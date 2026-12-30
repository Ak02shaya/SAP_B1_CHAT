"""Lightweight SQLite store for workspace names, categories, and descriptions."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent / "workspace_meta.db"
_DB_LOCK = threading.Lock()

DEFAULT_CATEGORIES = [
    "General",
    "Sales",
    "Inventory",
    "Finance",
    "Purchasing",
    "Customers",
]


def _get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=15, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_workspace_meta_db() -> None:
    """Ensures the workspace_meta table exists."""
    with _DB_LOCK:
        with _get_connection() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS workspace_meta (
                    u_id INTEGER NOT NULL,
                    ws_id INTEGER NOT NULL,
                    ws_name TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'General',
                    description TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (u_id, ws_id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ws_dashboards (
                    u_id INTEGER NOT NULL,
                    ws_id INTEGER NOT NULL,
                    dhb_id INTEGER NOT NULL,
                    dhb_name TEXT NOT NULL,
                    dhb_prompt TEXT NOT NULL,
                    dhb_status TEXT NOT NULL DEFAULT 'COMPLETED',
                    dashboard_json TEXT NOT NULL,
                    queries_json TEXT NOT NULL,
                    input_tokens INTEGER NOT NULL DEFAULT 0,
                    output_tokens INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (u_id, ws_id, dhb_id)
                )
                """
            )
            conn.commit()


def normalize_category(category: str | None) -> str:
    cleaned = " ".join((category or "").strip().split())
    return cleaned[:48] if cleaned else "General"


def upsert_workspace_meta(
    u_id: int,
    ws_id: int,
    ws_name: str,
    category: str | None = "General",
    description: str | None = "",
) -> dict:
    """Creates or updates workspace metadata for (u_id, ws_id)."""
    init_workspace_meta_db()
    clean_name = " ".join((ws_name or f"Project {ws_id}").strip().split())[:80] or f"Project {ws_id}"
    clean_category = normalize_category(category)
    clean_desc = (description or "").strip()[:240]
    now_iso = datetime.now(timezone.utc).isoformat()

    with _DB_LOCK:
        with _get_connection() as conn:
            conn.execute(
                """
                INSERT INTO workspace_meta (u_id, ws_id, ws_name, category, description, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(u_id, ws_id) DO UPDATE SET
                    ws_name = excluded.ws_name,
                    category = excluded.category,
                    description = excluded.description,
                    updated_at = excluded.updated_at
                """,
                (int(u_id), int(ws_id), clean_name, clean_category, clean_desc, now_iso),
            )
            conn.commit()

    return {
        "ws_id": int(ws_id),
        "ws_name": clean_name,
        "category": clean_category,
        "description": clean_desc,
        "updated_at": now_iso,
    }


def get_user_workspace_meta_map(u_id: int) -> dict[int, dict]:
    """Returns {ws_id: {ws_id, ws_name, category, description, updated_at}} for u_id."""
    init_workspace_meta_db()
    with _DB_LOCK:
        with _get_connection() as conn:
            rows = conn.execute(
                """
                SELECT ws_id, ws_name, category, description, updated_at
                FROM workspace_meta
                WHERE u_id = ?
                ORDER BY ws_id ASC
                """,
                (int(u_id),),
            ).fetchall()

    return {
        int(row["ws_id"]): {
            "ws_id": int(row["ws_id"]),
            "ws_name": row["ws_name"],
            "category": normalize_category(row["category"]),
            "description": row["description"] or "",
            "updated_at": row["updated_at"],
        }
        for row in rows
    }


def list_user_meta_workspace_ids(u_id: int) -> list[int]:
    return sorted(get_user_workspace_meta_map(u_id).keys())


def list_user_categories(u_id: int) -> list[str]:
    meta_map = get_user_workspace_meta_map(u_id)
    seen = list(DEFAULT_CATEGORIES)
    for item in meta_map.values():
        cat = item["category"]
        if cat not in seen:
            seen.append(cat)
    return seen


def save_dashboard_local(
    u_id: int,
    ws_id: int,
    dhb_id: int,
    dhb_name: str,
    dhb_prompt: str,
    dhb_status: str,
    dashboard_json: str,
    queries: list[dict],
    input_tokens: int = 0,
    output_tokens: int = 0,
) -> None:
    """Persists a dashboard snapshot and its SQL queries locally in SQLite."""
    init_workspace_meta_db()
    now_iso = datetime.now(timezone.utc).isoformat()
    with _DB_LOCK:
        with _get_connection() as conn:
            conn.execute(
                """
                INSERT INTO ws_dashboards (
                    u_id, ws_id, dhb_id, dhb_name, dhb_prompt, dhb_status,
                    dashboard_json, queries_json, input_tokens, output_tokens, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(u_id, ws_id, dhb_id) DO UPDATE SET
                    dhb_name = excluded.dhb_name,
                    dhb_prompt = excluded.dhb_prompt,
                    dhb_status = excluded.dhb_status,
                    dashboard_json = excluded.dashboard_json,
                    queries_json = excluded.queries_json,
                    input_tokens = excluded.input_tokens,
                    output_tokens = excluded.output_tokens,
                    updated_at = excluded.updated_at
                """,
                (
                    int(u_id),
                    int(ws_id),
                    int(dhb_id),
                    dhb_name or f"Dashboard {dhb_id}",
                    dhb_prompt or "",
                    dhb_status or "COMPLETED",
                    dashboard_json or "{}",
                    json.dumps(queries or [], ensure_ascii=False),
                    int(input_tokens or 0),
                    int(output_tokens or 0),
                    now_iso,
                ),
            )
            conn.commit()


def list_dashboards_local(u_id: int, ws_id: int) -> list[dict]:
    init_workspace_meta_db()
    with _DB_LOCK:
        with _get_connection() as conn:
            rows = conn.execute(
                """
                SELECT dhb_id, dhb_name, dhb_prompt, dhb_status
                FROM ws_dashboards
                WHERE u_id = ? AND ws_id = ?
                ORDER BY dhb_id DESC
                """,
                (int(u_id), int(ws_id)),
            ).fetchall()
    return [
        {
            "dhbId": int(row["dhb_id"]),
            "dhbName": row["dhb_name"] or "",
            "dhbPrompt": row["dhb_prompt"] or "",
            "dhbStatus": row["dhb_status"] or "COMPLETED",
        }
        for row in rows
    ]


def list_dashboard_workspace_ids_local(u_id: int) -> list[int]:
    init_workspace_meta_db()
    with _DB_LOCK:
        with _get_connection() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT ws_id
                FROM ws_dashboards
                WHERE u_id = ?
                ORDER BY ws_id ASC
                """,
                (int(u_id),),
            ).fetchall()
    return [int(row["ws_id"]) for row in rows if int(row["ws_id"]) > 0]


def get_dashboard_local(u_id: int, ws_id: int, dhb_id: int) -> dict | None:
    init_workspace_meta_db()
    with _DB_LOCK:
        with _get_connection() as conn:
            row = conn.execute(
                """
                SELECT dhb_id, dhb_name, dhb_prompt, dhb_status,
                       dashboard_json, queries_json, input_tokens, output_tokens
                FROM ws_dashboards
                WHERE u_id = ? AND ws_id = ? AND dhb_id = ?
                """,
                (int(u_id), int(ws_id), int(dhb_id)),
            ).fetchone()
    if row is None:
        return None
    try:
        queries = json.loads(row["queries_json"] or "[]")
    except json.JSONDecodeError:
        queries = []
    return {
        "dhbId": int(row["dhb_id"]),
        "dhbName": row["dhb_name"] or "",
        "dhbPrompt": row["dhb_prompt"] or "",
        "dhbStatus": row["dhb_status"] or "COMPLETED",
        "dashboardJson": row["dashboard_json"],
        "inputTokens": int(row["input_tokens"] or 0),
        "outputTokens": int(row["output_tokens"] or 0),
        "queries": queries,
    }


def get_max_local_dhb_id(u_id: int, ws_id: int) -> int:
    init_workspace_meta_db()
    with _DB_LOCK:
        with _get_connection() as conn:
            row = conn.execute(
                """
                SELECT COALESCE(MAX(dhb_id), 0) AS max_id
                FROM ws_dashboards
                WHERE u_id = ? AND ws_id = ?
                """,
                (int(u_id), int(ws_id)),
            ).fetchone()
    return int(row["max_id"] or 0) if row else 0