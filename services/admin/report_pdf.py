"""The click report as a PDF (Phase 21; PRD FR-RP2 "renders the PDF (charts + tables)"), drawn with reportlab.

    page 1   "Click report", what it covers, four numbers (clicks, unique visitors, links clicked, busiest day),
             then a bar chart of clicks per day (per week when it covers more than 9 weeks)
    then     the top links, and where the clicks came from: sources, devices and countries, each with a bar
    footer   on every page: the company, who it was made for and when, the page number

services/admin/reports.py reads the numbers (as the person who asked, so only what they may see) and hands them over
in a ClickSummary; this file only draws. render() is plain, slow-ish Python: the worker runs it in a thread so
it doesn't hold up the other consumers.

Text: the PDF uses Helvetica, which every PDF reader has built in, so no font file ships with Snip. It has the
Latin letters (é, ü, ñ …) but not Hindi, ₹ or emoji: those show as "?" here. The CSV keeps every letter.
Names people typed (link titles, workspaces) are drawn as plain text, never read as markup.
"""

import io
import math
from dataclasses import dataclass, field
from datetime import date, timedelta
from xml.sax.saxutils import escape

from reportlab.graphics.charts.barcharts import VerticalBarChart
from reportlab.graphics.shapes import Drawing, Rect
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

PAGE_WIDTH, PAGE_HEIGHT = A4
MARGIN = 18 * mm
WIDTH = PAGE_WIDTH - 2 * MARGIN  # what's between the margins
WEEKLY_AFTER_DAYS = 63  # more days than this: one bar per week, or the bars get too thin to read

INK = colors.HexColor("#111827")  # text
MUTED = colors.HexColor("#6B7280")  # labels, notes, axes
LINE = colors.HexColor("#E5E7EB")  # grid lines, table rules, empty bars
BRAND = colors.HexColor("#4F46E5")  # Snip's indigo: the bars
TINT = colors.HexColor("#EEF2FF")  # behind the four numbers
STRIPE = colors.HexColor("#F9FAFB")  # every other table row

H1 = ParagraphStyle("h1", fontName="Helvetica-Bold", fontSize=20, leading=24, textColor=INK)
SUB = ParagraphStyle("sub", fontName="Helvetica", fontSize=10, leading=14, textColor=MUTED)
H2 = ParagraphStyle("h2", fontName="Helvetica-Bold", fontSize=12, leading=16, textColor=INK, spaceBefore=4, spaceAfter=6)
BIG = ParagraphStyle("big", fontName="Helvetica-Bold", fontSize=18, leading=22, textColor=INK)
LABEL = ParagraphStyle("label", fontName="Helvetica", fontSize=8, leading=10, textColor=MUTED)
NOTE = ParagraphStyle("note", fontName="Helvetica", fontSize=8, leading=11, textColor=MUTED)
CELL = 8.5  # table text size


@dataclass
class ClickSummary:
    """Everything the PDF shows, already counted."""

    scope: str  # "Diwali Campaign 2026" or "All your workspaces"
    days: str  # "1–18 Dec 2026"
    time_zone: str  # the days are counted where the person is, e.g. Asia/Kolkata
    company: str
    made_for: str  # the person who asked
    made_at: str  # "22 Dec 2026, 10:30"
    clicks: int  # people only
    visitors: int
    bots: int  # link previews (WhatsApp, Slack …): not in the counts
    links_total: int  # links the report covers
    links_clicked: int
    per_day: list[tuple[date, int]] = field(default_factory=list)  # every day, 0 for quiet ones
    top_links: list[tuple[str, str, str, int, int]] = field(default_factory=list)  # short link (drawn without http://), title, workspace, clicks, visitors
    sources: list[tuple[str, int]] = field(default_factory=list)
    devices: list[tuple[str, int]] = field(default_factory=list)
    countries: list[tuple[str, int]] = field(default_factory=list)


def pdf_text(text: str | None) -> str:
    """What Helvetica can draw: Hindi, ₹ and emoji become "?" (the PDF says so in its docstring above)."""
    return (text or "").encode("cp1252", errors="replace").decode("cp1252")


def _p(text: str, style: ParagraphStyle) -> Paragraph:
    """A paragraph of plain text: escaped, so a title like "<b>" is printed, not obeyed."""
    return Paragraph(escape(pdf_text(text)), style)


def _fit(text: str | None, width: float, font: str = "Helvetica", size: float = CELL) -> str:
    """The text, cut with "…" so it fits in `width` points."""
    text = pdf_text(text)
    if stringWidth(text, font, size) <= width:
        return text
    while text and stringWidth(text + "…", font, size) > width:
        text = text[:-1]
    return text.rstrip() + "…"


def _day(day: date) -> str:
    return f"{day.day} {day:%b}"


# ---------- the parts of the page ----------


def _numbers(s: ClickSummary) -> Table:
    busiest = max(s.per_day, key=lambda point: point[1], default=None)
    tiles = [
        (f"{s.clicks:,}", "clicks by people"),
        (f"{s.visitors:,}", "unique visitors"),
        (f"{s.links_clicked:,} of {s.links_total:,}", "links clicked"),
        (f"{_day(busiest[0])}" if busiest and busiest[1] else "—",
         f"busiest day ({busiest[1]:,} clicks)" if busiest and busiest[1] else "busiest day"),
    ]
    table = Table([[[_p(big, BIG), _p(label, LABEL)] for big, label in tiles]], colWidths=[WIDTH / 4] * 4)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), TINT),
        ("LINEAFTER", (0, 0), (-2, -1), 3, colors.white),  # a white gap between the tiles
        ("TOPPADDING", (0, 0), (-1, -1), 8), ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ("LEFTPADDING", (0, 0), (-1, -1), 10), ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    return table


def _nice_step(top: int) -> int:
    """A round step for the axis (1, 2, 5, 10, 20, 50 …) that gives about 4 grid lines up to `top`."""
    raw = max(top, 1) / 4
    magnitude = 10 ** math.floor(math.log10(raw))
    step = next(m * magnitude for m in (1, 2, 5, 10) if raw <= m * magnitude)
    return max(1, int(step))


def points_to_draw(per_day: list[tuple[date, int]]) -> tuple[str, list[tuple[date, int]]]:
    """Per day, or per week (weeks start on Monday) when there are too many days for one bar each. A week is
    named by its first day in the report: a report from Thursday 1 Jan starts with the week "1 Jan", not "29 Dec"."""
    if len(per_day) <= WEEKLY_AFTER_DAYS:
        return "Clicks per day", per_day
    first = per_day[0][0]
    weeks: dict[date, int] = {}
    for day, clicks in per_day:
        week = max(day - timedelta(days=day.weekday()), first)
        weeks[week] = weeks.get(week, 0) + clicks
    return "Clicks per week (weeks start on Monday)", sorted(weeks.items())


def _chart(points: list[tuple[date, int]], height: float = 62 * mm) -> Drawing:
    """One series, so one colour and no legend; thin grid lines; at most about 10 dates under the bars."""
    drawing = Drawing(WIDTH, height)
    chart = VerticalBarChart()
    chart.x, chart.y, chart.width, chart.height = 34, 16, WIDTH - 40, height - 24
    chart.data = [[clicks for _, clicks in points]]
    every = max(1, math.ceil(len(points) / 10))
    chart.categoryAxis.categoryNames = [_day(day) if i % every == 0 else "" for i, (day, _) in enumerate(points)]
    chart.categoryAxis.labels.fontName, chart.categoryAxis.labels.fontSize = "Helvetica", 7
    chart.categoryAxis.labels.fillColor = MUTED
    chart.categoryAxis.strokeColor, chart.categoryAxis.visibleTicks = LINE, False
    step = _nice_step(max(clicks for _, clicks in points))
    chart.valueAxis.valueMin, chart.valueAxis.valueStep = 0, step
    chart.valueAxis.valueMax = step * max(1, math.ceil(max(clicks for _, clicks in points) / step))
    chart.valueAxis.labels.fontName, chart.valueAxis.labels.fontSize = "Helvetica", 7
    chart.valueAxis.labels.fillColor = MUTED
    chart.valueAxis.labelTextFormat = lambda value: f"{int(value):,}"
    chart.valueAxis.visibleAxis, chart.valueAxis.visibleTicks = False, False
    chart.valueAxis.visibleGrid, chart.valueAxis.gridStrokeColor, chart.valueAxis.gridStrokeWidth = True, LINE, 0.5
    chart.bars[0].fillColor, chart.bars[0].strokeColor = BRAND, None
    chart.barSpacing, chart.groupSpacing = 0, 1.5 if len(points) > 40 else 3  # a small gap between bars
    drawing.add(chart)
    return drawing


def _top_links(rows: list[tuple[str, str, str, int, int]]) -> Table:
    widths = [118, 172, 101, 50, 52]  # = WIDTH (493 points)
    body = [[_fit(short.split("://", 1)[-1], widths[0] - 8), _fit(title or "—", widths[1] - 8), _fit(workspace, widths[2] - 8),
             f"{clicks:,}", f"{visitors:,}"] for short, title, workspace, clicks, visitors in rows]
    table = Table([["Short link", "Title", "Workspace", "Clicks", "Visitors"], *body], colWidths=widths, repeatRows=1)
    table.setStyle(_table_style(numbers_from=3, rows=len(body)))
    return table


def _bar(share: float, width: float) -> Drawing:
    """A little bar in a table row: the row's share of all clicks."""
    drawing = Drawing(width, 7)
    drawing.add(Rect(0, 0, width, 7, fillColor=LINE, strokeColor=None))
    if share > 0:
        drawing.add(Rect(0, 0, max(1.5, width * share), 7, fillColor=BRAND, strokeColor=None))
    return drawing


def _breakdown(heading: str, rows: list[tuple[str, int]], total: int, width: float) -> Table:
    """Sources, devices or countries: name, a bar, the share, the clicks."""
    widths = [width * 0.42, width * 0.22, width * 0.16, width * 0.20]  # the name fits "whatsapp.com"
    body = [[_fit(name, widths[0] - 6), _bar(clicks / total if total else 0, widths[1] - 8),
             f"{round(100 * clicks / total) if total else 0}%", f"{clicks:,}"] for name, clicks in rows]
    table = Table([[heading, "", "Share", "Clicks"], *(body or [["No clicks", "", "", ""]])], colWidths=widths)
    table.setStyle(_table_style(numbers_from=2, rows=max(len(body), 1)))
    return table


def _table_style(numbers_from: int, rows: int) -> TableStyle:
    return TableStyle([
        ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", CELL), ("TEXTCOLOR", (0, 0), (-1, 0), MUTED),
        ("FONT", (0, 1), (-1, -1), "Helvetica", CELL), ("TEXTCOLOR", (0, 1), (-1, -1), INK),
        ("LINEBELOW", (0, 0), (-1, 0), 0.75, LINE),
        ("ROWBACKGROUNDS", (0, 1), (-1, rows), [colors.white, STRIPE]),
        ("ALIGN", (numbers_from, 0), (-1, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 3.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 4), ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ])


# ---------- the whole document ----------


def render(s: ClickSummary) -> bytes:
    """The PDF file, as bytes."""
    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=A4, leftMargin=MARGIN, rightMargin=MARGIN, topMargin=MARGIN,
                            bottomMargin=22 * mm, title=pdf_text(f"Click report · {s.scope} · {s.days}"),
                            author="Snip", subject="Click report", creator="Snip")

    def footer(canvas, document) -> None:
        canvas.saveState()
        canvas.setStrokeColor(LINE)
        canvas.line(MARGIN, 15 * mm, PAGE_WIDTH - MARGIN, 15 * mm)
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(MUTED)
        canvas.drawString(MARGIN, 10 * mm, _fit(f"Snip · {s.company} · made for {s.made_for} on {s.made_at}",
                                                WIDTH - 60, size=7.5))
        canvas.drawRightString(PAGE_WIDTH - MARGIN, 10 * mm, f"Page {document.page}")
        canvas.restoreState()

    heading, points = points_to_draw(s.per_day)
    third = WIDTH / 3
    story = [
        _p("Click report", H1),
        _p(f"{s.scope} · {s.days} · days counted in {s.time_zone}", SUB),
        Spacer(1, 6 * mm),
        _numbers(s),
        Spacer(1, 7 * mm),
        _p(heading, H2),
        _chart(points) if s.clicks else _p("No clicks by people in these days.", NOTE),
        Spacer(1, 6 * mm),
        _p(f"Top links ({len(s.top_links)} of {s.links_clicked:,} clicked)" if s.links_clicked else "Top links", H2),
        _top_links(s.top_links) if s.top_links else _p("None of these links was clicked in these days.", NOTE),
        Spacer(1, 6 * mm),
        _p("Where the clicks came from", H2),
        Table([[_breakdown("Source", s.sources, s.clicks, third - 8), _breakdown("Device", s.devices, s.clicks, third - 8),
                _breakdown("Country", s.countries, s.clicks, third - 8)]], colWidths=[third] * 3,
              style=[("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 8), ("VALIGN", (0, 0), (-1, -1), "TOP")]),
        Spacer(1, 6 * mm),
        _p(f"People only: {s.bots:,} link previews by bots (WhatsApp, Slack …) are not counted. Unique visitors are told "
           "apart by a fingerprint of their internet address, so the number is close, not exact. Sources, devices and "
           "countries show the top 10. Links in Trash are left out.", NOTE),
    ]
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return out.getvalue()
