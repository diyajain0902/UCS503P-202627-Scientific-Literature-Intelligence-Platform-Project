"""Tabular and document exports shared by the matrix, analyses and writing features.

* CSV: UTF-8 with BOM (Excel-friendly); cells that would start a spreadsheet formula are prefixed
  with an apostrophe (CSV/formula injection, OWASP).
* XLSX: openpyxl, wrapped text, frozen header, a second "About" sheet for provenance notes.
* PDF: HTML rendered by PyMuPDF's Story layout engine (no browser, no network fetches).
"""

import csv
import html
import io
from collections.abc import Sequence

import pymupdf
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value: object) -> str:
    text = "" if value is None else str(value)
    return f"'{text}" if text.startswith(_FORMULA_START) else text


def to_csv(headers: Sequence[str], rows: Sequence[Sequence[object]]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer, quoting=csv.QUOTE_MINIMAL)
    writer.writerow([safe_cell(h) for h in headers])
    for row in rows:
        writer.writerow([safe_cell(v) for v in row])
    return ("﻿" + buffer.getvalue()).encode("utf-8")


def to_xlsx(
    title: str,
    headers: Sequence[str],
    rows: Sequence[Sequence[object]],
    notes: Sequence[str] = (),
    widths: Sequence[int] | None = None,
) -> bytes:
    book = Workbook()
    sheet = book.active
    if sheet is None:
        raise RuntimeError("openpyxl created no worksheet")
    sheet.title = (title or "Sheet")[:31].translate(str.maketrans("", "", "[]:*?/\\")) or "Sheet"
    sheet.append([safe_cell(h) for h in headers])
    for cell in sheet[1]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="E8ECF3")
        cell.alignment = Alignment(wrap_text=True, vertical="top")
    for row in rows:
        sheet.append([safe_cell(v)[:32000] for v in row])
    for column in range(1, len(headers) + 1):
        width = widths[column - 1] if widths and column <= len(widths) else 32
        sheet.column_dimensions[get_column_letter(column)].width = width
    for line in sheet.iter_rows(min_row=2):
        for cell in line:
            cell.alignment = Alignment(wrap_text=True, vertical="top")
    sheet.freeze_panes = "B2"
    if notes:
        about = book.create_sheet("About")
        for note in notes:
            about.append([safe_cell(note)])
        about.column_dimensions["A"].width = 120
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


PDF_CSS = """
body { font-family: sans-serif; font-size: 9pt; color: #1b1f24; }
h1 { font-size: 15pt; margin: 0 0 4pt 0; }
h2 { font-size: 12pt; margin: 10pt 0 4pt 0; }
h3 { font-size: 10pt; margin: 8pt 0 3pt 0; }
p, li { line-height: 1.35; margin: 0 0 5pt 0; }
.muted { color: #5b6470; font-size: 8pt; }
table { border-collapse: collapse; width: 100%; }
th, td { border: 0.5pt solid #b9c0ca; padding: 3pt; vertical-align: top; text-align: left; }
th { background-color: #e8ecf3; }
"""


def html_to_pdf(body_html: str, landscape: bool = False, css: str = PDF_CSS) -> bytes:
    """Render trusted, already-escaped HTML to PDF; callers escape user or model text (``esc``)."""
    rect = pymupdf.paper_rect("a4-l" if landscape else "a4")
    m = 36  # margin, points
    where = pymupdf.Rect(rect.x0 + m, rect.y0 + m, rect.x1 - m, rect.y1 - m)
    story = pymupdf.Story(html=f"<body>{body_html}</body>", user_css=css)
    out = io.BytesIO()
    writer = pymupdf.DocumentWriter(out)
    more = True
    pages = 0
    while more:
        device = writer.begin_page(rect)
        more, _ = story.place(where)
        story.draw(device)
        writer.end_page()
        pages += 1
        if pages > 500:
            break
    writer.close()
    return out.getvalue()


def esc(value: object) -> str:
    return html.escape("" if value is None else str(value))
