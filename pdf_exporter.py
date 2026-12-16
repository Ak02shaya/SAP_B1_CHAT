import html
import io
import logging
import os
import re
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont, TTFError
from reportlab.platypus import (
    Paragraph,
    Preformatted,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

logger = logging.getLogger(__name__)
router = APIRouter()

TABLE_HEADER = colors.HexColor("#1F4E78")
TABLE_ROW_ALT = colors.HexColor("#F2F6FA")
TEXT_COLOR = colors.HexColor("#243447")
_FONT_NAMES = None


class ExportPDFRequest(BaseModel):
    content: str
    filename: str | None = None


def _font_names() -> tuple[str, str]:
    global _FONT_NAMES
    if _FONT_NAMES is not None:
        return _FONT_NAMES

    candidates = [
        os.getenv("PDF_FONT_PATH"),
        r"C:\Windows\Fonts\Nirmala.ttf",
        r"C:\Windows\Fonts\NirmalaUI.ttf",
        r"C:\Windows\Fonts\arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for candidate in candidates:
        if not candidate or not Path(candidate).is_file():
            continue
        try:
            pdfmetrics.registerFont(TTFont("SAPReport", candidate))
            pdfmetrics.registerFontFamily(
                "SAPReport",
                normal="SAPReport",
                bold="SAPReport",
                italic="SAPReport",
                boldItalic="SAPReport",
            )
            _FONT_NAMES = ("SAPReport", "SAPReport")
            return _FONT_NAMES
        except (OSError, TTFError, ValueError):
            logger.warning("Could not register PDF font at %s", candidate)

    _FONT_NAMES = ("Helvetica", "Helvetica-Bold")
    return _FONT_NAMES


def _inline_markup(text: str) -> str:
    safe_text = html.escape(text, quote=False)
    safe_text = re.sub(r"\[([^\]]+)\]\((https?://[^)]+)\)", r"\1 (\2)", safe_text)
    safe_text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", safe_text)
    safe_text = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<i>\1</i>", safe_text)
    safe_text = re.sub(r"`([^`]+)`", r'<font name="Courier">\1</font>', safe_text)
    return safe_text


def _table_cells(line: str) -> list[str]:
    value = line.strip()
    if value.startswith("|"):
        value = value[1:]
    if value.endswith("|"):
        value = value[:-1]
    return [cell.strip() for cell in value.split("|")]


def _is_table_separator(line: str) -> bool:
    cells = _table_cells(line)
    return bool(cells) and all(
        re.fullmatch(r":?-{3,}:?", cell.replace(" ", "")) is not None
        for cell in cells
    )


def _report_styles():
    regular_font, bold_font = _font_names()
    styles = getSampleStyleSheet()
    styles.add(ParagraphStyle(
        name="ReportTitle",
        parent=styles["Title"],
        fontName=bold_font,
        fontSize=20,
        leading=25,
        textColor=TABLE_HEADER,
        alignment=TA_CENTER,
        spaceAfter=14,
    ))
    styles.add(ParagraphStyle(
        name="ReportHeading1",
        parent=styles["Heading1"],
        fontName=bold_font,
        fontSize=16,
        leading=20,
        textColor=TABLE_HEADER,
        spaceBefore=12,
        spaceAfter=7,
    ))
    styles.add(ParagraphStyle(
        name="ReportHeading2",
        parent=styles["Heading2"],
        fontName=bold_font,
        fontSize=13,
        leading=17,
        textColor=TABLE_HEADER,
        spaceBefore=10,
        spaceAfter=5,
    ))
    styles.add(ParagraphStyle(
        name="ReportHeading3",
        parent=styles["Heading3"],
        fontName=bold_font,
        fontSize=11,
        leading=14,
        textColor=TEXT_COLOR,
        spaceBefore=8,
        spaceAfter=4,
    ))
    styles.add(ParagraphStyle(
        name="ReportBody",
        parent=styles["BodyText"],
        fontName=regular_font,
        fontSize=9.5,
        leading=14,
        textColor=TEXT_COLOR,
        spaceAfter=7,
    ))
    styles.add(ParagraphStyle(
        name="ReportBullet",
        parent=styles["ReportBody"],
        leftIndent=14,
        firstLineIndent=-9,
        spaceAfter=4,
    ))
    styles.add(ParagraphStyle(
        name="ReportTableHeader",
        parent=styles["ReportBody"],
        fontName=bold_font,
        textColor=colors.white,
        fontSize=8,
        leading=10,
        spaceAfter=0,
    ))
    styles.add(ParagraphStyle(
        name="ReportTableCell",
        parent=styles["ReportBody"],
        fontSize=8,
        leading=10,
        spaceAfter=0,
    ))
    styles.add(ParagraphStyle(
        name="ReportCode",
        parent=styles["Code"],
        fontName="Courier",
        fontSize=8,
        leading=10,
        backColor=TABLE_ROW_ALT,
        borderPadding=6,
        spaceAfter=8,
    ))
    styles.add(ParagraphStyle(
        name="ReportQuote",
        parent=styles["ReportBody"],
        leftIndent=12,
        borderColor=TABLE_HEADER,
        borderWidth=1,
        borderPadding=6,
        textColor=TEXT_COLOR,
    ))
    return styles


def _markdown_story(content: str, available_width: float) -> list:
    styles = _report_styles()
    story = []
    paragraph_lines = []

    def flush_paragraph():
        if paragraph_lines:
            paragraph = " ".join(line.strip() for line in paragraph_lines)
            story.append(Paragraph(_inline_markup(paragraph), styles["ReportBody"]))
            paragraph_lines.clear()

    lines = content.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index].strip()
        if not line:
            flush_paragraph()
            index += 1
            continue

        heading = re.match(r"^(#{1,3})\s+(.+)$", line)
        if heading:
            flush_paragraph()
            level = len(heading.group(1))
            style = styles[f"ReportHeading{level}"]
            story.append(Paragraph(_inline_markup(heading.group(2)), style))
            index += 1
            continue

        if line.startswith("```"):
            flush_paragraph()
            code_lines = []
            index += 1
            while index < len(lines) and not lines[index].strip().startswith("```"):
                code_lines.append(lines[index])
                index += 1
            story.append(Preformatted(
                html.escape("\n".join(code_lines)),
                styles["ReportCode"],
                maxLineLength=100,
            ))
            index += 1
            continue

        if line.startswith("|") and index + 1 < len(lines) and _is_table_separator(lines[index + 1]):
            flush_paragraph()
            header = _table_cells(line)
            index += 2
            body = []
            while index < len(lines) and lines[index].strip().startswith("|"):
                body.append(_table_cells(lines[index].strip()))
                index += 1

            column_count = len(header)
            if column_count:
                table_data = [[
                    Paragraph(_inline_markup(cell), styles["ReportTableHeader"])
                    for cell in header
                ]]
                for row in body:
                    row = (row + [""] * column_count)[:column_count]
                    table_data.append([
                        Paragraph(_inline_markup(cell), styles["ReportTableCell"])
                        for cell in row
                    ])
                column_width = available_width / column_count
                table = Table(
                    table_data,
                    colWidths=[column_width] * column_count,
                    repeatRows=1,
                    splitByRow=1,
                    hAlign="LEFT",
                )
                table.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (-1, 0), TABLE_HEADER),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, TABLE_ROW_ALT]),
                    ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#C9D4DF")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 5),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ]))
                story.extend([table, Spacer(1, 8)])
            continue

        if re.fullmatch(r"[-*_]{3,}", line):
            flush_paragraph()
            story.append(Spacer(1, 5))
            index += 1
            continue

        bullet = re.match(r"^[-*+]\s+(.+)$", line)
        numbered = re.match(r"^(\d+[.)])\s+(.+)$", line)
        if bullet or numbered:
            flush_paragraph()
            text = bullet.group(1) if bullet else numbered.group(2)
            marker = "•" if bullet else numbered.group(1)
            story.append(Paragraph(
                _inline_markup(text),
                styles["ReportBullet"],
                bulletText=marker,
            ))
            index += 1
            continue

        if line.startswith(">"):
            flush_paragraph()
            story.append(Paragraph(
                _inline_markup(line.lstrip("> ").strip()),
                styles["ReportQuote"],
            ))
            index += 1
            continue

        paragraph_lines.append(line)
        index += 1

    flush_paragraph()
    return story


def _draw_page_number(canvas, document):
    canvas.saveState()
    canvas.setFont("Helvetica", 8)
    canvas.setFillColor(colors.HexColor("#64748B"))
    canvas.drawString(18 * mm, 11 * mm, "SAP Business One Report")
    canvas.drawRightString(A4[0] - 18 * mm, 11 * mm, f"Page {document.page}")
    canvas.restoreState()


def build_pdf_bytes(content: str) -> io.BytesIO:
    if not content or not content.strip():
        raise HTTPException(status_code=400, detail="PDF content is required.")

    output = io.BytesIO()
    document = SimpleDocTemplate(
        output,
        pagesize=A4,
        leftMargin=18 * mm,
        rightMargin=18 * mm,
        topMargin=18 * mm,
        bottomMargin=20 * mm,
        title="SAP Business One Report",
        author="SAP Business One Copilot",
    )
    story = _markdown_story(content.strip(), document.width)
    document.build(story, onFirstPage=_draw_page_number, onLaterPages=_draw_page_number)
    output.seek(0)
    return output


def _safe_filename(filename: str | None) -> str:
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", (filename or "").strip())
    safe_name = safe_name.strip("._-")
    if not safe_name:
        safe_name = f"Chat_Bot_Report_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    if not safe_name.lower().endswith(".pdf"):
        safe_name += ".pdf"
    return safe_name


@router.post("/api/v1/export_pdf")
def export_pdf(request: ExportPDFRequest):
    try:
        pdf_buffer = build_pdf_bytes(request.content)
        filename = _safe_filename(request.filename)
        return StreamingResponse(
            pdf_buffer,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("PDF export failed")
        raise HTTPException(status_code=500, detail="PDF report generation failed") from exc
