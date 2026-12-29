import io
import os
import re
import logging
import requests
import pandas as pd
from datetime import datetime
from dotenv import load_dotenv
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter
from config import LIVE_QUERY_URL

load_dotenv()

logger = logging.getLogger(__name__)
router = APIRouter()

#COMPANY_API_URL = os.getenv("COMPANY_API_URL")
COMPANY_API_KEY = os.getenv("COMPANY_API_KEY", "YOUR_API_KEY")

hana_export_session = requests.Session()

FORBIDDEN_KEYWORDS = ["DROP ", "DELETE ", "UPDATE ", "INSERT ", "ALTER ", "EXEC ", "CREATE "]

def _clean_sap_value(val):
    """Converts SAP HANA 6-decimal numeric strings ('19337.000000') into real Excel numbers."""
    if val is None:
        return ""
    if isinstance(val, str) and re.fullmatch(r"-?\d+\.\d{6}", val.strip()):
        trimmed = val.strip().rstrip("0").rstrip(".")
        return int(trimmed) if "." not in trimmed else float(trimmed)
    return val

class ExportExcelRequest(BaseModel):
    sql: str
    filename: str | None = None
    question: str | None = None  # Add this


def _restore_saved_sql(sql_query: str) -> str:
    """Normalizes escaped quotes and restores missing single quotes from saved history SQL."""
    s = (sql_query or "").replace('\\"', '"').replace("\\'", "'").strip()
    if '\\n' in s and '\n' not in s:
        s = s.replace('\\n', '\n')

    # Restore unquoted LIKE patterns (e.g. NOT LIKE DEF% -> NOT LIKE 'DEF%')
    s = re.sub(
        r"(\b(?:NOT\s+)?LIKE\s+)(?!['\"(])([%A-Za-z0-9_.\-&/]+)",
        lambda m: f"{m.group(1)}'{m.group(2)}'",
        s,
        flags=re.IGNORECASE,
    )

    # Restore stripped single quotes on RHS of comparisons against quoted columns (e.g. T0."CANCELED" = N)
    boundary = r"(?=\s*(?:\b(?:AND|OR|ORDER\s+BY|GROUP\s+BY|HAVING|LIMIT|UNION|EXCEPT|INTERSECT|FROM|WHERE|INNER|LEFT|RIGHT|CROSS|FULL|JOIN|ON)\b|\)|;|$))"
    comp_pattern = re.compile(
        rf'("[^"]+"\s*(?:=|<>|!=|>=|<=|>|<)\s*)([^\'"(\n\r]+?){boundary}',
        flags=re.IGNORECASE,
    )

    def _quote_rhs(match: re.Match) -> str:
        lhs = match.group(1)
        rhs = match.group(2).strip()
        if not rhs:
            return match.group(0)
        upper_rhs = rhs.upper()
        is_date_col = bool(re.search(r"date", lhs, flags=re.IGNORECASE))
        if is_date_col and re.fullmatch(r"\d{8}", rhs):
            return f"{lhs}'{rhs}'"
        if (
            '"' in rhs
            or "'" in rhs
            or any(op in rhs for op in ("+", "*", "/", "(", ")"))
            or upper_rhs in {"NULL", "TRUE", "FALSE", "CURRENT_DATE", "CURRENT_TIME", "CURRENT_TIMESTAMP"}
            or upper_rhs.startswith(("SELECT ", "CASE ", "WHEN ", "CURRENT_", "ADD_", "YEAR(", "MONTH("))
            or re.fullmatch(r"-?\d+(?:\.\d+)?", rhs)
            or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*", rhs)
        ):
            return match.group(0)
        return f"{lhs}'{rhs}'"

    return comp_pattern.sub(_quote_rhs, s)


def _validate_and_prepare_sql(sql_query: str, question: str | None = None) -> str:
    clean_sql = _restore_saved_sql(sql_query.replace("```sql", "").replace("```", "").strip().rstrip(";"))
    upper_sql = clean_sql.upper()

    if not upper_sql.startswith(("SELECT", "WITH")) or any(k in upper_sql for k in FORBIDDEN_KEYWORDS):
        raise HTTPException(status_code=400, detail="Security Alert: Only SELECT queries are permitted.")
    #return re.sub(r"\s+LIMIT\s+100\b", "", clean_sql, flags=re.IGNORECASE) default value for strip
    # Only strip LIMIT 100 if the user didn't explicitly ask for 100
    user_asked_100 = bool(question and re.search(r"\b100\b", question))
    if not user_asked_100:
        clean_sql = re.sub(r"\s+LIMIT\s+100\b", "", clean_sql, flags=re.IGNORECASE)

    return clean_sql


def _fetch_full_hana_rows(sql_query: str) -> list[dict]:
    """Executes SQL directly against SAP HANA with NO row truncation."""
    headers = {
        "QIKCHAT-API-KEY": COMPANY_API_KEY,
        "Content-Type": "application/json",
    }
    response = hana_export_session.post(
        LIVE_QUERY_URL,
        headers=headers,
        data=sql_query.encode("utf-8"),
        timeout=120,
    )
    if response.status_code >= 400:
        raise HTTPException(
            status_code=400,
            detail=f"SAP HANA returned status {response.status_code}: {(response.text or '')[:240]}",
        )
    try:
        data = response.json()
    except ValueError:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid response from SAP HANA while exporting: {(response.text or '')[:240]}",
        )

    if isinstance(data, dict) and any(k.lower() in ["error", "message", "errormessage"] for k in data.keys()):
        raise HTTPException(status_code=400, detail=f"SAP HANA Error: {data}")

    rows = data if isinstance(data, list) else data.get("value", data.get("results", data.get("data", [])))
    return rows if isinstance(rows, list) else []

ID_COL_PATTERN = re.compile(
    r"(docnum|docentry|invoice|code|num|no$|_no\b|id$|_id\b|phone|mobile|year|pin|zip)",
    re.IGNORECASE,
)

def _style_worksheet(ws, df: pd.DataFrame):
    """Applies header styling, Indian number formatting, auto-filter, frozen header, and column widths."""
    header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)

    for col_idx, col_name in enumerate(df.columns, start=1):
        # 1. Style header
        header_cell = ws.cell(row=1, column=col_idx)
        header_cell.fill = header_fill
        header_cell.font = header_font
        header_cell.alignment = Alignment(horizontal="center", vertical="center")

        # 2. Apply Indian comma formatting to numeric columns (skip IDs / DocNums / Years)
        is_id_col = bool(ID_COL_PATTERN.search(str(col_name)))
        if not is_id_col and pd.api.types.is_numeric_dtype(df[col_name]):
            has_decimals = pd.api.types.is_float_dtype(df[col_name]) and (df[col_name].dropna() % 1 != 0).any()
            num_fmt = "[$-en-IN]#,##,##0.00" if has_decimals else "[$-en-IN]#,##,##0"

            for row_idx in range(2, len(df) + 2):
                cell = ws.cell(row=row_idx, column=col_idx)
                if isinstance(cell.value, (int, float)):
                    cell.number_format = num_fmt

        # 3. Auto-fit column width
        col_letter = get_column_letter(col_idx)
        max_len = max(
            [len(str(col_name))]
            + [len(str(v)) for v in df.iloc[:200, col_idx - 1]]
        )
        ws.column_dimensions[col_letter].width = min(max_len + 6, 45)

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions

    #filename = build_excel_filename(question)
_FILLER_WORDS = {
    "give", "show", "me", "the", "a", "an", "of", "for", "with", "and", "or",
    "to", "in", "on", "at", "by", "from", "please", "can", "you", "get", "list",
    "send", "mail", "email", "this", "that", "it", "report", "excel", "xlsx",
    "sheet", "export", "download", "draft", "share", "wise"
}

def build_excel_filename(question: str | None = None) -> str:
    """Generate a clean, safe .xlsx filename from the user's question with zero LLM tokens."""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    if not question:
        return f"Report_{stamp}.xlsx"

    # Strip email addresses and punctuation, keep alphanumeric words
    cleaned = re.sub(r"\S+@\S+", " ", question)
    words = re.findall(r"[A-Za-z0-9]+", cleaned)
    meaningful = [w for w in words if w.lower() not in _FILLER_WORDS]

    # Fall back to raw words if everything was filtered out
    chosen = (meaningful or words)[:5]
    slug = "_".join(w.capitalize() for w in chosen) if chosen else "Report"
    return f"{slug}_{stamp}.xlsx"

def build_excel_bytes(sql_block: str, question: str | None = None) -> io.BytesIO:
    """Splits one or more SQL queries, runs each on SAP HANA, and writes each to its own Excel tab."""
    raw_queries = [
        q.strip()
        for q in re.split(r"\n\s*\n(?=(?:SELECT|WITH)\b)", sql_block.strip(), flags=re.IGNORECASE)
        if q.strip()
    ]

    print("\n" + "=" * 60)
    print(f" EXCEL EXPORTER: Detected {len(raw_queries)} SQL query(s)")
    print("=" * 60)

    prepared_sheets: list[tuple[str, pd.DataFrame]] = []
    for idx, raw_q in enumerate(raw_queries, start=1):
        export_sql = _validate_and_prepare_sql(raw_q, question)

        print(f"\n--- [Query {idx}/{len(raw_queries)}] SQL Sent to SAP HANA ---")
        print(export_sql)

        rows = _fetch_full_hana_rows(export_sql)
        print(f"--- [Query {idx}/{len(raw_queries)}] Rows Returned: {len(rows)} ---")

        if not rows:
            print(f"Skipping Query {idx} (0 rows returned).")
            continue

        cleaned_rows = [{k: _clean_sap_value(v) for k, v in r.items()} for r in rows]
        df = pd.DataFrame(cleaned_rows)
        if df.empty:
            continue

        sheet_name = "SAP Report" if len(raw_queries) == 1 else f"Report {idx}"
        prepared_sheets.append((sheet_name, df))

    if not prepared_sheets:
        print("=" * 60 + "\n")
        raise HTTPException(status_code=404, detail="No records found to export for this query.")

    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        for sheet_name, df in prepared_sheets:
            df.to_excel(writer, index=False, sheet_name=sheet_name)
            _style_worksheet(writer.sheets[sheet_name], df)
            print(f"Written to Excel Tab: '{sheet_name}' ({len(df)} rows x {len(df.columns)} cols)")

    print("=" * 60 + "\n")

    output.seek(0)
    return output


@router.post("/api/v1/export_excel")
def export_excel(request: ExportExcelRequest):
    """Zero-token endpoint: executes SQL directly against SAP HANA and streams an .xlsx file."""
    try:
        excel_buffer = build_excel_bytes(request.sql, request.question)
        #filename = request.filename or f"Chat_Bot_Report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
        #filename = request.filename or build_excel_filename(request.question)
        filename = build_excel_filename(request.question) if request.question else (request.filename or build_excel_filename())

        return StreamingResponse(
            excel_buffer,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except HTTPException:
        raise
    except requests.exceptions.RequestException as e:
        logger.error(f"SAP HANA Connection Error during Excel export: {e}")
        raise HTTPException(status_code=502, detail=f"SAP HANA connection failed: {str(e)}")
    except Exception as e:
        logger.error(f"Excel Export Error: {e}")
        raise HTTPException(status_code=500, detail=f"Excel export failed: {str(e)}")