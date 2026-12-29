"""Vector PDF export of the GB engineering drawing sheet (reportlab).

Renders the exact same ``drawing._Sheet`` primitives that are written to DXF/SVG
into an A4 landscape vector PDF (297 x 210 mm):

  * white background, trim/frame/title-block border lines;
  * section hatch (45 degree thin lines), hidden lines (dashed), centre lines
    (dash-dot), visible outlines (thick), dimension/leader lines and filled
    arrow/datum triangles;
  * all texts with left/center/right anchors and rotation, vertically centred
    like the SVG (``dominant-baseline="central"``).  Pure WinAnsi/ASCII text
    uses the built-in Helvetica (Bold for bold), anything else uses the
    standard CJK CID font ``STSong-Light`` (UnicodeCIDFont, no font file
    needed; Adobe/Edge/Chrome render it natively).

Coordinates are converted from sheet millimetres (origin bottom-left) to PDF
points (1 mm = 72/25.4 pt, y_pdf = 210 - y_sheet).

Public API
----------
``export_sheet_pdf(sheet, path) -> int``
    Write ``path`` and return its size in bytes.  Raises on I/O or reportlab
    errors; the caller (``drawing.export_engineering_drawing`` / worker)
    decides how to handle a failed PDF export.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

__all__ = ["export_sheet_pdf", "SHEET_W", "SHEET_H"]

SHEET_W = 297.0
SHEET_H = 210.0
PT_PER_MM = 72.0 / 25.4

_CJK_FONT = "STSong-Light"
_LATIN_FONT = "Helvetica"
_LATIN_BOLD = "Helvetica-Bold"

# Same palette as the SVG writer in drawing.py.
_INK = (0x0B / 255.0, 0x15 / 255.0, 0x26 / 255.0)
_DIM_INK = (0x1F / 255.0, 0x29 / 255.0, 0x37 / 255.0)
_MUTED = (0x4B / 255.0, 0x55 / 255.0, 0x63 / 255.0)
_HIDDEN_INK = (0x6B / 255.0, 0x72 / 255.0, 0x80 / 255.0)
_CENTER_INK = (0x2F / 255.0, 0x5B / 255.0, 0x9E / 255.0)
_HATCH_INK = (0x4B / 255.0, 0x55 / 255.0, 0x63 / 255.0)

_TRIM_RECT = (5.0, 5.0, 292.0, 205.0)
_FRAME_RECT = (10.0, 10.0, 287.0, 200.0)

_CJK_FONT_REGISTERED = False


def _ensure_fonts() -> None:
    global _CJK_FONT_REGISTERED
    if _CJK_FONT_REGISTERED:
        return
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont

    if _CJK_FONT not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(UnicodeCIDFont(_CJK_FONT))
    _CJK_FONT_REGISTERED = True


def _font_for(text: str, bold: bool) -> str:
    """Helvetica (built-in, WinAnsi) for Latin text, STSong-Light for CJK/mixed text."""
    try:
        text.encode("cp1252")
        latin_ok = True
    except UnicodeEncodeError:
        latin_ok = False
    if latin_ok:
        return _LATIN_BOLD if bold else _LATIN_FONT
    return _CJK_FONT


def export_sheet_pdf(sheet: Any, path: str | Path) -> int:
    """Render ``sheet`` (drawing._Sheet) to a vector PDF at ``path``; returns bytes written."""
    _ensure_fonts()
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    page_w, page_h = SHEET_W * mm, SHEET_H * mm
    c = canvas.Canvas(str(target), pagesize=(page_w, page_h), pageCompression=1)
    c.setTitle("Virtual Path AI-Fab - GB engineering drawing (first-angle)")
    c.setAuthor("Virtual Path AI-Fab")
    c.setSubject("MBD-driven mechanical engineering drawing")

    def px(x: float) -> float:
        return float(x) * mm

    def py(y: float) -> float:
        return (SHEET_H - float(y)) * mm

    def set_stroke(color: Sequence[float], width_mm: float, dash_mm: Sequence[float] | None = None,
                   cap: int = 0, join: int = 0) -> None:
        c.setStrokeColorRGB(*color)
        c.setLineWidth(float(width_mm) * mm)
        c.setLineCap(cap)
        c.setLineJoin(join)
        if dash_mm:
            c.setDash([float(v) * mm for v in dash_mm], 0)
        else:
            c.setDash([], 0)

    def line(x1: float, y1: float, x2: float, y2: float) -> None:
        c.line(px(x1), py(y1), px(x2), py(y2))

    def polyline(points: Sequence[Sequence[float]], close: bool = False) -> None:
        if len(points) < 2:
            return
        path_obj = c.beginPath()
        path_obj.moveTo(px(points[0][0]), py(points[0][1]))
        for pt in points[1:]:
            path_obj.lineTo(px(pt[0]), py(pt[1]))
        if close:
            path_obj.close()
        c.drawPath(path_obj, stroke=1, fill=0)

    def rect_outline(x0: float, y0: float, x1: float, y1: float) -> None:
        c.rect(px(x0), py(y1), px(x1 - x0), px(y1 - y0), stroke=1, fill=0)

    # ---- white background
    c.setFillColorRGB(1.0, 1.0, 1.0)
    c.rect(0, 0, page_w, page_h, stroke=0, fill=1)

    # ---- border / frame / title grid
    set_stroke(_INK, 0.28, cap=0, join=0)
    rect_outline(*_TRIM_RECT)
    set_stroke(_INK, 0.55, cap=0, join=0)
    rect_outline(*_FRAME_RECT)
    set_stroke(_INK, 0.28, cap=0, join=0)
    for (ax, ay), (bx, by) in getattr(sheet, "border_lines", []):
        line(ax, ay, bx, by)

    # ---- section hatch
    if sheet.hatch:
        set_stroke(_HATCH_INK, 0.13, cap=0, join=0)
        for (ax, ay), (bx, by) in sheet.hatch:
            line(ax, ay, bx, by)

    # ---- centre lines (dash-dot)
    if sheet.center:
        set_stroke(_CENTER_INK, 0.17, dash_mm=(5.0, 1.1, 0.8, 1.1), cap=0, join=0)
        for poly in sheet.center:
            polyline(poly)

    # ---- hidden lines (dashed)
    if sheet.hidden:
        set_stroke(_HIDDEN_INK, 0.22, dash_mm=(1.7, 0.9), cap=0, join=0)
        for poly in sheet.hidden:
            polyline(poly)

    # ---- visible outlines (thick)
    if sheet.outline:
        set_stroke(_INK, 0.46, cap=1, join=1)
        for poly in sheet.outline:
            polyline(poly)

    # ---- dimension lines, leaders, GD&T frames, datum boxes, roughness ticks
    set_stroke(_DIM_INK, 0.17, cap=1, join=1)
    for (ax, ay), (bx, by) in sheet.dim_lines:
        line(ax, ay, bx, by)
    if sheet.arrows:
        c.setFillColorRGB(*_DIM_INK)
        for tri in sheet.arrows:
            path_obj = c.beginPath()
            path_obj.moveTo(px(tri[0][0]), py(tri[0][1]))
            path_obj.lineTo(px(tri[1][0]), py(tri[1][1]))
            path_obj.lineTo(px(tri[2][0]), py(tri[2][1]))
            path_obj.close()
            c.drawPath(path_obj, stroke=0, fill=1)

    # ---- text
    for item in sheet.texts:
        text = str(item.get("s", ""))
        if not text:
            continue
        size = float(item.get("height", 2.5)) * mm
        bold = bool(item.get("bold"))
        font = _font_for(text, bold)
        color = _MUTED if item.get("muted") else _INK
        c.setFillColorRGB(*color)
        c.setFont(font, size)
        x = px(item.get("x", 0.0))
        y = py(item.get("y", 0.0))
        anchor = item.get("anchor", "left")
        rotation = float(item.get("rotation", 0.0) or 0.0)
        baseline_dy = -0.36 * size  # SVG dominant-baseline="central" equivalent

        def draw_at(ox: float, oy: float) -> None:
            if anchor == "center":
                c.drawCentredString(ox, oy + baseline_dy, text)
            elif anchor == "right":
                c.drawRightString(ox, oy + baseline_dy, text)
            else:
                c.drawString(ox, oy + baseline_dy, text)

        if abs(rotation) > 1e-9:
            c.saveState()
            c.translate(x, y)
            c.rotate(rotation)
            draw_at(0.0, 0.0)
            c.restoreState()
        else:
            draw_at(x, y)

    c.showPage()
    c.save()
    return int(target.stat().st_size)
