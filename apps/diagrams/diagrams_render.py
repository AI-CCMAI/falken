"""Diagrams: a drawing written as SVG, PNG or PDF, with the standard library alone.

Every writer starts from the same list of marks (`marks()`): filled and stroked outlines in the drawing's units
(pixels), and pieces of text. SVG writes them as they are, with the text as text. PNG fills them on a grid of pixels
itself (scanlines with four samples a row and the exact share of each pixel across, which smooths the edges), the
letters drawn from the font's outlines (diagrams_font). PDF writes them as a page of paths, the letters as their
outlines too, so that it needs no font inside the file and any language prints.

TODO(office-render): once the shared renderer of the office applications (branch office-render) is merged, PDF goes
through its PDF writer (`pdf()` below is the only place to change): this one is a minimal page of its own.
"""
import math
import re
import struct
import zlib

from diagrams_font import font, text_width
import diagrams_typed as typed
from diagrams_layout import LINE, ellipse, outline_of, rounded

SANS = "DejaVu Sans, Helvetica, Arial, sans-serif"
MAX_PIXELS = 24_000_000


class RenderError(ValueError):
    pass


# --- Marks ---------------------------------------------------------------------------------------

def text_marks(lines, cx, top, size, colour, bold=False, bold_lines=0, anchor="middle", sizes=None):
    marks = []
    y = top
    for i, t in enumerate(lines):
        sz = sizes[i] if sizes else size
        b = bold or i < bold_lines
        y += sz * LINE
        marks.append(("text", cx, y - sz * LINE * 0.27, t, sz, b, colour, anchor))
    return marks


def text_height(lines, size, sizes=None):
    return sum((sizes[i] if sizes else size) * LINE for i in range(len(lines)))


def arrow_head(p, q, length=10.0, half=4.6):
    """The triangle of an arrow head pointing from p to q (its tip at q), and the point the line stops at."""
    dx, dy = q[0] - p[0], q[1] - p[1]
    d = math.hypot(dx, dy) or 1.0
    ux, uy = dx / d, dy / d
    bx, by = q[0] - ux * length, q[1] - uy * length
    return [q, (bx - uy * half, by + ux * half), (bx + uy * half, by - ux * half)], (bx + ux * 1.0, by + uy * 1.0)


def marks(d):
    """The drawing as marks, in the order they are drawn."""
    out = [("fill", [[(0, 0), (d["width"], 0), (d["width"], d["height"]), (0, d["height"])]], "#ffffff")]
    for g in d["groups"]:
        gm = typed.group_marks(g, text_marks)
        if gm is not None:
            out += gm
            continue
        out.append(("shape", rounded(g["x"], g["y"], g["w"], g["h"], 8, 4), g.get("fill", "#f7f7f7"),
                    g.get("stroke", "#9e9e9e"), 1.2, True))
        out.append(("text", g["x"] + 12, g["y"] + 20, g["name"], 12, True, "#333333", "start"))
    for f in d.get("frames", []):
        out += frame_marks(f)[:1]
    nodes = {n["id"]: n for n in d["nodes"]}
    for n in d["nodes"]:
        if n.get("shape") == "lifeline":
            hx = n["x"] + n["w"] / 2
            out.append(("line", [(hx, n["y"] + n["header"]), (hx, n["y"] + n["h"])], "#888888", 1.2, True))
    for a in d.get("activations", []):
        out.append(("shape", typed.rect(a["x"], a["y"], a["w"], a["h"]), "#eef3fb", "#555555", 1.1, False))
    for e in d["edges"]:
        if e.get("invisible") or len(e["points"]) < 2:
            continue
        pts = list(e["points"])
        heads = []
        stroke = e.get("stroke", "#4d4d4d")
        end_kind = e.get("head_end", "block" if e.get("heads") in ("end", "both") else None)
        start_kind = e.get("head_start", "block" if e.get("heads") == "both" else None)
        for kind, i, j in ((end_kind, -2, -1), (start_kind, 1, 0)):
            if not kind:
                continue
            if kind == "block":
                tri, stop = arrow_head(pts[i], pts[j])
                heads.append(("fill", [tri], stroke))
            else:
                ms, stop = typed.edge_head(kind, pts[i], pts[j])
                heads += ms or []
            pts[j] = stop
        out.append(("line", pts, stroke, e.get("width", 1.4), bool(e.get("dashed"))))
        out += heads
    for n in d["nodes"]:
        s = n.get("shape")
        if s == "lifeline":
            if n.get("actor"):
                ah = min(n["header"] - 16, 46)
                out += typed.actor_marks(n["x"] + n["w"] / 2 - ah * 0.32, n["y"] + 2, ah * 0.64, ah)
                out += text_marks(n["lines"], n["x"] + n["w"] / 2, n["y"] + ah + 2, n["font"], n["text"],
                                  n.get("bold"))
                continue
            box = dict(n, h=n["header"], shape="box")
            out.append(("shape", outline_of(box)[0], n["fill"], n["stroke"], 1.3, False))
            th = text_height(n["lines"], n["font"])
            out += text_marks(n["lines"], n["x"] + n["w"] / 2, n["y"] + (n["header"] - th) / 2, n["font"], n["text"],
                              n.get("bold"))
            continue
        special = typed.node_marks(n, text_marks, text_height) if n.get("type") or s in (
            "icon", "class", "final", "bar", "ellipse", "state", "person", "c4box", "c4db") else None
        if special is not None:
            out += special
            continue
        shape, over = outline_of(n)
        if s != "text":
            out.append(("shape", shape, n["fill"], n["stroke"], 1.3 if s != "dot" else 2, False))
        for o in over:
            out.append(("line", o, n["stroke"], 1.3, False))
        if n.get("lines") and any(n["lines"]):
            bl = n.get("bold_lines", 0)
            sizes = [n["font"] + 1 if i < bl else n["font"] for i in range(len(n["lines"]))] if bl else None
            th = text_height(n["lines"], n["font"], sizes)
            top = n["y"] + (n["h"] - th) / 2 + (4 if s == "database" else 0)
            out += text_marks(n["lines"], n["x"] + n["w"] / 2, top, n["font"], n["text"], n.get("bold"), bl,
                              sizes=sizes)
    for f in d.get("frames", []):
        out += frame_marks(f)[1:]
    for e in d["edges"]:
        if not e.get("label") or not e.get("label_at"):
            continue
        lx, ly = e["label_at"]
        w, h = e["label_size"]
        if e.get("label_bg", True):
            out.append(("fill", [rounded(lx - w / 2 - 2, ly - h / 2, w + 4, h, 3, 2)], "#ffffff"))
        out += text_marks(e["label_lines"], lx, ly - h / 2 + 1, 11, "#333333")
    for e in d["edges"]:
        for text, (x, y) in end_labels(e):
            out.append(("text", x, y, text, 11, False, "#333333", "middle"))
    for nt in d.get("notes", []):
        k = 10
        x, y, w, h = nt["x"], nt["y"], nt["w"], nt["h"]
        out.append(("shape", [(x, y), (x + w - k, y), (x + w, y + k), (x + w, y + h), (x, y + h)], "#fff9c4",
                    "#a39200", 1.1, False))
        out.append(("line", [(x + w - k, y), (x + w - k, y + k), (x + w, y + k)], "#a39200", 1.1, False))
        out += text_marks(nt["lines"], x + 8, y + 5, 11, "#333333", anchor="start")
    if d.get("title"):
        t = d["title"]
        out += text_marks(t["lines"], t["x"], t["y"], 18, "#1a1a1a", True, anchor="start")
    return out


def frame_marks(f):
    """A sequence diagram's frame: its box, its word in a tab at the top left, and its dashed else lines."""
    x, y, w, h = f["x"], f["y"], f["w"], f["h"]
    out = [("shape", typed.rect(x, y, w, h), "none", "#555555", 1.2, False)]
    tw = typed.text_width(f["tag"], 11, True) + 18
    out.append(("shape", [(x, y), (x + tw, y), (x + tw, y + 12), (x + tw - 8, y + 20), (x, y + 20)], "#eceff1",
                "#555555", 1.1, False))
    out.append(("text", x + 6, y + 14.5, f["tag"], 11, True, "#333333", "start"))
    for yy, label in f["else"]:
        out.append(("line", [(x, yy), (x + w, yy)], "#555555", 1.1, True))
        if label:
            lw = typed.text_width(label, 11)
            out.append(("fill", [rounded(x + 4, yy + 3, lw + 8, 15, 2, 2)], "#ffffff"))
            out.append(("text", x + 8, yy + 14, label, 11, False, "#333333", "start"))
    return out


def end_labels(e):
    """A line's words at its ends (the multiplicities of a UML association): beside each end, off the line."""
    ends = e.get("ends")
    pts = e.get("points") or []
    if not ends or len(pts) < 2:
        return []
    out = []
    for text, (p, q) in zip(ends, ((pts[0], pts[1]), (pts[-1], pts[-2]))):
        if not text:
            continue
        dx, dy = q[0] - p[0], q[1] - p[1]
        d = math.hypot(dx, dy) or 1.0
        ux, uy = dx / d, dy / d
        along, off = 18, 10 + typed.text_width(text, 11) / 2
        x = p[0] + ux * along - uy * off
        y = p[1] + uy * along + ux * 10 + 4
        out.append((text, (x, y)))
    return out


# --- SVG -----------------------------------------------------------------------------------------

def esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))


def pts_attr(pts):
    return " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)


def paint(c):
    """A colour as SVG and the rasteriser take it: #rrggbb or none (anything else would be a hole in an attribute)."""
    if c == "none":
        return c
    c = str(c or "")
    if re.fullmatch(r"#[0-9a-fA-F]{6}", c):
        return c.lower()
    if re.fullmatch(r"#[0-9a-fA-F]{3}", c):
        return "#" + "".join(x * 2 for x in c[1:].lower())
    return "#000000"


def num_attr(v):
    try:
        return f"{float(v):g}"
    except (TypeError, ValueError):
        return "1"


def svg(d):
    w, h = int(d["width"]), int(d["height"])
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">']
    for m in marks(d):
        if m[0] == "fill":
            for c in m[1]:
                out.append(f'<polygon points="{pts_attr(c)}" fill="{paint(m[2])}"/>')
        elif m[0] == "shape":
            fill, stroke = paint(m[2]), paint(m[3])
            out.append(f'<polygon points="{pts_attr(m[1])}" fill="{fill}" stroke="{stroke}" stroke-width="{num_attr(m[4])}"'
                       + (' stroke-dasharray="6 4"' if m[5] else "") + "/>")
        elif m[0] == "line":
            out.append(f'<polyline points="{pts_attr(m[1])}" fill="none" stroke="{paint(m[2])}" stroke-width="{num_attr(m[3])}" '
                       'stroke-linejoin="round"' + (' stroke-dasharray="6 4"' if m[4] else "") + "/>")
        elif m[0] == "text":
            _, x, y, t, size, bold, colour, anchor = m
            anchor = anchor if anchor in ("start", "middle", "end") else "middle"
            out.append(f'<text x="{x:.1f}" y="{y:.1f}" font-family="{SANS}" font-size="{num_attr(size)}"'
                       + (' font-weight="bold"' if bold else "") + f' fill="{paint(colour)}" text-anchor="{anchor}">'
                       f"{esc(t)}</text>")
    out.append("</svg>")
    return "\n".join(out).encode("utf-8")


# --- Shapes into pixels ----------------------------------------------------------------------------

def rgb(colour):
    c = paint(colour).lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def oriented(c):
    a = 0.0
    for (x0, y0), (x1, y1) in zip(c, c[1:] + c[:1]):
        a += x0 * y1 - x1 * y0
    return c if a >= 0 else c[::-1]


def stroke_outlines(pts, width, closed=False, dashed=False):
    """A line of some width as outlines that the nonzero rule joins: one per piece, a round joint at each corner."""
    if dashed:
        pieces = dashes(pts + ([pts[0]] if closed else []), 6.0, 4.0)
        closed = False
    else:
        pieces = [pts + ([pts[0]] if closed else [])]
    hw = width / 2
    out = []
    for piece in pieces:
        for (x0, y0), (x1, y1) in zip(piece, piece[1:]):
            dx, dy = x1 - x0, y1 - y0
            ln = math.hypot(dx, dy)
            if ln < 1e-6:
                continue
            nx, ny = -dy / ln * hw, dx / ln * hw
            out.append(oriented([(x0 + nx, y0 + ny), (x1 + nx, y1 + ny), (x1 - nx, y1 - ny), (x0 - nx, y0 - ny)]))
        for p in piece[1:-1]:
            out.append(oriented(ellipse(p[0], p[1], hw, hw, 8)))
    return out


def dashes(pts, on, off):
    out, cur, left, drawing = [], [pts[0]], on, True
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        seg = math.hypot(x1 - x0, y1 - y0)
        pos = 0.0
        while seg - pos > left:
            pos += left
            t = pos / seg
            p = (x0 + (x1 - x0) * t, y0 + (y1 - y0) * t)
            if drawing:
                cur.append(p)
                out.append(cur)
            cur = [p]
            drawing = not drawing
            left = on if drawing else off
        left -= seg - pos
        if drawing:
            cur.append((x1, y1))
        else:
            cur = [(x1, y1)]
    if drawing and len(cur) > 1:
        out.append(cur)
    return out


def glyph_outlines(text, x, y, size, bold, anchor):
    f = font(bold)
    if f is None:
        raise RenderError("NO_FONT")
    k = size / f.upm
    w = f.width(text, size)
    if anchor == "middle":
        x -= w / 2
    elif anchor == "end":
        x -= w
    out = []
    for ch in text:
        g = f.gid(ch)
        for c in f.outline(g):
            out.append([(x + gx * k, y - gy * k) for gx, gy in c])
        x += f.advance(g) * k
    return out


class Raster:
    SUB = 4

    def __init__(self, width, height, scale):
        self.s = scale
        self.W, self.H = max(1, math.ceil(width * scale)), max(1, math.ceil(height * scale))
        if self.W * self.H > MAX_PIXELS:
            raise RenderError("TOO_BIG")
        self.px = bytearray(b"\xff" * (self.W * self.H * 3))

    def fill(self, contours, colour, alpha=1.0):
        s, W, H, S = self.s, self.W, self.H, self.SUB
        segs = []
        minx, maxx = math.inf, -math.inf
        for c in contours:
            m = len(c)
            for i in range(m):
                x0, y0 = c[i][0] * s, c[i][1] * s
                x1, y1 = c[(i + 1) % m][0] * s, c[(i + 1) % m][1] * s
                minx, maxx = min(minx, x0), max(maxx, x0)
                if y0 == y1:
                    continue
                d = 1
                if y0 > y1:
                    x0, y0, x1, y1, d = x1, y1, x0, y0, -1
                segs.append((y0, y1, x0, (x1 - x0) / (y1 - y0), d))
        if not segs:
            return
        segs.sort()
        ylo = max(0, int(segs[0][0]))
        yhi = min(H - 1, int(max(e[1] for e in segs)))
        xlo = max(0, int(minx))
        xhi = min(W - 1, int(maxx) + 1)
        if xlo > xhi or ylo > yhi:
            return
        span = xhi - xlo + 2
        r, g, b = rgb(colour)
        px = self.px
        active, k = [], 0
        full = bytes((r, g, b))
        for row in range(ylo, yhi + 1):
            while k < len(segs) and segs[k][0] < row + 1:
                active.append(segs[k])
                k += 1
            active = [e for e in active if e[1] > row]
            if not active:
                continue
            cov = [0.0] * (span + 1)
            diff = [0] * (span + 1)
            touched_lo, touched_hi = span, -1
            for j in range(S):
                ys = row + (j + 0.5) / S
                xs = sorted((e[2] + (ys - e[0]) * e[3], e[4]) for e in active if e[0] <= ys < e[1])
                wind, xa = 0, 0.0
                for x, dd in xs:
                    if wind == 0:
                        xa = x
                    wind += dd
                    if wind == 0:
                        a = min(max(xa, xlo), xhi + 1) - xlo
                        bb = min(max(x, xlo), xhi + 1) - xlo
                        if bb <= a:
                            continue
                        ia, ib = int(a), int(bb)
                        if ia == ib:
                            cov[ia] += bb - a
                        else:
                            cov[ia] += ia + 1 - a
                            if ib > ia + 1:
                                diff[ia + 1] += 1
                                diff[ib] -= 1
                            if ib <= span:
                                cov[ib] += bb - ib
                        touched_lo = min(touched_lo, ia)
                        touched_hi = max(touched_hi, ib)
            if touched_hi < 0:
                continue
            run = 0
            for i in range(0, touched_lo):
                run += diff[i]
            base = (row * W + xlo) * 3
            i = touched_lo
            last = min(touched_hi, span - 1, W - 1 - xlo)
            while i <= last:
                run += diff[i]
                c = (cov[i] + run) / S
                if c >= 0.999 and alpha >= 1.0:
                    # a run of full pixels: written at once
                    j = i + 1
                    rr = run
                    while j <= last:
                        rr2 = rr + diff[j]
                        if cov[j] != 0.0 or rr2 < S:
                            break
                        rr = rr2
                        j += 1
                    p = base + i * 3
                    px[p:p + (j - i) * 3] = full * (j - i)
                    run = rr
                    i = j
                    continue
                if c > 0.004:
                    c = min(c, 1.0) * alpha
                    p = base + i * 3
                    px[p] = int(px[p] + (r - px[p]) * c)
                    px[p + 1] = int(px[p + 1] + (g - px[p + 1]) * c)
                    px[p + 2] = int(px[p + 2] + (b - px[p + 2]) * c)
                i += 1

    def png(self):
        W, H = self.W, self.H
        rows = bytearray()
        stride = W * 3
        for y in range(H):
            rows.append(0)
            rows += self.px[y * stride:(y + 1) * stride]

        def chunk(tag, data):
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", W, H, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(bytes(rows), 6)) + chunk(b"IEND", b""))


MIN_SCALE = 0.05


def fitting(d, scale):
    """The scale, made smaller until the picture fits MAX_PIXELS (a big diagram is a smaller picture, not an
    error); the Raster still refuses one that does not fit even at MIN_SCALE."""
    w, h = max(float(d["width"]), 1.0), max(float(d["height"]), 1.0)
    scale = max(min(scale, math.sqrt(MAX_PIXELS / (w * h)) * 0.995), MIN_SCALE)
    while math.ceil(w * scale) * math.ceil(h * scale) > MAX_PIXELS and scale * 0.98 >= MIN_SCALE:
        scale *= 0.98
    return scale


def png(d, scale=2.0):
    if font(False) is None:
        raise RenderError("NO_FONT")
    scale = fitting(d, scale)
    r = Raster(d["width"], d["height"], scale)
    for m in marks(d)[1:]:
        if m[0] == "fill":
            r.fill(m[1], m[2])
        elif m[0] == "shape":
            if m[2] != "none":
                r.fill([m[1]], m[2])
            if m[3] != "none":
                r.fill(stroke_outlines(m[1], m[4], closed=True, dashed=m[5]), m[3])
        elif m[0] == "line":
            r.fill(stroke_outlines(m[1], m[3], dashed=m[4]), m[2])
        elif m[0] == "text":
            _, x, y, t, size, bold, colour, anchor = m
            r.fill(glyph_outlines(t, x, y, size, bold, anchor), colour)
    return r.png()


# --- PDF -----------------------------------------------------------------------------------------

def pdf(d):
    """A one-page PDF of the drawing: paths for the shapes and for the letters (no font in the file).
    TODO(office-render): switch to the shared PDF writer when the office-render branch is merged."""
    k = 0.75   # pixels to points
    W, H = d["width"] * k, d["height"] * k
    ops = []

    def P(x, y):
        return f"{x * k:.2f} {H - y * k:.2f}"

    def path(contours, close=True):
        for c in contours:
            ops.append(P(*c[0]) + " m " + " ".join(P(*p) + " l" for p in c[1:]) + (" h" if close else ""))

    def colour(c, op):
        r, g, b = rgb(c)
        return f"{r / 255:.3f} {g / 255:.3f} {b / 255:.3f} {op}"
    use_font = font(False) is not None
    ops.append("1 J 1 j")
    for m in marks(d)[1:]:
        if m[0] == "fill":
            ops.append(colour(m[2], "rg"))
            path(m[1])
            ops.append("f")
        elif m[0] == "shape":
            ops.append(f"{m[4] * k:.2f} w " + ("[4.5 3] 0 d" if m[5] else "[] 0 d"))
            if m[2] != "none":
                ops.append(colour(m[2], "rg"))
            if m[3] != "none":
                ops.append(colour(m[3], "RG"))
            path([m[1]])
            ops.append("B" if m[2] != "none" and m[3] != "none" else ("f" if m[2] != "none" else "S"))
        elif m[0] == "line":
            ops.append(f"{m[3] * k:.2f} w " + ("[4.5 3] 0 d" if m[4] else "[] 0 d") + " " + colour(m[2], "RG"))
            path([m[1]], close=False)
            ops.append("S")
        elif m[0] == "text":
            _, x, y, t, size, bold, col, anchor = m
            ops.append(colour(col, "rg"))
            if use_font:
                path(glyph_outlines(t, x, y, size, bold, anchor))
                ops.append("f")
            else:
                w = len(t) * size * 0.55
                x0 = x - (w / 2 if anchor == "middle" else (w if anchor == "end" else 0))
                txt = t.encode("cp1252", "replace").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")
                ops.append(f"BT /{'F2' if bold else 'F1'} {size * k:.2f} Tf {P(x0, y)} Td (".encode().decode()
                           + txt.decode("latin-1") + ") Tj ET")
    content = zlib.compress("\n".join(ops).encode("latin-1"), 6)
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {W:.2f} {H:.2f}] /Contents 4 0 R "
         "/Resources << /Font << /F1 5 0 R /F2 6 0 R >> >> >>").encode(),
        b"<< /Length " + str(len(content)).encode() + b" /Filter /FlateDecode >>\nstream\n" + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
        b"<< /Producer (Falken Diagrams) >>",
    ]
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R /Info {len(objs)} 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def text_size(text, size, bold=False):
    return text_width(text, size, bold)
