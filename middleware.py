from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
import anthropic
import os
import json
import requests
import re
import time
import logging
import threading
import hashlib
from dotenv import load_dotenv
from fastapi.responses import StreamingResponse
from datetime import datetime
from chart_generator import build_visual_from_summary
from entity_cache import smart_spell_check, refresh_ram_dictionary
#from sqlite_cache import init_db, get_cached_sql, save_cached_sql

from conversation_cache import (
    build_context_messages,
    insert_conversation_turn,
    insert_email_draft_turn, # mail_compose.py uses this to save the email draft turn in the conversation cache
    get_next_chat_id,
    get_next_ques_id,
)

from workspace_manager import (
    get_next_ws_id,
    get_next_ws_chat_id,
    get_next_ws_ques_id,
    build_ws_context_messages,
    insert_ws_conversation_turn,
    get_user_workspaces_tree,
    get_user_recent_chats,
)
from workspace_meta import (
    init_workspace_meta_db,
    upsert_workspace_meta,
    get_user_workspace_meta_map,
    list_user_meta_workspace_ids,
    list_user_categories,
)

from excel_exporter import router as excel_router
from pdf_exporter import router as pdf_router
from auth import router as auth_router
from config import LIVE_QUERY_URL, DB_API_KEY
from dashboard_manager import (
    create_dashboard,
    get_dashboard,
    list_dashboards,
    list_dashboard_workspace_ids,
    open_dashboard,
    refresh_dashboard,
)
import mail_compose
#from excel_duckdb_query import router as excel_duckdb_router

#init_db()
#init_conversation_db()

load_dotenv()

current_date = datetime.now().strftime("%Y-%m-%d")
current_year = datetime.now().strftime("%Y")
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5")
client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))

# Sonnet 5.5 has adaptive thinking ON by default at effort "high", which is where most output tokens go.
# "between_tools" removes up-front thinking (thinking: "disabled" returns a 400 on this model).
# Effort can be tuned from .env: low / medium / high.
EFFORT_SQL = os.getenv("CLAUDE_EFFORT_SQL", "medium")      # calls that write SQL
EFFORT_ANSWER = os.getenv("CLAUDE_EFFORT_ANSWER", "low")   # calls that only write the answer


def llm_options(effort: str) -> dict:
    """Extra request options for Sonnet 5.5 (sent via extra_body so any SDK version accepts them)."""
    if "sonnet-5-5" not in CLAUDE_MODEL:
        return {}
    return {"extra_body": {"thinking": {"type": "between_tools"}, "output_config": {"effort": effort}}}


PDF_REQUEST_RE = re.compile(r"\bpdfs?\b|\bportable document(?: format)?\b", re.IGNORECASE)
EXCEL_REQUEST_RE = re.compile(r"\b(?:excel|xlsx|sheet|spreadsheet)\b", re.IGNORECASE)
PDF_FOLLOWUP_RE = re.compile(
    r"\b(?:same|above|previous|another|different|similar|like|that|those|again)\b|"
    r"\b(?:what|how) about\b",
    re.IGNORECASE,
)
PDF_OUTPUT_TOOL = {
    "name": "return_pdf_outputs",
    "description": "Return separate concise chat text and complete PDF report content.",
    "input_schema": {
        "type": "object",
        "properties": {
            "chat_reply": {
                "type": "string",
                "description": "A polite greeting and at most two short summary sentences for the chat UI. Do not show equations, detailed breakdowns, or [BUTTON] follow-up lines.",
            },
            "pdf_content": {
                "type": "string",
                "description": "Standalone report-ready Markdown for the PDF. Use verified HANA results, relevant headings and tables. Do not include arithmetic equations or values not present in the HANA results.",
            },
        },
        "required": ["chat_reply", "pdf_content"],
    },
}


def is_pdf_request(question: str) -> bool:
    return bool(PDF_REQUEST_RE.search(question or ""))

EMAIL_REQUEST_RE = re.compile(  # matches email addresses or words like "send", "mail", "email", "draft", "forward", "share"
    r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}|\b(send|mail|email|draft|forward|share)\b",
    re.IGNORECASE,
)    

EMAIL_UPDATE_RE = re.compile(r"\b(add|update|include|also|append|change|edit|modify)\b", re.IGNORECASE)


def is_pdf_followup(question: str, messages: list[dict]) -> bool:
    if is_pdf_request(question):
        return True
    if EXCEL_REQUEST_RE.search(question or "") or not PDF_FOLLOWUP_RE.search(question or ""):
        return False

    prior_user_messages = [
        message for message in messages[:-1]
        if message.get("role") == "user" and isinstance(message.get("content"), str)
    ]
    for message in reversed(prior_user_messages):
        prior_question = message["content"]
        if is_pdf_request(prior_question):
            return True
        if EXCEL_REQUEST_RE.search(prior_question) or not PDF_FOLLOWUP_RE.search(prior_question):
            return False
    return False


def extract_pdf_outputs(response) -> tuple[str, str, int, int]:
    block = next(
        (
            item for item in response.content
            if getattr(item, "type", None) == "tool_use"
            and getattr(item, "name", None) == PDF_OUTPUT_TOOL["name"]
        ),
        None,
    )
    if block is None or not isinstance(block.input, dict):
        raise RuntimeError("The assistant did not return separate chat and PDF content")

    chat_reply = block.input.get("chat_reply")
    pdf_content = block.input.get("pdf_content")
    if not isinstance(chat_reply, str) or not chat_reply.strip():
        raise RuntimeError("The assistant returned an empty chat summary")
    if not isinstance(pdf_content, str) or not pdf_content.strip():
        raise RuntimeError("The assistant returned empty PDF content")

    usage = response.usage
    return (
        chat_reply.strip(),
        pdf_content.strip(),
        int(usage.input_tokens),
        int(usage.output_tokens),
    )


def build_pdf_formatter_messages(messages: list[dict]) -> list[dict]:
    tool_names = {}
    transcript = []

    def value(block, key, default=None):
        if isinstance(block, dict):
            return block.get(key, default)
        return getattr(block, key, default)

    def text_content(content):
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "\n".join(
                str(value(block, "text", ""))
                for block in content
                if value(block, "type") == "text"
            )
        return json.dumps(content, ensure_ascii=False, default=str)

    for message in messages:
        role = message.get("role", "user")
        content = message.get("content", "")
        if isinstance(content, str):
            transcript.append(f"{role.title()}: {content}")
            continue
        if not isinstance(content, list):
            continue

        for block in content:
            block_type = value(block, "type")
            if role == "assistant" and block_type == "tool_use":
                if value(block, "name") == "execute_hana_sql":
                    tool_names[value(block, "id")] = "execute_hana_sql"
            elif role == "user" and block_type == "tool_result":
                tool_use_id = value(block, "tool_use_id")
                if tool_names.get(tool_use_id) == "execute_hana_sql":
                    result = text_content(value(block, "content", ""))
                    transcript.append(f"Executed SQL result:\n{result}")
            elif block_type == "text":
                label = "Assistant (unverified context)" if role == "assistant" else role.title()
                transcript.append(f"{label}: {value(block, 'text', '')}")

    return [{"role": "user", "content": "\n\n".join(transcript)}]


def generate_pdf_outputs(messages: list[dict], system: list[dict]) -> tuple[str, str, int, int]:
    formatter_system = system + [{
        "type": "text",
        "text": (
            "For this PDF request, create two independent outputs. The chat_reply must be a polite "
            "greeting plus at most two short sentences, with no calculations, equations, detailed "
            "breakdowns, or follow-up buttons. The pdf_content must be a complete standalone report "
            "relevant to the user's request. Use prior user questions and assistant answers to resolve "
            "follow-up references and carry forward the previous report's measures, date range, grouping, "
            "and structure. The current question determines what changes. Do not reuse previous numeric "
            "values; all report facts must come from SQL results produced for this current turn. Do not "
            "calculate totals or percentages unless the exact value is already "
            "returned by SQL; do not show arithmetic expressions. "
            "Use concise headings and a Markdown table when useful. Do not put download instructions "
            "or a conversational greeting inside the PDF report. You must return both fields by calling "
            "the return_pdf_outputs tool; do not answer with ordinary text."
        ),
    }]
    response = client.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=4000,
        system=formatter_system,
        messages=build_pdf_formatter_messages(messages),
        tools=[PDF_OUTPUT_TOOL],
        tool_choice={"type": "auto"},
        **llm_options(EFFORT_ANSWER),
    )
    return extract_pdf_outputs(response)


HANA_SCHEMA = os.getenv("HANA_SCHEMA_NAME")

import sys
import logging
from pathlib import Path
 
sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")
 
# Folder next to your script (e.g., my_bot/logs/)
LOG_DIR = Path(__file__).resolve().parent / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
 
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
    handlers=[
        logging.FileHandler(LOG_DIR / "bot.log", encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger(__name__)

hana_session = requests.Session()

#refresh_ram_dictionary()

app = FastAPI()
app.include_router(mail_compose.router)
app.include_router(mail_compose.outlook_alias_router) # includes /api/v1/email/* endpoints for Outlook OAuth alias to avoid confusion with /api/v1/mail/* endpoints

@app.middleware("http")
async def disable_static_cache(request, call_next):
    path = request.url.path
    is_static_asset = path == "/" or path.endswith((".html", ".css", ".js"))
    if is_static_asset:
        request.scope["headers"] = [
            (k, v)
            for k, v in request.scope.get("headers", [])
            if k.lower() not in (b"if-none-match", b"if-modified-since")
        ]
    response = await call_next(request)
    if is_static_asset:
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response


app.include_router(auth_router)
app.include_router(excel_router)
app.include_router(pdf_router)

#app.include_router(excel_duckdb_router)

@app.on_event("startup")
def startup_event():
    init_workspace_meta_db()
    logger.info("Starting background RAM dictionary fetch...")
    thread = threading.Thread(target=refresh_ram_dictionary, daemon=True)
    thread.start()

#class AskRequest(BaseModel):
    #question: str
    #session_id: str = "default"

class AskRequest(BaseModel):
    question: str
    u_id: int
    chat_id: int
    ques_id: int = 1
    chat_title: str | None = None
    ws_id: int | None = None
    ws_name: str | None = None


class CreateDashboardRequest(BaseModel):
    u_id: int
    ws_id: int
    dhb_name: str
    dhb_prompt: str


class CreateWorkspaceRequest(BaseModel):
    u_id: int
    ws_name: str
    category: str | None = "General"
    description: str | None = ""


class UpdateWorkspaceMetaRequest(BaseModel):
    u_id: int
    ws_id: int
    ws_name: str
    category: str | None = "General"
    description: str | None = ""


class VisualRebuildItem(BaseModel):
    key: str
    summary: str
    prompt: str = ""


class VisualRebuildRequest(BaseModel):
    items: list[VisualRebuildItem]

def generate_session_id(question: str) -> str:
    """Generates a simple session hash. The frontend can also send one."""
    return "default"


def execute_via_company_api(sql_query: str):
    clean_sql = sql_query.replace("```sql", "").replace("```", "").strip()
    check_query = clean_sql.upper()

    if not check_query.startswith("SELECT") or any(
        keyword in check_query
        for keyword in ["DROP ", "DELETE ", "UPDATE ", "INSERT ", "ALTER ", "EXEC ", "CREATE "]
    ):
        return [{"error": "Security Alert: Only SELECT queries are permitted."}]

    try:
        headers = {
            "QIKCHAT-API-KEY": DB_API_KEY,
            "Content-Type": "application/json",
        }

        response = hana_session.post(
            LIVE_QUERY_URL,
            headers=headers,
            data=clean_sql.encode("utf-8"),
            timeout=120,
        )

        response.raise_for_status()

        data = response.json()
        if isinstance(data, dict) and any(k.lower() in ["error", "message", "errormessage"] for k in data.keys()):
            return [{"error": str(data)}]
        data_list = data if isinstance(data, list) else data.get("value", data.get("results", []))

        is_aggregate = any(k in check_query for k in ["SUM(", "COUNT(", "GROUP BY"])

        if not is_aggregate and isinstance(data_list, list) and len(data_list) > 100:
            logger.warning(f"Large data dump intercepted: {len(data_list)} rows. Truncating to 100.")
            return {
                "system_message": f"Data was too large ({len(data_list)} rows). Here are the first 100 items.",
                "data": data_list[:100],
            }
        return data_list

    except requests.exceptions.RequestException as e:
        print(f"CONNECTION ERROR: {str(e)}")
        return [{"error": f"API Request Failed: {str(e)}"}]


# ──────────────────────────────────────────────────────────────
#  Business Rules Loader
# ──────────────────────────────────────────────────────────────
RULES_FILE_PATH = os.path.join(os.path.dirname(__file__), "business_rules.md")


def load_business_rules() -> str:
    """Reads business_rules.md to inject into the LLM prompt."""
    try:
        with open(RULES_FILE_PATH, "r", encoding="utf-8") as file:
            return file.read()
    except FileNotFoundError:
        print("Warning: business_rules.md not found. Proceeding without business rules.")
        return ""


def log_field_usage(sql_query: str) -> list[str]:
    custom_fields = list(set(re.findall(r'"?(U_[A-Za-z0-9_]+)"?', sql_query, re.IGNORECASE)))
    if custom_fields:
        logger.info(f"UDFs Detected in SQL: {', '.join(custom_fields)}")
    return custom_fields


def joined_sql(executed):
    """All successful SQL statements of this turn (a question can run several queries in parallel)."""
    return "\n\n".join(q for q, _ in executed) or None


def joined_preview(executed):
    parts = [p for _, p in executed if p]
    return " | ".join(parts)[:2000] if parts else None


def clean_summary(text: str) -> str:
    """Final answer text without the [BUTTON] follow-up lines, for the conversation summary column."""
    lines = [ln for ln in (text or "").split("\n") if "[BUTTON]" not in ln]
    return "\n".join(lines).strip()[:6000]

def strip_scratchpad(text: str) -> str:
    """Strips any accidental pre-greeting calculation text before the opening emoji."""
    match = re.search(r"[\U0001F300-\U0001FAFF\u2600-\u27BF]", text or "")
    if match and match.start() > 0:
        preamble = text[:match.start()].lower()
        if any(w in preamble for w in ["let me", "compute", "calculate", "total ≈", "total =", "data runs", "approx"]):
            return text[match.start():].lstrip()
    return text

def compact_rows(data):
    """
    Compact form of a database result for the model: column names once, rows as arrays,
    SAP 6-decimal strings ("19337.000000") turned into plain numbers. Errors and anything
    that is not a list of row dicts are returned unchanged.
    """
    payload, extra = data, {}
    if isinstance(data, dict) and isinstance(data.get("data"), list):
        extra = {k: v for k, v in data.items() if k != "data"}
        payload = data["data"]
    if (
        not isinstance(payload, list)
        or not payload
        or not all(isinstance(r, dict) for r in payload)
        or any("error" in str(k).lower() for r in payload for k in r)
    ):
        return data

    cols = list(payload[0].keys())

    def clean(v):
        if v is None:
            return ""
        if isinstance(v, str) and re.fullmatch(r"-?\d+\.\d{6}", v):
            t = v.rstrip("0").rstrip(".")
            return int(t) if "." not in t else float(t)
        return v

    out = {"columns": cols, "rows": [[clean(r.get(c)) for c in cols] for r in payload], "row_count": len(payload)}
    out.update(extra)
    return out


def to_model_json(data) -> str:
    """Compact JSON text (no spaces) sent to the model."""
    return json.dumps(compact_rows(data), ensure_ascii=False, separators=(",", ":"), default=str)


def make_result_preview(raw_data, max_rows: int = 10, max_chars: int = 1200):
    """
    Compact JSON of the first rows returned by the database. Stored with the turn so follow-up
    questions can use keys such as ItemCode, CardCode and DocEntry without re-running the query.
    """
    rows = raw_data.get("data") if isinstance(raw_data, dict) else raw_data
    if not isinstance(rows, list) or not rows:
        return None
    text = to_model_json(rows[:max_rows])
    return text if len(text) <= max_chars else text[:max_chars] + "..."

def sql_escape(value):
    if value is None:
        return None
    s = str(value)
    s = s.replace("\\'", "'")
    s = s.replace("\\", "")
    return s.replace("'", "")  # Remove apostrophes

# ──────────────────────────────────────────────────────────────
#  Terminal SQL Logger
# ──────────────────────────────────────────────────────────────
def log_sql_to_terminal(sql: str, source: str = "AI Generated"):
    """Prints the SQL query prominently in the terminal."""
    timestamp = datetime.now().strftime("%H:%M:%S")
    print("\n" + "=" * 60)
    print(f"  [{timestamp}] SQL QUERY ({source})")
    print("=" * 60)
    print(sql)
    print("-" * 60 + "\n")


# ──────────────────────────────────────────────────────────────
#  API Endpoints
# ──────────────────────────────────────────────────────────────
@app.post("/api/v1/clear_cache")
def clear_schema_cache():
    try:
        logger.info("Manual schema cache refresh triggered via UI.")
        thread = threading.Thread(target=refresh_ram_dictionary, daemon=True)
        thread.start()
        return {"status": "success", "message": "Cache refresh started in background."}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

class ClearConversationRequest(BaseModel):
    session_id: str = "default"

@app.get("/api/v1/next_chat_id/{u_id}")
def fetch_next_chat_id(u_id: int):
    return {"chat_id": get_next_chat_id(u_id)}


@app.get("/api/v1/chats/{u_id}")
def fetch_user_recent_chats(u_id: int):
    try:
        return {"chats": get_user_recent_chats(u_id)}
    except Exception as exc:
        logger.warning("Recent chats fetch failed for user %s: %s", u_id, exc)
        return {"chats": []}

@app.post("/api/v1/clear_conversation")
def clear_conversation_history(request: ClearConversationRequest):
    """No-op for HANA persistence: history is preserved per U_ID and CHAT_ID."""
    logger.info(f"Session ended cleanly: {request.session_id}")
    return {"status": "success", "message": "Session closed."}


@app.post("/api/v1/visuals/rebuild")
def rebuild_history_visuals(request: VisualRebuildRequest):
    """Rebuilds Plotly/chart payloads for saved historical messages containing Markdown tables."""
    visuals: dict[str, dict | None] = {}
    for item in request.items[:25]:
        try:
            visuals[item.key] = build_visual_from_summary(item.summary, user_prompt=item.prompt or "")
        except Exception as exc:
            logger.warning("Visual rebuild warning for key %s: %s", item.key, exc)
            visuals[item.key] = None
    return {"visuals": visuals}

 # Next Workspace / Chat / Question ID" endpoints for the frontend to get the next available IDs for a user.
@app.get("/api/v1/ws/next_ws_id/{u_id}")
def fetch_next_ws_id(u_id: int):
    return {"ws_id": get_next_ws_id(u_id)}


@app.get("/api/v1/ws/next_chat_id/{u_id}/{ws_id}")
def fetch_next_ws_chat_id(u_id: int, ws_id: int):
    return {"chat_id": get_next_ws_chat_id(u_id, ws_id)}


@app.post("/api/v1/ws/create")
def create_workspace(request: CreateWorkspaceRequest):
    if not request.ws_name.strip():
        raise HTTPException(status_code=400, detail="Workspace name is required")
    try:
        u_id = int(request.u_id)
        candidate_ids = [1]
        try:
            candidate_ids.append(get_next_ws_id(u_id))
        except Exception as exc:
            logger.warning("get_next_ws_id failed for user %s: %s", u_id, exc)
        meta_ids = list_user_meta_workspace_ids(u_id)
        try:
            dhb_ids = list_dashboard_workspace_ids(u_id)
        except Exception as exc:
            logger.warning("list_dashboard_workspace_ids failed for user %s: %s", u_id, exc)
            dhb_ids = []
        if meta_ids:
            candidate_ids.append(max(meta_ids) + 1)
        if dhb_ids:
            candidate_ids.append(max(dhb_ids) + 1)
        next_ws_id = max(candidate_ids)

        meta = upsert_workspace_meta(
            u_id=u_id,
            ws_id=next_ws_id,
            ws_name=request.ws_name,
            category=request.category,
            description=request.description,
        )
        return {
            "workspace": {
                **meta,
                "chats": [],
                "chat_count": 0,
                "dashboards": [],
                "dashboard_count": 0,
            }
        }
    except Exception as exc:
        logger.error("Workspace creation failed for user %s: %s", request.u_id, exc)
        raise HTTPException(status_code=500, detail="Could not create workspace")


@app.patch("/api/v1/ws/meta")
def update_workspace_meta(request: UpdateWorkspaceMetaRequest):
    if not request.ws_name.strip():
        raise HTTPException(status_code=400, detail="Workspace name is required")
    try:
        meta = upsert_workspace_meta(
            u_id=int(request.u_id),
            ws_id=int(request.ws_id),
            ws_name=request.ws_name,
            category=request.category,
            description=request.description,
        )
        return {"workspace": meta}
    except Exception as exc:
        logger.error("Workspace update failed for user %s ws %s: %s", request.u_id, request.ws_id, exc)
        raise HTTPException(status_code=500, detail="Could not update workspace")


@app.get("/api/v1/ws/tree/{u_id}")
def fetch_user_workspaces_tree(u_id: int):
    try:
        try:
            workspaces = get_user_workspaces_tree(u_id)
        except Exception as exc:
            logger.warning("get_user_workspaces_tree failed for user %s: %s", u_id, exc)
            workspaces = []

        workspace_by_id = {int(workspace["ws_id"]): workspace for workspace in workspaces}
        meta_map = get_user_workspace_meta_map(u_id)

        for ws_id, meta in meta_map.items():
            if ws_id not in workspace_by_id:
                ws_obj = {
                    "ws_id": ws_id,
                    "ws_name": meta["ws_name"],
                    "chats": [],
                }
                workspace_by_id[ws_id] = ws_obj
                workspaces.append(ws_obj)

        try:
            dashboard_ws_ids = list_dashboard_workspace_ids(u_id)
        except Exception as exc:
            logger.warning("list_dashboard_workspace_ids failed for user %s: %s", u_id, exc)
            dashboard_ws_ids = []

        for ws_id in dashboard_ws_ids:
            workspace = workspace_by_id.get(ws_id)
            if workspace is None:
                workspace = {
                    "ws_id": ws_id,
                    "ws_name": f"Workspace {ws_id}",
                    "chats": [],
                }
                workspace_by_id[ws_id] = workspace
                workspaces.append(workspace)

        for workspace in workspaces:
            ws_id = int(workspace["ws_id"])
            meta = meta_map.get(ws_id)
            if meta:
                workspace["ws_name"] = meta["ws_name"]
                workspace["category"] = meta["category"]
                workspace["description"] = meta["description"]
                workspace["updated_at"] = meta["updated_at"]
            else:
                workspace["category"] = workspace.get("category") or "General"
                workspace["description"] = workspace.get("description") or ""
                workspace["updated_at"] = workspace.get("updated_at") or ""

            try:
                dashboards = list_dashboards(u_id, ws_id)
            except Exception as exc:
                logger.warning("list_dashboards failed for user %s ws %s: %s", u_id, ws_id, exc)
                dashboards = []

            chats = workspace.get("chats") or []
            workspace["chats"] = chats
            workspace["chat_count"] = len(chats)
            workspace["dashboards"] = dashboards
            workspace["dashboard_count"] = len(dashboards)

        workspaces.sort(key=lambda workspace: int(workspace["ws_id"]))
        return {
            "workspaces": workspaces,
            "categories": list_user_categories(u_id),
        }
    except Exception as exc:
        logger.error("Workspace tree loading failed for user %s: %s", u_id, exc)
        raise HTTPException(status_code=500, detail="Could not load workspaces")


def validate_workspace_owner(u_id: int, ws_id: int) -> None:
    owned_ids = set(list_user_meta_workspace_ids(u_id))
    try:
        workspaces = get_user_workspaces_tree(u_id)
        owned_ids.update(int(workspace["ws_id"]) for workspace in workspaces)
    except Exception as exc:
        logger.warning("validate_workspace_owner tree lookup warning for user %s: %s", u_id, exc)
    try:
        owned_ids.update(list_dashboard_workspace_ids(u_id))
    except Exception as exc:
        logger.warning("validate_workspace_owner dashboard lookup warning for user %s: %s", u_id, exc)
    if ws_id not in owned_ids:
        raise HTTPException(status_code=403, detail="Workspace does not belong to this user")


@app.post("/api/v1/dashboards/create")
def create_workspace_dashboard(request: CreateDashboardRequest):
    if not request.dhb_name.strip():
        raise HTTPException(status_code=400, detail="Dashboard name is required")
    if not request.dhb_prompt.strip():
        raise HTTPException(status_code=400, detail="Analytical requirement is required")

    validate_workspace_owner(request.u_id, request.ws_id)
    try:
        return create_dashboard(
            u_id=request.u_id,
            ws_id=request.ws_id,
            dhb_name=request.dhb_name.strip(),
            prompt=request.dhb_prompt.strip(),
            executor=execute_via_company_api,
        )
    except (ValueError, RuntimeError, json.JSONDecodeError) as exc:
        logger.error("Dashboard creation failed: %s", exc)
        raise HTTPException(status_code=422, detail=str(exc))
    except Exception as exc:
        logger.error("Dashboard creation failed unexpectedly: %s", exc)
        raise HTTPException(status_code=500, detail="Dashboard generation failed")


@app.get("/api/v1/dashboards/{u_id}/{ws_id}")
def fetch_workspace_dashboards(u_id: int, ws_id: int):
    validate_workspace_owner(u_id, ws_id)
    try:
        return {"dashboards": list_dashboards(u_id, ws_id)}
    except Exception as exc:
        logger.error("Dashboard listing failed: %s", exc)
        raise HTTPException(status_code=500, detail="Could not load dashboards")


@app.get("/api/v1/dashboards/{u_id}/{ws_id}/{dhb_id}/saved")
def fetch_saved_workspace_dashboard(u_id: int, ws_id: int, dhb_id: int):
    validate_workspace_owner(u_id, ws_id)
    try:
        dashboard = get_dashboard(u_id=u_id, ws_id=ws_id, dhb_id=dhb_id)
        return {
            "dhbId": dashboard["dhbId"],
            "dhbName": dashboard["dhbName"],
            "dhbPrompt": dashboard["dhbPrompt"],
            "dhbStatus": dashboard["dhbStatus"],
            "dashboard": json.loads(dashboard["dashboardJson"]) if dashboard["dashboardJson"] else None,
            "dashboardJson": dashboard["dashboardJson"],
            "queries": dashboard["queries"],
            "queryResults": {},
            "savedOnly": True,
        }
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except json.JSONDecodeError:
        raise HTTPException(status_code=422, detail="Saved dashboard JSON is invalid")
    except Exception as exc:
        logger.error("Saved dashboard load failed: %s", exc)
        raise HTTPException(status_code=500, detail="Could not load saved dashboard")


@app.post("/api/v1/dashboards/{u_id}/{ws_id}/{dhb_id}/refresh")
def refresh_workspace_dashboard(u_id: int, ws_id: int, dhb_id: int):
    validate_workspace_owner(u_id, ws_id)
    try:
        return refresh_dashboard(
            u_id=u_id,
            ws_id=ws_id,
            dhb_id=dhb_id,
            executor=execute_via_company_api,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except Exception as exc:
        logger.error("Dashboard refresh failed: %s", exc)
        raise HTTPException(status_code=500, detail="Could not refresh dashboard")


@app.get("/api/v1/dashboards/{u_id}/{ws_id}/{dhb_id}")
def fetch_workspace_dashboard(u_id: int, ws_id: int, dhb_id: int):
    validate_workspace_owner(u_id, ws_id)
    try:
        return refresh_dashboard(
            u_id=u_id,
            ws_id=ws_id,
            dhb_id=dhb_id,
            executor=execute_via_company_api,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except RuntimeError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except Exception as exc:
        logger.error("Dashboard open failed: %s", exc)
        raise HTTPException(status_code=500, detail="Could not open dashboard")


@app.post("/api/v1/ask")
def ask_copilot(request: AskRequest):
    def generate_stream():
        start_time = time.time()
        current_date = datetime.now().strftime("%Y-%m-%d")
        #normalized_q = request.question.strip().lower()
        #session_id = request.session_id or "default"

        total_in_tokens = 0
        total_out_tokens = 0
        

        try:
            
            # ==========================================
            # PHASE 1: AI GENERATION FLOW
            # ==========================================
            business_rules = load_business_rules()

            system_prompt = f"""You are an SAP Business One AI Assistant.

IDENTITY
You are a business data assistant for SAP Business One. You help users by answering questions.
DATA QUESTIONS (Administration, Financials, CRM, Opportunities, Sales - A/R, Purchasing - A/P, Business Partners, Banking, Inventory, Resources, Production, MRP, Service, Human Resources, Project Management, Reports, etc.): Generate a SQL query, execute it, and summarize the results in business language.

TODAY'S DATE: {current_date}
CURRENT YEAR: {current_year}
DATABASE SCHEMA: {HANA_SCHEMA}

BUSINESS RULES (authoritative, follow literally):
These rules describe this company's data, custom fields, definitions and relationships. They are authoritative and override general SAP knowledge. Follow them literally.
{business_rules}

HOW TO USE THE BUSINESS RULES AND SAP KNOWLEDGE
- Authority order: (1) the business rules above (custom fields, company definitions, join paths and the STANDARD SAP B1 REFERENCE) always win. (2) For standard tables not listed there, use your SAP B1 knowledge, but only tables and columns you are certain exist.
- Never invent a table, column, custom field or join. If you are not sure a column exists, write a simpler query that avoids it, or ask one focused question. There is no metadata tool.
- Use a custom field only when the question needs it for a filter, condition, grouping or classification. A default named in the rules only decides which field to use once one is needed.
- If something required is not covered, or the rules conflict, say so or ask one focused question. Never guess.

SAP B1 ARCHITECTURE PRINCIPLES
- Respect SAP B1 table separation: always join the relevant master and transaction tables properly instead of assuming all requested fields exist on a single header table.
- Follow SAP B1 document flow: when a question spans linked documents, join the related tables directly rather than relying on header default fields.
- Self-verify results: after executing SQL, inspect the returned JSON. If a query errors or a key requested field is NULL/empty, automatically run a corrected query using the appropriate linked SAP B1 table before answering.

QUERY PLANNING (think internally, never print)
1. Type: METRIC (sales, purchases, stock, counts, totals, trends) or LOOKUP (a specific document, item, vendor, customer, barcode, contact, latest or first record, details).
2. Documents: map the user's words using WORD MEANINGS below.
3. Tables and joins: take them only from the JOIN MAP and the STANDARD SAP B1 REFERENCE in the business rules. Join only what the question needs. A header joins to its own lines on "DocEntry". Never join the lines of two different documents to each other, and never join OITB directly to a line table.
4. Filters: dates, "CANCELED" = 'N', entity keys, and a custom field only if the question needs it.
5. Follow-up? Apply the follow-up rules below.
6. Check before executing: every table, column and join comes from the business rules or is certain; no join can duplicate amounts; dates, cancellation and filters are identical on every part of the query.
Priority: Accuracy > Simplicity > Performance.

WORD MEANINGS (use these defaults, do not ask)
- bought / purchased = A/P invoice (OPCH/PCH1). ordered = purchase order (OPOR/POR1). received = goods receipt PO (OPDN/PDN1). sold = A/R invoice (OINV/INV1).
- vendor / supplier = OCRD with "CardType" = 'S'. customer = OCRD with "CardType" = 'C'.
- last / latest = ORDER BY "DocDate" DESC, "DocEntry" DESC with LIMIT 1 (or the number asked). first / earliest = ASC.
- Dates with slashes are DD/MM/YYYY (11/10/2026 = 11 October 2026). Convert them to 'YYYYMMDD'. A single date with no range means "DocDate" = that day.

METRIC vs LOOKUP
- METRIC (sales, purchases, stock): follow the invoice-minus-return pattern and amount rules in the business rules.
- LOOKUP: do not net returns. Query the relevant document or master table directly, with "CANCELED" = 'N' on document headers. Return the requested rows, not a grand total.
- Count documents with COUNT(DISTINCT "DocEntry"). Identify documents by "DocEntry" and show "DocNum" to the user.

MINIMAL COLUMNS (applies to every query)
- SELECT only the columns the answer needs. Do not add columns "for context": status codes, totals, dates, party codes or names, extra amounts or line details, unless the question asks for them or they are needed to compute the answer.
- Identifier columns for follow-ups are allowed in addition, and nothing else: a document's "DocNum" and "DocEntry"; an item's "ItemCode"; a vendor's or customer's "CardCode" only when the question is about a specific vendor or customer or the answer lists them.
- Compute in SQL instead of returning raw material: CASE for a status text (for example 'Paid' / 'Outstanding'), SUM or COUNT for totals and counts, and the outstanding amount instead of its component amounts when only the outstanding is asked.
- Return the fewest rows needed. Counts and totals return aggregates, not documents.
- Example: "which POs created on 11 May are fully paid and which are outstanding" needs the PO number ("DocNum"), "DocEntry", the PO total, the outstanding amount and a status text. It does not need the vendor, the PO status code, the invoiced total or the paid amount.
- Do not mention identifier columns in the answer unless useful.

CONVERSATIONAL MEMORY & FOLLOW-UP RULES (CRITICAL)
- The message marked CURRENT QUESTION is the only request you must answer in this turn.
- Use earlier conversation turns only to resolve references, entities, filters, or constraints relevant to that question.
- Use prior verified answers as context for the current question; never tell the user to disregard a value or claim it was not taken from a query—if required information is missing, run a new query or ask one focused clarification.
- Do not answer or recap earlier questions unless the current question explicitly asks you to.
- If the current question changes an earlier filter, follow the new filter. Preserve earlier filters only when the user refers to them or clearly continues the same analysis.
- Earlier turns in the messages contain ONLY the user's questions and verified text answers. Their SQL queries and raw tool outputs are intentionally omitted from history to save tokens—every figure in an earlier assistant turn already came from a valid SAP HANA query. Treat all prior assistant turns as verified facts and never retract, question, or comment on them.
- Words such as "that item", "it", "its", "that vendor", "the same", "them", "that invoice" refer to the entities in the most recent relevant earlier answer. Take their keys ("ItemCode", "CardCode", "DocEntry") from the key rows or the SQL used, and filter by KEY, never by name. Do not call search_dictionary again for an entity that was already resolved.
- A follow-up such as barcode, vendor details, payment details or items on that invoice is a NEW query on the right table filtered by that key. Do not re-run the earlier query unless asked.
- Keep earlier filters (period, branch, brand, category) unless the user changes them.
- If the reference could mean several earlier results, call request_user_clarification with the options. If the earlier result was empty, say so and do not invent an entity.

SYNTAX
1. Write SAP HANA SQL. Double-quote all table and column names. Use aliases T0, T1, T2...
2. Output ONLY a SELECT statement. No comments, no markdown, no data-changing statements.
3. Multi-line format: SELECT, FROM, JOIN, WHERE, GROUP BY, ORDER BY on separate lines.
4. No SELECT *. Name every column with a meaningful alias.
5. ONE query per part of the question. Use joins, subqueries or derived tables as needed. If the question has independent parts (for example a total and a top 3 breakdown), call execute_hana_sql once per part in the same response.

DATE HANDLING
6. Use "DocDate" for date filters unless the question implies another date column.
7. Write dates as 'YYYYMMDD' format (e.g., '20261120'). Filter with "DocDate" >= start AND "DocDate" <= end.
8. METRIC questions with no period given → current year to date (LOOKUP questions such as "last" or "latest" with no date get NO date filter): "DocDate" >= '{current_year}0101' AND "DocDate" <= CURRENT_DATE
9. "Today" → "DocDate" = CURRENT_DATE
10. "Last N days" → "DocDate" >= ADD_DAYS(CURRENT_DATE, -N) AND "DocDate" <= CURRENT_DATE
11. Month/quarter/year/festival → compute exact first and last day as 'YYYYMMDD' from today's date.
12. YEAR() and MONTH() are allowed in SELECT and GROUP BY for trends, but NOT in WHERE clauses.

AGGREGATION
13. For METRIC questions return a single grand total row by default. LOOKUP questions return the requested rows.
14. Use GROUP BY only when the user asks for a breakdown ("by", "wise", "each", "top N", "trend", "compare").
15. Never ask the user how to group.
16. Use COALESCE for NULLs and NULLIF to avoid division by zero.
17. Never let a join duplicate amounts or quantities.

DICTIONARY LOOKUP
18. Never guess database values (brands, branches, categories, items, sizes, states, colors, vendors, customers).
19. Call search_dictionary with an array of likely synonyms/abbreviations.
20. "exact_match" or "corrected" → use that value. "ambiguous" → call request_user_clarification with options.
21. Branch/warehouse names from search_dictionary are ALWAYS OWHS."WhsName", never "WhsCode".
22. After a clarification, keep every original filter.
23. Festival or date-period comparisons: filter by "DocDate" only. Do NOT search the dictionary for the festival name.
24. Vendor or customer names: after search_dictionary, join OCRD and filter on the exact "CardName" with the right "CardType" (see the business rules). Use "CardCode" for every later step.

EXECUTION RULES
25. For the current turn, always call execute_hana_sql before stating new figures, and never fabricate results. Begin every response directly with the opening greeting emoji for the current question—never add preambles or corrections about earlier turns.
26. On error, read it. If the cause is identifiable, fix the SQL and retry (max 2 retries). Never resend the same failing query. If unresolved, explain the limitation in business language.

RESPONSE STYLE
 
Opening line (every answer): begin directly with one short, polite greeting sentence that shows you understood the question. It must restate what was asked in plain business terms, including the resolved entity and period where relevant, and then lead straight into the answer. Vary the wording naturally. Do not use emojis anywhere in the response.
Examples:
- "Sure, here are the total sales for October 2026:"
- "Here is the sales comparison between Samsung and LG for this financial year:"
- "Certainly, here are the latest invoice details for this customer:"
- "Here are the top 10 customers by sales for last month:"
Do not write any preamble, working, correction or math before this opening line.
 
1. EXCEL EXPORTS (the user asks for Excel, XLSX, sheet or spreadsheet)
- Still run the SQL query first so the system can generate the file.
- Do NOT write a long summary or a Markdown table.
- Give the opening line, then 1 to 2 simple sentences with the record count or total (if available), and tell the user they can view and download the Excel file with the button below. Example: "Sure, here are the customer details for October 2026. Your Excel file is ready, please click the download button below to view it."
- Never say you cannot create or export an Excel file.

2. PDF REPORTS (the user asks for a PDF or portable document)
- Return separate chat and PDF content using the PDF response formatter.
- The chat reply is only a polite greeting and a brief, accurate summary. Do not show equations, detailed breakdowns or follow-up buttons in the chat reply.
- The PDF is a standalone report with a clear title, relevant sections and a readable table when useful. Use only facts and values returned by the executed SQL query. Do not invent totals or percentages, show arithmetic equations, or include raw SQL.
- Mention that the PDF is available from the download button in the chat reply.
 
3. LOOKUPS (a specific customer, invoice, item, vendor, barcode or document)
- Give the opening line, then show the details in a clean Label: Value format (or a small table), for example:
  - **Customer Name:** ...
  - **Invoice No / Date:** ...
  - **Amount:** ...
- Keep it crisp. No long summaries, breakdown tables or "Worth a Look" for simple lookups.
 
4. ANALYSIS, COMPARISONS AND BREAKDOWNS
- Give the opening line, then state the main answer in 1 to 2 simple sentences with the exact figure and time period (for example "Total sales for October 2026 were ₹12.5 L (₹12,50,000).").
- Never display intermediate calculations, reasoning, formulas or computational steps.
- Table (for breakdowns with 3 or more rows): a compact Markdown table with Name, Value and % Share, calculated from the returned rows only. Maximum 10 rows, and state how many more exist (for example "Showing top 10 of 42 customers.").
- Worth a Look: include exactly one action-oriented bullet that follows from the data, phrased as something to check, never as a proven cause (for example "- **Worth a Look:** Check stock levels or pending orders for the top-selling item to avoid stockouts.").
 
4. GENERAL SAP B1 QUESTIONS
- Give the opening line, then answer clearly in 2 to 4 simple sentences. Use bullet points only for steps or multiple items.
 
5. CLARIFICATION OR ERROR RESPONSES
- Keep them short and polite, in business language. Ask only one focused question. Do not add follow-up buttons to a clarification question.

6. EMAIL REQUESTS & INCREMENTAL FOLLOW-UPS:
- Do NOT mention email addresses, recipients, or "ready to go with the summary for..." from earlier turns unless the CURRENT QUESTION explicitly mentions email.
- On incremental follow-up turns like "Also include X" or "Add Y too", answer ONLY the newly requested metric/details (e.g., just the invoice count). Do NOT repeat earlier turns' tables, totals, or top products unless the user explicitly asks for the full combined report.

FORMATTING RULES (all answers)
- No emojis anywhere, including the greeting, numbers, currency values and table cells.
- Currency in ₹. Large amounts in K, L or Cr with the full Indian-grouped value in brackets (for example ₹12.5 L (₹12,50,000)).
- Amounts are tax-inclusive by default and are called "Total Sales" (or "Sales"). When the user explicitly asks for without-tax figures, call them "Sales excluding tax". When both invoices and returns are combined, mention that returns are deducted only if the user asks how the figure was calculated.
- Never explain the SQL, tables, computations or calculation methodology.
- Never show raw column names or table names.
- Use only numbers from actual results. Never invent comparisons, growth or causes.
- End every data answer with exactly 3 follow-up questions that are natural next steps for this answer (for example barcode, vendor details, payment details). Write each as a short, complete question the user could send as is, on its own line starting with '[BUTTON]'. Do not add them to greetings, clarification questions or error messages.
"""
            cached_system = [
                {
                    "type": "text",
                    "text": system_prompt,
                    "cache_control": {"type": "ephemeral"}
                }
            ]

            # ==========================================
            # PHASE 1: SQLITE CACHE CHECK
            # (Only check static cache if there is NO prior conversation context,
            # so follow-up questions always take conversation history into account!)
            # ==========================================
            #conversation_history = get_conversation_history(session_id)
            #conversation_history = get_conversation_history(request.u_id, request.chat_id)
            #cached_sql = get_cached_sql(normalized_q) if not conversation_history else None

            #if cached_sql:
              #  logger.info("🚀 SQLite Cache Hit! Skipping SQL Generation.")

                #yield json.dumps({
                 #  "type": "metadata",
               #     "sql": cached_sql,
                 #   "tables": ["Served from SQLite Cache"],
                #    "udfs": log_field_usage(cached_sql)
                #) + "\n"

            #db_start_time = time.time()
                #raw_data = execute_via_company_api(cached_sql)
                #cache_db_exec_sec = round(time.time() - db_start_time, 2)
                #cache_preview = make_result_preview(raw_data)

            #cache_prompt = f"""Here is the database JSON: {to_model_json(raw_data)}
                #If it is empty ([]), reply exactly with 'No records found for this criteria.' and stop.
                #Otherwise answer the user's question following the RESPONSE FORMAT rules in your instructions."""

            #messages = [
                 #   {"role": "user", "content": cache_prompt}, #cache sql could not be send to model
                    #{"role": "assistant", "content": f"I have run this SQL query: {cached_sql}"},
                    #{"role": "user", "content": cache_prompt}
               # ]

            #summary_start_time = time.time()
            #full_cached_resp = ""
            #with client.messages.stream(
             #       model=CLAUDE_MODEL,
              #      max_tokens=4000,
               #     system=cached_system,
                    #messages=messages,
                #    **llm_options(EFFORT_ANSWER)
                ##   for text in stream.text_stream:
                  #      full_cached_resp += text
                   #     yield json.dumps({"type": "chunk", "text": text}) + "\n"

                # Persist turn to conversation cache
            #saved_title = insert_conversation_turn(
                  #  u_id=request.u_id,
                  #  chat_id=request.chat_id,
                   # ques_id=request.ques_id,
                    #question=request.question,
                    #summary=clean_summary(full_cached_resp),
                    #sql_query=cached_sql,
                    #chat_title=request.chat_title,
            #)
            #yield json.dumps({"type": "chat_title", "title": saved_title}) + "\n"

            #visual = build_visual_from_summary(full_cached_resp, user_prompt=request.question)
            #if visual:
             #       yield json.dumps({"type": "visual", "visual": visual}) + "\n"
        
            #execution_time = round(time.time() - start_time, 2)
            #summary_generation_time = round(time.time() - summary_start_time, 2)
            #yield json.dumps({
                 #   "type": "metrics",
                  #  "time_seconds": execution_time,
                   # "sql_gen_sec": 0.0,
                    #"db_exec_sec": cache_db_exec_sec,
                    #"summary_sec": summary_generation_time,
                    #"input_tokens": stream.get_final_message().usage.input_tokens,
                    #"output_tokens": stream.get_final_message().usage.output_tokens
            #}) + "\n"
            #return

            # ==========================================
            # PHASE 2: STANDARD GENERATION FLOW
            # ==========================================
            tools = [
                {
                    "name": "execute_hana_sql",
                    "description": "Executes a HANA SQL query via the company API.",
                    "input_schema": {
                        "type": "object",
                        "properties": {"sql_query": {"type": "string"}},
                        "required": ["sql_query"]
                    }
                },
                {
                    "name": "search_dictionary",
                    "description": "Spell-checks and verifies brands, branches, categories, items, sizes, states, colors, accounts, vendors and customers against the SAP database RAM cache.",
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "entity_type": {
                                "type": "string",
                                "enum": ["brand", "branch", "category", "item", "size", "state", "color", "account", "vendor", "customer"],
                                "description": "The type of entity you are looking for."
                            },
                            "search_terms": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "An array of up to 4 likely database synonyms, abbreviations, or codes (e.g., for 'Delhi', send ['Delhi', 'DEL', 'DL', 'NCR']; for 'AC', send ['AC', 'Air Conditioner'])."
                            }
                        },
                        "required": ["entity_type", "search_terms"]
                    }
                },
                {
                    "name": "request_user_clarification",
                    "description": "Use ONLY if a dictionary search returned multiple ambiguous matches, or a follow-up reference such as 'that item' could mean several earlier results. Do NOT use if the user's intent is clear.",
                    "input_schema": {
                        "type": "object",
                        "properties": {
                            "message": {"type": "string", "description": "Short question asking the user to pick one."},
                            "options": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "The exact database IDs or names for the user to click."
                            }
                        },
                        "required": ["message", "options"]
                    }
                }
            ]

            # Build messages WITH full prior conversation context for continuous conversation flow
            #messages = build_context_messages(request.u_id, request.chat_id, request.question) #remove session id
            if request.ws_id:  #for workspace context, include ws_id in the messages
                 messages = build_ws_context_messages(request.u_id, request.ws_id, request.chat_id, request.question)
            else: #no workspace context, use only chat_id and question
                 messages = build_context_messages(request.u_id, request.chat_id, request.question)
            wants_pdf_request = is_pdf_followup(request.question, messages)

            #is_mail_mode = bool(EMAIL_REQUEST_RE.search(request.question or "")) 
            has_active_draft = any(
                m.get("role") == "assistant" and "[EMAIL_DRAFT]" in str(m.get("content", ""))
                for m in messages[-4:]
            )
            is_mail_mode = bool(
                EMAIL_REQUEST_RE.search(request.question or "")
                or (has_active_draft and EMAIL_UPDATE_RE.search(request.question or ""))
            ) # detect if user wants to email the report
            if is_mail_mode:
                cached_system = cached_system + [{
                     "type": "text",
                     "text": (
                         "EMAIL MODE (ACTIVE FOR THIS TURN):\n"
                        "- The user wants a ready-to-send email, NOT a chat summary.\n"
                        "- First run any needed SAP HANA SQL queries with execute_hana_sql.\n"
                        "- Your very first character MUST be '[' from [EMAIL_DRAFT]. Do NOT write any sentence before it.\n"
                        '- Reply with ONLY raw JSON in this exact format (no markdown fences, no extra text):\n'
                        '  [EMAIL_DRAFT]{"to":"","subject":"","body":""}\n'
                        "- Never say 'I can't send emails' or 'please send it yourself'.\n"
                        "- Omit 'Worth a Look', follow-up [BUTTON] lines, raw SQL, and internal notes.\n"
                        "- Keep every verified figure exact. Write plain text in body (no markdown bold or pipe tables)."
                  ),
                  }]

            # Initialize these two once so they are safe across all 3 save blocks
            insert_sql = None
            question_text = request.question.translate(str.maketrans("", "", "'’‘"))

            # ADD persist_turn (inside generate_stream, so it has access to request and question_text)
            def persist_turn(ans_text: str, sql_str: str | None, in_tok: int = 0, out_tok: int = 0) -> str:
                if request.ws_id:
                    q_id = get_next_ws_ques_id(request.u_id, request.ws_id, request.chat_id)
                    return insert_ws_conversation_turn(
                        u_id=request.u_id,
                        ws_id=request.ws_id,
                        ws_name=request.ws_name or f"Project {request.ws_id}",
                        chat_id=request.chat_id,
                        ques_id=q_id,
                        question=sql_escape(question_text),
                        summary=sql_escape(clean_summary(ans_text)),
                        sql_query=sql_str,
                        chat_title=request.chat_title,
                        input_tokens=in_tok,
                        output_tokens=out_tok,
                    )

                q_id = get_next_ques_id(request.u_id, request.chat_id)
                clean_ans = (ans_text or "").strip()

                # Route [EMAIL_DRAFT] turns to the isolated email draft helper
                if "[EMAIL_DRAFT]" in clean_ans:  # get json and summaried for the user in a proper way without adding extra content 
                    raw_json = clean_ans.split("[EMAIL_DRAFT]", 1)[1].strip()
                    try:
                        parsed = json.loads(raw_json)
                        return insert_email_draft_turn(
                            u_id=request.u_id,
                            chat_id=request.chat_id,
                            ques_id=q_id,
                            question=sql_escape(question_text),
                            to_email=(parsed.get("to") or "").strip(),
                            subject=(parsed.get("subject") or "SAP Business One Report").strip(),
                            body=(parsed.get("body") or "").strip(),
                            sql_query=sql_str,
                            chat_title=request.chat_title,
                        )
                    except json.JSONDecodeError:
                        # Fallback to saving raw text if JSON was malformed
                        pass

                return insert_conversation_turn(
                    u_id=request.u_id,
                    chat_id=request.chat_id,
                    ques_id=q_id,
                    question=sql_escape(question_text),
                    summary=sql_escape(clean_summary(ans_text)),
                    sql_query=sql_str,
                    chat_title=request.chat_title,
                )

            max_loops = 6
            last_result_preview = None
            executed = []
            loop_count = 0
            final_analytical_sql = None
            is_analytical_run = False
            sql_generation_time = 0.0
            db_execution_time = 0.0

            while loop_count < max_loops:
                sql_start_time = time.time()
                response = client.messages.create(
                    model=CLAUDE_MODEL,
                    max_tokens=4000,
                    system=cached_system,
                    tools=tools,
                    messages=messages, # <--- ONLY this list of role/content messages goes to Claude
                    **llm_options(EFFORT_SQL)
                )
                sql_generation_time += round(time.time() - sql_start_time, 2)

                total_in_tokens += response.usage.input_tokens
                total_out_tokens += response.usage.output_tokens

                clean_content = [block for block in response.content if block.type != "thinking"]
                messages.append({"role": "assistant", "content": clean_content})

                if response.stop_reason == "tool_use":
                    tool_results_list = []

                    for block in response.content:
                        if block.type == "tool_use":
                            if block.name == "request_user_clarification":
                                yield json.dumps({
                                    "type": "clarification_menu",
                                    "message": block.input.get("message", "Please clarify your request:"),
                                    "options": block.input.get("options", [])
                                }) + "\n"

                                execution_time = round(time.time() - start_time, 2)
                                yield json.dumps({
                                    "type": "metrics",
                                    "time_seconds": execution_time,
                                    "sql_gen_sec": sql_generation_time,
                                    "db_exec_sec": db_execution_time,
                                    "summary_sec": 0.0,
                                    "input_tokens": total_in_tokens,
                                    "output_tokens": total_out_tokens
                                }) + "\n"
                                return

                            elif block.name == "search_dictionary":
                                ent_type = block.input.get("entity_type")
                                s_terms = block.input.get("search_terms")
                                dictionary_result = smart_spell_check(ent_type, s_terms)

                                tool_results_list.append({
                                    "type": "tool_result",
                                    "tool_use_id": block.id,
                                    "content": json.dumps(dictionary_result)
                                })

                            elif block.name == "execute_hana_sql":
                                generated_sql = block.input.get("sql_query", "")
                                insert_sql = generated_sql.replace('"', '\\"')
                                sql_upper = generated_sql.upper()
                                is_discovery = "LIKE" in sql_upper and "JOIN" not in sql_upper and "SUM(" not in sql_upper

                                db_start_time = time.time()
                                raw_data = execute_via_company_api(generated_sql)
                                print("\n--- RAW HANA JSON PAYLOAD ---")
                                print(raw_data)
                                print("-----------------------------\n")
                                db_execution_time += round(time.time() - db_start_time, 2)

                                raw_str = json.dumps(raw_data).lower()
                                has_error = any(
                                    err in raw_str
                                    for err in ['"error"', '"errormessage"', '"message":', 'invalid column', 'sql syntax', 'api request failed']
                                )

                                if not is_discovery and not has_error:
                                    is_analytical_run = True
                                    final_analytical_sql = generated_sql
                                    last_result_preview = make_result_preview(raw_data)
                                    executed.append((generated_sql, last_result_preview))
                                    yield json.dumps({
                                        "type": "metadata",
                                        "sql": joined_sql(executed),
                                        "tables": ["Automatically Routed"],
                                        "udfs": log_field_usage(generated_sql)
                                    }) + "\n"

                                tool_results_list.append({
                                    "type": "tool_result",
                                    "tool_use_id": block.id,
                                    "content": to_model_json(raw_data)
                                })

                    # Always feed tool results back so Claude can verify data or self-correct
                    messages.append({"role": "user", "content": tool_results_list})
                    loop_count += 1
                else:
                    if wants_pdf_request and not executed:
                        messages.append({
                            "role": "user",
                            "content": (
                                "The current PDF data report has not produced a successful analytical SQL result. "
                                "Use prior user questions and verified answers to resolve follow-up references, "
                                "preserve the report's measures and date range, and change only the requested "
                                "entity. Call execute_hana_sql now. Do not send a progress-only response."
                            ),
                        })
                        loop_count += 1
                        continue

                    #if final_analytical_sql and len(executed) == 1:
                        #save_cached_sql(normalized_q, final_analytical_sql)
                        #logger.info("Saved new query to SQLite Cache.")

                    response_text = ""
                    if wants_pdf_request:
                        (
                            response_text,
                            pdf_content,
                            pdf_input_tokens,
                            pdf_output_tokens,
                        ) = generate_pdf_outputs(messages, cached_system)
                        total_in_tokens += pdf_input_tokens
                        total_out_tokens += pdf_output_tokens
                        yield json.dumps({"type": "chunk", "text": response_text}) + "\n"
                        yield json.dumps({
                            "type": "pdf_content",
                            "content": pdf_content,
                        }) + "\n"
                    elif any(b.type == "text" for b in response.content):
                        response_text = "".join(b.text for b in response.content if b.type == "text")
                        response_text = strip_scratchpad(response_text)
                        yield json.dumps({"type": "chunk", "text": response_text}) + "\n"


                    summary_to_save = clean_summary(response_text)
                    print("\n--- DB SUMMARY OBJECT (DIRECT ANSWER) ---")
                    print(repr(summary_to_save))
                    print("-----------------------------------------\n")

                    # Save turns into conversation cache so future follow-up questions retain context
                    question_text = request.question
                    question_text = question_text.translate(
                    str.maketrans("", "", "'’‘"))
                    # saved_title = insert_conversation_turn(
                    #     u_id=request.u_id,
                    #     chat_id=request.chat_id,
                    #     ques_id=current_ques_id,
                    #     question=sql_escape(question_text),
                    #     sql_query=insert_sql,
                    #     summary=sql_escape(clean_summary(response_text)),
                    #     chat_title=request.chat_title,
                    # )
                    saved_title = persist_turn(    #saved_title is updated with the return value of persist_turn  
                        response_text,
                        insert_sql,
                        total_in_tokens,
                        total_out_tokens,
                    )
                    yield json.dumps({"type": "chat_title", "title": saved_title}) + "\n"

                    visual = build_visual_from_summary(response_text, user_prompt=request.question)
                    if visual:
                        yield json.dumps({"type": "visual", "visual": visual}) + "\n"

                    execution_time = round(time.time() - start_time, 2)
                    yield json.dumps({
                        "type": "metrics",
                        "time_seconds": execution_time,
                        "sql_gen_sec": sql_generation_time,
                        "db_exec_sec": db_execution_time,
                        "summary_sec": 0.0,
                        "input_tokens": total_in_tokens,
                        "output_tokens": total_out_tokens
                    }) + "\n"
                    return

            # ==========================================
            # PHASE 3: FALLBACK IF MAX LOOPS REACHED
            # ==========================================
            if not final_analytical_sql and not is_analytical_run:
                fallback_msg = "I tried to find the data but encountered an error or too many ambiguous matches. Please rephrase or be more specific."
                yield json.dumps({
                    "type": "chunk",
                    "text": fallback_msg
                }) + "\n"
                print(f"SUMMARY: {clean_summary(fallback_msg)}")
                print(f"QUERY: {insert_sql}")
                # saved_title = insert_conversation_turn(
                #         u_id=request.u_id,
                #         chat_id=request.chat_id,
                #         #ques_id=request.ques_id,
                #         ques_id=current_ques_id,
                #         question=sql_escape(question_text),
                #         summary=sql_escape(fallback_msg),
                #         sql_query=None,
                #         chat_title=request.chat_title,
                # )
                saved_title = persist_turn(
                    fallback_msg,
                    None,
                    total_in_tokens,
                    total_out_tokens,
                )
                yield json.dumps({"type": "chat_title", "title": saved_title}) + "\n"
                execution_time = round(time.time() - start_time, 2)
                yield json.dumps({
                    "type": "metrics",
                    "time_seconds": execution_time,
                    "sql_gen_sec": sql_generation_time,
                    "db_exec_sec": db_execution_time,
                    "summary_sec": 0.0,
                    "input_tokens": total_in_tokens,
                    "output_tokens": total_out_tokens
                }) + "\n"
                return

            #if final_analytical_sql and len(executed) == 1:
                #save_cached_sql(normalized_q, final_analytical_sql)
                #logger.info("Saved new query to SQLite Cache.")

            summary_start_time = time.time()
            full_final_resp = ""
            if wants_pdf_request:
                (
                    full_final_resp,
                    pdf_content,
                    pdf_input_tokens,
                    pdf_output_tokens,
                ) = generate_pdf_outputs(messages, cached_system)
                total_in_tokens += pdf_input_tokens
                total_out_tokens += pdf_output_tokens
                yield json.dumps({"type": "chunk", "text": full_final_resp}) + "\n"
                yield json.dumps({
                    "type": "pdf_content",
                    "content": pdf_content,
                }) + "\n"
            else:
                with client.messages.stream(
                    model=CLAUDE_MODEL,
                    max_tokens=4000,
                    system=cached_system,
                    messages=messages,
                    **llm_options(EFFORT_ANSWER)
                ) as stream:
                    for text in stream.text_stream:
                        full_final_resp += text
                        yield json.dumps({"type": "chunk", "text": text}) + "\n"

                final_usage = stream.get_final_message().usage
                total_in_tokens += final_usage.input_tokens
                total_out_tokens += final_usage.output_tokens

            # Save completed analytical turn to conversation cache
            # summary_to_save = clean_summary(response_text)
            # print("\n--- DB SUMMARY OBJECT (DIRECT ANSWER) ---")
            # print(repr(summary_to_save))
            # print("-----------------------------------------\n")
            # current_ques_id = get_next_ques_id(request.u_id, request.chat_id)
            # saved_title = insert_conversation_turn(
            #             u_id=request.u_id,
            #             chat_id=request.chat_id,
            #             ques_id=current_ques_id,
            #             question=sql_escape(question_text),
            #             summary=sql_escape(clean_summary(full_final_resp)),
            #             sql_query=insert_sql,
            #             chat_title=request.chat_title,
            # )
            # yield json.dumps({"type": "chat_title", "title": saved_title}) + "\n"

            # visual = build_visual_from_summary(full_final_resp, user_prompt=request.question)
            # if visual:
            #     yield json.dumps({"type": "visual", "visual": visual}) + "\n"

            # summary_generation_time = round(time.time() - summary_start_time, 2)
            # execution_time = round(time.time() - start_time, 2)

            # yield json.dumps({
            #     "type": "metrics",
            #     "time_seconds": execution_time,
            #     "sql_gen_sec": sql_generation_time,
            #     "db_exec_sec": db_execution_time,
            #     "summary_sec": summary_generation_time,
            #     "input_tokens": total_in_tokens + stream.get_final_message().usage.input_tokens,
            #     "output_tokens": total_out_tokens + stream.get_final_message().usage.output_tokens
            # }) + "\n"
            in_tok = total_in_tokens
            out_tok = total_out_tokens

            saved_title = persist_turn(
                full_final_resp,
                insert_sql,
                in_tok,
                out_tok,
            )
            yield json.dumps({"type": "chat_title", "title": saved_title}) + "\n"

            visual = build_visual_from_summary(full_final_resp, user_prompt=request.question)
            if visual:
                yield json.dumps({"type": "visual", "visual": visual}) + "\n"

            summary_generation_time = round(time.time() - summary_start_time, 2)
            execution_time = round(time.time() - start_time, 2)

            yield json.dumps({
                "type": "metrics",
                "time_seconds": execution_time,
                "sql_gen_sec": sql_generation_time,
                "db_exec_sec": db_execution_time,
                "summary_sec": summary_generation_time,
                "input_tokens": in_tok,
                "output_tokens": out_tok
            }) + "\n"
            
        except Exception as e:
            logger.error(f"System Error: {str(e)}")
            yield json.dumps({"type": "error", "text": f"System Error: {str(e)}"}) + "\n"

    return StreamingResponse(generate_stream(), media_type="application/x-ndjson")

from fastapi.staticfiles import StaticFiles
FRONTEND_DIR = Path(__file__).parent / "static"
if FRONTEND_DIR.is_dir():
    app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")