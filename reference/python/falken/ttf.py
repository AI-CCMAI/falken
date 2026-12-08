"""A TrueType font read with the standard library: what drawing text needs (falken.draw) and what a PDF carries
(falken.pdf).

    font = ttf.load(bold=False)          # DejaVu Sans from the system's fonts, or None
    font.advance("Año")                  # width in em (1.0 = the font's size)
    font.outline(gid)                    # [[(x, y), ...] ...] closed contours in font units, y up
    font.subset(gids)                    # a smaller TrueType file with only those glyphs (same glyph numbers)

Only TrueType outlines ('glyf'), which DejaVu (the image's fonts) has. No shaping: one character, one glyph (text is
put in NFC first, so an accented letter is one glyph); no kerning. FALKEN_FONT_DIR names a folder to look in first
('none': no font, as on a system without one).
"""
import os
import struct
import unicodedata

FONT_DIRS = ["/usr/share/fonts/dejavu", "/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/TTF",
             "/usr/share/fonts/truetype", "/usr/share/fonts", "/usr/local/share/fonts"]
NAMES = {False: ("DejaVuSans.ttf",), True: ("DejaVuSans-Bold.ttf",)}
MAX_FONT = 16 << 20

_cache = {}


class FontError(Exception):
    """A font file that cannot be read as TrueType."""


def find(bold=False):
    """The path of the font to use, or None."""
    if os.environ.get("FALKEN_FONT_DIR") == "none":  # (the tests: a system without the font)
        return None
    dirs = ([os.environ["FALKEN_FONT_DIR"]] if os.environ.get("FALKEN_FONT_DIR") else []) + FONT_DIRS
    for d in dirs:
        for name in NAMES[bool(bold)]:
            p = os.path.join(d, name)
            if os.path.isfile(p):
                return p
    for d in dirs:  # one level deeper (a distribution's own layout)
        try:
            subs = sorted(os.listdir(d))
        except OSError:
            continue
        for s in subs:
            for name in NAMES[bool(bold)]:
                p = os.path.join(d, s, name)
                if os.path.isfile(p):
                    return p
    return None


def load(bold=False):
    """The font (kept once read), or None when there is none on this system."""
    path = find(bold)
    if not path:
        return None
    if path not in _cache:
        with open(path, "rb") as fh:
            data = fh.read(MAX_FONT + 1)
        if len(data) > MAX_FONT:
            raise FontError("the font file is too big")
        _cache[path] = Font(data, path)
    return _cache[path]


class Font:
    def __init__(self, data, path=""):
        self.data, self.path = data, path
        try:
            self._read()
        except (struct.error, KeyError, IndexError) as e:
            raise FontError(f"{os.path.basename(path)} is not a TrueType font this can read") from e
        self._outlines = {}

    def _read(self):
        d = self.data
        if d[:4] not in (b"\x00\x01\x00\x00", b"true"):
            raise FontError("not a TrueType font")
        n = struct.unpack(">H", d[4:6])[0]
        self.tables = {}
        for i in range(n):
            tag, _, off, length = struct.unpack(">4sIII", d[12 + 16 * i:28 + 16 * i])
            self.tables[tag.decode("latin-1")] = (off, length)
        head = self.table("head")
        self.upem = struct.unpack(">H", head[18:20])[0]
        self.bbox = struct.unpack(">hhhh", head[36:44])
        self.loca_long = struct.unpack(">h", head[50:52])[0] == 1
        hhea = self.table("hhea")
        self.ascent, self.descent = struct.unpack(">hh", hhea[4:8])
        n_hm = struct.unpack(">H", hhea[34:36])[0]
        self.num_glyphs = struct.unpack(">H", self.table("maxp")[4:6])[0]
        hmtx = self.table("hmtx")
        adv = [struct.unpack(">H", hmtx[4 * i:4 * i + 2])[0] for i in range(n_hm)]
        self.advances = adv + [adv[-1]] * (self.num_glyphs - n_hm)
        loca = self.table("loca")
        if self.loca_long:
            self.loca = list(struct.unpack(f">{self.num_glyphs + 1}I", loca[:4 * (self.num_glyphs + 1)]))
        else:
            self.loca = [2 * v for v in struct.unpack(f">{self.num_glyphs + 1}H", loca[:2 * (self.num_glyphs + 1)])]
        self.glyf_off = self.tables["glyf"][0]
        self.cmap = self._cmap()
        self.cap_height = self.ascent * 0.73
        self.italic_angle = 0
        if "OS/2" in self.tables:
            os2 = self.table("OS/2")
            if len(os2) >= 90 and struct.unpack(">H", os2[0:2])[0] >= 2:
                self.cap_height = struct.unpack(">h", os2[88:90])[0]
        if "post" in self.tables:
            self.italic_angle = struct.unpack(">i", self.table("post")[4:8])[0] / 65536
        self.name = self._ps_name() or "DejaVuSans"
        self.notdef_q = self.cmap.get(ord("?"), 0)

    def table(self, tag):
        off, length = self.tables[tag]
        return self.data[off:off + length]

    def _cmap(self):
        c = self.table("cmap")
        n = struct.unpack(">H", c[2:4])[0]
        best = None
        for i in range(n):
            pid, eid, off = struct.unpack(">HHI", c[4 + 8 * i:12 + 8 * i])
            fmt = struct.unpack(">H", c[off:off + 2])[0]
            rank = {(3, 10, 12): 0, (0, 4, 12): 0, (3, 1, 4): 1, (0, 3, 4): 1}.get((pid, eid, fmt), 9 if fmt in (4, 12) else None)
            if rank is not None and (best is None or rank < best[0]):
                best = (rank, off, fmt)
        if best is None:
            raise FontError("the font has no Unicode character map")
        _, off, fmt = best
        out = {}
        if fmt == 4:
            segs = struct.unpack(">H", c[off + 6:off + 8])[0] // 2
            p = off + 14
            ends = struct.unpack(f">{segs}H", c[p:p + 2 * segs])
            p += 2 * segs + 2
            starts = struct.unpack(f">{segs}H", c[p:p + 2 * segs])
            p += 2 * segs
            deltas = struct.unpack(f">{segs}h", c[p:p + 2 * segs])
            p += 2 * segs
            range_at = p
            ranges = struct.unpack(f">{segs}H", c[p:p + 2 * segs])
            for k in range(segs):
                for ch in range(starts[k], ends[k] + 1):
                    if ch == 0xFFFF:
                        continue
                    if ranges[k] == 0:
                        g = (ch + deltas[k]) & 0xFFFF
                    else:
                        at = range_at + 2 * k + ranges[k] + 2 * (ch - starts[k])
                        g = struct.unpack(">H", c[at:at + 2])[0]
                        g = (g + deltas[k]) & 0xFFFF if g else 0
                    if g:
                        out[ch] = g
        else:
            groups = struct.unpack(">I", c[off + 12:off + 16])[0]
            for k in range(groups):
                a, b, g = struct.unpack(">III", c[off + 16 + 12 * k:off + 28 + 12 * k])
                for ch in range(a, min(b, a + 0x10000) + 1):
                    out[ch] = g + ch - a
        return out

    def _ps_name(self):
        if "name" not in self.tables:
            return None
        t = self.table("name")
        count, strings = struct.unpack(">HH", t[2:6])
        for i in range(count):
            pid, eid, lid, nid, length, off = struct.unpack(">6H", t[6 + 12 * i:18 + 12 * i])
            if nid == 6:
                raw = t[strings + off:strings + off + length]
                s = raw.decode("utf-16-be", "replace") if pid in (0, 3) else raw.decode("latin-1")
                s = "".join(ch for ch in s if ch.isalnum() or ch in "-_")
                if s:
                    return s
        return None

    # --- characters and widths ---
    def gid(self, ch):
        g = self.cmap.get(ord(ch))
        if g is None:
            return self.notdef_q
        return g

    def gids(self, text):
        return [self.gid(ch) for ch in prepare(text)]

    def advance(self, text):
        """The width of the text, in em."""
        return sum(self.advances[g] for g in self.gids(text)) / self.upem

    def glyph_width(self, gid):
        return self.advances[gid] / self.upem

    # --- outlines ---
    def _glyph(self, gid):
        if not 0 <= gid < self.num_glyphs:
            return b""
        a, b = self.loca[gid], self.loca[gid + 1]
        return self.data[self.glyf_off + a:self.glyf_off + b] if b > a else b""

    def components(self, gid):
        """The glyphs a composite glyph is made of (for the subset)."""
        g = self._glyph(gid)
        if len(g) < 10 or struct.unpack(">h", g[:2])[0] >= 0:
            return []
        out, p = [], 10
        while True:
            flags, comp = struct.unpack(">HH", g[p:p + 4])
            out.append(comp)
            p += 4 + (4 if flags & 1 else 2)
            p += 2 if flags & 8 else 4 if flags & 0x40 else 8 if flags & 0x80 else 0
            if not flags & 0x20:
                return out

    def outline(self, gid, depth=0):
        """The glyph's contours: lists of (x, y) in font units, the curves cut in straight pieces."""
        if gid in self._outlines:
            return self._outlines[gid]
        g = self._glyph(gid)
        contours = []
        if len(g) >= 10 and depth < 8:
            n = struct.unpack(">h", g[:2])[0]
            if n >= 0:
                contours = self._simple(g, n)
            else:
                p = 10
                while True:
                    flags, comp = struct.unpack(">HH", g[p:p + 4])
                    p += 4
                    if flags & 1:
                        dx, dy = struct.unpack(">hh", g[p:p + 4])
                        p += 4
                    else:
                        dx, dy = struct.unpack(">bb", g[p:p + 2])
                        p += 2
                    a, b, c, d = 1.0, 0.0, 0.0, 1.0
                    if flags & 8:
                        a = d = struct.unpack(">h", g[p:p + 2])[0] / 16384
                        p += 2
                    elif flags & 0x40:
                        a, d = (v / 16384 for v in struct.unpack(">hh", g[p:p + 4]))
                        p += 4
                    elif flags & 0x80:
                        a, b, c, d = (v / 16384 for v in struct.unpack(">hhhh", g[p:p + 8]))
                        p += 8
                    if not flags & 2:
                        dx = dy = 0  # (point matching: rare, not done)
                    for cont in self.outline(comp, depth + 1):
                        contours.append([(a * x + c * y + dx, b * x + d * y + dy) for x, y in cont])
                    if not flags & 0x20:
                        break
        self._outlines[gid] = contours
        return contours

    def _simple(self, g, n):
        ends = struct.unpack(f">{n}H", g[10:10 + 2 * n])
        if not n:
            return []
        npts = ends[-1] + 1
        p = 10 + 2 * n
        ins = struct.unpack(">H", g[p:p + 2])[0]
        p += 2 + ins
        flags = []
        while len(flags) < npts:
            f = g[p]
            p += 1
            flags.append(f)
            if f & 8:
                r = g[p]
                p += 1
                flags.extend([f] * r)
        flags = flags[:npts]
        xs, ys = [], []
        for coords, short, same in ((xs, 2, 16), (ys, 4, 32)):
            v = 0
            for f in flags:
                if f & short:
                    dv = g[p]
                    p += 1
                    v += dv if f & same else -dv
                elif not f & same:
                    v += struct.unpack(">h", g[p:p + 2])[0]
                    p += 2
                coords.append(v)
        contours, start = [], 0
        for end in ends:
            pts = [(xs[i], ys[i], flags[i] & 1) for i in range(start, end + 1)]
            start = end + 1
            if pts:
                contours.append(flatten(pts))
        return contours

    # --- for a PDF ---
    def subset(self, keep):
        """A TrueType file with the same glyph numbers, every glyph not in `keep` (nor in one of them) empty."""
        keep = set(keep) | {0}
        todo = list(keep)
        while todo:
            for comp in self.components(todo.pop()):
                if comp not in keep:
                    keep.add(comp)
                    todo.append(comp)
        glyf, loca = bytearray(), []
        for gid in range(self.num_glyphs):
            loca.append(len(glyf))
            if gid in keep:
                glyf += self._glyph(gid)
                glyf += b"\0" * (-len(glyf) % 4)
        loca.append(len(glyf))
        tables = {}
        for tag in ("cmap", "cvt ", "fpgm", "prep", "hhea", "hmtx", "maxp", "OS/2", "name"):
            if tag in self.tables:
                tables[tag] = bytes(self.table(tag))
        head = bytearray(self.table("head"))
        head[8:12] = b"\0\0\0\0"
        head[50:52] = struct.pack(">h", 1)
        tables["head"] = bytes(head)
        tables["glyf"] = bytes(glyf)
        tables["loca"] = struct.pack(f">{len(loca)}I", *loca)
        post = struct.pack(">IIhhIIIII", 0x00030000, int(self.italic_angle * 65536) & 0xFFFFFFFF, 0, 0, 0, 0, 0, 0, 0)
        tables["post"] = post
        return build_sfnt(tables)


def flatten(pts):
    """A TrueType contour (on and off curve points) as a polygon: each quadratic curve in a few straight pieces."""
    n = len(pts)
    if not any(p[2] for p in pts):  # all off the curve: start at the middle of the first two
        x0, y0 = (pts[0][0] + pts[1 % n][0]) / 2, (pts[0][1] + pts[1 % n][1]) / 2
        pts = [(x0, y0, 1)] + pts
        n += 1
    k = next(i for i, p in enumerate(pts) if p[2])
    pts = pts[k:] + pts[:k]
    out = [(pts[0][0], pts[0][1])]
    cur = (pts[0][0], pts[0][1])
    ctrl = None
    for x, y, on in pts[1:] + [pts[0]]:
        if on:
            if ctrl is None:
                out.append((x, y))
            else:
                out.extend(quad(cur, ctrl, (x, y)))
                ctrl = None
            cur = (x, y)
        else:
            if ctrl is not None:
                mid = ((ctrl[0] + x) / 2, (ctrl[1] + y) / 2)
                out.extend(quad(cur, ctrl, mid))
                cur = mid
            ctrl = (x, y)
    return out


def quad(p0, p1, p2, steps=None):
    if steps is None:
        size = abs(p0[0] - p2[0]) + abs(p0[1] - p2[1]) + abs(p1[0] - p0[0]) + abs(p1[1] - p0[1])
        steps = 2 if size < 60 else 4 if size < 300 else 6
    out = []
    for i in range(1, steps + 1):
        t = i / steps
        u = 1 - t
        out.append((u * u * p0[0] + 2 * u * t * p1[0] + t * t * p2[0], u * u * p0[1] + 2 * u * t * p1[1] + t * t * p2[1]))
    return out


def build_sfnt(tables):
    tags = sorted(tables)
    n = len(tags)
    es = max(k for k in range(8) if 2 ** k <= n)
    head = struct.pack(">IHHHH", 0x00010000, n, 16 * 2 ** es, es, 16 * n - 16 * 2 ** es)
    offset = 12 + 16 * n
    dir_, body = b"", b""
    for tag in tags:
        data = tables[tag]
        dir_ += struct.pack(">4sIII", tag.encode("latin-1"), checksum(data), offset + len(body), len(data))
        body += data + b"\0" * (-len(data) % 4)
    font = bytearray(head + dir_ + body)
    adj = (0xB1B0AFBA - checksum(bytes(font))) & 0xFFFFFFFF
    at = 12 + 16 * n + body_offset(tags, tables, "head") + 8
    font[at:at + 4] = struct.pack(">I", adj)
    return bytes(font)


def body_offset(tags, tables, want):
    off = 0
    for tag in tags:
        if tag == want:
            return off
        off += len(tables[tag]) + (-len(tables[tag]) % 4)
    raise KeyError(want)


def checksum(data):
    data = data + b"\0" * (-len(data) % 4)
    return sum(struct.unpack(f">{len(data) // 4}I", data)) & 0xFFFFFFFF


def prepare(text):
    """Text as it is drawn: NFC (an accented letter is one character), no control characters."""
    t = unicodedata.normalize("NFC", str(text))
    return "".join(ch for ch in t if unicodedata.category(ch) not in ("Cc", "Cf"))
