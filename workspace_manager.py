import os
import re
import requests
from dotenv import load_dotenv
from config import CONV_SELECT_URL, WS_CONV_INSERT_URL, DB_API_KEY
from conversation_cache import extract_chat_title

load_dotenv()

HANA_USER_SCHEMA = os.getenv("HANA_USER_SCHEMA", "PAI_AI")
WS_CONV_TABLE = os.getenv("HANA_WS_CONVERSATION", "AI_WS_CONVERSATIONS")
DEFAULT_CONTEXT_N = int(os.getenv("CONVERSATION_CONTEXT_N", "10"))

HEADERS = {
    "Content-Type": "application/json",
    "QIKCHAT-API-KEY": DB_API_KEY,
}


def _extract_rows(data) -> list[dict]:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        return data.get("value") or data.get("data") or data.get("results") or []
    return []


def get_next_ws_id(u_id: int) -> int:
    """Returns MAX(WS_ID) + 1 for this U_ID from AI_WS_CONVERSATIONS."""
    sql = f"""
    SELECT COALESCE(MAX("WS_ID"), 0) + 1 AS "NEXT_WS_ID"
    FROM "{HANA_USER_SCHEMA}"."{WS_CONV_TABLE}"
    WHERE "U_ID" = {int(u_id)}
    """
    try:
        resp = requests.get(CONV_SELECT_URL, headers=HEADERS, params={"query": sql}, timeout=30)
        resp.raise_for_status()
        rows = _extract_rows(resp.json())
        if rows:
            return int(rows[0].get("NEXT_WS_ID", 1))
    except Exception as e:
        print(f"get_next_ws_id error: {e}", flush=True)
    return 1


def get_next_ws_chat_id(u_id: int, ws_id: int) -> int:
    """Returns MAX(CHAT_ID) + 1 inside a specific (U_ID, WS_ID) in AI_WS_CONVERSATIONS."""
    sql = f"""
    SELECT COALESCE(MAX("CHAT_ID"), 0) + 1 AS "NEXT_CHAT_ID"
    FROM "{HANA_USER_SCHEMA}"."{WS_CONV_TABLE}"
    WHERE "U_ID" = {int(u_id)} AND "WS_ID" = {int(ws_id)}
    """
    try:
        resp = requests.get(CONV_SELECT_URL, headers=HEADERS, params={"query": sql}, timeout=30)
        resp.raise_for_status()
        rows = _extract_rows(resp.json())
        if rows:
            return int(rows[0].get("NEXT_CHAT_ID", 1))
    except Exception as e:
        print(f"get_next_ws_chat_id error: {e}", flush=True)
    return 1


def get_next_ws_ques_id(u_id: int, ws_id: int, chat_id: int) -> int:
    """Returns MAX(QUES_ID) + 1 inside (U_ID, WS_ID, CHAT_ID) in AI_WS_CONVERSATIONS."""
    sql = (
        f'SELECT MAX("QUES_ID") AS "MAX_QUES_ID" '
        f'FROM "{HANA_USER_SCHEMA}"."{WS_CONV_TABLE}" '
        f'WHERE "U_ID" = {int(u_id)} AND "WS_ID" = {int(ws_id)} AND "CHAT_ID" = {int(chat_id)}'
    )
    try:
        resp = requests.get(CONV_SELECT_URL, headers=HEADERS, params={"query": sql}, timeout=30)
        resp.raise_for_status()
        rows = _extract_rows(resp.json())
        if rows:
            return int(rows[0].get("MAX_QUES_ID") or 0) + 1
    except Exception as e:
        print(f"get_next_ws_ques_id error: {e}", flush=True)
    return 1


def get_ws_conversation_history(u_id: int, ws_id: int, chat_id: int, n: int | None = None) -> list[dict]:
    """Fetches the last N pairs strictly for (U_ID, WS_ID, CHAT_ID) from AI_WS_CONVERSATIONS."""
    row_limit = (n if n is not None else DEFAULT_CONTEXT_N) * 2
    if row_limit <= 0:
        return []

    sql = (
        f'SELECT "QUES_ID", "ROLE", "CONTEXT", "CHAT_TITLE", "QUERY" '
        f'FROM "{HANA_USER_SCHEMA}"."{WS_CONV_TABLE}" '
        f'WHERE "U_ID" = {int(u_id)} AND "WS_ID" = {int(ws_id)} AND "CHAT_ID" = {int(chat_id)} '
        f'ORDER BY "QUES_ID" DESC, CASE WHEN LOWER("ROLE") = \'assistant\' THEN 1 ELSE 2 END ASC '
        f'LIMIT {int(row_limit)}'
    )
    try:
        resp = requests.get(CONV_SELECT_URL, headers=HEADERS, params={"query": sql}, timeout=30)
        resp.raise_for_status()
        rows = _extract_rows(resp.json())
        rows.sort(key=lambda r: (int(r.get("QUES_ID") or 0), 0 if str(r.get("ROLE", "")).lower() == "user" else 1))
        return rows
    except Exception as e:
        print(f"get_ws_conversation_history error: {e}", flush=True)
        return []


def build_ws_context_messages(u_id: int, ws_id: int, chat_id: int, current_question: str, n: int | None = None) -> list[dict]:
    """Builds Claude message list scoped strictly to (U_ID, WS_ID, CHAT_ID)."""
    rows = get_ws_conversation_history(u_id=u_id, ws_id=ws_id, chat_id=chat_id, n=n)
    messages = []
    for row in rows:
        role = str(row.get("ROLE") or "user").lower()
        context = row.get("CONTEXT") or ""
        if context.strip():
            messages.append({"role": role, "content": context})

    messages.append({"role": "user", "content": f"CURRENT QUESTION (answer this request):\n{current_question}"})
    return messages


def insert_ws_conversation_turn(
    u_id: int,
    ws_id: int,
    ws_name: str,
    chat_id: int,
    ques_id: int,
    question: str,
    summary: str,
    sql_query: str | None = None,
    chat_title: str | None = None,
    input_tokens: int = 0,
    output_tokens: int = 0,
) -> str:
    """Inserts user + assistant turns into AI_WS_CONVERSATIONS via WS_CONV_INSERT_URL."""
    title = chat_title if (chat_title and ques_id > 1) else extract_chat_title(question)
    clean_ws_name = (ws_name or f"Project {ws_id}").strip()
    sql_text = (sql_query or "").strip() or "N/A"

    rows = [
        {
            "wsId": int(ws_id),
            "wsName": clean_ws_name,
            "chatId": int(chat_id),
            "chatTitle": title,
            "userId": int(u_id),
            "questionId": int(ques_id),
            "role": "user",
            "context": question,
            "query": sql_text,
            "inputTokens": 0,
            "outputTokens": 0,
        },
        {
            "wsId": int(ws_id),
            "wsName": clean_ws_name,
            "chatId": int(chat_id),
            "chatTitle": title,
            "userId": int(u_id),
            "questionId": int(ques_id),
            "role": "assistant",
            "context": summary,
            "query": sql_text,
            "inputTokens": int(input_tokens or 0),
            "outputTokens": int(output_tokens or 0),
        },
    ]

    for payload in rows:
        resp = requests.post(WS_CONV_INSERT_URL, json=payload, headers=HEADERS, timeout=15)
        print(f"[WS InsertRecord] role={payload['role']} status={resp.status_code} response={resp.text[:300]!r}", flush=True)
        resp.raise_for_status()

    return title


def get_user_workspaces_tree(u_id: int) -> list[dict]:
    """Loads saved workspaces/projects and their chats from AI_WS_CONVERSATIONS for sidebar hydration."""
    sql = (
        f'SELECT "WS_ID", "WS_NAME", "CHAT_ID", "CHAT_TITLE", "QUES_ID", "ROLE", "CONTEXT", "QUERY" '
        f'FROM "{HANA_USER_SCHEMA}"."{WS_CONV_TABLE}" '
        f'WHERE "U_ID" = {int(u_id)} '
        f'ORDER BY "WS_ID" ASC, "CHAT_ID" ASC, "QUES_ID" ASC'
    )
    resp = requests.get(CONV_SELECT_URL, headers=HEADERS, params={"query": sql}, timeout=30)
    resp.raise_for_status()
    rows = _extract_rows(resp.json())

    def row_value(row: dict, key: str):
        return next((value for name, value in row.items() if str(name).lower() == key.lower()), None)

    ws_map: dict[int, dict] = {}
    for row in rows:
        ws_id = int(row_value(row, "WS_ID") or 0)
        if not ws_id:
            continue
        ws_name_value = row_value(row, "WS_NAME")
        ws_name = ws_name_value or f"Project {ws_id}"
        chat_id = int(row_value(row, "CHAT_ID") or 1)
        row_chat_title = row_value(row, "CHAT_TITLE")

        if ws_id not in ws_map:
            ws_map[ws_id] = {"ws_id": ws_id, "ws_name": ws_name, "chats": {}}
        elif ws_name_value:
            ws_map[ws_id]["ws_name"] = str(ws_name_value).strip()

        chats_dict = ws_map[ws_id]["chats"]
        if chat_id not in chats_dict:
            chats_dict[chat_id] = {
                "chat_id": chat_id,
                "chat_title": row_chat_title or f"Chat {chat_id}",
                "max_ques_id": 1,
                "messages": [],
            }
        elif row_chat_title:
            chats_dict[chat_id]["chat_title"] = str(row_chat_title).strip()

        q_id = int(row_value(row, "QUES_ID") or 1)
        chats_dict[chat_id]["max_ques_id"] = max(chats_dict[chat_id]["max_ques_id"], q_id + 1)
        query = row_value(row, "QUERY")
        chats_dict[chat_id]["messages"].append({
            "role": str(row_value(row, "ROLE") or "user").lower(),
            "text": row_value(row, "CONTEXT") or "",
            "sql": query if query and query != "N/A" else None,
        })

    return [
        {
            "ws_id": ws["ws_id"],
            "ws_name": ws["ws_name"],
            "chats": list(ws["chats"].values()),
        }
        for ws in ws_map.values()
    ]