import json
import logging
import os
import re
from pathlib import Path
from datetime import datetime
from typing import Callable
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError

import anthropic
import requests
from dotenv import load_dotenv

from config import DB_API_KEY, FILE_SELECT_URL, CONV_SELECT_URL, WS_DHB_INSERT_URL
from entity_cache import smart_spell_check
from workspace_meta import (
    save_dashboard_local,
    list_dashboards_local,
    list_dashboard_workspace_ids_local,
    get_dashboard_local,
    get_max_local_dhb_id,
)

load_dotenv()

logger = logging.getLogger(__name__)

HANA_USER_SCHEMA = os.getenv("HANA_USER_SCHEMA", "PAI_AI")
DASHBOARD_TABLE = os.getenv("HANA_DASHBOARD_TABLE", "AI_WS_DASHBOARDS")
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5")
client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))

HEADERS = {
    "Content-Type": "application/json",
    "QIKCHAT-API-KEY": DB_API_KEY,
}

current_date = datetime.now().strftime("%Y-%m-%d")
current_year = datetime.now().strftime("%Y")

DASHBOARD_COMPONENT_TYPES = {"kpi", "chart", "table", "text"}
DASHBOARD_CHART_TYPES = {"bar", "line", "pie", "doughnut"}


def _table_ref() -> str:
    return f'"{HANA_USER_SCHEMA}"."{DASHBOARD_TABLE}"'


def _extract_rows(data) -> list[dict]:
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]
    if isinstance(data, dict):
        for key in ("value", "data", "results"):
            candidate = data.get(key)
            if isinstance(candidate, list):
                return [row for row in candidate if isinstance(row, dict)]
            if isinstance(candidate, dict):
                candidate_rows = _extract_rows(candidate)
                if candidate_rows:
                    return candidate_rows

        row_keys = {
            "DHB_ID", "dhbId", "dhb_id",
            "WS_ID", "wsId", "ws_id",
            "USER_ID", "userId", "user_id",
        }
        if row_keys.intersection(data.keys()):
            return [data]

        for candidate in data.values():
            if isinstance(candidate, list):
                rows = [row for row in candidate if isinstance(row, dict)]
                if rows:
                    return rows
    return []


def _row_get(row: dict, *names: str):
    if not isinstance(row, dict):
        return None
    for name in names:
        if name in row:
            return row[name]
    lower_names = {name.lower(): name for name in names}
    for key, value in row.items():
        if str(key).lower() in lower_names:
            return value
    return None


def _row_int(row: dict, *names: str, default: int = 0) -> int:
    value = _row_get(row, *names)
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def run_dashboard_select(sql: str, params: tuple | list | None = None) -> list[dict]:
    if params:
        def sql_lit(value):
            if value is None:
                return "NULL"
            if isinstance(value, (int, float)):
                return str(value)
            return "'" + str(value).replace("'", "''") + "'"

        parts = sql.split("?")
        if len(parts) - 1 != len(params):
            raise RuntimeError("Dashboard SQL placeholder/parameter count mismatch")
        sql = parts[0]
        for value, tail in zip(params, parts[1:]):
            sql += sql_lit(value) + tail

    last_exc = None
    for endpoint_url in (FILE_SELECT_URL, CONV_SELECT_URL):
        if not endpoint_url:
            continue
        try:
            response = requests.get(
                endpoint_url,
                headers={"QIKCHAT-API-KEY": DB_API_KEY, "Accept": "application/json"},
                params={"query": sql},
                timeout=60,
            )
            response.raise_for_status()
            rows = _extract_rows(response.json())
            if rows:
                return rows
        except Exception as exc:
            last_exc = exc
            logger.warning("Dashboard select failed on %s: %s", endpoint_url, exc)
    if last_exc is not None:
        raise last_exc
    return []


def load_business_rules() -> str:
    rules_path = Path(__file__).resolve().parent / "business_rules.md"
    return rules_path.read_text(encoding="utf-8")


def llm_options(effort: str) -> dict:
    if "sonnet-5-5" not in CLAUDE_MODEL:
        return {}
    return {"extra_body": {"thinking": {"type": "between_tools"}, "output_config": {"effort": effort}}}


def validate_readonly_sql(sql: str) -> str:
    clean = sql.strip()
    if clean.startswith("```"):
        raise ValueError("SQL must not contain Markdown code fences")
    first = re.split(r"\s+", clean, maxsplit=1)[0].upper() if clean else ""
    forbidden = re.compile(r"\b(DROP|DELETE|UPDATE|INSERT|ALTER|CREATE|TRUNCATE|MERGE|CALL|EXEC|EXECUTE)\b", re.I)
    if first not in {"SELECT", "WITH"} or forbidden.search(clean):
        raise ValueError("Only read-only SELECT or WITH SQL queries are allowed")
    if ";" in clean.rstrip(";"):
        raise ValueError("Each dashboard query must contain one SQL statement")
    return clean


def get_next_dashboard_id(u_id: int, ws_id: int) -> int:
    hana_next = 1
    try:
        rows = run_dashboard_select(
            f'SELECT COALESCE(MAX("DHB_ID"), 0) + 1 AS "NEXT_DHB_ID" '
            f'FROM {_table_ref()} WHERE "WS_ID" = ? AND "USER_ID" = ?',
            (ws_id, u_id),
        )
        if rows:
            hana_next = int(rows[0].get("NEXT_DHB_ID") or 1)
    except Exception as exc:
        logger.warning("get_next_dashboard_id HANA query failed: %s", exc)
    local_next = get_max_local_dhb_id(u_id, ws_id) + 1
    return max(hana_next, local_next)


def get_next_query_id(u_id: int, ws_id: int, dhb_id: int) -> int:
    try:
        rows = run_dashboard_select(
            f'SELECT COALESCE(MAX("QUERY_ID"), 0) + 1 AS "NEXT_QUERY_ID" '
            f'FROM {_table_ref()} '
            f'WHERE "WS_ID" = ? AND "USER_ID" = ? AND "DHB_ID" = ?',
            (ws_id, u_id, dhb_id),
        )
        if rows:
            return int(rows[0].get("NEXT_QUERY_ID") or 1)
    except Exception as exc:
        logger.warning("get_next_query_id HANA query failed: %s", exc)
    return 1


def insert_dashboard_rows(rows: list[dict]) -> None:
    for row in rows:
        response = requests.post(
            WS_DHB_INSERT_URL,
            json=row,
            headers=HEADERS,
            timeout=60,
        )
        logger.info(
            "[InsertDashboardQuery] status=%s response=%s",
            response.status_code,
            (response.text or "")[:300],
        )
        response.raise_for_status()
        if response.text:
            try:
                data = response.json()
                if isinstance(data, dict) and any(
                    key.lower() in {"error", "errormessage"} for key in data
                ):
                    raise RuntimeError(f"Dashboard insert API error: {data}")
            except json.JSONDecodeError:
                pass


def list_dashboards(u_id: int, ws_id: int) -> list[dict]:
    seen: dict[int, dict] = {}
    try:
        rows = run_dashboard_select(
            f'SELECT "DHB_ID", "DHB_NAME", "DHB_PROMPT", "DHB_STATUS" '
            f'FROM {_table_ref()} '
            f'WHERE "WS_ID" = ? AND "USER_ID" = ? '
            f'ORDER BY "DHB_ID" DESC',
            (ws_id, u_id),
        )
        for row in rows:
            dhb_id = _row_int(row, "DHB_ID", "dhbId", "dhb_id")
            if not dhb_id or dhb_id in seen:
                continue
            seen[dhb_id] = {
                "dhbId": dhb_id,
                "dhbName": _row_get(row, "DHB_NAME", "dhbName", "dhb_name") or "",
                "dhbPrompt": _row_get(row, "DHB_PROMPT", "dhbPrompt", "dhb_prompt") or "",
                "dhbStatus": _row_get(row, "DHB_STATUS", "dhbStatus", "dhb_status") or "COMPLETED",
            }
        if rows and not seen:
            logger.warning("list_dashboards got %d row(s) with unparsed DHB_ID keys: %s", len(rows), list(rows[0].keys()))
    except Exception as exc:
        logger.warning("list_dashboards HANA query failed for u_id=%s ws_id=%s: %s", u_id, ws_id, exc)

    for local_item in list_dashboards_local(u_id, ws_id):
        if local_item["dhbId"] not in seen:
            seen[local_item["dhbId"]] = local_item

    result = sorted(seen.values(), key=lambda d: int(d["dhbId"]), reverse=True)
    logger.info("list_dashboards(u_id=%s, ws_id=%s) -> %d dashboard(s)", u_id, ws_id, len(result))
    return result


def list_dashboard_workspace_ids(u_id: int) -> list[int]:
    """Returns workspace IDs that contain at least one dashboard row."""
    workspace_ids = set(list_dashboard_workspace_ids_local(u_id))
    try:
        rows = run_dashboard_select(
            f'SELECT DISTINCT "WS_ID" '
            f'FROM {_table_ref()} '
            f'WHERE "USER_ID" = ? '
            f'ORDER BY "WS_ID" ASC',
            (u_id,),
        )
        for row in rows:
            value = _row_int(row, "WS_ID", "wsId", "ws_id", default=-1)
            if value > 0:
                workspace_ids.add(value)
    except Exception as exc:
        logger.warning("list_dashboard_workspace_ids HANA query failed for u_id=%s: %s", u_id, exc)
    return sorted(workspace_ids)


def get_dashboard(u_id: int, ws_id: int, dhb_id: int) -> dict:
    rows = []
    try:
        rows = run_dashboard_select(
            f'SELECT "DHB_ID", "DHB_NAME", "DHB_PROMPT", "DHB_STATUS", '
            f'"QUERY_ID", "SQL_QUERY", "QUERY_ORDER", "DASHBOARD_JSON", '
            f'"INPUT_TOKENS", "OUTPUT_TOKENS" '
            f'FROM {_table_ref()} '
            f'WHERE "WS_ID" = ? AND "USER_ID" = ? AND "DHB_ID" = ? '
            f'ORDER BY "QUERY_ORDER" ASC',
            (ws_id, u_id, dhb_id),
        )
    except Exception as exc:
        logger.warning("get_dashboard HANA query failed for u_id=%s ws_id=%s dhb_id=%s: %s", u_id, ws_id, dhb_id, exc)

    if not rows:
        local_dhb = get_dashboard_local(u_id, ws_id, dhb_id)
        if local_dhb is not None:
            return local_dhb
        raise ValueError("Dashboard not found for this workspace and user")

    first = rows[0]
    dashboard_json = None
    for row in rows:
        saved_dashboard = _row_get(row, "DASHBOARD_JSON", "dashboardJson", "dashboard_json")
        if saved_dashboard:
            dashboard_json = saved_dashboard
            break

    return {
        "dhbId": dhb_id,
        "dhbName": _row_get(first, "DHB_NAME", "dhbName", "dhb_name") or "",
        "dhbPrompt": _row_get(first, "DHB_PROMPT", "dhbPrompt", "dhb_prompt") or "",
        "dhbStatus": _row_get(first, "DHB_STATUS", "dhbStatus", "dhb_status") or "COMPLETED",
        "dashboardJson": dashboard_json,
        "inputTokens": _row_int(first, "INPUT_TOKENS", "inputTokens", "input_tokens"),
        "outputTokens": _row_int(first, "OUTPUT_TOKENS", "outputTokens", "output_tokens"),
        "queries": [
            {
                "queryId": _row_int(row, "QUERY_ID", "queryId", "query_id"),
                "sql": _row_get(row, "SQL_QUERY", "sqlQuery", "sql_query") or "",
                "queryOrder": _row_int(row, "QUERY_ORDER", "queryOrder", "query_order"),
            }
            for row in rows
        ],
    }


def _parse_json_object(text: str) -> dict:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)

    decoder = json.JSONDecoder()
    start = cleaned.find("{")
    if start >= 0:
        try:
            payload, _ = decoder.raw_decode(cleaned[start:])
            if isinstance(payload, dict):
                return payload
        except json.JSONDecodeError:
            pass

    try:
        payload = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        if start < 0:
            raise
        repaired = cleaned[start:]
        stack = []
        in_string = False
        escaped = False
        for char in repaired:
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
            elif char == "{":
                stack.append("}")
            elif char == "[":
                stack.append("]")
            elif char in "}]":
                if stack and char == stack[-1]:
                    stack.pop()

        repaired = repaired.rstrip()
        repaired = re.sub(r",\s*$", "", repaired)
        if in_string:
            repaired += '"'
        while stack:
            repaired += stack.pop()
        payload = json.loads(repaired)
    if not isinstance(payload, dict):
        raise ValueError("LLM response must be a JSON object")
    return payload


def _generate_queries(prompt: str) -> tuple[list[str], int, int]:
    system = f"""You are an expert SAP Business One HANA analytics engineer.

        Use these business rules:
        {load_business_rules()}

        Resolve mentioned entities using search_dictionary before filtering. Use exact database values only. Never guess ambiguous entities.

        Generate the minimum necessary read-only SELECT queries as valid JSON:
        {{"queries":[{{"sql":"SELECT ..."}}]}}

        For broad requests such as "analyze Samsung sales", "give overview" or "analyze", generate a comprehensive analytical dataset covering all relevant perspectives supported by the data:

        - Overall KPIs: sales, quantity, gross profit.
        - Time comparisons: current versus previous year, month-over-month, weekly and monthly trends, where date coverage permits.
        - Business breakdowns: category, brand, branch and top-performing items.
        - Other relevant perspectives such as customer performance when supported.

        Adapt the analysis to the user's actual subject and filters. Do not generate unrelated purchase or inventory analysis for a sales-only request.

        For specific questions, generate only the necessary queries and useful supporting comparisons.

        Use actual date ranges for comparisons, chronological date grouping, and year/month fields for monthly trends. Never fabricate missing periods or values.

        Use only supported business metrics and formulas. Apply all user filters consistently.

        Avoid duplicate queries and redundant dimensions. Combine compatible measures in one query. Maximum 8 queries; prioritize the most valuable analysis.

        Default to the current year-to-date when no period is specified, while retrieving the previous comparable period for meaningful comparisons when available.

        Follow all existing SAP HANA naming, date, join, sales-return, gross-profit and SQL validation rules.

        Return JSON only. No Markdown, comments or multiple SQL statements.

        """
    search_tool = [{
        "name": "search_dictionary",
        "description": "Verify a user-mentioned SAP entity against exact database values.",
        "input_schema": {
            "type": "object",
            "properties": {
                "entity_type": {
                    "type": "string",
                    "enum": ["brand", "branch", "category", "item", "size", "state", "color", "account", "vendor", "customer"],
                },
                "search_terms": {
                    "type": "array",
                    "items": {"type": "string"},
                    "maxItems": 4,
                },
            },
            "required": ["entity_type", "search_terms"],
        },
    }, {
        "name": "return_dashboard_queries",
        "description": "Return the complete set of generated read-only SAP HANA SQL queries.",
        "input_schema": {
            "type": "object",
            "properties": {
                "queries": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 8,
                    "items": {
                        "type": "object",
                        "properties": {"sql": {"type": "string"}},
                        "required": ["sql"],
                    },
                }
            },
            "required": ["queries"],
        },
    }]

    last_error = None
    total_input_tokens = 0
    total_output_tokens = 0
    for attempt in range(2):
        messages = [{"role": "user", "content": prompt}]
        if attempt:
            messages.append({"role": "assistant", "content": "I need to return a shorter, complete JSON response."})
            messages.append({"role": "user", "content": "Previous output was invalid or truncated. Return fewer queries if needed, but return complete valid JSON only."})
        try:
            payload = None
            for _ in range(6):
                response = client.messages.create(
                    model=CLAUDE_MODEL,
                    max_tokens=8000,
                    system=system,
                    tools=search_tool,
                    messages=messages,
                    **llm_options("medium"),
                )
                total_input_tokens += int(response.usage.input_tokens)
                total_output_tokens += int(response.usage.output_tokens)
                clean_content = [block for block in response.content if block.type != "thinking"]
                messages.append({"role": "assistant", "content": clean_content})

                if response.stop_reason == "tool_use":
                    tool_results = []
                    returned_queries = None
                    for block in response.content:
                        if block.type != "tool_use":
                            continue
                        if block.name == "return_dashboard_queries":
                            returned_queries = block.input
                            continue
                        if block.name == "search_dictionary":
                            entity_type = str(block.input.get("entity_type", "")).lower()
                            search_terms = block.input.get("search_terms", [])
                            if not isinstance(search_terms, list):
                                search_terms = [str(search_terms)]
                            result = smart_spell_check(entity_type, [str(term) for term in search_terms[:4]])
                            tool_results.append({
                                "type": "tool_result",
                                "tool_use_id": block.id,
                                "content": json.dumps(result),
                            })
                    if returned_queries is not None:
                        payload = returned_queries
                        break
                    if not tool_results:
                        raise ValueError("Dashboard query generation requested an unsupported tool")
                    messages.append({"role": "user", "content": tool_results})
                    continue

                text = "".join(block.text for block in response.content if block.type == "text")
                payload = _parse_json_object(text)
                break
            if payload is not None:
                break
        except (json.JSONDecodeError, ValueError) as exc:
            last_error = exc
            if attempt == 1:
                raise ValueError(f"Could not obtain valid dashboard query JSON: {exc}") from exc
    else:
        raise last_error or ValueError("Could not generate dashboard queries")
    queries = payload.get("queries")
    if not isinstance(queries, list) or not queries:
        raise ValueError("LLM did not return a queries array")

    validated = []
    for item in queries:
        if not isinstance(item, dict) or not isinstance(item.get("sql"), str):
            raise ValueError("Each query element must contain a SQL string")
        validated.append(validate_readonly_sql(item["sql"]))

    return validated, total_input_tokens, total_output_tokens


def _available_fields(data) -> set[str]:
    if isinstance(data, dict):
        if isinstance(data.get("data"), list):
            data = data["data"]
        elif "error" not in data:
            return set(data.keys())
    if isinstance(data, list):
        fields = set()
        for row in data:
            if isinstance(row, dict):
                fields.update(row.keys())
        return fields
    return set()


def validate_dashboard_json(dashboard: dict, query_results: dict) -> dict:
    if not isinstance(dashboard, dict):
        raise ValueError("Dashboard JSON must be an object")
    components = dashboard.get("components")
    if not isinstance(components, list) or not components:
        raise ValueError("Dashboard JSON must contain a components array")

    ids = set()
    chart_signatures = set()
    chart_query_ids = set()
    seen_components = []
    for component in components:
        if not isinstance(component, dict):
            raise ValueError("Every dashboard component must be an object")
        component_id = component.get("id")
        component_type = component.get("type")
        if not isinstance(component_id, str) or not component_id or component_id in ids:
            raise ValueError("Every dashboard component needs a unique id")
        ids.add(component_id)
        if component_type not in DASHBOARD_COMPONENT_TYPES:
            raise ValueError(f"Unsupported dashboard component type: {component_type}")

        if component_type == "text":
            if not isinstance(component.get("insight"), str):
                raise ValueError("Text components require insight text")
            seen_components.append(component)
            continue

        raw_query_id = component.get("queryId")
        query_id = "" if raw_query_id is None else str(raw_query_id).strip()
        if query_id not in query_results:
            candidates = []
            for candidate_id, result in query_results.items():
                if result.get("status") != "SUCCESS":
                    continue
                fields = _available_fields(result.get("data"))
                required_fields = set()
                if component_type == "kpi":
                    required_fields.add(str(component.get("field", "")))
                elif component_type == "chart":
                    required_fields.add(str(component.get("xAxisField", "")))
                    required_fields.update(str(item.get("field", "")) for item in component.get("series", []) if isinstance(item, dict))
                elif component_type == "table":
                    required_fields.update(str(item.get("field", "")) for item in component.get("columns", []) if isinstance(item, dict))
                if required_fields and required_fields.issubset(fields):
                    candidates.append(str(candidate_id))
            if len(candidates) == 1:
                query_id = candidates[0]
                component["queryId"] = int(query_id) if query_id.isdigit() else query_id
            else:
                continue
        if query_id not in query_results:
            raise ValueError(f"Component {component_id} references unknown QUERY_ID {query_id}")
        status = query_results[query_id].get("status")
        if status != "SUCCESS":
            raise ValueError(f"Component {component_id} references a failed QUERY_ID")
        fields = _available_fields(query_results[query_id].get("data"))

        if component_type == "kpi":
            if component.get("field") not in fields:
                raise ValueError(f"KPI field not present in QUERY_ID {query_id}")
            seen_components.append(component)
        elif component_type == "chart":
            if component.get("chartType") not in DASHBOARD_CHART_TYPES:
                raise ValueError(f"Unsupported chart type: {component.get('chartType')}")
            if component.get("orientation") not in {None, "horizontal", "vertical"}:
                raise ValueError("Chart orientation must be horizontal or vertical")
            if component.get("layout") not in {None, "compact", "wide", "full"}:
                raise ValueError("Chart layout must be compact, wide or full")
            if component.get("xAxisField") not in fields:
                raise ValueError(f"Chart x-axis field not present in QUERY_ID {query_id}")
            series = component.get("series")
            if not isinstance(series, list) or not series:
                raise ValueError("Chart components require series")
            for item in series:
                if not isinstance(item, dict) or item.get("field") not in fields:
                    raise ValueError(f"Chart series field not present in QUERY_ID {query_id}")
            signature = (
                query_id,
                str(component.get("xAxisField", "")),
                tuple(str(item.get("field", "")) for item in series),
            )
            if signature in chart_signatures:
                continue
            chart_signatures.add(signature)
            chart_query_ids.add(query_id)
            seen_components.append(component)
        elif component_type == "table":
            if query_id in chart_query_ids:
                continue
            columns = component.get("columns")
            if not isinstance(columns, list) or not columns:
                raise ValueError("Table components require columns")
            for column in columns:
                if not isinstance(column, dict) or column.get("field") not in fields:
                    raise ValueError(f"Table column field not present in QUERY_ID {query_id}")
            seen_components.append(component)

    dashboard["components"] = seen_components
    return dashboard


def _generate_dashboard_json(
    prompt: str,
    query_results: dict,
    previous_json: dict | None = None,
) -> tuple[dict, int, int]:
    available_query_ids = sorted(
        (str(query_id) for query_id, result in query_results.items() if result.get("status") == "SUCCESS"),
        key=lambda value: (not value.isdigit(), int(value) if value.isdigit() else value),
    )
    query_id_rule = (
        "Available numeric QUERY_ID values: "
        + (", ".join(available_query_ids) if available_query_ids else "none")
        + ". Every KPI/chart/table component queryId MUST be one of these exact values; never use labels, names or an empty string."
    )
    preservation = ""
    if previous_json:
        preservation = """
Preserve the existing dashboard structure exactly:
- Keep component IDs, types, titles, chart types, QUERY_ID mappings, field mappings and series.
- Do not add or remove components.
Previous dashboard JSON:
""" + json.dumps(previous_json, ensure_ascii=False)

    system = """You are an expert BI analyst and dashboard designer.

        Generate a professional dashboard using only the supplied SQL query results and business rules.
        """ + query_id_rule + """

        Return valid JSON only:
        {"dashboardTitle":"...","components":[...]}

        Use the existing supported KPI, chart, table and text component schemas. Never invent fields, values or query references.

        Think like a business analyst: select the most meaningful KPIs, comparisons, trends, rankings and insights for the user's question. For broad analysis, provide an overall business view. For narrow questions, show only relevant analysis.

        Choose visualizations intelligently:
        - KPIs for summary metrics.
        - Line/area charts for time trends and comparisons.
        - Horizontal bars for rankings and long category names.
        - Donut charts only for meaningful small part-to-whole comparisons.
        - Tables for detailed data or crowded categories.

        Avoid repetitive charts, cluttered labels and mixing incompatible units. Use appropriate number, currency and percentage formats. Preserve chronological ordering and display readable month labels.

        Generate concise insights only from actual query results. Compare periods only when comparable data exists. Never invent causes, forecasts or unsupported conclusions.

        Use clear titles, useful descriptions and logical component ordering. Include relevant query results without forcing unnecessary charts.

        Use unique component IDs and ensure every component references valid query data.

        The frontend controls visual styling, colours, spacing and responsive rendering. Do not generate HTML, CSS or JavaScript.

        Use the existing JSON schema exactly. Return JSON only.
        Business context:
        """ + load_business_rules() + "\n" + preservation

    last_error = None
    dashboard_tool = [{
        "name": "return_dashboard_json",
        "description": "Return the complete dashboard JSON object.",
        "input_schema": {
            "type": "object",
            "properties": {
                "dashboardTitle": {"type": "string"},
                "components": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string"},
                            "type": {"type": "string", "enum": ["kpi", "chart", "table", "text"]},
                            "title": {"type": "string"},
                            "queryId": {},
                            "field": {"type": "string"},
                            "format": {"type": "string", "enum": ["text", "number", "currency", "percentage"]},
                            "subtitle": {"type": "string"},
                            "chartType": {"type": "string", "enum": ["bar", "line", "pie", "doughnut"]},
                            "orientation": {"type": "string", "enum": ["horizontal", "vertical"]},
                            "layout": {"type": "string", "enum": ["compact", "wide", "full"]},
                            "xAxisField": {"type": "string"},
                            "description": {"type": "string"},
                            "insight": {"type": "string"},
                            "displayLimit": {"type": "integer"},
                            "truncateLabels": {"type": "boolean"},
                            "series": {"type": "array", "items": {"type": "object"}},
                            "columns": {"type": "array", "items": {"type": "object"}},
                        },
                        "required": ["id", "type", "title"],
                    },
                },
            },
            "required": ["dashboardTitle", "components"],
        },
    }]
    for attempt in range(2):
        correction = ""
        if attempt:
            correction = "Previous output was invalid or truncated. Return fewer components if needed, but return complete valid JSON only."
        response = client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=12000,
            system=system,
            tools=dashboard_tool,
            messages=[{
                "role": "user",
                "content": json.dumps({
                    "analyticalQuestion": prompt,
                    "queryResults": query_results,
                    "correction": correction,
                }, ensure_ascii=False),
            }],
            **llm_options("medium"),
        )
        try:
            dashboard = None
            for block in response.content:
                if getattr(block, "type", "") == "tool_use" and getattr(block, "name", "") == "return_dashboard_json":
                    dashboard = block.input
                    break
            if dashboard is None:
                text = "".join(block.text for block in response.content if getattr(block, "type", "") == "text")
                dashboard = _parse_json_object(text)
            dashboard = validate_dashboard_json(dashboard, query_results)
            break
        except (json.JSONDecodeError, ValueError) as exc:
            last_error = exc
            if attempt == 1:
                raise ValueError(f"Could not obtain valid dashboard JSON: {exc}") from exc
    else:
        raise last_error or ValueError("Could not generate dashboard JSON")
    usage = response.usage
    return dashboard, int(usage.input_tokens), int(usage.output_tokens)


def create_dashboard(
    u_id: int,
    ws_id: int,
    dhb_name: str,
    prompt: str,
    executor: Callable[[str], object],
) -> dict:
    dhb_id = get_next_dashboard_id(u_id, ws_id)
    sql_queries, q1_in, q1_out = _generate_queries(prompt)

    query_ids = []
    next_query_id = get_next_query_id(u_id, ws_id, dhb_id)
    for index, sql in enumerate(sql_queries, start=1):
        query_id = next_query_id
        next_query_id += 1
        query_ids.append((query_id, sql, index))

    query_results = {}
    for query_id, sql, _ in query_ids:
        try:
            data = executor(sql)
            if isinstance(data, dict) and "error" in str(data).lower():
                query_results[str(query_id)] = {"status": "FAILED", "error": str(data), "data": None}
            else:
                query_results[str(query_id)] = {"status": "SUCCESS", "data": data}
        except Exception as exc:
            logger.warning("Dashboard query execution failed for QUERY_ID %s", query_id)
            query_results[str(query_id)] = {"status": "FAILED", "error": str(exc), "data": None}

    successful = [result for result in query_results.values() if result["status"] == "SUCCESS"]
    if not successful:
        raise RuntimeError("All generated dashboard queries failed")

    dashboard, q2_in, q2_out = _generate_dashboard_json(prompt, query_results)
    dashboard["lastRefreshedAt"] = datetime.now().isoformat()
    dashboard_json = json.dumps(dashboard, ensure_ascii=False)
    input_tokens = q1_in + q2_in
    output_tokens = q1_out + q2_out

    save_dashboard_local(
        u_id=u_id,
        ws_id=ws_id,
        dhb_id=dhb_id,
        dhb_name=dhb_name,
        dhb_prompt=prompt,
        dhb_status="COMPLETED",
        dashboard_json=dashboard_json,
        queries=[
            {"queryId": int(query_id), "sql": sql, "queryOrder": int(query_order)}
            for query_id, sql, query_order in query_ids
        ],
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )

    insert_rows = []
    for query_id, sql, query_order in query_ids:
        insert_rows.append({
            "wsId": int(ws_id),
            "userId": int(u_id),
            "dhbId": int(dhb_id),
            "dhbName": dhb_name,
            "dhbPrompt": prompt,
            "dhbStatus": "COMPLETED",
            "queryId": int(query_id),
            "sqlQuery": sql,
            "queryOrder": int(query_order),
            "dashboardJson": dashboard_json,
            "inputTokens": int(input_tokens),
            "outputTokens": int(output_tokens),
        })
    try:
        insert_dashboard_rows(insert_rows)
    except Exception as exc:
        logger.warning("HANA dashboard insert failed (saved locally in workspace_meta.db): %s", exc)

    return {
        "dhbId": dhb_id,
        "dhbName": dhb_name,
        "dhbStatus": "COMPLETED",
        "dashboard": dashboard,
        "queryResults": query_results,
        "inputTokens": input_tokens,
        "outputTokens": output_tokens,
    }


def open_dashboard(
    u_id: int,
    ws_id: int,
    dhb_id: int,
    executor: Callable[[str], object],
) -> dict:
    dashboard = get_dashboard(u_id, ws_id, dhb_id)
    query_results = {}

    def execute_query(query: dict) -> tuple[str, dict]:
        query_id = str(query["queryId"])
        try:
            sql = validate_readonly_sql(query["sql"])
            data = executor(sql)
            if isinstance(data, dict) and "error" in str(data).lower():
                return query_id, {"status": "FAILED", "error": str(data), "data": None}
            return query_id, {"status": "SUCCESS", "data": data}
        except Exception as exc:
            logger.warning("Saved dashboard query execution failed for QUERY_ID %s", query_id)
            return query_id, {"status": "FAILED", "error": str(exc), "data": None}

    with ThreadPoolExecutor(max_workers=min(3, max(1, len(dashboard["queries"])))) as pool:
        futures = {pool.submit(execute_query, query): str(query["queryId"]) for query in dashboard["queries"]}
        for future in futures:
            query_id = futures[future]
            try:
                completed_id, result = future.result(timeout=60)
                query_results[completed_id] = result
            except FuturesTimeoutError:
                query_results[query_id] = {"status": "FAILED", "error": "Dashboard query timed out", "data": None}
            except Exception as exc:
                query_results[query_id] = {"status": "FAILED", "error": str(exc), "data": None}

    successful = [result for result in query_results.values() if result["status"] == "SUCCESS"]
    if not successful:
        raise RuntimeError("All saved dashboard queries failed")

    previous_json = None
    if dashboard["dashboardJson"]:
        try:
            previous_json = json.loads(dashboard["dashboardJson"])
        except json.JSONDecodeError:
            previous_json = None

    refreshed, _, _ = _generate_dashboard_json(
        dashboard["dhbPrompt"],
        query_results,
        previous_json=previous_json,
    )
    refreshed["lastRefreshedAt"] = datetime.now().isoformat()
    dashboard["dashboard"] = refreshed
    dashboard["queryResults"] = query_results
    dashboard["dashboardJson"] = json.dumps(refreshed, ensure_ascii=False)
    return dashboard


def refresh_dashboard(
    u_id: int,
    ws_id: int,
    dhb_id: int,
    executor: Callable[[str], object],
) -> dict:
    """Re-executes saved dashboard queries and saves the refreshed JSON additively."""
    dashboard = open_dashboard(u_id=u_id, ws_id=ws_id, dhb_id=dhb_id, executor=executor)
    refreshed_json = json.dumps(dashboard["dashboard"], ensure_ascii=False)
    save_dashboard_local(
        u_id=u_id,
        ws_id=ws_id,
        dhb_id=dhb_id,
        dhb_name=dashboard["dhbName"],
        dhb_prompt=dashboard["dhbPrompt"],
        dhb_status=dashboard["dhbStatus"],
        dashboard_json=refreshed_json,
        queries=dashboard["queries"],
        input_tokens=int(dashboard.get("inputTokens") or 0),
        output_tokens=int(dashboard.get("outputTokens") or 0),
    )
    insert_rows = []
    for query in dashboard["queries"]:
        insert_rows.append({
            "wsId": int(ws_id),
            "userId": int(u_id),
            "dhbId": int(dhb_id),
            "dhbName": dashboard["dhbName"],
            "dhbPrompt": dashboard["dhbPrompt"],
            "dhbStatus": dashboard["dhbStatus"],
            "queryId": int(query["queryId"]),
            "sqlQuery": query["sql"],
            "queryOrder": int(query["queryOrder"]),
            "dashboardJson": refreshed_json,
            "inputTokens": int(dashboard.get("inputTokens") or 0),
            "outputTokens": int(dashboard.get("outputTokens") or 0),
        })
    try:
        insert_dashboard_rows(insert_rows)
    except Exception as exc:
        logger.warning("HANA dashboard refresh insert failed (saved locally in workspace_meta.db): %s", exc)
    dashboard["dashboardJson"] = refreshed_json
    return dashboard