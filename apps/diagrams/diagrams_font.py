"""Diagrams: the letters, from a TrueType font file, with the standard library alone.

The layout measures every label with the font's own widths, and the PNG writer draws each letter from its outline
(the quadratic curves of the 'glyf' table, flattened into short lines). The font is DejaVu Sans, which OSYR's image
carries (/usr/share/fonts/dejavu); DIAGRAMS_FONT names another file. With no font at all, widths are estimated and
only the PNG cannot be made (SVG and PDF name a font the viewer has).
"""
import os
import struct

PLACES = ("/usr/share/fonts/dejavu", "/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/TTF",
          "/usr/share/fonts/dejavu-sans-fonts", "/usr/local/share/fonts")
MAX_FONT = 30 << 20
_FONTS = {}


class FontError(ValueError):
    pass


def font_path(bold=False):
    name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    given = os.environ.get("DIAGRAMS_FONT_BOLD" if bold else "DIAGRAMS_FONT")
    if given:
        return given if os.path.isfile(given) else None
    for d in PLACES:
        p = os.path.join(d, name)
        if os.path.isfile(p):
            return p
    return None


def font(bold=False):
    """The font (bold: its bold face, or the regular one), or None when there is no font file."""
    if bold in _FONTS:
        return _FONTS[bold]
    path = font_path(bold)
    f = None
    if path:
        try:
            f = Font(path)
        except (OSError, FontError, struct.error, IndexError):
            f = None
    if f is None and bold:
        f = font(False)
    _FONTS[bold] = f
    return f


class Font:
    def __init__(self, path):
        with open(path, "rb") as fh:
            data = fh.read(MAX_FONT + 1)
        if len(data) > MAX_FONT or len(data) < 12:
            raise FontError("not a font")
        self.data = data
        n = struct.unpack_from(">H", data, 4)[0]
        self.tables = {}
        for i in range(n):
            tag, _, off, length = struct.unpack_from(">4sIII", data, 12 + 16 * i)
            if off + length > len(data):
                raise FontError("a table beyond the end")
            self.tables[tag.decode("latin-1")] = (off, length)
        for need in ("head", "maxp", "hhea", "hmtx", "cmap", "loca", "glyf"):
            if need not in self.tables:
                raise FontError(f"no {need} table")
        head = self.tables["head"][0]
        self.upm = struct.unpack_from(">H", data, head + 18)[0] or 2048
        self.long_loca = struct.unpack_from(">h", data, head + 50)[0] == 1
        self.glyphs = struct.unpack_from(">H", data, self.tables["maxp"][0] + 4)[0]
        hhea = self.tables["hhea"][0]
        self.ascent, self.descent = struct.unpack_from(">hh", data, hhea + 4)
        self.metrics = struct.unpack_from(">H", data, hhea + 34)[0]
        self.cmap = self._cmap()
        self._adv = {}
        self._outline = {}

    # --- characters to glyphs ---
    def _cmap(self):
        data, (base, _) = self.data, self.tables["cmap"]
        n = struct.unpack_from(">H", data, base + 2)[0]
        best = None
        for i in range(n):
            plat, enc, off = struct.unpack_from(">HHI", data, base + 4 + 8 * i)
            fmt = struct.unpack_from(">H", data, base + off)[0]
            rank = {(3, 10, 12): 0, (0, 4, 12): 1, (3, 1, 4): 2, (0, 3, 4): 3}.get((plat, enc, fmt))
            if rank is None and fmt in (4, 12):
                rank = 5
            if rank is not None and (best is None or rank < best[0]):
                best = (rank, base + off, fmt)
        if best is None:
            raise FontError("no usable cmap")
        _, off, fmt = best
        m = {}
        if fmt == 12:
            groups = struct.unpack_from(">I", data, off + 12)[0]
            for g in range(groups):
                start, end, gid = struct.unpack_from(">III", data, off + 16 + 12 * g)
                if end - start > 0x30000:
                    continue
                for c in range(start, end + 1):
                    m[c] = gid + c - start
        else:
            segs = struct.unpack_from(">H", data, off + 6)[0] // 2
            ends = off + 14
            starts = ends + 2 * segs + 2
            deltas = starts + 2 * segs
            ranges = deltas + 2 * segs
            for s in range(segs):
                end = struct.unpack_from(">H", data, ends + 2 * s)[0]
                start = struct.unpack_from(">H", data, starts + 2 * s)[0]
                delta = struct.unpack_from(">h", data, deltas + 2 * s)[0]
                ro = struct.unpack_from(">H", data, ranges + 2 * s)[0]
                if start > end:
                    continue
                for c in range(start, min(end, 0xFFFE) + 1):
                    if ro == 0:
                        g = (c + delta) & 0xFFFF
                    else:
                        at = ranges + 2 * s + ro + 2 * (c - start)
                        g = struct.unpack_from(">H", data, at)[0] if at + 2 <= len(data) else 0
                        if g:
                            g = (g + delta) & 0xFFFF
                    if g:
                        m[c] = g
        return m

    def gid(self, ch):
        return self.cmap.get(ord(ch), self.cmap.get(0xFFFD, 0))

    def advance(self, gid):
        a = self._adv.get(gid)
        if a is None:
            i = min(gid, self.metrics - 1)
            a = struct.unpack_from(">H", self.data, self.tables["hmtx"][0] + 4 * i)[0]
            self._adv[gid] = a
        return a

    def width(self, text, size):
        return sum(self.advance(self.gid(c)) for c in text) * size / self.upm

    # --- outlines ---
    def _loca(self, gid):
        base = self.tables["loca"][0]
        if self.long_loca:
            a, b = struct.unpack_from(">II", self.data, base + 4 * gid)
        else:
            a, b = (2 * x for x in struct.unpack_from(">HH", self.data, base + 2 * gid))
        return a, b

    def outline(self, gid, depth=0):
        """The glyph's contours, each a list of (x, y) in font units (y up), curves flattened."""
        got = self._outline.get(gid)
        if got is not None:
            return got
        contours = []
        if 0 <= gid < self.glyphs and depth < 6:
            a, b = self._loca(gid)
            if b > a:
                off = self.tables["glyf"][0] + a
                n = struct.unpack_from(">h", self.data, off)[0]
                contours = self._simple(off, n) if n >= 0 else self._composite(off, depth)
        self._outline[gid] = contours
        return contours

    def _simple(self, off, n):
        data = self.data
        p = off + 10
        ends = list(struct.unpack_from(f">{n}H", data, p))
        p += 2 * n
        ilen = struct.unpack_from(">H", data, p)[0]
        p += 2 + ilen
        count = (ends[-1] + 1) if ends else 0
        flags = []
        while len(flags) < count:
            f = data[p]
            p += 1
            flags.append(f)
            if f & 8:
                r = data[p]
                p += 1
                flags.extend([f] * r)
        flags = flags[:count]
        xs, x = [], 0
        for f in flags:
            if f & 2:
                d = data[p]
                p += 1
                x += d if f & 16 else -d
            elif not f & 16:
                x += struct.unpack_from(">h", data, p)[0]
                p += 2
            xs.append(x)
        ys, y = [], 0
        for f in flags:
            if f & 4:
                d = data[p]
                p += 1
                y += d if f & 32 else -d
            elif not f & 32:
                y += struct.unpack_from(">h", data, p)[0]
                p += 2
            ys.append(y)
        contours, start = [], 0
        for end in ends:
            pts = [(xs[i], ys[i], bool(flags[i] & 1)) for i in range(start, end + 1)]
            start = end + 1
            if len(pts) >= 2:
                contours.append(flatten(pts))
        return contours

    def _composite(self, off, depth):
        data, p, out = self.data, off + 10, []
        while True:
            flags, gid = struct.unpack_from(">HH", data, p)
            p += 4
            if flags & 1:
                a1, a2 = struct.unpack_from(">hh" if flags & 2 else ">HH", data, p)
                p += 4
            else:
                a1, a2 = struct.unpack_from(">bb" if flags & 2 else ">BB", data, p)
                p += 2
            sx = sy = 1.0
            m01 = m10 = 0.0
            if flags & 8:
                sx = sy = struct.unpack_from(">h", data, p)[0] / 16384
                p += 2
            elif flags & 0x40:
                sx, sy = (v / 16384 for v in struct.unpack_from(">hh", data, p))
                p += 4
            elif flags & 0x80:
                sx, m01, m10, sy = (v / 16384 for v in struct.unpack_from(">hhhh", data, p))
                p += 8
            dx, dy = (a1, a2) if flags & 2 else (0, 0)
            for c in self.outline(gid, depth + 1):
                out.append([(x * sx + y * m10 + dx, x * m01 + y * sy + dy) for x, y in c])
            if not flags & 0x20:
                break
        return out


def flatten(pts, steps=4):
    """A TrueType contour (points on and off the curve) as straight lines."""
    n = len(pts)
    # start at a point on the curve (or the middle of the first two off points)
    first = next((i for i, p in enumerate(pts) if p[2]), None)
    if first is None:
        x0, y0 = (pts[0][0] + pts[1][0]) / 2, (pts[0][1] + pts[1][1]) / 2
        pts = [(x0, y0, True)] + pts
        n += 1
        first = 0
    seq = pts[first:] + pts[:first] + [pts[first]]
    out = [(seq[0][0], seq[0][1])]
    ctrl = None
    for x, y, on in seq[1:]:
        if on:
            if ctrl is None:
                out.append((x, y))
            else:
                quad(out, ctrl, (x, y), steps)
                ctrl = None
        else:
            if ctrl is not None:
                mid = ((ctrl[0] + x) / 2, (ctrl[1] + y) / 2)
                quad(out, ctrl, mid, steps)
            ctrl = (x, y)
    return out


def quad(out, c, e, steps):
    sx, sy = out[-1]
    for i in range(1, steps + 1):
        t = i / steps
        u = 1 - t
        out.append((u * u * sx + 2 * u * t * c[0] + t * t * e[0], u * u * sy + 2 * u * t * c[1] + t * t * e[1]))


def text_width(text, size, bold=False):
    f = font(bold)
    if f is None:
        return len(text) * size * (0.66 if bold else 0.6)
    return f.width(text, size)
