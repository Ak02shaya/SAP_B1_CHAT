import base64
import json
import os
import re
import secrets
from email.message import EmailMessage

import msal
import requests
from anthropic import Anthropic
from fastapi import APIRouter, HTTPException
from fastapi.responses import RedirectResponse
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from pydantic import BaseModel

#from conversation_cache import build_context_messages
from excel_exporter import build_excel_bytes, build_excel_filename
from workspace_manager import build_ws_context_messages

from conversation_cache import (
    build_context_messages,
    get_next_ques_id,
    insert_email_draft_turn,
)

from urllib.parse import quote 

#TOKENREFRESH

#from google.auth.exceptions import RefreshError
#from googleapiclient.errors import HttpError
router = APIRouter(prefix="/api/v1/mail", tags=["Mail Compose"]) 

outlook_alias_router = APIRouter(prefix="/api/v1/email", tags=["Outlook OAuth Alias"]) #outlook alias router for /api/v1/email/* endpoints to avoid confusion with /api/v1/mail/* endpoints

# =====================================================================
# SHARED CONFIG & MODELS
# =====================================================================
client = Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))
MAIL_MODEL = os.getenv("MAIL_COMPOSE_MODEL", os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5"))

EMAIL_REGEX = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
#* Adding rule `6` to `SYSTEM_PROMPT` ensures Claude merges **only** relevant facts across the last 3 updates and uses the latest value if a figure appears more than once.
SYSTEM_PROMPT = """Convert the analytics summary into an email that strictly follows the user's instruction.
Return ONLY raw JSON: {"to":"","subject":"","body":""}. No markdown fences or extra text.

Rules:
- "to": recipient email address from the user's instruction (if any), else "".
- "subject": clear, brief report title (or use the exact subject the user asked for).
- "body": plain text only (no markdown bold, headers, or pipe tables).
  1. Follow the user's specific email instructions first: tone (formal, casual, urgent, executive), greeting/closing, custom fields, extra notes, or specific content they asked to include.
  2. Include only the verified numbers, totals, dates, and branches from the analytics summary—keep every figure exact.
  3. If the user asks to include extra fields that are NOT in the summary, leave a brief plain-text note like "[Field not available in report]" rather than inventing values.
  4. If the user does not specify a format, write a concise, professional email with a greeting, short summary, key figures, and sign-off.
  5. Omit "Worth a Look", follow-up suggestions, "[BUTTON]" lines, raw SQL, and internal notes.
  6. If multiple [Report update ...] sections are provided, include only facts relevant to the user's email instruction—ignore unrelated earlier reports. If the user asks to combine/include everything or the updates are about the same report, merge all distinct facts into one unified email; if the same figure appears more than once, use the latest update.
"""

# Server-side CSRF state map: state_token -> u_id
_oauth_states: dict[str, int] = {}
# Pending draft store so first-time OAuth login redirects straight to the draft
_pending_drafts: dict[int, "DraftRequest"] = {}


class MailComposeRequest(BaseModel):
    instruction: str
    u_id: int
    chat_id: int
    ws_id: int | None = None
    summary_override: str | None = None
    has_excel: bool = False
    sql: str | None = None
    include_recent_updates: bool = False # If True, include the last 3 assistant updates in the summary context for drafting the email.


class MailComposeResponse(BaseModel):
    to: str
    subject: str
    body: str
    gmail_url: str
    outlook_url: str


class DraftRequest(BaseModel):
    u_id: int
    to: str
    subject: str
    body: str
    sql: str | None = None
    question: str | None = None
    filename: str | None = None

class MailClassifyRequest(BaseModel):
    instruction: str
    
#tiny classifier endpoint

@router.post("/classify")
async def classify_mail_intent(payload: MailClassifyRequest):
    """Lightweight router (~100 tokens, no business_rules.md): decides NEEDS_DATA vs MAIL_ONLY."""
    res = client.messages.create(
        model=MAIL_MODEL,
        max_tokens=10,
        system=(
            "Classify the user's email request into exactly one word:\n"
            "- NEEDS_DATA: asks to fetch new/fresh business data, run a report, or query sales/stock/invoices/customers AND email it.\n"
            "- MAIL_ONLY: only asks to email, forward, draft, or reformat the previous/existing answer.\n"
            "Reply with ONLY NEEDS_DATA or MAIL_ONLY."
        ),
        messages=[{"role": "user", "content": payload.instruction}],
    )
    #label = res.content[0].text.strip().upper()
    label = next(  
        (b.text for b in res.content if getattr(b, "type", None) == "text"), #get the first text block
        "",
    ).strip().upper()
    needs_data = "NEEDS_DATA" in label
    return {"needs_data": needs_data}

def load_latest_summary(
    u_id: int,
    chat_id: int,
    ws_id: int | None = None,
    last_n: int = 3,
) -> str:
    """Fetch only the single latest assistant analytics summary from conversation_cache."""
    if ws_id:
        messages = build_ws_context_messages(u_id, ws_id, chat_id, "") or []
    else:
        messages = build_context_messages(u_id, chat_id, "") or []

    assistant_parts = [
        msg.get("content", "").strip()
        for msg in messages
        if msg.get("role") == "assistant"
        and isinstance(msg.get("content"), str)
        and msg.get("content").strip()
    ]
    recent = assistant_parts[-last_n:] #last N assistant messages
    if not recent:
        return ""
    return "\n\n---\n\n".join(
        f"[Report update {i + 1} of {len(recent)}]\n{text}" #get the index and total count for clarity
        for i, text in enumerate(recent)
    )
    #return assistant_parts[-1] if assistant_parts else ""


# =====================================================================
# 1. GMAIL SECTION (OAuth + PKCE + Draft with Excel Attachment in RAM)
# =====================================================================
GMAIL_CLIENT_ID = os.getenv("GMAIL_CLIENT_ID", "")
GMAIL_CLIENT_SECRET = os.getenv("GMAIL_CLIENT_SECRET", "")
GMAIL_REDIRECT_URI = os.getenv(
    "GMAIL_REDIRECT_URI",
    "http://127.0.0.1:7094/api/v1/mail/gmail/callback",
)
GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.compose"]

_gmail_tokens: dict[int, dict] = {}
_gmail_code_verifiers: dict[str, str] = {}


def _get_gmail_flow(state: str | None = None) -> Flow:
    """Build OAuth flow directly from .env variables."""
    if not (GMAIL_CLIENT_ID and GMAIL_CLIENT_SECRET):
        raise HTTPException(
            status_code=500,
            detail="Missing GMAIL_CLIENT_ID or GMAIL_CLIENT_SECRET in .env",
        )

    client_config = {
        "web": {
            "client_id": GMAIL_CLIENT_ID,
            "client_secret": GMAIL_CLIENT_SECRET,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [GMAIL_REDIRECT_URI],
        }
    }
    return Flow.from_client_config(
        client_config,
        scopes=GMAIL_SCOPES,
        redirect_uri=GMAIL_REDIRECT_URI,
        state=state,
    )


@router.get("/gmail/login")
def gmail_login(u_id: int):
    """Step 1: Redirect user to Google OAuth consent screen with CSRF-safe state and PKCE."""
    state_token = secrets.token_urlsafe(16)
    _oauth_states[state_token] = u_id
   
    # Server-side CSRF state map: state_token -> u_id
    #_oauth_states: dict[str, int] = {}
   
    flow = _get_gmail_flow(state=state_token)
    auth_url, _ = flow.authorization_url(
        access_type="offline",
        include_granted_scopes="true",
        prompt="select_account consent",
    )
    if flow.code_verifier:
        _gmail_code_verifiers[state_token] = flow.code_verifier
    return RedirectResponse(auth_url)


@router.get("/gmail/callback")
def gmail_callback(code: str, state: str = ""):
    """Step 2: Validate state, restore PKCE verifier, and exchange ?code=... for tokens."""
    u_id = _oauth_states.pop(state, None)
    if u_id is None:
        raise HTTPException(status_code=400, detail="Invalid or expired OAuth state.")

    try:
        flow = _get_gmail_flow(state=state)
        saved_verifier = _gmail_code_verifiers.pop(state, None)
        if saved_verifier:
            flow.code_verifier = saved_verifier

        flow.fetch_token(code=code)
        creds = flow.credentials
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Gmail authentication failed: {e}")

    _gmail_tokens[u_id] = {
        "token": creds.token,
        "refresh_token": creds.refresh_token,
        "token_uri": creds.token_uri,
        "client_id": creds.client_id,
        "client_secret": creds.client_secret,
        "scopes": list(creds.scopes or GMAIL_SCOPES),
    }
 
    pending = _pending_drafts.pop(u_id, None)
    if pending:
        gmail_res = create_gmail_draft_with_excel(pending)
        if gmail_res.get("web_link"):
            return RedirectResponse(gmail_res["web_link"])
    return {
        "status": "connected",
        "provider": "gmail",
        "u_id": u_id,
        "message": "Gmail connected. You can close this tab.",
    }


@router.post("/gmail/draft")
def create_gmail_draft_with_excel(payload: DraftRequest):
    """Create a Gmail draft with the Excel report attached directly from RAM."""
    token_data = _gmail_tokens.get(payload.u_id)
    if not token_data:
        raise HTTPException(
            status_code=401,
            detail=(
                f"Gmail not connected for u_id={payload.u_id}. "
                f"Open /api/v1/mail/gmail/login?u_id={payload.u_id} first."
            ),
        )

    creds = Credentials(**token_data)
    service = build("gmail", "v1", credentials=creds)

    msg = EmailMessage()
    if payload.to:
        msg["To"] = payload.to
    msg["Subject"] = payload.subject
    msg.set_content(payload.body)

    if payload.sql:
        excel_buffer = build_excel_bytes(payload.sql, payload.question)
        filename = payload.filename or build_excel_filename(payload.question or payload.subject)
        msg.add_attachment(
            excel_buffer.getvalue(),
            maintype="application",
            subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            filename=filename,
        )

    encoded_msg = base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")
    draft = (
        service.users()
        .drafts()
        .create(userId="me", body={"message": {"raw": encoded_msg}})
        .execute()
    )

    draft_id = draft.get("id", "")
    message_id = draft["message"]["id"]
    draft_url = f"https://mail.google.com/mail/u/0/#drafts?compose={message_id}"
    return {
        "draft_id": draft_id,
        "web_link": draft_url,
    }


# =====================================================================
# 2. OUTLOOK SECTION (Microsoft Entra ID OAuth + Graph Draft with Excel)
# =====================================================================
OUTLOOK_CLIENT_ID = os.getenv("OUTLOOK_CLIENT_ID", "")
OUTLOOK_TENANT_ID = os.getenv("OUTLOOK_TENANT_ID", "")
OUTLOOK_CLIENT_SECRET = os.getenv("OUTLOOK_CLIENT_SECRET", "")
OUTLOOK_REDIRECT_URI = os.getenv(
    "OUTLOOK_REDIRECT_URI", "http://localhost:7094/api/v1/email/outlook/callback")
OUTLOOK_AUTHORITY = f"https://login.microsoftonline.com/{OUTLOOK_TENANT_ID}"
OUTLOOK_SCOPES = ["Mail.ReadWrite", "Mail.Send"]

_outlook_tokens: dict[int, str] = {}


def _get_msal_app() -> msal.ConfidentialClientApplication:
    if not (OUTLOOK_CLIENT_ID and OUTLOOK_TENANT_ID and OUTLOOK_CLIENT_SECRET):
        raise HTTPException(
            status_code=500,
            detail="Missing OUTLOOK_CLIENT_ID, OUTLOOK_TENANT_ID, or OUTLOOK_CLIENT_SECRET in .env",
        )
    return msal.ConfidentialClientApplication(
        OUTLOOK_CLIENT_ID,
        authority=OUTLOOK_AUTHORITY,
        client_credential=OUTLOOK_CLIENT_SECRET,
    )


@router.get("/outlook/login")
def outlook_login(u_id: int):
    """Step 1: Redirect user to Microsoft Entra ID login with CSRF-safe state."""
    state_token = secrets.token_urlsafe(16)
    _oauth_states[state_token] = u_id

    # Server-side CSRF state map: state_token -> u_id
   # _oauth_states: dict[str, int] = {}

    msal_app = _get_msal_app()
    auth_url = msal_app.get_authorization_request_url(
        scopes=OUTLOOK_SCOPES,
        redirect_uri=OUTLOOK_REDIRECT_URI,
        state=state_token,
    )
    return RedirectResponse(auth_url)


@router.get("/outlook/callback")
def outlook_callback(code: str, state: str = ""):
    """Step 2: Validate state and exchange ?code=... for access token."""
    u_id = _oauth_states.pop(state, None)
    if u_id is None:
        raise HTTPException(status_code=400, detail="Invalid or expired OAuth state.")

    msal_app = _get_msal_app()
    result = msal_app.acquire_token_by_authorization_code(
        code=code,
        scopes=OUTLOOK_SCOPES,
        redirect_uri=OUTLOOK_REDIRECT_URI,
    )
    if "access_token" not in result:
        raise HTTPException(
            status_code=400,
            detail=result.get("error_description", "Failed to acquire Outlook access token."),
        )
    
    _outlook_tokens[u_id] = result["access_token"]
    pending = _pending_drafts.pop(u_id, None)
    if pending:
        outlook_res = create_outlook_draft_with_excel(pending)
        if outlook_res.get("web_link"):
            return RedirectResponse(outlook_res["web_link"])
    
    return {
        "status": "connected",
        "provider": "outlook",
        "u_id": u_id,
        "message": "Outlook connected. You can close this tab.",
    }

@outlook_alias_router.get("/outlook/callback")
def outlook_callback_alias(code: str, state: str = ""):
    return outlook_callback(code=code, state=state)


@router.post("/outlook/draft")
def create_outlook_draft_with_excel(payload: DraftRequest):
    """Create an Outlook draft in the user's Drafts folder with Excel attached from RAM."""
    access_token = _outlook_tokens.get(payload.u_id)
    if not access_token:
        raise HTTPException(
            status_code=401,
            detail=(
                f"Outlook not connected for u_id={payload.u_id}. "
                f"Open /api/v1/mail/outlook/login?u_id={payload.u_id} first."
            ),
        )

    attachments = []
    if payload.sql:
        excel_buffer = build_excel_bytes(payload.sql, payload.question)
        encoded_file = base64.b64encode(excel_buffer.getvalue()).decode("utf-8")
        attachment_name = payload.filename or build_excel_filename(payload.question or payload.subject)
        attachments.append(
            {
                "@odata.type": "#microsoft.graph.fileAttachment",
                "name": attachment_name,
                "contentType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "contentBytes": encoded_file,
            }
        )

    graph_payload = {
        "subject": payload.subject,
        "body": {
            "contentType": "Text",
            "content": payload.body,
        },
        "toRecipients": [{"emailAddress": {"address": payload.to}}] if payload.to else [],
        "attachments": attachments,
    }

    res = requests.post(
        "https://graph.microsoft.com/v1.0/me/messages",
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        },
        json=graph_payload,
        timeout=30,
    )
    if res.status_code >= 400:
        raise HTTPException(status_code=res.status_code, detail=res.text)


    # data = res.json()
    # draft_id = data.get("id", "")
    # web_link = data.get("webLink")
    # # Microsoft Graph returns /deeplink/read/ by default; switch to /deeplink/compose/ so the draft opens editable
    # # web_link = web_link.replace("/deeplink/read/", "/deeplink/compose/")
    # web_link = f"https://outlook.cloud.microsoft/mail/deeplink/compose?ItemID={quote(draft_id, safe='')}&exvsurl=1"
    # #draft_id = data.get("id", "")
    # # For work/school Microsoft 365 accounts use outlook.office.com;
    # # for personal @outlook.com/@hotmail.com accounts use outlook.live.com
    # #outlook_url = f"https://outlook.office.com/mail/deeplink/compose?ItemID={quote(draft_id, safe='')}"
    
    # return {
    #     #"draft_id": data.get("id"),
    #     "draft_id": draft_id,
    #     #"message_id": data.get("message", {}).get("id"),
    #     #"web_link": "https://outlook.office.com/mail/drafts/" + quote(data.get("id", ""), safe=""),  
    #      "web_link": web_link,
    #     #"web_link": data.get("webLink"),
    # }
    # data = res.json()
    # draft_id = data.get("id", "")
    # # Outlook Web's compose deeplink expects ?ItemID= only (no /<ID> in the path)
    # web_link = (
    #     f"https://outlook.cloud.microsoft/mail/deeplink/compose?ItemID={quote(draft_id, safe='')}&exvsurl=1"
    #     if draft_id
    #     else "https://outlook.cloud.microsoft/mail/drafts"
    # )

    # return {
    #     "draft_id": draft_id,
    #     "web_link": web_link,
    # }

    # data = res.json()
    # draft_id = data.get("id", "")
    # return {
    #     "draft_id": draft_id,
    #     "web_link": "https://outlook.cloud.microsoft/mail/drafts",
    # }

    # Get the created Outlook draft
    data = res.json()
    draft_id = data.get("id")

    if not draft_id:
        raise HTTPException(
            status_code=500,
            detail="Outlook draft created, but draft ID was not returned."
        )

    # URL-encode the Microsoft Graph message ID
    encoded_id = quote(draft_id, safe="")

    # Open the exact draft directly in Outlook compose mode
    web_link = (
        f"https://outlook.cloud.microsoft/mail/deeplink/compose/"
        f"{encoded_id}?ItemID={encoded_id}&exvsurl=1"
    )

    return {
        "draft_id": draft_id,
        "web_link": web_link
    }



# =====================================================================
# 3. MAIN COMPOSE ENDPOINT (Preview Card + Auto Draft / Login Links)
# =====================================================================
@router.post("/compose", response_model=MailComposeResponse)
async def compose_email(payload: MailComposeRequest):
    """Compose an email draft from the latest verified analytics summary and user instruction."""
# 1. Prefer the fresh summary passed from the combined flow; fallback to conversation_cache
    summary_text = (payload.summary_override or "").strip()
    if not summary_text:
        last_n = 3 if payload.include_recent_updates else 1
        summary_text = load_latest_summary(
            u_id=payload.u_id,
            chat_id=payload.chat_id,
            ws_id=payload.ws_id,
            last_n=last_n,
        )

    if not summary_text:
        raise HTTPException(
            status_code=404,
            detail="No verified report summary found to draft an email. Please run a data query first.",
        )

    print(
        f"[MAIL DEBUG] u_id={payload.u_id} | has_excel={payload.has_excel} | "
        f"has_sql={bool(payload.sql)} | gmail_connected={payload.u_id in _gmail_tokens} | "
        f"outlook_connected={payload.u_id in _outlook_tokens}"
    )

    # 2. Build user message for Claude
    has_attachment = bool(payload.has_excel or payload.sql)
    excel_note = (
        "An Excel (.xlsx) file will be attached to this report."
        if has_attachment
        else "No Excel file was attached to this turn."
    )
    user_prompt = (
        f"User instruction: {payload.instruction}\n\n"
        f"Excel status: {excel_note}\n\n"
        f"Latest verified analytics summary:\n{summary_text}"
    )

    # 3. Lightweight Claude call
    response = client.messages.create(
        model=MAIL_MODEL,
        max_tokens=2000,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_prompt}],
    )

    usage = response.usage
    in_tokens = usage.input_tokens or 0
    out_tokens = usage.output_tokens or 0
    cache_read = getattr(usage, "cache_read_input_tokens", 0) or 0
    cache_write = getattr(usage, "cache_creation_input_tokens", 0) or 0
    total_tokens = in_tokens + out_tokens + cache_read + cache_write
    print(
        f"[MAIL COMPOSE TOKENS] input={in_tokens} | output={out_tokens} | "
        f"cache_read={cache_read} | cache_write={cache_write} | total={total_tokens}"
    )

    text_block = next(
    (block for block in response.content if getattr(block, "type", None) == "text"),
    None,
    )
    if text_block is None:
        raise HTTPException(
        status_code=500,
        detail="Model returned no text block for the email draft.",
    )

    raw_text = text_block.text.strip()

    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError:
        cleaned = re.sub(r"^```json\s*|\s*```$", "", raw_text, flags=re.IGNORECASE).strip()
        try:
            parsed = json.loads(cleaned)
        except json.JSONDecodeError:
            raise HTTPException(
                status_code=500,
                detail=f"Model returned incomplete JSON (stop_reason={response.stop_reason}). Try again.",
            )

    to_email = (parsed.get("to") or "").strip()
    if not to_email:
        match = EMAIL_REGEX.search(payload.instruction)
        if match:
            to_email = match.group(0)

    subject = (parsed.get("subject") or "SAP Business One Report").strip()
    body = (parsed.get("body") or "").strip()

    draft_req = DraftRequest(
        u_id=payload.u_id,
        to=to_email,
        subject=subject,
        body=body,
        sql=payload.sql,
        question=subject,
    )

    # Gmail: create real draft with Excel if connected, else link to Google sign-in
    if payload.u_id in _gmail_tokens:
        gmail_res = create_gmail_draft_with_excel(draft_req)
        gmail_url = gmail_res.get("web_link") or ""
    else:
        _pending_drafts[payload.u_id] = draft_req
        gmail_url = f"/api/v1/mail/gmail/login?u_id={payload.u_id}"

    # Outlook: create real draft with Excel if connected, else link to Microsoft sign-in
    if payload.u_id in _outlook_tokens:
        outlook_res = create_outlook_draft_with_excel(draft_req)
        outlook_url = outlook_res.get("web_link") or ""
    else:
        _pending_drafts[payload.u_id] = draft_req
        outlook_url = f"/api/v1/mail/outlook/login?u_id={payload.u_id}"
        
    # Save email draft under role='assistant' in conversation_cache (non-workspace chats)
    if not payload.ws_id:
        try:
            q_id = get_next_ques_id(payload.u_id, payload.chat_id)
            insert_email_draft_turn(
                u_id=payload.u_id,
                chat_id=payload.chat_id,
                ques_id=q_id,
                question=payload.instruction,
                to_email=to_email,
                subject=subject,
                body=body,
                sql_query=payload.sql,
                chat_title=None,
            )
        except Exception as save_err:
            print(f"[MAIL CACHE WARNING] Could not save email draft: {save_err}", flush=True)

    return MailComposeResponse(
        to=to_email,
        subject=subject,
        body=body,
        gmail_url=gmail_url,
        outlook_url=outlook_url,
    )

