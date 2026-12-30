"""Chart generation for SAP B1 chatbot summaries.

Public functions and payload keys are kept compatible with previous versions.
"""

import json
import math
import re

import pandas as pd
import plotly.express as px


# ---------------------------------------------------------------------------
# 1. Intent keywords
# ---------------------------------------------------------------------------
TREND_KEYWORDS = re.compile(
    r"\b(trend|trends|over time|timeline|progression|trajectory|history|historical|"
    r"daily|day[\s-]?wise|day by day|weekly|week[\s-]?wise|monthly|month[\s-]?wise|"
    r"month by month|quarterly|quarter[\s-]?wise|yearly|annual|annually|year[\s-]?wise|"
    r"year by year|last\s+\d+\s+(day|days|week|weeks|month|months|year|years)|"
    r"last\s+(two|three|four|five|six|seven|ten)\s+(days|weeks|months|years)|"
    r"previous\s+(day|days|week|weeks|month|months|year|years)|"
    r"past\s+\d+\s+(day|days|week|weeks|month|months|year|years)|yoy|mom|wow)\b",
    re.IGNORECASE,
)
COMPARE_KEYWORDS = re.compile(
    r"\b(compare|comparison|vs\.?|versus|against|difference|variance|"
    r"profit|loss|margin|growth|target|actual|budget|performance|before and after)\b",
    re.IGNORECASE,
)
SHARE_KEYWORDS = re.compile(
    r"\b(share|distribution|mix|split|contribution|composition|proportion|pie)\b",
    re.IGNORECASE,
)
BREAKDOWN_KEYWORDS = re.compile(
    r"\b(by\s+(brand|category|customer|client|item|product|vendor|supplier|"
    r"region|state|city|branch|warehouse|salesperson|employee|department|group)|"
    r"top|bottom|highest|lowest|best|worst|leading|rank|ranking|breakdown|wise)\b",
    re.IGNORECASE,
)
EXPLICIT_CHART_KEYWORDS = re.compile(
    r"\b(chart|graph|plot|visual|visualize|visualise|diagram|bar|line|pie|area)\b",
    re.IGNORECASE,
)
LOOKUP_ONLY_KEYWORDS = re.compile(
    r"\b(address|gstin|gst\s*no|pan\s*no|barcode|email|contact\s*details|"
    r"phone\s*number|mobile\s*number)\b",
    re.IGNORECASE,
)
TOP_N_RE = re.compile(r"\b(?:top|bottom)\s+(\d{1,2})\b", re.IGNORECASE)


# ---------------------------------------------------------------------------
# 2. Column classification
# ---------------------------------------------------------------------------
NON_METRIC_COL_RE = re.compile(
    r"\b(id|code|no|num|docnum|docentry|mobile|phone|contact|pin|zip|pincode|"
    r"gst|pan|hsn|sac|sr|sno|sl|date|year|month)\b",
    re.IGNORECASE,
)
PCT_COL_RE = re.compile(r"(%|share|percent|pct|ratio|margin|growth)", re.IGNORECASE)
COUNT_COL_RE = re.compile(
    r"\b(qty|quantity|count|units|pcs|nos|orders|invoices|customers|items|"
    r"stock|days|employees)\b",
    re.IGNORECASE,
)
DATE_COL_RE = re.compile(r"\b(date|day|week|month|quarter|year|period|time)\b", re.IGNORECASE)


def _parse_number(value):
    """Parse common formatted numbers, including Indian currency notation."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, (int, float)):
        return float(value)

    text = str(value).strip()
    if not text or text.lower() in {"-", "—", "n/a", "na", "null", "none"}:
        return None

    is_negative = text.startswith("-") or (text.startswith("(") and text.endswith(")"))

    # Prefer the expanded value when summaries show both e.g. ₹12.5 L (₹12,50,000).
    bracket_match = re.search(r"\(([^)]+)\)", text)
    token = bracket_match.group(1) if bracket_match and not text.startswith("(") else text
    token = token.strip().lower().replace("inr", "").replace("rs.", "").replace("rs", "")
    token = re.sub(r"[₹$,%\s,()]", "", token)

    multiplier = 1.0
    suffixes = (
        ("crores", 1e7), ("crore", 1e7), ("cr", 1e7),
        ("lakhs", 1e5), ("lakh", 1e5), ("lac", 1e5), ("l", 1e5),
        ("million", 1e6), ("mn", 1e6), ("m", 1e6), ("thousand", 1e3), ("k", 1e3),
    )
    for suffix, factor in suffixes:
        if token.endswith(suffix):
            multiplier = factor
            token = token[: -len(suffix)]
            break

    try:
        number = float(token) * multiplier
        return round(-abs(number) if is_negative else number, 2)
    except (TypeError, ValueError):
        return None


def _short_label(label: str, max_len: int = 26) -> str:
    value = str(label).strip()
    return value if len(value) <= max_len else value[: max_len - 3].rstrip() + "..."


def _classify_numeric_columns(df: pd.DataFrame):
    """Return up to two numeric metrics from one consistent unit family."""
    currency_cols, count_cols, pct_cols = [], [], []

    for col in df.columns[1:]:
        parsed = df[col].map(_parse_number)
        valid_count = int(parsed.notna().sum())
        if len(parsed) and parsed.notna().mean() >= 0.8 and valid_count >= 2:
            name = str(col)
            # Check count and percentage hints before NON_METRIC_COL_RE so
            # columns like "No. of Invoices" are not dropped by "\bno\b".
            if PCT_COL_RE.search(name):
                df[col] = parsed
                pct_cols.append(col)
            elif COUNT_COL_RE.search(name):
                df[col] = parsed
                count_cols.append(col)
            elif not NON_METRIC_COL_RE.search(name):
                df[col] = parsed
                currency_cols.append(col)

    if currency_cols:
        return currency_cols[:2], "currency"
    if count_cols:
        return count_cols[:2], "count"
    if pct_cols:
        return pct_cols[:2], "percent"
    return [], None


def _find_grouping_column(df: pd.DataFrame, x_col: str, y_cols: list[str]) -> str | None:
    """Finds an optional secondary text dimension (e.g., Branch alongside Brand)."""
    y_set = set(y_cols)
    for col in df.columns[1:]:
        if col == x_col or col in y_set:
            continue
        col_str = str(col)
        if NON_METRIC_COL_RE.search(col_str) or DATE_COL_RE.search(col_str):
            continue
        unique_count = df[col].astype(str).str.strip().nunique()
        if 2 <= unique_count <= 6:
            return col
    return None


def _parse_dates(series: pd.Series) -> pd.Series:
    """Parse dates without treating ordinary numeric IDs as dates."""
    return pd.to_datetime(series.astype(str).str.strip(), errors="coerce", format="mixed")


def _is_date_column(series: pd.Series, column_name: str) -> tuple[bool, pd.Series]:
    parsed = _parse_dates(series)
    if not len(series):
        return False, parsed
    valid_ratio = parsed.notna().mean()
    name_suggests_date = bool(DATE_COL_RE.search(str(column_name)))
    values_look_like_dates = series.astype(str).str.contains(
        r"[-/]|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\b",
        case=False,
        regex=True,
    ).mean() >= 0.8
    return valid_ratio >= 0.8 and (name_suggests_date or values_look_like_dates), parsed


# ---------------------------------------------------------------------------
# 3. Chart selection and data preparation
# ---------------------------------------------------------------------------
def _detect_chart_intent(
    user_prompt: str,
    df: pd.DataFrame,
    x_col: str,
    y_cols: list[str],
    metric_unit: str,
    color_col: str | None = None,
    multi_table: bool = False,
):
    prompt = (user_prompt or "").strip()
    row_count = len(df)
    avg_label_len = df[x_col].astype(str).str.len().mean() if row_count else 0
    is_time_series, _ = _is_date_column(df[x_col], x_col)

    headers_text = f"{x_col} {color_col or ''} {' '.join(map(str, y_cols))}"
    has_trend = is_time_series or (
        bool(TREND_KEYWORDS.search(prompt)) and (not multi_table or bool(DATE_COL_RE.search(headers_text)))
    )
    has_compare = bool(COMPARE_KEYWORDS.search(prompt))
    has_share = bool(SHARE_KEYWORDS.search(prompt)) and (
        not multi_table or bool(SHARE_KEYWORDS.search(headers_text))
    )
    has_breakdown = bool(BREAKDOWN_KEYWORDS.search(prompt))

    metric_label = " vs ".join(map(str, y_cols))
    chart_title = f"{metric_label} by {x_col}" + (f" & {color_col}" if color_col else "")

    if has_trend:
        chart_type = "area" if (re.search(r"\barea\b", prompt, re.IGNORECASE) and not color_col) else "line"
        return chart_type, ["line", "area", "bar", "table"], f"{metric_label} Trend ({x_col})"

    if color_col:
        return "grouped_bar", ["grouped_bar", "bar", "line", "table"], chart_title

    if has_share and row_count <= 6 and len(y_cols) == 1 and (df[y_cols[0]].dropna() >= 0).all():
        return "pie", ["pie", "hbar", "bar", "table"], f"{metric_label} Share by {x_col}"

    if has_compare and len(y_cols) >= 2:
        return "grouped_bar", ["grouped_bar", "bar", "line", "table"], f"{metric_label} Comparison"

    use_horizontal = (avg_label_len > 11 or row_count > 6) and len(y_cols) == 1
    if has_breakdown or has_compare or row_count >= 3:
        if use_horizontal:
            return "hbar", ["hbar", "bar", "line", "table"], chart_title
        return "bar", ["bar", "hbar", "line", "table"], chart_title

    return ("hbar" if use_horizontal else "bar"), ["bar", "hbar", "table"], chart_title


def _prepare_plot_data(
    df: pd.DataFrame,
    x_col: str,
    y_cols: list[str],
    user_prompt: str,
    color_col: str | None = None,
    max_points: int = 12,
) -> pd.DataFrame:
    """Sort trends chronologically and apply explicit top/bottom N requests."""
    cols_to_keep = [x_col] + ([color_col] if color_col else []) + y_cols
    plot_df = df[cols_to_keep].copy()
    prompt = user_prompt or ""
    is_date, parsed_dates = _is_date_column(plot_df[x_col], x_col)

    if is_date:
        plot_df = plot_df.assign(_sort_date=parsed_dates)
        plot_df = plot_df.sort_values("_sort_date", kind="stable").drop(columns="_sort_date")
    elif not color_col:
        match = TOP_N_RE.search(prompt)
        if match and y_cols:
            requested_n = max(1, min(int(match.group(1)), 100))
            descending = not re.search(r"\bbottom\b", prompt, re.IGNORECASE)
            plot_df = plot_df.sort_values(
                y_cols[0], ascending=not descending, na_position="last", kind="stable"
            ).head(requested_n)
        elif re.search(r"\b(bottom|lowest|worst)\b", prompt, re.IGNORECASE) and y_cols:
            plot_df = plot_df.sort_values(y_cols[0], ascending=True, na_position="last", kind="stable")
        elif re.search(r"\b(top|highest|best|leading)\b", prompt, re.IGNORECASE) and y_cols:
            plot_df = plot_df.sort_values(y_cols[0], ascending=False, na_position="last", kind="stable")

    if color_col:
        top_x = (
            plot_df.groupby(x_col, sort=False)[y_cols[0]]
            .sum()
            .nlargest(8)
            .index
        )
        plot_df = plot_df[plot_df[x_col].isin(top_x)]
    elif len(plot_df) > max_points and not is_date:
        plot_df = plot_df.head(max_points)
    elif len(plot_df) > 100:
        plot_df = plot_df.head(100)

    return plot_df.reset_index(drop=True)


# ---------------------------------------------------------------------------
# 4. Plotly rendering
# ---------------------------------------------------------------------------
def build_plotly_figure(
    df: pd.DataFrame,
    chart_type: str,
    x_col: str,
    y_cols: list[str],
    metric_unit: str = "currency",
    title: str = "",
    color_col: str | None = None,
):
    """Build a Plotly figure and return its JSON-compatible dictionary."""
    if df.empty or not y_cols or x_col not in df.columns:
        return None

    plot_df = df.copy()
    plot_df["_full_label"] = plot_df[x_col].astype(str)
    plot_df["_display_label"] = plot_df[x_col].map(lambda value: _short_label(value, 26))
    row_count = len(plot_df)
    show_legend = len(y_cols) > 1 or bool(color_col)

    if metric_unit == "currency":
        tick_prefix, tick_suffix, tick_fmt = "₹", "", ",.0f"
    elif metric_unit == "percent":
        tick_prefix, tick_suffix, tick_fmt = "", "%", ",.1f"
    else:
        tick_prefix, tick_suffix, tick_fmt = "", "", ",.0f"

    hover = {"_full_label": True, "_display_label": False}
    if color_col:
        hover[color_col] = True

    if chart_type == "line":
        fig = px.line(
            plot_df,
            x="_display_label",
            y=y_cols[0] if color_col else y_cols,
            color=color_col,
            markers=True,
            title=title,
            hover_data=hover,
            custom_data=["_full_label"],
        )
        fig.update_traces(line={"width": 3}, marker={"size": 8})
    elif chart_type == "area":
        fig = px.area(
            plot_df,
            x="_display_label",
            y=y_cols[0] if color_col else y_cols,
            color=color_col,
            title=title,
            hover_data=hover,
            custom_data=["_full_label"],
        )
    elif chart_type == "pie":
        pie_df = plot_df.dropna(subset=[y_cols[0]])
        pie_df = pie_df[pie_df[y_cols[0]] >= 0]
        if pie_df.empty or pie_df[y_cols[0]].sum() <= 0:
            return None
        fig = px.pie(
            pie_df,
            names="_display_label",
            values=y_cols[0],
            hole=0.42,
            title=title,
            hover_data={"_full_label": True},
        )
        fig.update_traces(textposition="inside", textinfo="percent", insidetextorientation="horizontal")
    elif chart_type == "hbar":
        fig = px.bar(
            plot_df,
            x=y_cols[0],
            y="_display_label",
            color=color_col,
            barmode="group" if color_col else "relative",
            orientation="h",
            title=title,
            hover_data=hover,
            custom_data=["_full_label"],
        )
        fig.update_yaxes(autorange="reversed", title_text="", automargin=True)
        fig.update_xaxes(
            title_text=str(y_cols[0]),
            tickprefix=tick_prefix,
            ticksuffix=tick_suffix,
            tickformat=tick_fmt,
            automargin=True,
        )
    else:  # bar and grouped_bar
        fig = px.bar(
            plot_df,
            x="_display_label",
            y=y_cols[0] if color_col else y_cols,
            color=color_col,
            barmode="group",
            title=title,
            hover_data=hover,
            custom_data=["_full_label"],
        )

    if chart_type in ("bar", "grouped_bar", "line", "area"):
        max_label_length = int(plot_df["_display_label"].str.len().max() or 0)
        angle = -35 if (max_label_length > 8 or plot_df["_display_label"].nunique() > 5) else 0
        fig.update_xaxes(title_text="", tickangle=angle, automargin=True)
        fig.update_yaxes(
            title_text=str(y_cols[0]) if (len(y_cols) == 1 or color_col) else "",
            tickprefix=tick_prefix,
            ticksuffix=tick_suffix,
            tickformat=tick_fmt,
            automargin=True,
        )

    dynamic_height = max(350, min(700, row_count * 38 + 130)) if chart_type == "hbar" else 420
    fig.update_layout(
        height=dynamic_height,
        showlegend=show_legend or chart_type == "pie",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        uniformtext_minsize=10,
        uniformtext_mode="hide",
        hovermode="closest" if chart_type in ("pie", "hbar") or color_col else "x unified",
        title={"x": 0.0, "xanchor": "left", "font": {"size": 16}},
        legend={
            "orientation": "h",
            "yanchor": "bottom",
            "y": 1.02,
            "xanchor": "right",
            "x": 1.0,
            "title_text": str(color_col) if color_col else "",
        },
        margin={"l": 25, "r": 25, "t": 70, "b": 45},
    )
    return _to_plain_plotly(fig.to_plotly_json())


def _to_plain_plotly(obj):
    """Recursively converts Plotly/NumPy/Pandas objects to plain JSON lists without bdata."""
    if obj is None or isinstance(obj, (bool, str, int)):
        return obj
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else obj
    if isinstance(obj, dict):
        return {str(k): _to_plain_plotly(v) for k, v in obj.items() if k != "template"}
    if isinstance(obj, (list, tuple)):
        return [_to_plain_plotly(item) for item in obj]
    if hasattr(obj, "tolist"):
        return _to_plain_plotly(obj.tolist())
    if hasattr(obj, "item"):
        try:
            return _to_plain_plotly(obj.item())
        except Exception:
            return str(obj)


# ---------------------------------------------------------------------------
# 5. Markdown table extraction and public entry points
    return str(obj)


# ---------------------------------------------------------------------------
# 5. Markdown table extraction and public entry points
# ---------------------------------------------------------------------------
def _is_separator_row(line: str) -> bool:
    cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
    return bool(cells) and all(re.fullmatch(r":?-{3,}:?", cell or "") for cell in cells)


def _extract_all_markdown_tables(summary_text: str) -> list[list[str]]:
    """Splits a response into separate contiguous Markdown tables."""
    tables: list[list[str]] = []
    current_table: list[str] = []

    for raw_line in (summary_text or "").splitlines():
        line = raw_line.strip()
        if line.startswith("|") and line.endswith("|"):
            current_table.append(line)
        elif current_table:
            tables.append(current_table)
            current_table = []

    if current_table:
        tables.append(current_table)

    return tables


def _build_single_chart(table_lines: list[str], prompt: str, multi_table: bool = False):
    """Builds one chart payload from a single contiguous Markdown table."""
    if len(table_lines) < 4:
        return None

    headers = [cell.strip() for cell in table_lines[0].strip("|").split("|")]
    data_rows = []
    for line in table_lines[1:]:
        if _is_separator_row(line):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) == len(headers) and cells != headers:
            data_rows.append(cells)

    if len(data_rows) < 2 or not headers:
        return None

    df = pd.DataFrame(data_rows, columns=headers)
    y_cols, metric_unit = _classify_numeric_columns(df)
    if not y_cols:
        return None

    x_col = df.columns[0]
    color_col = _find_grouping_column(df, x_col, y_cols)
    active_y_cols = [y_cols[0]] if color_col else y_cols

    full_cols = [x_col] + ([color_col] if color_col else []) + active_y_cols
    full_df = df[full_cols].copy()

    chart_type, allowed, title = _detect_chart_intent(
        prompt, full_df, x_col, active_y_cols, metric_unit, color_col=color_col, multi_table=multi_table
    )
    plot_df = _prepare_plot_data(full_df, x_col, active_y_cols, prompt, color_col=color_col)
    plotly_fig = build_plotly_figure(
        plot_df, chart_type, x_col, active_y_cols, metric_unit, title, color_col=color_col
    )
    if plotly_fig is None:
        return None

    return {
        "default_type": chart_type,
        "allowed_types": allowed,
        "x_key": x_col,
        "y_keys": active_y_cols,
        "color_key": color_col,
        "metric_unit": metric_unit,
        "total_rows": len(df),
        "data": plot_df.to_dict(orient="records"),
        "full_data": full_df.to_dict(orient="records"),
        "plotly_fig": plotly_fig,
    }


def build_charts_from_summary(summary_text: str, user_prompt: str = "", max_charts: int = 3) -> list[dict]:
    """Extracts all Markdown tables in the summary and returns one chart per table."""
    prompt = (user_prompt or "").strip()
    if prompt and LOOKUP_ONLY_KEYWORDS.search(prompt) and not EXPLICIT_CHART_KEYWORDS.search(prompt):
        return []

    all_tables = _extract_all_markdown_tables(summary_text)
    multi_table = len(all_tables) > 1

    charts = []
    for table_lines in all_tables:
        chart_payload = _build_single_chart(table_lines, prompt, multi_table=multi_table)
        if chart_payload:
            charts.append(chart_payload)
        if len(charts) >= max_charts:
            break

    return charts


def build_chart_from_summary(summary_text: str, user_prompt: str = ""):
    """Backwards-compatible single-chart helper."""
    charts = build_charts_from_summary(summary_text, user_prompt=user_prompt, max_charts=1)
    return charts[0] if charts else None


def build_visual_from_summary(summary_text: str, user_prompt: str = ""):
    """Main entry point: returns all extracted charts (1 for single questions, 2+ for combined questions)."""
    charts = build_charts_from_summary(summary_text, user_prompt=user_prompt)
    if not charts:
        return None

    return {
        "visual_type": "chart",
        "charts": charts,
        "chart": charts[0],
        "plotly_fig": charts[0]["plotly_fig"],
    }