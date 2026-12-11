import json
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import anthropic
import duckdb
import openpyxl
import pandas as pd
import requests
from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

from config import DB_API_KEY, FILE_INSERT_URL, FILE_SELECT_URL

router = APIRouter(prefix="/api", tags=["Project Files Excel AI"])

BASE_STORAGE_DIR = Path(os.getenv("WORKSPACE_STORAGE_DIR", "./storage")).resolve()
HANA_SCHEMA = os.getenv("HANA_SCHEMA_NAME", "")
USER_TABLE_NAME = os.getenv("USER_TABLE_NAME", "AI_FILES_DETAILS")
EXCEL_CLAUDE_MODEL = os.getenv("EXCEL_CLAUDE_MODEL", os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5"))

EFFORT_SQL = os.getenv("CLAUDE_EFFORT_SQL", "medium")
EFFORT_ANSWER = os.getenv("CLAUDE_EFFORT_ANSWER", "low")


def llm_options(effort: str) -> dict:
    """Extra request options for Sonnet 5.5 (sent via extra_body so any SDK version accepts them)."""
    if "sonnet-5-5" not in EXCEL_CLAUDE_MODEL:
        return {}
    return {"extra_body": {"thinking": {"type": "between_tools"}, "output_config": {"effort": effort}}}


_USER_DB_LOCKS: dict[int, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()
_hana_session = requests.Session()

MINIMAL_EXCEL_SYSTEM_PROMPT = """You write read-only DuckDB SQL queries for user-uploaded Excel/CSV tables.

Rules:
1. Return ONLY one SELECT or WITH query. No markdown, no comments, no SQLite/HANA syntax.
2. Double-quote all table names and column names (e.g. SELECT "brand", SUM("sales") FROM "p1_f1__q1_sales").
3. Use ILIKE for case-insensitive text filters.
4. When joining or unioning multiple sheets or files in the same project, use each sheet's exact "duckdb_table_name" and column names from the provided schema.
5. Never generate INSERT, UPDATE, DELETE, DROP, CREATE, ALTER, TRUNCATE, COPY, ATTACH, or PRAGMA.
6. Apply ORDER BY ... LIMIT N ONLY when the user explicitly specifies a limit in their question (such as "top 10", "top 50", "top 100", or "first 5"). Otherwise, do NOT add a LIMIT clause so all matching rows are analyzed.
 """

FORBIDDEN_SQL = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|CREATE|ALTER|TRUNCATE|COPY|ATTACH|DETACH|PRAGMA|CALL|INSTALL|LOAD)\b",
    re.IGNORECASE,
)


# ──────────────────────────────────────────────────────────────
#  Pydantic Models (Exact Endpoint Parameters)
# ──────────────────────────────────────────────────────────────
class FileInsertRequest(BaseModel):
    userId: int
    projectId: int
    fileName: str = Field(..., min_length=1)
    dbName: str = ""
    dbPath: str = ""
    fileSize: int = 0
    fileStatus: str = "ACTIVE"
    isActive: str = "1"
    fileDetails: str = ""


class ExcelAskRequest(BaseModel):
    userId: int
    projectId: int
    question: str = Field(..., min_length=1)
    fileIds: list[int] | None = None


# ──────────────────────────────────────────────────────────────
#  Helpers: User DB Runners (FILE_SELECT_URL & FILE_INSERT_URL)
# ──────────────────────────────────────────────────────────────
def _table_ref() -> str:
    table = (USER_TABLE_NAME or "AI_FILES_DETAILS").strip().strip('"')
    schema = (HANA_SCHEMA or "").strip().strip('"')
    return f'"{schema}"."{table}"' if schema else f'"{table}"'


def _sql_lit(val: Any) -> str:
    if val is None:
        return "NULL"
    if isinstance(val, bool):
        return "'1'" if val else "'0'"
    if isinstance(val, (int, float)):
        return str(val)
    escaped = str(val).replace("'", "''")
    return f"'{escaped}'"


def _bind_sql(sql: str, params: tuple[Any, ...] | list[Any] | None = None) -> str:
    if not params:
        return sql
    parts = sql.split("?")
    if len(parts) - 1 != len(params):
        raise ValueError(f"SQL placeholder count ({len(parts) - 1}) != params ({len(params)})")
    out = [parts[0]]
    for p, tail in zip(params, parts[1:]):
        out.append(_sql_lit(p))
        out.append(tail)
    return "".join(out)


def run_file_select(sql: str, params: tuple[Any, ...] | list[Any] | None = None) -> list[dict[str, Any]]:
    """Executes SELECT queries against AI_FILES_DETAILS via FILE_SELECT_URL (GET ?query=...)."""
    bound_sql = _bind_sql(sql, params)
    headers = {
        "QIKCHAT-API-KEY": DB_API_KEY,
        "Accept": "application/json",
    }
    resp = _hana_session.get(
        FILE_SELECT_URL,
        headers=headers,
        params={"query": bound_sql},
        timeout=60,
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"FILE_SELECT_URL {resp.status_code}: {resp.text}")

    if not resp.text.strip():
        return []

    data = resp.json()

    if isinstance(data, str):
        try:
            data = json.loads(data)
        except json.JSONDecodeError:
            raise RuntimeError(f"File Select API returned raw string: {data}")

    if isinstance(data, dict):
        if any(k.lower() in ("error", "errormessage") for k in data) or str(data.get("status", "")).lower() == "error":
            raise RuntimeError(f"File Select API Error: {data}")
        rows = data.get("value") or data.get("results") or data.get("data") or []
        if isinstance(rows, str):
            rows = json.loads(rows)
        return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []

    if isinstance(data, list):
        return [r for r in data if isinstance(r, dict)]

    return []

def post_file_record_to_api(payload: dict[str, Any]) -> dict[str, Any]:
    """Sends the exact file metadata JSON payload to FILE_INSERT_URL."""
    headers = {
        "QIKCHAT-API-KEY": DB_API_KEY,
        "Content-Type": "application/json",
    }
    resp = _hana_session.post(
        FILE_INSERT_URL,
        headers=headers,
        json=payload,
        timeout=60,
    )
    resp.raise_for_status()
    if not resp.text.strip():
        return {"status": "success"}
    data = resp.json()
    if isinstance(data, dict) and any(k.lower() in ("error", "errormessage") for k in data):
        raise RuntimeError(f"File Insert API Error: {data}")
    return data if isinstance(data, dict) else {"result": data}


def _get_next_project_id(user_id: int) -> int:
    """Returns MAX(PROJECT_ID) + 1 for this user via FILE_SELECT_URL (0 -> 1, 1 -> 2, etc.)."""
    rows = run_file_select(
        f'SELECT COALESCE(MAX("PROJECT_ID"), 0) + 1 AS "NEXT_PROJECT_ID" '
        f'FROM {_table_ref()} WHERE "USER_ID" = ?',
        (user_id,),
    )
    if rows:
        val = rows[0].get("NEXT_PROJECT_ID") or rows[0].get("next_project_id")
        if val is not None:
            return int(val)
    return 1


def _get_next_file_ids(user_id: int, project_id: int) -> tuple[int, int]:
    """
    Uses FILE_SELECT_URL to compute:
    - global_pk_id: unique primary key across AI_FILES_DETAILS (MAX(FILE_ID) + 1)
    - project_file_no: 1-based file counter for this (USER_ID, PROJECT_ID),
      incrementing 1, 2, 3... within a project and resetting to 1 on a new projectId.
    """
    pk_rows = run_file_select(
        f'SELECT COALESCE(MAX("FILE_ID"), 0) + 1 AS "NEXT_PK_ID" FROM {_table_ref()}'
    )
    global_pk_id = 1
    if pk_rows:
        val = pk_rows[0].get("NEXT_PK_ID") or pk_rows[0].get("next_pk_id")
        if val is not None:
            global_pk_id = int(val)

    seq_rows = run_file_select(
        f'SELECT COUNT(*) + 1 AS "NEXT_PROJ_FILE_NO" '
        f'FROM {_table_ref()} WHERE "USER_ID" = ? AND "PROJECT_ID" = ?',
        (user_id, project_id),
    )
    project_file_no = 1
    if seq_rows:
        val = seq_rows[0].get("NEXT_PROJ_FILE_NO") or seq_rows[0].get("next_proj_file_no")
        if val is not None:
            project_file_no = int(val)

    return global_pk_id, project_file_no


def _get_user_lock(user_id: int) -> threading.Lock:
    with _LOCKS_GUARD:
        if user_id not in _USER_DB_LOCKS:
            _USER_DB_LOCKS[user_id] = threading.Lock()
        return _USER_DB_LOCKS[user_id]


def _user_db_info(user_id: int) -> tuple[str, Path]:
    """Returns (dbName, dbPath) isolated per userId: e.g. ('user_1.duckdb', .../storage/u_1/user_1.duckdb)."""
    db_name = f"user_{user_id}.duckdb"
    db_path = BASE_STORAGE_DIR / f"u_{user_id}" / db_name
    return db_name, db_path


def _slugify(text: str, max_len: int = 28) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", str(text).strip().lower()).strip("_")
    return (slug or "sheet")[:max_len]


def log_excel_query_stats(
    sql: str,
    input_tokens: int,
    output_tokens: int,
    sql_gen_sec: float,
    db_exec_sec: float,
    total_sec: float,
) -> None:
    ts = datetime.now().strftime("%H:%M:%S")
    total_tokens = input_tokens + output_tokens
    print("\n" + "=" * 64)
    print(f"  [{ts}] EXCEL DUCKDB QUERY TELEMETRY")
    print("=" * 64)
    print(f"SQL Query:\n{sql}")
    print("-" * 64)
    print(f"Tokens -> Input: {input_tokens} | Output: {output_tokens} | Total: {total_tokens}")
    print(
        f"Time (s) -> SQL Gen: {sql_gen_sec:.3f}s | DB Exec: {db_exec_sec:.3f}s | Total: {total_sec:.3f}s"
    )
    print("=" * 64 + "\n")


# ──────────────────────────────────────────────────────────────
#  Excel / CSV Ingestion into User-Specific DuckDB
# ──────────────────────────────────────────────────────────────
def _ingest_file_to_duckdb(
    source_file: Path,
    duck_db_path: Path,
    user_id: int,
    project_id: int,
    file_id: int,
    file_name: str,
) -> dict[str, Any]:
    """Extracts all sheets using openpyxl + pandas and writes tables into user_{userId}.duckdb."""
    ext = source_file.suffix.lower()
    tables_to_write: list[tuple[str, pd.DataFrame]] = []
    sheets_meta: list[dict[str, Any]] = []

    if ext == ".csv":
        df = pd.read_csv(source_file).dropna(how="all").dropna(axis=1, how="all")
        df.columns = [
            _slugify(c, 40) or f"col_{i + 1}" for i, c in enumerate(df.columns)
        ]
        t_name = f"p{project_id}_f{file_id}__csv_data"
        if not df.empty:
            tables_to_write.append((t_name, df))
        sheets_meta.append({
            "sheet_id": 1,
            "sheet_name": "CSV_Data",
            "duckdb_table_name": t_name,
            "row_count": int(len(df)),
            "column_count": int(len(df.columns)),
            "columns": [{"name": c, "dtype": str(df[c].dtype)} for c in df.columns],
            "sample_rows": df.head(3).fillna("").astype(str).to_dict(orient="records"),
        })
    else:
        wb = openpyxl.load_workbook(source_file, read_only=True, data_only=True)
        try:
            for idx, sheet_name in enumerate(wb.sheetnames, start=1):
                df = (
                    pd.read_excel(source_file, sheet_name=sheet_name, engine="openpyxl")
                    .dropna(how="all")
                    .dropna(axis=1, how="all")
                )
                df.columns = [
                    _slugify(c, 40) or f"col_{i + 1}" for i, c in enumerate(df.columns)
                ]
                t_name = f"p{project_id}_f{file_id}__{_slugify(sheet_name)}"
                if not df.empty:
                    tables_to_write.append((t_name, df))
                sheets_meta.append({
                    "sheet_id": idx,
                    "sheet_name": sheet_name,
                    "duckdb_table_name": t_name,
                    "row_count": int(len(df)),
                    "column_count": int(len(df.columns)),
                    "columns": [{"name": c, "dtype": str(df[c].dtype)} for c in df.columns],
                    "sample_rows": df.head(3).fillna("").astype(str).to_dict(orient="records"),
                })
        finally:
            wb.close()

    duck_db_path.parent.mkdir(parents=True, exist_ok=True)
    with _get_user_lock(user_id):
        con = duckdb.connect(str(duck_db_path), read_only=False)
        try:
            for t_name, t_df in tables_to_write:
                con.register("_tmp_df", t_df)
                con.execute(f'CREATE OR REPLACE TABLE "{t_name}" AS SELECT * FROM _tmp_df')
                con.unregister("_tmp_df")
        finally:
            con.close()

    return {   #inside the file details we will store the following information
        "user_id": user_id,
        "project_id": project_id,
        #"file_id": file_id,
        "f_id": file_id,
        "file_name": file_name,
        "sheet_count": len(sheets_meta),
        "duckdb_tables": [t[0] for t in tables_to_write],
        "sheets": sheets_meta,
    }


# ──────────────────────────────────────────────────────────────
#  1) Next Project ID Helper Endpoint
# ──────────────────────────────────────────────────────────────
@router.get("/next-project-id/{user_id}")
def fetch_next_project_id(user_id: int):
    """Returns MAX(PROJECT_ID) + 1 for the given user via FILE_SELECT_URL."""
    return {"userId": user_id, "nextProjectId": _get_next_project_id(user_id)}


# ──────────────────────────────────────────────────────────────
#  2) Upload File -> Project Folder + User DuckDB + FILE_INSERT_URL
# ──────────────────────────────────────────────────────────────
@router.post("/upload-excel")
async def upload_excel_to_project(
    userId: int = Form(...),
    projectId: int = Form(0),
    file: UploadFile = File(...),
):
    t0 = time.perf_counter()
    safe_name = Path(file.filename or "").name
    ext = Path(safe_name).suffix.lower()
    if ext not in {".xlsx", ".xls", ".csv"}:
        raise HTTPException(status_code=400, detail="Only .xlsx, .xls, and .csv files are supported.")

    content = await file.read()
    file_size = len(content)
    if file_size == 0:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    # Auto-increment projectId if creating a new project (projectId <= 0)
    resolved_project_id = projectId if projectId > 0 else _get_next_project_id(userId)

    # Save raw file inside user's project folder: storage/u_{userId}/p_{resolved_project_id}/{fileName}
    project_folder = BASE_STORAGE_DIR / f"u_{userId}" / f"p_{resolved_project_id}"
    project_folder.mkdir(parents=True, exist_ok=True)
    saved_file_path = project_folder / safe_name
    saved_file_path.write_bytes(content)

    # Separate DuckDB per user: user_{userId}.duckdb
    db_name, db_path = _user_db_info(userId)
    global_pk_id, project_file_no = _get_next_file_ids(userId, resolved_project_id)

    try:
        details_obj = _ingest_file_to_duckdb(
            source_file=saved_file_path,
            duck_db_path=db_path,
            user_id=userId,
            project_id=resolved_project_id,
            file_id=project_file_no,
            file_name=safe_name,
        )
        details_obj["primary_file_id"] = global_pk_id
        details_json_str = json.dumps(details_obj, ensure_ascii=False, default=str)

        insert_payload = {
            "fileId": global_pk_id,
            "userId": userId,
            "projectId": resolved_project_id,
            "fileName": safe_name,
            "dbName": db_name,
            "dbPath": str(db_path),
            "fileSize": file_size,
            "fileStatus": "ACTIVE",
            "isActive": "1",
            "fileDetails": details_json_str,
        }
        api_res = post_file_record_to_api(insert_payload)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Excel ingestion or DB insert failed: {exc}")

    elapsed_sec = round(time.perf_counter() - t0, 3)
    return {
        "fileId": api_res.get("fileId", global_pk_id),
        "projectFileNo": project_file_no,
        "userId": userId,
        "projectId": resolved_project_id,
        "fileName": safe_name,
        "dbName": db_name,
        "dbPath": str(db_path),
        "fileSize": file_size,
        "fileStatus": "ACTIVE",
        "isActive": "1",
        "fileDetails": details_json_str,
        "apiResponse": api_res,
        "elapsedSeconds": elapsed_sec,
    }


# ──────────────────────────────────────────────────────────────
#  3) Direct JSON Metadata Insert Endpoint -> FILE_INSERT_URL
# ──────────────────────────────────────────────────────────────
@router.post("/insert-file")
def insert_file_record(payload: FileInsertRequest):
    safe_name = Path(payload.fileName).name
    default_db_name, default_db_path = _user_db_info(payload.userId)
    resolved_project_id = payload.projectId if payload.projectId > 0 else _get_next_project_id(payload.userId)
    global_pk_id, _ = _get_next_file_ids(payload.userId, resolved_project_id)

    db_name = payload.dbName.strip() if payload.dbName and payload.dbName != "string" else default_db_name
    db_path = payload.dbPath.strip() if payload.dbPath and payload.dbPath != "string" else str(default_db_path)
    is_active = "1" if str(payload.isActive).strip().lower() in ("1", "true", "yes", "active") else "0"
    file_status = payload.fileStatus.strip() if payload.fileStatus and payload.fileStatus != "string" else "ACTIVE"

    insert_payload = {
        "fileId": global_pk_id,
        "userId": payload.userId,
        "projectId": resolved_project_id,
        "fileName": safe_name,
        "dbName": db_name,
        "dbPath": db_path,
        "fileSize": payload.fileSize,
        "fileStatus": file_status,
        "isActive": is_active,
        "fileDetails": payload.fileDetails,
    }

    try:
        api_res = post_file_record_to_api(insert_payload)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to insert file record: {exc}")

    return {
        **insert_payload,
        "apiResponse": api_res,
    }


# ──────────────────────────────────────────────────────────────
#  4) List User's Project Folders & Active Files -> FILE_SELECT_URL
# ──────────────────────────────────────────────────────────────
@router.get("/list/{user_id}")
def list_user_project_files(user_id: int, project_id: int | None = None):
    sql = f"""
        SELECT "FILE_ID", "USER_ID", "PROJECT_ID", "FILE_NAME", "DB_NAME",
               "DB_PATH", "FILE_SIZE", "FILE_STATUS", "IS_ACTIVE", "CREATED_AT"
        FROM {_table_ref()}
        WHERE "USER_ID" = ? AND "IS_ACTIVE" = '1'
    """
    params: list[Any] = [user_id]
    if project_id is not None:
        sql += ' AND "PROJECT_ID" = ?'
        params.append(project_id)
    sql += ' ORDER BY "PROJECT_ID" ASC, "FILE_ID" DESC'

    rows = run_file_select(sql, tuple(params))
    return {"userId": user_id, "files": rows}


# ──────────────────────────────────────────────────────────────
#  5) Ask AI About Active Files in User's Project (No Row Limit)
# ──────────────────────────────────────────────────────────────
def _get_active_sheet_schemas(
    user_id: int,
    project_id: int,
    file_ids: list[int] | None = None,
) -> tuple[Path, list[dict[str, Any]], set[str]]:
    """Loads active sheet schemas for user_id + project_id via FILE_SELECT_URL (with DuckDB fallback)."""
    sql = f"""
        SELECT "FILE_ID", "FILE_NAME", "DB_NAME", "DB_PATH", "FILE_STATUS", "IS_ACTIVE", "FILE_DETAILS"
        FROM {_table_ref()}
        WHERE "USER_ID" = ?
          AND "PROJECT_ID" = ?
          AND TRIM("IS_ACTIVE") = '1'
          AND UPPER(TRIM(COALESCE("FILE_STATUS", 'ACTIVE'))) = 'ACTIVE'
    """
    params: list[Any] = [user_id, project_id]

    if file_ids:
        placeholders = ",".join("?" for _ in file_ids)
        sql += f' AND "FILE_ID" IN ({placeholders})'
        params.extend(file_ids)

    sql += ' ORDER BY "FILE_ID" ASC'
    rows = run_file_select(sql, tuple(params))
    print(f"[ASK-EXCEL DEBUG] user_id={user_id}, project_id={project_id}, hana_rows={len(rows)}")

    _, default_db_path = _user_db_info(user_id)
    db_path = default_db_path
    schemas: list[dict[str, Any]] = []
    allowed_tables: set[str] = set()

    for r in rows:
        if not isinstance(r, dict):
            continue

        # Case-insensitive key lookup
        r_upper = {str(k).upper(): v for k, v in r.items()}
        file_id = r_upper.get("FILE_ID")
        file_name = r_upper.get("FILE_NAME")
        raw_db_path = r_upper.get("DB_PATH")
        raw_details = r_upper.get("FILE_DETAILS")

        if raw_db_path and str(raw_db_path).strip():
            candidate = Path(str(raw_db_path))
            db_path = candidate if candidate.is_absolute() else (BASE_STORAGE_DIR.parent / candidate)

        if not raw_details:
            print(f"[ASK-EXCEL DEBUG] FILE_ID={file_id} has empty FILE_DETAILS; keys={list(r.keys())}")
            continue

        parsed = json.loads(str(raw_details)) if isinstance(raw_details, str) else raw_details
        for sheet in parsed.get("sheets", []):
            table_name = str(sheet.get("duckdb_table_name", "")).strip()
            if not table_name or int(sheet.get("row_count", 0)) <= 0:
                continue
            allowed_tables.add(table_name)
            schemas.append({
                "fileId": file_id,
                "fileName": file_name,
                "sheetName": sheet.get("sheet_name"),
                "duckdb_table_name": table_name,
                "rowCount": sheet.get("row_count"),
                "columns": sheet.get("columns", []),
                "sampleRows": sheet.get("sample_rows", [])[:2],
            })

    # Fallback: if HANA returned rows (or DuckDB has p{project_id}_ tables) but FILE_DETAILS was empty/omitted
    if not schemas and db_path.exists():
        prefix = f"p{project_id}_f"
        con = duckdb.connect(str(db_path), read_only=True)
        try:
            tbls = [
                row[0] for row in con.execute("SHOW TABLES").fetchall()
                if str(row[0]).startswith(prefix)
            ]
            for idx, tbl in enumerate(tbls, start=1):
                cnt = int(con.execute(f'SELECT COUNT(*) FROM "{tbl}"').fetchone()[0])
                if cnt <= 0:
                    continue
                cols_info = con.execute(f'DESCRIBE "{tbl}"').fetchall()
                sample_df = con.execute(f'SELECT * FROM "{tbl}" LIMIT 2').fetchdf()
                allowed_tables.add(tbl)
                schemas.append({
                    "fileId": idx,
                    "fileName": tbl,
                    "sheetName": tbl.split("__", 1)[-1],
                    "duckdb_table_name": tbl,
                    "rowCount": cnt,
                    "columns": [{"name": c[0], "dtype": str(c[1])} for c in cols_info],
                    "sampleRows": sample_df.fillna("").astype(str).to_dict(orient="records"),
                })
        finally:
            con.close()

    return db_path, schemas, allowed_tables



def _generate_duckdb_sql(question: str, schemas: list[dict[str, Any]]) -> tuple[str, int, int, float]:
    t0 = time.perf_counter()
    client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))
    user_content = (
        f"Tables & Schemas:\n{json.dumps(schemas, ensure_ascii=False)}\n\n"
        f"Question: {question}"
    )

    msg = client.messages.create(
        model=EXCEL_CLAUDE_MODEL,
        max_tokens=800,
        system=MINIMAL_EXCEL_SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_content}],
        **llm_options(EFFORT_SQL),
    )
    sql_gen_sec = round(time.perf_counter() - t0, 3)

    in_tokens = int(getattr(msg.usage, "input_tokens", 0) or 0)
    out_tokens = int(getattr(msg.usage, "output_tokens", 0) or 0)

    raw_sql = "".join(
        block.text for block in msg.content if getattr(block, "type", "") == "text"
    ).strip()
    raw_sql = re.sub(r"^```(?:sql)?\s*|\s*```$", "", raw_sql, flags=re.IGNORECASE).strip().rstrip(";").strip()

    if not raw_sql or ";" in raw_sql:
        raise HTTPException(status_code=422, detail="Invalid SQL returned by model.")
    if not re.match(r"^(SELECT|WITH)\b", raw_sql, re.IGNORECASE) or FORBIDDEN_SQL.search(raw_sql):
        raise HTTPException(status_code=422, detail="Only read-only SELECT queries are permitted.")

    return raw_sql, in_tokens, out_tokens, sql_gen_sec


def _verify_tables_in_sql(sql: str, allowed_tables: set[str]) -> None:
    referenced = set(re.findall(r"\bp\d+_f\d+__[a-zA-Z0-9_]+\b", sql))
    if not referenced:
        raise HTTPException(status_code=422, detail="SQL did not reference any allowed sheet table.")
    disallowed = referenced - allowed_tables
    if disallowed:
        raise HTTPException(status_code=403, detail=f"Disallowed table(s): {sorted(disallowed)}")
    
def _summarize_excel_results(
    question: str,
    sql: str,
    rows: list[dict[str, Any]],
    total_row_count: int,
) -> tuple[str, int, int, float]:
    """Analyzes all DuckDB results and tailors the response format to the user's question."""
    t0 = time.perf_counter()
    client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))

    prompt = (
        f"User Question: {question}\n\n"
        f"Executed DuckDB SQL:\n{sql}\n\n"
        f"Total Rows Returned: {total_row_count}\n"
        f"Query Result Data (JSON):\n{json.dumps(rows, ensure_ascii=False, default=str)}\n\n"
        "Instructions:\n"
        "1. Answer the user's question directly using exact figures grounded strictly in the query results above.\n"
        "2. If the user explicitly asks to see rows, records, a list, or a top-N breakdown (e.g., 'show rows', 'list all', 'top 10'), present the relevant rows clearly.\n"
        "3. Otherwise, do NOT dump all rows in your response—provide a concise analytical summary with key totals, top/bottom performers, patterns, and actionable recommendations if requested.\n"
        "4. If the user asks for a chart, graph, plot, or visual (or the query compares 2+ categories/dates), you MUST include a self-contained interactive HTML+SVG chart at the very end wrapped inside <CHART_HTML>...</CHART_HTML> tags. Use dark theme (#0e1117 background, #fafafa text), interactive mouseover tooltips showing exact values, and pure inline HTML/CSS/SVG/JS (no external CDN scripts)."
    )

    msg = client.messages.create(
        model=EXCEL_CLAUDE_MODEL,
        max_tokens=2500,
        system="You are a concise business data analyst. Ground every figure strictly in the provided query results.",
        messages=[{"role": "user", "content": prompt}],
        **llm_options(EFFORT_ANSWER),
    )
    ans_sec = round(time.perf_counter() - t0, 3)
    in_tok = int(getattr(msg.usage, "input_tokens", 0) or 0)
    out_tok = int(getattr(msg.usage, "output_tokens", 0) or 0)
    summary_text = "".join(
        block.text for block in msg.content if getattr(block, "type", "") == "text"
    ).strip()
    return summary_text, in_tok, out_tok, ans_sec

@router.post("/ask-excel")
def ask_excel_duckdb(req: ExcelAskRequest):
    req_start = time.perf_counter()

    db_path, schemas, allowed_tables = _get_active_sheet_schemas(
        user_id=req.userId,
        project_id=req.projectId,
        file_ids=req.fileIds,
    )
    if not schemas or not allowed_tables:
        raise HTTPException(status_code=404, detail="No active uploaded sheets found for this user and project.")
    if not db_path.exists():
        raise HTTPException(status_code=404, detail=f"DuckDB file not found at {db_path}.")

    sql, input_tokens, output_tokens, sql_gen_sec = _generate_duckdb_sql(req.question, schemas)
    _verify_tables_in_sql(sql, allowed_tables)

    db_start = time.perf_counter()
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        df = con.execute(sql).fetchdf()
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"DuckDB query failed: {exc}")
    finally:
        con.close()
    db_exec_sec = round(time.perf_counter() - db_start, 3)
    total_sec = round(time.perf_counter() - req_start, 3)

    log_excel_query_stats(
        sql=sql,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        sql_gen_sec=sql_gen_sec,
        db_exec_sec=db_exec_sec,
        total_sec=total_sec,
    )

    rows = df.astype(object).where(pd.notna(df), "").to_dict(orient="records")
    summary, ans_in_tokens, ans_out_tokens, ans_sec = _summarize_excel_results(
        question=req.question,
        sql=sql,
        rows=rows,
        total_row_count=int(len(df)),
    )
    total_in = input_tokens + ans_in_tokens
    total_out = output_tokens + ans_out_tokens
    total_sec = round(time.perf_counter() - req_start, 3)

    log_excel_query_stats(
        sql=sql,
        input_tokens=total_in,
        output_tokens=total_out,
        sql_gen_sec=sql_gen_sec,
        db_exec_sec=db_exec_sec,
        total_sec=total_sec,
    )

    return {
        "userId": req.userId,
        "projectId": req.projectId,
        "question": req.question,
        "summary": summary,
        "sql": sql,
        "tokenUsage": {
            "inputTokens": total_in,
            "outputTokens": total_out,
            "totalTokens": total_in + total_out,
        },
        "timingSeconds": {
            "sqlGeneration": sql_gen_sec,
            "dbExecution": db_exec_sec,
            "answerGeneration": ans_sec,
            "total": total_sec,
        },
        "rowCount": int(len(df)),
        "columns": list(df.columns),
        "rows": rows,
    }