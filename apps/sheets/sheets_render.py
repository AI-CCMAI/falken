"""Sheets drawn here, with the standard library only (falken.draw, falken.pdf): a sheet's PDF (its tabs as tables, then
their charts) and the picture of a chart for the screen. LibreOffice is not needed for either.

    data = sheet_pdf(book, "Expenses")         # the PDF's bytes
    path = chart_png(sheet, chart, points, title)   # a PNG in the cache, for the view

A table wider than a page is written in smaller letters (down to 6 points), then its cells are cut with '…'. Only the
cells that have something are measured and written (the grid is lines, one per row and column on a page); a sheet
of more than MAX_PDF_CELLS filled cells, or that would take more than MAX_PDF_PAGES pages, is refused (TooBig).
"""
import hashlib
import json
import os
import tempfile
import time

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


KEEP_CHARTS = 64          # chart pictures kept in the cache (the oldest go)
MAX_PDF_CELLS = 50_000    # cells with something in them, in all the tabs of a sheet's PDF
MAX_PDF_PAGES = 300       # pages of a sheet's PDF
CELL_CHARS = 300          # characters of a cell measured and drawn at most (a column is never wider than MAX_COL)


class TooBig(ValueError):
    """The PDF would be larger than a PDF made here may be: `what` says how, for the person."""

    def __init__(self, what):
        super().__init__(what)
        self.what = what


def cache_dir():
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return os.path.join(base, "falken", "sheets")


def prune(folder, keep=KEEP_CHARTS):
    """The oldest chart pictures out of the cache, so that `keep` stay."""
    try:
        old = sorted((e for e in os.scandir(folder)
                      if e.name.startswith("chart-") and e.is_file(follow_symlinks=False)),
                     key=lambda e: e.stat(follow_symlinks=False).st_mtime)
    except OSError:
        return
    for e in old[:-keep] if len(old) > keep else []:
        try:
            os.remove(e.path)
        except OSError:
            pass


def chart_png(kind, title, points):
    """The chart drawn as a PNG in the cache (drawn once for the same numbers): its path."""
    key = hashlib.sha256(json.dumps([kind, title, points, CHART_W, CHART_H, SHOWN_SCALE,
                                     draw.LABEL_SIZE]).encode()).hexdigest()[:16]
    folder = cache_dir()
    path = os.path.join(folder, f"chart-{key}.png")
    if not os.path.isfile(path):
        os.makedirs(folder, exist_ok=True)
        with draw.timed("chart_png", kind=kind, app="sheets") as t:
            png = draw.to_png(draw.chart_canvas(kind, title, points, CHART_W, CHART_H), SHOWN_SCALE)
            t.extra["bytes"] = len(png)
        fd, tmp = tempfile.mkstemp(prefix=".chart-", suffix=".part", dir=folder)  # (a name of its own: two at once)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(png)
            os.replace(tmp, path)
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
        prune(folder)
    else:
        try:
            os.utime(path)  # (used now: it stays longer)
        except OSError:
            pass
    return path


def cells_of(sheet, shown, numeric):
    """The cells that have something, as {(row, col): (text, right aligned, bold, width of the text at 1 point)};
    and the table's size (rows, cols). Each text is measured once (a column's width at any size of letters is then
    a multiplication)."""
    out = {}
    for (r, c), cell in sheet.cells.items():
        text = " ".join(shown(cell).split())[:CELL_CHARS]
        bold = bool(getattr(cell, "bold", False))
        if text or bold:
            out[(r, c)] = (text, numeric(cell), bold, draw.measure(text, 1.0, bold) if text else 0.0)
    rows = max((r for r, _ in out), default=0)
    cols = max((c for _, c in out), default=0)
    return out, rows, cols


def widths_at(unit, size):
    """The columns' widths at a size of letters, from each column's widest text at 1 point."""
    return [max(min(MAX_COL * size / SIZE, u * size + 2 * CELL_PAD), 18.0) for u in unit]


class Pages:
    """Pages of one size, filled from the top; the grid of the table on each page is drawn when it is full."""

    def __init__(self, size, title, counted):
        self.size, self.title, self.pages, self.counted = size, title, [], counted
        self.y = 0.0
        self.grid = None   # (x positions of the columns' edges, y of each row's top) on this page
        self.new()

    def new(self):
        self.close_grid()
        if self.counted[0] + len(self.pages) >= MAX_PDF_PAGES:
            raise TooBig(f"it would take more than {MAX_PDF_PAGES} pages")
        self.page = draw.Canvas(*self.size)
        self.pages.append(self.page)
        self.y = MARGIN

    def room(self):
        return self.size[1] - MARGIN - self.y

    def close_grid(self):
        if self.grid and self.grid[1]:
            xs, ys = self.grid
            ys = ys + [self.y]
            for y in ys:
                self.page.line([(xs[0], y), (xs[-1], y)], GRID, 0.5)
            for x in xs:
                self.page.line([(x, ys[0]), (x, ys[-1])], GRID, 0.5)
        self.grid = None


def sheet_pdf(book, name, shown, numeric, chart_points, chart_title):
    """The PDF of a workbook: each tab's table, then its charts. TooBig when it would pass MAX_PDF_CELLS cells or
    MAX_PDF_PAGES pages (nothing is drawn past them)."""
    started = time.monotonic()
    tabs = [(sh,) + cells_of(sh, shown, numeric) for sh in book.sheets]
    filled = sum(len(t[1]) for t in tabs)
    if filled > MAX_PDF_CELLS:
        draw.trace("refuse", "sheet_pdf", cells=filled)
        raise TooBig(f"it has {filled} filled cells and a PDF made here takes at most {MAX_PDF_CELLS}")
    pages = []
    counted = [0]
    for sh, cells, rows, cols in tabs:
        unit = [0.0] * cols
        for (r, c), v in cells.items():
            unit[c - 1] = max(unit[c - 1], v[3])
        size = SIZE
        orient = A4
        widths = widths_at(unit, size)
        if sum(widths) > A4[0] - 2 * MARGIN:
            orient = (A4[1], A4[0])
        room_w = orient[0] - 2 * MARGIN
        while sum(widths) > room_w and size > MIN_SIZE:
            size = max(MIN_SIZE, size - 0.5)
            widths = widths_at(unit, size)
        if sum(widths) > room_w:  # still too wide: every column its share, the cells cut
            scale = room_w / sum(widths)
            widths = [w * scale for w in widths]
        xs = [MARGIN]
        for w in widths:
            xs.append(xs[-1] + w)
        p = Pages(orient, name, counted)
        head = name if len(book.sheets) == 1 else f"{name} · {sh.name}"
        p.page.text(MARGIN, p.y + 14, draw.ellipsis(head, 14, room_w, True), 14, INK, bold=True)
        p.y += 26
        row_h = size * 1.7
        by_row = {}
        for (r, c), v in cells.items():
            by_row.setdefault(r, []).append((c, v))
        header = by_row.get(1) if sh.header else None

        def row_at(row, fill=None, bold=False):
            if p.grid is None:
                p.grid = (xs, [])
            p.grid[1].append(p.y)
            if fill:
                p.page.rect(MARGIN, p.y, xs[-1] - MARGIN, row_h, fill=fill)
            for c, (text, right, cell_bold, u) in sorted(row or []):
                if not text:
                    continue
                b = bold or cell_bold
                x, w = xs[c - 1], widths[c - 1]
                t = text if u * size <= w - 2 * CELL_PAD else draw.ellipsis(text, size, w - 2 * CELL_PAD, b)
                base = p.y + row_h / 2 + size * 0.35
                if right:
                    p.page.text(x + w - CELL_PAD, base, t, size, INK, b, anchor="end")
                else:
                    p.page.text(x + CELL_PAD, base, t, size, INK, b)
            p.y += row_h
        if not cells:
            p.page.text(MARGIN, p.y + 12, "(empty)", 10, MUTED)
            p.y += 20
        for r in range(1, rows + 1):
            if p.room() < row_h:
                p.new()
                if header and r > 1:
                    row_at(header, HEAD_FILL, True)
            row_at(by_row.get(r), HEAD_FILL if (header and r == 1) else None, bool(header and r == 1))
        p.close_grid()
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
        counted[0] += len(p.pages)
    total = len(pages)
    for n, page in enumerate(pages, 1):
        page.text(page.w - MARGIN, page.h - MARGIN / 2, f"{n} / {total}", 8, MUTED, anchor="end")
    with draw.timed("sheet_pdf", engine="python", pages=total, cells=filled) as t:
        data = pdfwriter.write(pages, name)
        t.extra["bytes"] = len(data)
        t.extra["layout_s"] = t.start - started
    return data
