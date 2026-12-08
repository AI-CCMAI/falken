"""Drawing for the office applications, with the standard library only: a page or a chart is a Canvas of a few kinds
of marks, and the Canvas is written as SVG, as a PNG (drawn here, pixel by pixel) or as a PDF page (falken.pdf).

    c = Canvas(480, 300, bg="#ffffff")          # units are points (1/72 inch); y grows downwards
    c.rect(...), c.line(...), c.polygon(...), c.text(...), c.image(...), c.place(other, x, y, w, h)
    svg = to_svg(c); png = to_png(c, scale=2)
    chart_canvas("bar", "Spent by month", [("2026-01", 120.0), ...])

Text is measured with the TrueType font the system has (DejaVu Sans, falken.ttf), so a line breaks at the same place
in the PNG, the PDF and the SVG. A PNG drawn here shows PNG pictures; a JPEG photo is drawn as a framed box with its
name (decoding JPEG is not done here: the PDF carries the JPEG as it is, and a viewer draws it).

Every drawing that is written leaves a line in Falken's office.log (`trace`): which step, how it ended, how long it
took, counts; never a title, a text, a name or a number of the person's.
"""
import base64
import fcntl
import json
import math
import os
import re
import stat
import struct
import time
import zlib
from itertools import accumulate

from . import ttf

# The categorical colours, in their order (never cycled: a pie folds what is past them into "Other")
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
SERIES_DARK = ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"]
MAX_PNG_PIXELS = 4_000_000     # a PNG picture bigger than this is drawn as a framed box (decoding it would be slow)
TRACE_MAX = 256 * 1024
MAX_CHART_POINTS = 200         # points a bar or line chart draws (more are averaged: `thin`)
LABEL_SIZE = 11.5              # the letters of a chart's axes, in points of the chart


# --- Colours ---------------------------------------------------------------------------------------------------

def rgb(colour):
    """'#rrggbb' as (r, g, b) from 0 to 255."""
    c = str(colour).lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    try:
        return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
    except ValueError:
        return 0, 0, 0


def mix(a, b, t):
    """The colour t of the way from a to b."""
    ra, rb = rgb(a), rgb(b)
    return "#%02x%02x%02x" % tuple(round(x + (y - x) * t) for x, y in zip(ra, rb))


def is_dark(colour):
    r, g, b = rgb(colour)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b < 110


# --- Text ------------------------------------------------------------------------------------------------------

def font(bold=False):
    try:
        return ttf.load(bold)
    except (OSError, ttf.FontError):
        return None


def measure(text, size, bold=False):
    """The width of the text in points at that size."""
    f = font(bold)
    if f is None:
        return 0.55 * size * len(ttf.prepare(text))
    return f.advance(text) * size


def char_widths(text, size, bold=False):
    """The width of each character of the text as it is drawn (`ttf.prepare`d), in points at that size."""
    f = font(bold)
    if f is None:
        return [0.55 * size] * len(text)
    k = size / f.upem
    adv, gid = f.advances, f.gid
    return [adv[gid(ch)] * k for ch in text]


def fit(widths, start, room):
    """How many characters from `start` fit in `room` (at least one, when there is one): a running width."""
    used, k = 0.0, start
    while k < len(widths) and used + widths[k] <= room:
        used += widths[k]
        k += 1
    return max(k - start, 1 if start < len(widths) else 0)


def wrap(text, size, width, bold=False):
    """The text broken into lines no wider than `width` (a word longer than a line is cut). Linear in the text:
    every character is measured once."""
    lines = []
    space = measure(" ", size, bold)
    for para in str(text).split("\n"):
        words = ttf.prepare(para).split()
        if not words:
            lines.append("")
            continue
        cur, cur_w = "", 0.0
        for w in words:
            ws = char_widths(w, size, bold)
            ww = sum(ws)
            if cur and cur_w + space + ww <= width:
                cur, cur_w = cur + " " + w, cur_w + space + ww
                continue
            if not cur and ww <= width:
                cur, cur_w = w, ww
                continue
            if cur:
                lines.append(cur)
            start = 0
            while ww > width and len(w) - start > 1:
                k = fit(ws, start, width)
                lines.append(w[start:start + k])
                ww -= sum(ws[start:start + k])
                start += k
            cur, cur_w = w[start:], max(ww, 0.0)
        lines.append(cur)
    return lines


def ellipsis(text, size, width, bold=False):
    """The text cut with '…' so that it fits in `width` (the cut found with a running width, not by trying)."""
    text = ttf.prepare(" ".join(str(text).split()))
    ws = char_widths(text, size, bold)
    if sum(ws) <= width:
        return text
    k = fit(ws, 0, width - measure("…", size, bold)) if width > measure("…", size, bold) else 0
    if k == 1 and ws[0] + measure("…", size, bold) > width:
        k = 0
    text = text[:k]
    return (text.rstrip() + "…") if text else ""


def ascent(size, bold=False):
    f = font(bold)
    return size * (f.ascent / f.upem if f else 0.76)


# --- The canvas ------------------------------------------------------------------------------------------------

class Canvas:
    """Marks on a page of w x h points, in the order they are drawn."""

    def __init__(self, w, h, bg="#ffffff"):
        self.w, self.h, self.bg = float(w), float(h), bg
        self.ops = []

    def rect(self, x, y, w, h, fill=None, stroke=None, width=1.0):
        if w > 0 and h > 0:
            self.ops.append(("rect", x, y, w, h, fill, stroke, width))

    def line(self, points, colour, width=1.0):
        if len(points) >= 2:
            self.ops.append(("line", [tuple(p) for p in points], colour, width))

    def polygon(self, points, fill):
        if len(points) >= 3:
            self.ops.append(("poly", [tuple(p) for p in points], fill))

    def circle(self, cx, cy, r, fill, steps=20):
        self.polygon([(cx + r * math.cos(2 * math.pi * k / steps), cy + r * math.sin(2 * math.pi * k / steps))
                      for k in range(steps)], fill)

    def text(self, x, y, s, size, colour, bold=False, anchor="start"):
        """One line of text whose baseline is at y; anchor: start, middle or end of the line at x."""
        s = ttf.prepare(" ".join(str(s).split()))
        if s:
            self.ops.append(("text", x, y, s, size, colour, bool(bold), anchor))

    def image(self, x, y, w, h, data, name=""):
        if w > 0 and h > 0:
            self.ops.append(("image", x, y, w, h, data, name))

    def place(self, other, x, y, w, h):
        """Another canvas drawn into the box, its proportions kept, centred."""
        s = min(w / other.w, h / other.h)
        ox, oy = x + (w - other.w * s) / 2, y + (h - other.h * s) / 2
        if other.bg:
            self.rect(ox, oy, other.w * s, other.h * s, fill=other.bg)
        for op in other.ops:
            self.ops.append(transform(op, s, ox, oy))


def transform(op, s, ox, oy):
    kind = op[0]
    if kind == "rect":
        _, x, y, w, h, fill, stroke, width = op
        return ("rect", ox + x * s, oy + y * s, w * s, h * s, fill, stroke, width * s)
    if kind == "line":
        return ("line", [(ox + x * s, oy + y * s) for x, y in op[1]], op[2], op[3] * s)
    if kind == "poly":
        return ("poly", [(ox + x * s, oy + y * s) for x, y in op[1]], op[2])
    if kind == "text":
        _, x, y, t, size, colour, bold, anchor = op
        return ("text", ox + x * s, oy + y * s, t, size * s, colour, bold, anchor)
    _, x, y, w, h, data, name = op
    return ("image", ox + x * s, oy + y * s, w * s, h * s, data, name)


def text_x(op):
    """Where a text op starts (its anchor resolved)."""
    _, x, _, t, size, _, bold, anchor = op
    if anchor == "middle":
        return x - measure(t, size, bold) / 2
    if anchor == "end":
        return x - measure(t, size, bold)
    return x


# --- Charts ----------------------------------------------------------------------------------------------------

def nice_step(span, ticks=5):
    raw = span / max(ticks, 1)
    if raw <= 0:
        return 1.0
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * mag:
            return m * mag
    return 10 * mag


def short_number(v):
    """A number as an axis says it: 1,200 -> 1.2k; 3500000 -> 3.5M; 2.5 stays."""
    a = abs(v)
    for limit, div, unit in ((1e9, 1e9, "G"), (1e6, 1e6, "M"), (1e4, 1e3, "k")):
        if a >= limit:
            t = f"{v / div:.1f}".rstrip("0").rstrip(".")
            return t + unit
    if a >= 100 or float(v).is_integer():
        return f"{v:,.0f}"
    return f"{v:,.2f}".rstrip("0").rstrip(".")


def thin(points, most=MAX_CHART_POINTS):
    """At most `most` points: runs of neighbours averaged into one, labelled by the first of the run (a chart of
    5,000 days becomes one of 200 stretches). The same points when there are not more."""
    n = len(points)
    if n <= most:
        return list(points)
    out = []
    for i in range(most):
        a, b = i * n // most, (i + 1) * n // most
        run = points[a:b]
        out.append((run[0][0], sum(v for _, v in run) / len(run)))
    return out


def chart_canvas(kind, title, points, w=480, h=300, bg="#ffffff", fg="#222222"):
    """A chart as a canvas: kind bar, line or pie; points [(label, value)] in their order (more than
    MAX_CHART_POINTS are averaged down to that many: `thin`)."""
    c = Canvas(w, h, bg=bg)
    dark = is_dark(bg)
    series = SERIES_DARK if dark else SERIES
    muted = mix(fg, bg, 0.45)
    grid = mix(fg, bg, 0.85)
    pad = 14.0
    top = pad
    if title:
        tsize = 15.0
        c.text(pad, top + ascent(tsize, True), ellipsis(title, tsize, w - 2 * pad, True), tsize, fg, bold=True)
        top += tsize * 1.5
    points = [(" ".join(str(k).split()) or "-", float(v)) for k, v in points
              if isinstance(v, (int, float)) and math.isfinite(v)]
    if not points:
        c.text(w / 2, h / 2, "(no numbers to draw)", 12, muted, anchor="middle")
        return c
    if kind == "pie":
        return pie(c, points, top, pad, series, fg, muted, bg)
    points = thin(points)
    lsize = LABEL_SIZE
    lo = min(0.0, min(v for _, v in points))
    hi = max(0.0, max(v for _, v in points))
    if hi == lo:
        hi = lo + 1
    step = nice_step(hi - lo)
    lo_t, hi_t = math.floor(lo / step) * step, math.ceil(hi / step) * step
    ticks = []
    v = lo_t
    while v <= hi_t + step / 1000:
        ticks.append(round(v, 10))
        v += step
    left = pad + max(measure(short_number(t), lsize) for t in ticks) + 6
    right = w - pad
    bottom = h - pad - lsize * 1.6
    plot_top = top + 4
    span = hi_t - lo_t

    def y_of(val):
        return bottom - (val - lo_t) / span * (bottom - plot_top)
    for t in ticks:
        y = y_of(t)
        c.line([(left, y), (right, y)], grid if t else muted, 0.8 if t else 1.0)
        c.text(left - 6, y + lsize * 0.35, short_number(t), lsize, muted, anchor="end")
    n = len(points)
    band = (right - left) / n
    every = 1
    widest = max(measure(k, lsize) for k, _ in points)
    while every < n and band * every < min(widest, 90) + 6:
        every += 1
    for i, (k, _) in enumerate(points):
        if i % every == 0:
            label = ellipsis(k, lsize, band * every - 4)
            c.text(left + band * (i + 0.5), h - pad, label, lsize, muted, anchor="middle")
    colour = series[0]
    if kind == "line":
        pts = [(left + band * (i + 0.5), y_of(v)) for i, (_, v) in enumerate(points)]
        c.line(pts, colour, 2.0)
        if n <= 24:
            for x, y in pts:
                c.circle(x, y, 3.2, colour)
                c.circle(x, y, 1.6, bg)
    else:
        bw = max(1.0, min(band * 0.64, 60))
        zero = y_of(0.0)
        for i, (_, v) in enumerate(points):
            x = left + band * (i + 0.5) - bw / 2
            y1 = y_of(v)
            c.rect(x, min(y1, zero), bw, max(abs(zero - y1), 0.6), fill=colour)
            if n <= 8:
                vy = (y1 - 4) if v >= 0 else (y1 + lsize + 2)
                c.text(x + bw / 2, vy, short_number(v), lsize, fg, anchor="middle")
    return c


def pie(c, points, top, pad, series, fg, muted, bg):
    w, h = c.w, c.h
    pos = [(k, v) for k, v in points if v > 0]
    if not pos:
        c.text(w / 2, h / 2, "(no positive numbers for a pie)", 12, muted, anchor="middle")
        return c
    if len(pos) > len(series):
        keep = len(series) - 1
        pos = pos[:keep] + [("Other", sum(v for _, v in pos[keep:]))]
    total = sum(v for _, v in pos)
    lsize = 11.0
    legend_w = min(w * 0.45, max(measure(f"{k}  100%", lsize) for k, _ in pos) + 26)
    r = max(10.0, min((w - legend_w - 3 * pad) / 2, (h - top - pad) / 2))
    cx, cy = pad + r, top + (h - top - pad) / 2
    a = -math.pi / 2
    edges = []
    for i, (k, v) in enumerate(pos):
        sweep = 2 * math.pi * v / total
        steps = max(2, int(sweep / (math.pi / 60)) + 1)
        pts = [(cx, cy)] + [(cx + r * math.cos(a + sweep * j / steps), cy + r * math.sin(a + sweep * j / steps))
                            for j in range(steps + 1)]
        c.polygon(pts, series[i])
        edges.append(a)
        a += sweep
    if len(pos) > 1:
        for e in edges:
            c.line([(cx, cy), (cx + r * math.cos(e), cy + r * math.sin(e))], bg, 2.0)
    lx = cx + r + 2 * pad
    room = w - lx - pad
    line_h = lsize * 1.7
    ly = cy - line_h * len(pos) / 2 + lsize
    for i, (k, v) in enumerate(pos):
        c.rect(lx, ly - lsize * 0.8, lsize * 0.85, lsize * 0.85, fill=series[i])
        pct = f"{100 * v / total:.0f}%"
        c.text(lx + room, ly, pct, lsize, fg, anchor="end")
        label_w = room - lsize * 1.4 - measure(pct, lsize) - 6
        c.text(lx + lsize * 1.4, ly, ellipsis(k, lsize, label_w), lsize, fg)
        ly += line_h
    return c


# --- SVG -------------------------------------------------------------------------------------------------------

def xesc(s):
    s = re.sub("[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(s))
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def f2(v):
    return f"{v:.2f}".rstrip("0").rstrip(".")


def to_svg(c):
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{f2(c.w)}pt" height="{f2(c.h)}pt" '
           f'viewBox="0 0 {f2(c.w)} {f2(c.h)}" font-family="DejaVu Sans, Verdana, sans-serif">']
    if c.bg:
        out.append(f'<rect width="{f2(c.w)}" height="{f2(c.h)}" fill="{c.bg}"/>')
    for op in c.ops:
        kind = op[0]
        if kind == "rect":
            _, x, y, w, h, fill, stroke, width = op
            out.append(f'<rect x="{f2(x)}" y="{f2(y)}" width="{f2(w)}" height="{f2(h)}" fill="{fill or "none"}"'
                       + (f' stroke="{stroke}" stroke-width="{f2(width)}"' if stroke else "") + "/>")
        elif kind == "line":
            pts = " ".join(f"{f2(x)},{f2(y)}" for x, y in op[1])
            out.append(f'<polyline points="{pts}" fill="none" stroke="{op[2]}" stroke-width="{f2(op[3])}" '
                       'stroke-linejoin="round" stroke-linecap="round"/>')
        elif kind == "poly":
            pts = " ".join(f"{f2(x)},{f2(y)}" for x, y in op[1])
            out.append(f'<polygon points="{pts}" fill="{op[2]}"/>')
        elif kind == "text":
            _, x, y, t, size, colour, bold, anchor = op
            out.append(f'<text x="{f2(x)}" y="{f2(y)}" font-size="{f2(size)}" fill="{colour}"'
                       + (' font-weight="bold"' if bold else "")
                       + (f' text-anchor="{anchor}"' if anchor != "start" else "") + f">{xesc(t)}</text>")
        elif kind == "image":
            _, x, y, w, h, data, name = op
            mime = "image/png" if data[:4] == b"\x89PNG" else "image/jpeg"
            out.append(f'<image x="{f2(x)}" y="{f2(y)}" width="{f2(w)}" height="{f2(h)}" preserveAspectRatio="none" '
                       f'href="data:{mime};base64,{base64.b64encode(data).decode()}"/>')
    out.append("</svg>")
    return "\n".join(out)


# --- PNG: reading and writing ------------------------------------------------------------------------------------

def png_bytes(w, h, rows):
    """A PNG (8-bit RGB) from the rows of pixels (bytes of 3 * w each)."""
    raw = b"".join(b"\0" + bytes(r) for r in rows)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def png_info(data):
    """(width, height, bit depth, colour type, interlaced, palette, transparency, compressed pixels) or None."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    p, info, idat, plte, trns = 8, None, [], b"", b""
    while p + 8 <= len(data):
        length, tag = struct.unpack(">I4s", data[p:p + 8])
        body = data[p + 8:p + 8 + length]
        if tag == b"IHDR":
            info = struct.unpack(">IIBBBBB", body[:13])
        elif tag == b"PLTE":
            plte = body
        elif tag == b"tRNS":
            trns = body
        elif tag == b"IDAT":
            idat.append(body)
        elif tag == b"IEND":
            break
        p += 12 + length
    if not info:
        return None
    w, h, depth, ctype, _, _, interlace = info
    return w, h, depth, ctype, interlace, plte, trns, b"".join(idat)


ADAM7 = [(0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4), (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2)]
_masks = {}


def _masks_of(n):
    """(low seven bits of each byte, top bit of each byte, all bits) for n bytes: adding bytes without carries."""
    m = _masks.get(n)
    if m is None:
        if len(_masks) > 64:
            _masks.clear()
        m = _masks[n] = (int.from_bytes(b"\x7f" * n, "little"), int.from_bytes(b"\x80" * n, "little"), (1 << 8 * n) - 1)
    return m


def _add_bytes(a, b, low, high):
    """Each byte of a plus the same byte of b, modulo 256 (the numbers hold the bytes, little end first)."""
    return ((a & low) + (b & low)) ^ ((a ^ b) & high)


def unfilter(raw, rows, stride, bpp):
    """The rows of a PNG image (or of one Adam7 pass) with their filters undone, one by one. `raw` holds each row
    after its filter byte. None (bad filter) ends it. Up and Sub are done on whole rows as big numbers; Average and
    Paeth byte by byte."""
    if not rows or not stride:
        return
    low, high, full = _masks_of(stride)
    prev = bytes(stride)
    for y in range(rows):
        at = y * (stride + 1)
        f = raw[at]
        line = raw[at + 1:at + 1 + stride]
        if f == 0:
            row = bytes(line)
        elif f == 2:
            row = _add_bytes(int.from_bytes(line, "little"), int.from_bytes(prev, "little"), low, high) \
                .to_bytes(stride, "little")
        elif f == 1:
            x, shift = int.from_bytes(line, "little"), 8 * bpp
            while shift < 8 * stride:  # a running sum of each channel, doubling the reach each time
                x = _add_bytes(x, (x << shift) & full, low, high)
                shift *= 2
            row = x.to_bytes(stride, "little")
        elif f == 3:
            row = bytearray(line)
            for i in range(min(bpp, stride)):
                row[i] = (row[i] + (prev[i] >> 1)) & 255
            for i in range(bpp, stride):
                row[i] = (row[i] + ((row[i - bpp] + prev[i]) >> 1)) & 255
        elif f == 4:
            row = bytearray(line)
            for i in range(min(bpp, stride)):
                row[i] = (row[i] + prev[i]) & 255
            for i in range(bpp, stride):
                a, b, c = row[i - bpp], prev[i], prev[i - bpp]
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - c - c)
                row[i] = (row[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
        else:
            yield None
            return
        yield row
        prev = row


def png_rows(data, max_pixels=MAX_PNG_PIXELS):
    """A PNG's pixels row by row as 8-bit (rgb bytes, alpha bytes or None): (w, h, row iterator), or None for what is
    not read here (bit depths under 8 except a palette's 8, a bad or oversized file). 16-bit samples keep their top
    byte; an interlaced picture is put together first. The pixels are unpacked to at most the size the header says
    (a small file that would unpack to more is refused: a 'decompression bomb')."""
    info = png_info(data) if isinstance(data, (bytes, bytearray)) else data
    if not info:
        return None
    w, h, depth, ctype, interlace, plte, trns, idat = info
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(ctype)
    if not channels or depth not in (8, 16) or (ctype == 3 and depth != 8) or not w or not h \
            or w * h > max_pixels or interlace not in (0, 1):
        return None
    bpp = channels * depth // 8
    passes = ADAM7 if interlace else [(0, 0, 1, 1)]
    sizes = [(-(-(w - x0) // dx) if w > x0 else 0, -(-(h - y0) // dy) if h > y0 else 0) for x0, y0, dx, dy in passes]
    expected = sum(ph * (pw * bpp + 1) for pw, ph in sizes if pw and ph)
    d = zlib.decompressobj()
    try:
        raw = d.decompress(idat, expected + 1)
    except zlib.error:
        return None
    if len(raw) != expected or d.unconsumed_tail:
        return None
    stride = w * bpp

    def full_rows():
        if not interlace:
            yield from unfilter(raw, h, stride, bpp)
            return
        img = bytearray(stride * h)
        at = 0
        for (x0, y0, dx, dy), (pw, ph) in zip(passes, sizes):
            if not pw or not ph:
                continue
            pstride = pw * bpp
            sub = raw[at:at + ph * (pstride + 1)]
            at += ph * (pstride + 1)
            for k, row in enumerate(unfilter(sub, ph, pstride, bpp)):
                if row is None:
                    yield None
                    return
                base = (y0 + k * dy) * stride + x0 * bpp
                for ch in range(bpp):
                    img[base + ch:base + ch + (pw - 1) * dx * bpp + 1:dx * bpp] = row[ch::bpp]
        for y in range(h):
            yield bytes(img[y * stride:(y + 1) * stride])

    if ctype == 3:
        pal = [tuple(plte[3 * i:3 * i + 3]) if 3 * i + 3 <= len(plte) else (0, 0, 0) for i in range(256)]
        tables = [bytes(p[k] for p in pal) for k in range(3)]
        alpha_table = bytes(trns[i] if i < len(trns) else 255 for i in range(256)) if trns else None

    def pixels():
        for row in full_rows():
            if row is None:
                raise ValueError("bad PNG filter")
            if depth == 16:
                row = row[0::2]
            if ctype == 2:
                yield bytes(row), None
                continue
            rgb = bytearray(3 * w)
            if ctype == 6:
                for k in range(3):
                    rgb[k::3] = row[k::4]
                yield bytes(rgb), bytes(row[3::4])
            elif ctype == 4:
                for k in range(3):
                    rgb[k::3] = row[0::2]
                yield bytes(rgb), bytes(row[1::2])
            elif ctype == 0:
                for k in range(3):
                    rgb[k::3] = row
                yield bytes(rgb), None
            else:
                row = bytes(row)
                for k in range(3):
                    rgb[k::3] = row.translate(tables[k])
                yield bytes(rgb), (row.translate(alpha_table) if alpha_table else None)
    return w, h, pixels()


def png_decode(data, max_pixels=MAX_PNG_PIXELS):
    """(w, h, rgb bytes, alpha bytes or None) of a PNG (8 or 16 bits, interlaced or not); None for anything else."""
    got = png_rows(data, max_pixels)
    if not got:
        return None
    w, h, rows = got
    rgb, alpha = bytearray(), bytearray()
    has_alpha = False
    try:
        for c, a in rows:
            rgb += c
            if a is not None:
                has_alpha = True
                alpha += a
    except ValueError:
        return None
    return w, h, bytes(rgb), (bytes(alpha) if has_alpha else None)


# --- PNG: drawing ----------------------------------------------------------------------------------------------

SUB = 4  # rows of samples in a row of pixels


def coverage(contours, width, height):
    """For each row of pixels a shape covers: (y, x0, [coverage from 0 to 1 of the pixels from x0]). Non-zero
    winding (TrueType's rule and the one used for every mark here)."""
    edges = []
    ymin, ymax, xmin, xmax = math.inf, -math.inf, math.inf, -math.inf
    for cont in contours:
        n = len(cont)
        for i in range(n):
            x0, y0 = cont[i]
            x1, y1 = cont[(i + 1) % n]
            xmin, xmax = min(xmin, x0), max(xmax, x0)
            if y0 == y1:
                continue
            d = 1
            if y0 > y1:
                x0, y0, x1, y1, d = x1, y1, x0, y0, -1
            edges.append((y0, y1, x0, (x1 - x0) / (y1 - y0), d))
            ymin, ymax = min(ymin, y0), max(ymax, y1)
    if not edges:
        return
    y_start, y_end = max(0, int(math.floor(ymin))), min(height, int(math.ceil(ymax)))
    bx0, bx1 = max(0, int(math.floor(xmin))), min(width, int(math.ceil(xmax)) + 1)
    if y_start >= y_end or bx0 >= bx1:
        return
    span_w = bx1 - bx0
    edges.sort()
    k, active = 0, []
    frac = 1.0 / SUB
    for py in range(y_start, y_end):
        while k < len(edges) and edges[k][0] < py + 1:
            active.append(edges[k])
            k += 1
        active = [e for e in active if e[1] > py]
        if not active:
            continue
        acc = [0.0] * (span_w + 1)
        dif = [0.0] * (span_w + 2)
        hit = False
        for s in range(SUB):
            sy = py + (s + 0.5) * frac
            xs = sorted((e[2] + (sy - e[0]) * e[3], e[4]) for e in active if e[0] <= sy < e[1])
            wind = 0
            for j in range(len(xs) - 1):
                wind += xs[j][1]
                if not wind:
                    continue
                xa, xb = xs[j][0] - bx0, xs[j + 1][0] - bx0
                if xb <= 0 or xa >= span_w:
                    continue
                xa, xb = max(xa, 0.0), min(xb, float(span_w))
                if xb <= xa:
                    continue
                hit = True
                ia, ib = int(xa), int(xb)
                if ia == ib:
                    acc[ia] += (xb - xa) * frac
                else:
                    acc[ia] += (ia + 1 - xa) * frac
                    dif[ia + 1] += frac
                    dif[ib] -= frac
                    acc[ib] += (xb - ib) * frac
        if hit:
            full = list(accumulate(dif))
            yield py, bx0, [min(1.0, a + f) for a, f in zip(acc[:span_w], full)]


def stroke_quads(points, width):
    """A line of some width as quadrilaterals (one per piece), all turning the same way so that they add up."""
    out = []
    hw = width / 2
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        dx, dy = x1 - x0, y1 - y0
        ln = math.hypot(dx, dy)
        if ln == 0:
            continue
        nx, ny = -dy / ln * hw, dx / ln * hw
        ex, ey = dx / ln * hw * 0.5, dy / ln * hw * 0.5  # a little past each end: the joins close
        out.append([(x0 + nx - ex, y0 + ny - ey), (x1 + nx + ex, y1 + ny + ey), (x1 - nx + ex, y1 - ny + ey),
                    (x0 - nx - ex, y0 - ny - ey)])
    return [q if area(q) > 0 else q[::-1] for q in out]


def area(poly):
    return sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(poly, poly[1:] + poly[:1])) / 2


class Raster:
    """Pixels of a page (RGB), drawn into with coverage (anti-aliased edges)."""

    def __init__(self, w, h, bg):
        self.w, self.h = w, h
        self.buf = bytearray(bytes(rgb(bg)) * (w * h))
        self.glyphs = {}

    def blend_row(self, y, x0, cov, colour):
        r, g, b = colour
        buf = self.buf
        base = (y * self.w + x0) * 3
        solid = bytes((r, g, b))
        for i, a in enumerate(cov):
            if a <= 0.004:
                continue
            o = base + 3 * i
            if a >= 0.996:
                buf[o:o + 3] = solid
            else:
                ia = 1 - a
                buf[o] = int(buf[o] * ia + r * a + 0.5)
                buf[o + 1] = int(buf[o + 1] * ia + g * a + 0.5)
                buf[o + 2] = int(buf[o + 2] * ia + b * a + 0.5)

    def fill(self, contours, colour):
        col = rgb(colour)
        for y, x0, cov in coverage(contours, self.w, self.h):
            self.blend_row(y, x0, cov, col)

    def rect(self, x, y, w, h, colour):
        x0, x1 = max(0, round(x)), min(self.w, round(x + w))
        y0, y1 = max(0, round(y)), min(self.h, round(y + h))
        if x1 <= x0:
            x1 = min(self.w, x0 + 1) if w > 0.3 else x0
        if y1 <= y0:
            y1 = min(self.h, y0 + 1) if h > 0.3 else y0
        if x1 <= x0 or y1 <= y0:
            return
        run = bytes(rgb(colour)) * (x1 - x0)
        for yy in range(y0, y1):
            o = (yy * self.w + x0) * 3
            self.buf[o:o + len(run)] = run

    def text(self, x, y, s, size, colour, bold):
        f = font(bold)
        if f is None:
            return
        col = rgb(colour)
        scale = size / f.upem
        pen = x
        for ch in s:
            gid = f.gid(ch)
            frac = round((pen - math.floor(pen)) * 3) / 3
            key = (id(f), gid, round(size * 4), frac)
            if key not in self.glyphs:
                conts = [[(frac + gx * scale, -gy * scale) for gx, gy in cont] for cont in f.outline(gid)]
                self.glyphs[key] = self.glyph_mask(conts)
            mask = self.glyphs[key]
            if mask:
                ox, oy, rows = mask
                bx, by = int(math.floor(pen)) + ox, int(round(y)) + oy
                for dy, (dx, cov) in enumerate(rows):
                    yy = by + dy
                    if 0 <= yy < self.h and cov:
                        xx = bx + dx
                        if xx < 0:
                            cov = cov[-xx:]
                            xx = 0
                        if xx + len(cov) > self.w:
                            cov = cov[:max(0, self.w - xx)]
                        if cov:
                            self.blend_row(yy, xx, cov, col)
            pen += f.advances[gid] * scale

    @staticmethod
    def glyph_mask(conts):
        """A glyph's coverage, its outline moved so that it starts at (0, 0): (dx, dy, [(x0, row)])."""
        pts = [p for c in conts for p in c]
        if not pts:
            return None
        mx, my = math.floor(min(p[0] for p in pts)), math.floor(min(p[1] for p in pts))
        moved = [[(px - mx, py - my) for px, py in c] for c in conts]
        h = int(math.ceil(max(p[1] for p in pts) - my)) + 1
        w = int(math.ceil(max(p[0] for p in pts) - mx)) + 2
        rows = [(0, [])] * h
        for yy, x0, cov in coverage(moved, w, h):
            rows[yy] = (x0, cov)
        return mx, my, rows

    def image(self, x, y, w, h, data, name):
        x0, y0 = max(0, int(round(x))), max(0, int(round(y)))
        x1, y1 = min(self.w, int(round(x + w))), min(self.h, int(round(y + h)))
        if x1 <= x0 or y1 <= y0:
            return
        pic = png_decode(data) if data[:4] == b"\x89PNG" else None
        if not pic:
            self.placeholder(x, y, w, h, name)
            return
        pw, ph, pix, alpha = pic
        dw = x1 - x0
        xs = [min(pw - 1, int((xx + 0.5 - x) * pw / w)) for xx in range(x0, x1)]
        for yy in range(y0, y1):
            sy = min(ph - 1, max(0, int((yy + 0.5 - y) * ph / h)))
            o = (yy * self.w + x0) * 3
            if alpha is None:
                row = bytearray(3 * dw)
                for i, sx in enumerate(xs):
                    p = 3 * (sy * pw + sx)
                    row[3 * i:3 * i + 3] = pix[p:p + 3]
                self.buf[o:o + 3 * dw] = row
            else:
                for i, sx in enumerate(xs):
                    a = alpha[sy * pw + sx] / 255
                    if a <= 0:
                        continue
                    p = 3 * (sy * pw + sx)
                    q = o + 3 * i
                    for ch in range(3):
                        self.buf[q + ch] = int(self.buf[q + ch] * (1 - a) + pix[p + ch] * a + 0.5)

    def placeholder(self, x, y, w, h, name):
        """A photo this drawing does not decode (a JPEG): a framed box with its name."""
        self.rect(x, y, w, h, "#e8e8e8")
        lw = max(1, round(min(w, h) / 150))
        for (a, b, c, d) in ((x, y, w, lw), (x, y + h - lw, w, lw), (x, y, lw, h), (x + w - lw, y, lw, h)):
            self.rect(a, b, c, d, "#9a9a9a")
        size = max(8.0, min(h / 10, w / 14))
        label = ellipsis(name or "photo", size, w - 2 * size)
        self.text(x + (w - measure(label, size)) / 2, y + h / 2 + size / 3, label, size, "#555555", False)

    def rows(self):
        stride = self.w * 3
        return [self.buf[i:i + stride] for i in range(0, len(self.buf), stride)]


def to_png(c, scale=1.0):
    """The canvas drawn as PNG bytes, `scale` pixels to a point."""
    w, h = max(1, int(round(c.w * scale))), max(1, int(round(c.h * scale)))
    r = Raster(w, h, c.bg or "#ffffff")
    for op in c.ops:
        kind = op[0]
        if kind == "rect":
            _, x, y, rw, rh, fill, stroke, width = op
            if fill:
                r.rect(x * scale, y * scale, rw * scale, rh * scale, fill)
            if stroke:
                lw = max(1.0, width * scale)
                for (a, b, cw, ch) in ((x, y, rw, 0), (x, y + rh, rw, 0), (x, y, 0, rh), (x + rw, y, 0, rh)):
                    r.rect(a * scale - lw / 2, b * scale - lw / 2, cw * scale + lw, ch * scale + lw, stroke)
        elif kind == "line":
            pts = [(x * scale, y * scale) for x, y in op[1]]
            lw = max(0.8, op[3] * scale)
            if len(pts) == 2 and (pts[0][0] == pts[1][0] or pts[0][1] == pts[1][1]) and lw <= 1.5:
                (xa, ya), (xb, yb) = pts
                r.rect(min(xa, xb) - lw / 2, min(ya, yb) - lw / 2, abs(xb - xa) + lw, abs(yb - ya) + lw, op[2])
            else:
                r.fill(stroke_quads(pts, lw), op[2])
        elif kind == "poly":
            r.fill([[(x * scale, y * scale) for x, y in op[1]]], op[2])
        elif kind == "text":
            _, x, y, t, size, colour, bold, anchor = op
            r.text(text_x(op) * scale, y * scale, t, size * scale, colour, bold)
        elif kind == "image":
            _, x, y, iw, ih, data, name = op
            r.image(x * scale, y * scale, iw * scale, ih * scale, data, name)
    return png_bytes(w, h, r.rows())


# --- The trace (office.log) ------------------------------------------------------------------------------------

STEPS = {"chart_svg", "chart_png", "slide_png", "slides_pdf", "sheet_pdf", "pdftoppm", "libreoffice", "show",
         "export", "chart_ref", "slide_text"}
EVENTS = {"ok", "fail", "fallback", "trim", "refuse"}
WORDS = re.compile(r"[a-z0-9_]{1,24}")
EXTRA = {"engine", "kind", "format", "why", "app"}
NUMBERS = {"s", "pages", "bytes", "n", "of", "chars", "points", "cells", "pictures_lost", "layout_s"}


def state_root():
    return os.environ.get("FALKEN_STATE") or os.path.join(
        os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state"), "falken")


def trace_path():
    """office.log in Falken's state folder (next to mail.log), where OSYR's report reads it."""
    return os.path.join(state_root(), "office.log")


def trace(event, step, **extra):
    """One line in office.log: fixed words and numbers only (anything else is left out). A write that fails is
    skipped: a trace never costs the drawing its work."""
    entry = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "pid": os.getpid(),
             "event": event if event in EVENTS else "?", "step": step if step in STEPS else "?"}
    for k, v in extra.items():
        if k in NUMBERS and isinstance(v, (int, float)) and not isinstance(v, bool):
            entry[k] = round(v, 2) if isinstance(v, float) else v
        elif k in EXTRA and isinstance(v, str) and WORDS.fullmatch(v):
            entry[k] = v
        elif k == "error" and isinstance(v, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]{0,60}", v):
            entry[k] = v
        elif k == "error" and isinstance(v, BaseException):
            entry[k] = type(v).__name__
    try:
        path = trace_path()
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                     0o600)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                return
            if st.st_size > TRACE_MAX:
                fcntl.flock(fd, fcntl.LOCK_EX)
                try:
                    now = os.lstat(path)
                    if (now.st_ino, now.st_dev) == (st.st_ino, st.st_dev):
                        os.replace(path, path + ".old")
                finally:
                    fcntl.flock(fd, fcntl.LOCK_UN)
            os.write(fd, (json.dumps(entry) + "\n").encode())
        finally:
            os.close(fd)
    except OSError:
        pass


class timed:
    """with timed("chart_png", kind="bar") as t: ...; t.extra["bytes"] = n — one trace line, ok or fail with the
    error's class (the error goes on)."""

    def __init__(self, step, **extra):
        self.step, self.extra = step, dict(extra)

    def __enter__(self):
        self.start = time.monotonic()
        return self

    def __exit__(self, kind, value, tb):
        s = time.monotonic() - self.start
        if kind is None:
            trace(self.extra.pop("event", "ok"), self.step, s=s, **self.extra)
        else:
            trace("fail", self.step, s=s, error=kind.__name__, **self.extra)
        return False
