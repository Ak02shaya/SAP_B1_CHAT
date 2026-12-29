import os
import re
import requests
from datetime import datetime
from dotenv import load_dotenv
from config import CONV_SELECT_URL, CONV_INSERT_URL, DB_API_KEY
import logging
logger = logging.getLogger(__name__)


load_dotenv()

HANA_USER_SCHEMA = os.getenv("HANA_USER_SCHEMA")
CONV_TABLE = os.getenv("HANA_USER_CONVERSATION")
DEFAULT_CONTEXT_N = int(os.getenv("CONVERSATION_CONTEXT_N", "10"))

    
HEADERS = {
    "Content-Type": "application/json",
    "QIKCHAT-API-KEY": DB_API_KEY ,
}

def get_next_chat_id(u_id: int) -> int:
    """Returns MAX(CHAT_ID) + 1 for this user from SAP HANA, or 1 if they have no chats yet."""
    sql = f"""
    SELECT COALESCE(MAX("CHAT_ID"), 0) + 1 AS "NEXT_CHAT_ID"
    FROM "{HANA_USER_SCHEMA}"."{CONV_TABLE}"
    WHERE "U_ID" = {int(u_id)}
    """
    try:
        response = requests.get(
            CONV_SELECT_URL,
            headers=HEADERS,
            params={"query": sql},
            #data=sql.strip().encode("utf-8"),
            timeout=30,
        )
        response.raise_for_status()
        data = response.json()
        rows = data if isinstance(data, list) else data.get("value", data.get("results", []))
        if rows and isinstance(rows, list):
            return int(rows[0].get("NEXT_CHAT_ID", 1))
    except Exception as e:
        print(f"get_next_chat_id error: {e}")
    return 1

def get_next_ques_id(u_id: int, chat_id: int) -> int:
    """Fetches MAX(QUES_ID) from SAP HANA and returns + 1 (returns 1 if NULL/no rows)."""
    sql = (
        f'SELECT MAX("QUES_ID") AS "MAX_QUES_ID" '
        f'FROM "{HANA_USER_SCHEMA}"."{CONV_TABLE}" '
        f'WHERE "U_ID" = {int(u_id)} AND "CHAT_ID" = {int(chat_id)}'
    )
    try:
        response = requests.get(
            CONV_SELECT_URL,
            headers=HEADERS,
            params={"query": sql},
            #data=sql.encode("utf-8"),
            timeout=30,
        )
        response.raise_for_status()
        data = response.json()
        rows = data if isinstance(data, list) else data.get("value", data.get("results", data.get("data", [])))
        if rows and isinstance(rows, list):
            max_id = rows[0].get("MAX_QUES_ID")
            return int(max_id or 0) + 1
    except Exception as e:
        print(f"get_next_ques_id error: {e}", flush=True)
    return 1

FILLER_PREFIXES = re.compile(
    r"^(please\s+|can\s+you\s+|could\s+you\s+|would\s+you\s+|"
    r"give\s+me\s+the\s+|give\s+me\s+|give\s+the\s+|give\s+|"
    r"show\s+me\s+the\s+|show\s+me\s+|show\s+the\s+|show\s+|"
    r"get\s+me\s+the\s+|get\s+me\s+|get\s+the\s+|get\s+|"
    r"list\s+the\s+|list\s+|find\s+the\s+|find\s+|"
    r"tell\s+me\s+the\s+|tell\s+me\s+|what\s+are\s+the\s+|"
    r"what\s+is\s+the\s+|what\s+were\s+the\s+|who\s+are\s+the\s+)+",
    re.IGNORECASE,
)


def extract_chat_title(question: str, max_words: int = 6, max_chars: int = 45 ) -> str:
    """Generates a short CHAT_TITLE from the first question."""
    """Builds a clean, readable chat title directly from the user's first question."""
    text = re.sub(r"[^\w\s\-&/%]", "", (question or "").strip())
    text = FILLER_PREFIXES.sub("", text).strip()

    if not text:
        text = (question or "New Chat").strip()

    words = text.split()[:max_words]
    title = " ".join(words).title()

    if len(title) > max_chars:
        title = title[:max_chars].rsplit(" ", 1)[0].strip()

    return title or "New Chat"


def get_conversation_history(u_id: int, chat_id: int, n: int | None = None) -> list[dict]:
    """
    Fetches the last N pairs (N * 2 rows) strictly for this U_ID and CHAT_ID using SQL,
    then sorts them oldest -> newest so Claude reads the conversation in order.
    """
    row_limit = (n if n is not None else DEFAULT_CONTEXT_N) * 2
    if row_limit <= 0:
        return []

    sql = (
        f'SELECT "QUES_ID", "ROLE", "CONTEXT", "CHAT_TITLE" '
        f'FROM "{HANA_USER_SCHEMA}"."{CONV_TABLE}" '
        f'WHERE "U_ID" = {int(u_id)} AND "CHAT_ID" = {int(chat_id)} '
        f'ORDER BY "QUES_ID" DESC, CASE WHEN LOWER("ROLE") = \'assistant\' THEN 1 ELSE 2 END ASC '
        f'LIMIT {int(row_limit)}'
    )
    try:
        resp = requests.get(
            CONV_SELECT_URL,
            headers=HEADERS,
            params={"query": sql},
            #data=sql.encode("utf-8"),
            timeout=30,
        )
        if resp.status_code != 200:
            print("GetLastDetails Error:", resp.status_code, resp.text, flush=True)
        resp.raise_for_status()
        data = resp.json()

        print(f"\n[HISTORY FETCH] u_id={u_id}, chat_id={chat_id} -> raw response: {str(data)[:400]}", flush=True)

        if isinstance(data, list):
            rows = data
        else:
            rows = data.get("data") or data.get("results") or data.get("value") or []

        def sort_key(r):
            q_id = r.get("QUES_ID") or r.get("questionID") or r.get("ques_id") or 0
            role = str(r.get("ROLE") or r.get("role") or "").lower()
            return (int(q_id), 0 if role == "user" else 1)

        rows.sort(key=sort_key)
        return rows
    except Exception as e:
        print(f"get_conversation_history error: {e}", flush=True)
        return []


def build_context_messages(u_id: int, chat_id: int, current_question: str, n: int | None = None) -> list[dict]:
    """Converts fetched HANA rows into Claude's messages list."""
    rows = get_conversation_history(u_id=u_id, chat_id=chat_id, n=n)
    messages = []

    for row in rows:
        role = str(row.get("ROLE") or row.get("role") or "user").lower()
        context = row.get("CONTEXT") or row.get("context") or ""
        if context.strip():
            messages.append({"role": role, "content": context})

    messages.append({"role": "user", "content": f"CURRENT QUESTION (answer this request):\n{current_question}",})
    print(f"[CONTEXT SENT TO CLAUDE] {len(messages)} messages (prior={len(messages)-1})", flush=True)
    return messages
    

def insert_conversation_turn(
    u_id: int,
    chat_id: int,
    ques_id: int,
    question: str,
    summary: str,
    sql_query: str | None = None,
    chat_title: str | None = None,
) -> str:
    """
    Inserts 2 rows (user + assistant) under this U_ID and CHAT_ID.
    Returns the CHAT_TITLE so the session can reuse it for subsequent questions.
    """
    title = chat_title if (chat_title and ques_id > 1) else extract_chat_title(question)
    sql_text = (sql_query or "").strip() or "N/A"
    
    rows = [
        {
            "chatId": chat_id,
            "chatTitle": title,
            "userId": str(u_id),
            "questionID":ques_id,
            "role": "user",
            "context": question,
            "query": sql_text
        },
        {
            "chatId": chat_id,
            "chatTitle": title,
            "userId": str(u_id),
            "questionID": ques_id,
            "role": "assistant",
            "context": summary,
            "query": sql_text

        },
    ]


    # for payload in rows:
    #     resp = requests.post(CONV_INSERT_URL, json=payload, headers=HEADERS, timeout=30)
    #     print("InsertRecord URL:", resp.request.url, flush=True)
    #     print("InsertRecord Status:", resp.status_code, flush=True)
    #     print("InsertRecord Response:", resp.text, flush=True)

    #     resp.raise_for_status()

    # return title
    for payload in rows:
        role = payload["role"]
        try:
            resp = requests.post(CONV_INSERT_URL, json=payload, headers=HEADERS, timeout=15)
        except requests.RequestException as e:
            print(
                f"[InsertRecord] role={role} request failed: {type(e).__name__}",
                flush=True,
            )
            raise

        response_text = resp.text.strip()
        request_url_length = len(resp.request.url) if resp.request and resp.request.url else 0
        print(
            f"[InsertRecord] role={role} status={resp.status_code} "
            f"url_length={request_url_length} response={response_text[:500]!r}",
            flush=True,
        )
        resp.raise_for_status()

    return title

# =====================================================================
# EMAIL DRAFT HELPERS (Isolated from normal conversation_cache logic)
# If email draft storage needs changes later, edit ONLY this section.
# =====================================================================

def insert_email_draft_turn(
    u_id: int,
    chat_id: int,
    ques_id: int,
    question: str,
    to_email: str,
    subject: str,
    body: str,
    sql_query: str | None = None,
    chat_title: str | None = None,
) -> str:
    """
    Saves an email draft under role='assistant' using the [EMAIL_DRAFT] marker
    so Claude can recognize active Mail Mode on follow-up turns.
    Kept separate from insert_conversation_turn() so normal chat is unaffected.
    """
    title = chat_title if (chat_title and ques_id > 1) else extract_chat_title(question)
    sql_text = (sql_query or "").strip() or "N/A"

    # Format with clear [EMAIL_DRAFT] marker for Claude + UI history parsing
    safe_body = (body or "").replace("\\n", "\n").replace("'", "")
    draft_context = (
        f"[EMAIL_DRAFT]\n"
        f"To: {to_email or '(not specified)'}\n"
        f"Subject: {subject or 'SAP Business One Report'}\n"
        f"Body:\n{safe_body}"
    )

    # Strip single quotes to match existing HANA insert safety
    safe_question = (question or "Email draft").replace("'", "")
    safe_context = draft_context.replace("'", "")

    rows = [
        {
            "chatId": chat_id,
            "chatTitle": title,
            "userId": str(u_id),
            "questionID": ques_id,
            "role": "user",
            "context": safe_question,
            "query": sql_text,
        },
        {
            "chatId": chat_id,
            "chatTitle": title,
            "userId": str(u_id),
            "questionID": ques_id,
            "role": "assistant",
            "context": safe_context,
            "query": sql_text,
        },
    ]

    for payload in rows:
        role = payload["role"]
        try:
            resp = requests.post(CONV_INSERT_URL, json=payload, headers=HEADERS, timeout=15)
        except requests.RequestException as e:
            print(
                f"[InsertEmailDraft] role={role} request failed: {type(e).__name__}",
                flush=True,
            )
            raise

        response_text = resp.text.strip()
        print(
            f"[InsertEmailDraft] role={role} status={resp.status_code} "
            f"response={response_text[:500]!r}",
            flush=True,
        )
        resp.raise_for_status()

    return title


def get_recent_email_sqls(u_id: int, chat_id: int, limit: int = 3) -> list[str]:
    """
    Fetches the last N non-empty SQL queries saved under role='assistant'
    for this chat (ordered oldest -> newest). Used to build multi-tab Excel
    attachments for Scenario 3 without changing get_conversation_history().
    """
    sql = (
        f'SELECT "QUES_ID", "QUERY" '
        f'FROM "{HANA_USER_SCHEMA}"."{CONV_TABLE}" '
        f'WHERE "U_ID" = {int(u_id)} AND "CHAT_ID" = {int(chat_id)} '
        f'AND LOWER("ROLE") = \'assistant\' '
        f'ORDER BY "QUES_ID" DESC '
        f'LIMIT {int(limit)}'
    )
    try:
        resp = requests.get(
            CONV_SELECT_URL,
            headers=HEADERS,
            params={"query": sql},
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        rows = (
            data
            if isinstance(data, list)
            else data.get("data") or data.get("results") or data.get("value") or []
        )
        rows.reverse()  # oldest -> newest so Sheet 1 = Turn 1, Sheet 2 = Turn 2, etc.
        return [
            r.get("QUERY")
            for r in rows
            if r.get("QUERY") and str(r.get("QUERY")).strip() not in ("", "N/A")
        ]
    except Exception as e:
        print(f"get_recent_email_sqls error: {e}", flush=True)
        return []