"""Sheets drawn here, with the standard library only (falken.draw, falken.pdf): a sheet's PDF (its tabs as tables, then
their charts) and the picture of a chart for the screen. LibreOffice is not needed for either.

    data = sheet_pdf(book, "Expenses")         # the PDF's bytes
    path = chart_png(sheet, chart, points, title)   # a PNG in the cache, for the view

A table wider than a page is written in smaller letters (down to 6 points), then its cells are cut with '…'.
"""
import hashlib
import json
import os

from falken import draw
from falken import pdf as pdfwriter

A4 = (595.28, 841.89)
MARGIN = 36.0
SIZE = 9.0
MIN_SIZE = 6.0
CELL_PAD = 4.0
MAX_COL = 220.0
GRID = "#c8c8c8"
HEAD_FILL = "#eef2f7"
INK = "#222222"
MUTED = "#666666"
CHART_W, CHART_H = 480.0, 300.0
SHOWN_SCALE = 2


def cache_dir():
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return os.path.join(base, "falken", "sheets")


def chart_png(kind, title, points):
    """The chart drawn as a PNG in the cache (drawn once for the same numbers): its path."""
    key = hashlib.sha256(json.dumps([kind, title, points, CHART_W, CHART_H, SHOWN_SCALE]).encode()).hexdigest()[:16]
    folder = cache_dir()
    path = os.path.join(folder, f"chart-{key}.png")
    if not os.path.isfile(path):
        os.makedirs(folder, exist_ok=True)
        with draw.timed("chart_png", kind=kind, app="sheets") as t:
            png = draw.to_png(draw.chart_canvas(kind, title, points, CHART_W, CHART_H), SHOWN_SCALE)
            t.extra["bytes"] = len(png)
        tmp = path + ".part"
        with open(tmp, "wb") as fh:
            fh.write(png)
        os.replace(tmp, path)
    return path


def table_of(sheet, shown, numeric):
    """The sheet's cells as rows of (text, right aligned, bold)."""
    rows, cols = sheet.size()
    out = []
    for r in range(1, rows + 1):
        row = []
        for c in range(1, cols + 1):
            cell = sheet.get(r, c)
            row.append((" ".join(shown(cell).split()) if cell else "", bool(cell) and numeric(cell),
                        bool(cell) and bool(getattr(cell, "bold", False))))
        out.append(row)
    return out


def widths_of(table, size):
    cols = max((len(r) for r in table), default=0)
    out = []
    for c in range(cols):
        w = max((draw.measure(r[c][0], size, r[c][2]) for r in table if c < len(r)), default=0)
        out.append(min(MAX_COL * size / SIZE, w + 2 * CELL_PAD))
    return [max(w, 18.0) for w in out]


class Pages:
    """Pages of one size, filled from the top."""

    def __init__(self, size, title):
        self.size, self.title, self.pages = size, title, []
        self.y = 0.0
        self.new()

    def new(self):
        self.page = draw.Canvas(*self.size)
        self.pages.append(self.page)
        self.y = MARGIN

    def room(self):
        return self.size[1] - MARGIN - self.y


def sheet_pdf(book, name, shown, numeric, chart_points, chart_title):
    """The PDF of a workbook: each tab's table, then its charts."""
    pages = []
    for k, sh in enumerate(book.sheets):
        table = table_of(sh, shown, numeric)
        size = SIZE
        orient = A4
        widths = widths_of(table, size)
        if sum(widths) > A4[0] - 2 * MARGIN:
            orient = (A4[1], A4[0])
        room_w = orient[0] - 2 * MARGIN
        while sum(widths) > room_w and size > MIN_SIZE:
            size = max(MIN_SIZE, size - 0.5)
            widths = widths_of(table, size)
        if sum(widths) > room_w:  # still too wide: every column its share, the cells cut
            scale = room_w / sum(widths)
            widths = [w * scale for w in widths]
        p = Pages(orient, name)
        head = name if len(book.sheets) == 1 else f"{name} · {sh.name}"
        p.page.text(MARGIN, p.y + 14, draw.ellipsis(head, 14, room_w, True), 14, INK, bold=True)
        p.y += 26
        row_h = size * 1.7
        header = table[0] if table and sh.header else None

        def row_at(row, fill=None, bold=False):
            x = MARGIN
            for c, w in enumerate(widths):
                text, right, cell_bold = row[c] if c < len(row) else ("", False, False)
                if fill:
                    p.page.rect(x, p.y, w, row_h, fill=fill)
                p.page.rect(x, p.y, w, row_h, stroke=GRID, width=0.5)
                if text:
                    t = draw.ellipsis(text, size, w - 2 * CELL_PAD, bold or cell_bold)
                    base = p.y + row_h / 2 + size * 0.35
                    if right:
                        p.page.text(x + w - CELL_PAD, base, t, size, INK, bold or cell_bold, anchor="end")
                    else:
                        p.page.text(x + CELL_PAD, base, t, size, INK, bold or cell_bold)
                x += w
            p.y += row_h
        if not table:
            p.page.text(MARGIN, p.y + 12, "(empty)", 10, MUTED)
            p.y += 20
        for i, row in enumerate(table):
            if p.room() < row_h:
                p.new()
                if header and i > 0:
                    row_at(header, HEAD_FILL, True)
            row_at(row, HEAD_FILL if (header and i == 0) else None, bool(header and i == 0))
        for ch in sh.charts:
            pts = chart_points(sh, ch)
            w = min(room_w, 520.0)
            h = w * CHART_H / CHART_W
            if p.room() < h + 20:
                p.new()
            else:
                p.y += 20
            c = draw.chart_canvas(ch["kind"], chart_title(sh, ch), pts, CHART_W, CHART_H)
            c.bg = None
            p.page.place(c, MARGIN, p.y, w, h)
            p.y += h
        pages += p.pages
    total = len(pages)
    for n, page in enumerate(pages, 1):
        page.text(page.w - MARGIN, page.h - MARGIN / 2, f"{n} / {total}", 8, MUTED, anchor="end")
    with draw.timed("sheet_pdf", engine="python", pages=total) as t:
        data = pdfwriter.write(pages, name)
        t.extra["bytes"] = len(data)
    return data
