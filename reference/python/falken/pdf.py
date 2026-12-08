"""A PDF from falken.draw canvases, with the standard library only: vector marks, text in the system's TrueType font
(DejaVu Sans, only the letters used, embedded: accents, ñ, €, ¿ and any letter the font has), JPEG photos as they
are and PNG pictures (with their transparency).

    data = pdf.write([canvas1, canvas2], title="Water cycle")

One page per canvas, of the canvas's size in points. Without a TrueType font on the system the text is written in
Helvetica (a font every PDF reader has) with the Latin-1 letters, '?' for the rest.
"""
import hashlib
import struct
import time
import zlib

from . import draw, ttf

PRODUCER = "Falken Office"
MAX_PNG_PIXELS = 16_000_000   # a PNG that must be read here (transparency, interlaced) and is bigger is not carried


def num(v):
    s = f"{v:.3f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def colour(c):
    r, g, b = draw.rgb(c)
    return f"{num(r / 255)} {num(g / 255)} {num(b / 255)}"


def pdf_string(s):
    """A text string of the document's information: UTF-16 with its mark, in hex."""
    return "<FEFF" + str(s).encode("utf-16-be").hex().upper() + ">"


def literal(b):
    return b"(" + b.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)") + b")"


class FontUse:
    """A font as the document uses it: its glyphs, and the letters each one stands for."""

    def __init__(self, font, key):
        self.font, self.key, self.used = font, key, {}

    def encode(self, text):
        out = []
        for ch in ttf.prepare(text):
            g = self.font.gid(ch)
            self.used.setdefault(g, ch if self.font.cmap.get(ord(ch)) else "?")
            out.append(g)
        return "<" + "".join(f"{g:04X}" for g in out) + ">"


def jpeg_info(data):
    """(width, height, components, Adobe mark) of a JPEG, or None."""
    if data[:2] != b"\xff\xd8":
        return None
    i, adobe = 2, False
    while i + 9 < len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xD8, 0x01, 0xFF) or 0xD0 <= marker <= 0xD7:
            i += 2 if marker != 0xFF else 1
            continue
        seg = struct.unpack(">H", data[i + 2:i + 4])[0]
        if marker == 0xEE and data[i + 4:i + 9] == b"Adobe":
            adobe = True
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            h, w = struct.unpack(">HH", data[i + 5:i + 9])
            return w, h, data[i + 9], adobe
        i += 2 + seg
    return None


class Writer:
    def __init__(self):
        self.objects = []          # bytes of each object, numbered from 1
        self.fonts = {}            # bold -> FontUse
        self.images = {}           # sha -> (object number, name)
        self.failed = []           # the names of the pictures drawn as a box (they could not be carried)

    def add(self, body=b""):
        self.objects.append(body)
        return len(self.objects)

    def set(self, n, body):
        self.objects[n - 1] = body

    def stream(self, data, extra="", compress=True):
        if compress:
            data = zlib.compress(data, 9)
            extra = "/Filter /FlateDecode " + extra
        return self.add(f"<< /Length {len(data)} {extra}>>\nstream\n".encode() + data + b"\nendstream")

    def font_for(self, bold):
        if bold not in self.fonts:
            f = draw.font(bold) or draw.font(False)
            self.fonts[bold] = FontUse(f, f"F{len(self.fonts) + 1}") if f else None
        return self.fonts[bold]

    # --- pictures ---
    def image(self, data):
        """The picture's object and name, or None when it cannot be carried (it is then drawn as a box)."""
        key = hashlib.sha256(data).hexdigest()
        if key in self.images:
            return self.images[key]
        name = f"Im{len(self.images) + 1}"
        obj = None
        j = jpeg_info(data)
        if j:
            w, h, comps, adobe = j
            space = {1: "/DeviceGray", 3: "/DeviceRGB", 4: "/DeviceCMYK"}.get(comps)
            if space:
                decode = "/Decode [1 0 1 0 1 0 1 0] " if comps == 4 and adobe else ""
                obj = self.stream(data, f"/Type /XObject /Subtype /Image /Width {w} /Height {h} /ColorSpace {space} "
                                        f"/BitsPerComponent 8 {decode}/Filter /DCTDecode ", compress=False)
        elif data[:4] == b"\x89PNG":
            obj = self.png(data)
        self.images[key] = (obj, name) if obj else None
        return self.images[key]

    def png(self, data):
        """A PNG as an image: its compressed pixels as they are when the PDF can undo its filters (no transparency,
        not interlaced, any bit depth), else read here row by row, the colour and the transparency (an SMask) each
        compressed as they come."""
        info = draw.png_info(data)
        if not info:
            return None
        w, h, depth, ctype, interlace, plte, trns, idat = info
        depths = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8)}.get(ctype, ())
        if depth in depths and not interlace and not trns and w and h and (plte or ctype != 3):
            colors = 3 if ctype == 2 else 1
            parms = f"/DecodeParms << /Predictor 15 /Colors {colors} /BitsPerComponent {depth} /Columns {w} >> "
            if ctype == 3:
                pal = self.stream(plte, compress=False)
                space = f"[/Indexed /DeviceRGB {len(plte) // 3 - 1} {pal} 0 R]"
            else:
                space = "/DeviceRGB" if ctype == 2 else "/DeviceGray"
            return self.stream(idat, f"/Type /XObject /Subtype /Image /Width {w} /Height {h} /ColorSpace {space} "
                                     f"/BitsPerComponent {depth} /Filter /FlateDecode {parms}", compress=False)
        got = draw.png_rows(info, MAX_PNG_PIXELS)
        if not got:
            return None
        w, h, rows = got
        colour_z, alpha_z = zlib.compressobj(6), zlib.compressobj(6)
        colour_out, alpha_out = [], []
        has_alpha, opaque = False, True
        try:
            for c, a in rows:
                colour_out.append(colour_z.compress(c))
                if a is not None:
                    has_alpha = True
                    opaque = opaque and a.count(255) == len(a)
                    alpha_out.append(alpha_z.compress(a))
        except ValueError:
            return None
        colour_out.append(colour_z.flush())
        smask = ""
        if has_alpha and not opaque:
            alpha_out.append(alpha_z.flush())
            m = self.stream(b"".join(alpha_out), f"/Type /XObject /Subtype /Image /Width {w} /Height {h} "
                                                 "/ColorSpace /DeviceGray /BitsPerComponent 8 /Filter /FlateDecode ",
                            compress=False)
            smask = f"/SMask {m} 0 R "
        return self.stream(b"".join(colour_out), f"/Type /XObject /Subtype /Image /Width {w} /Height {h} "
                                                 f"/ColorSpace /DeviceRGB /BitsPerComponent 8 {smask}"
                                                 "/Filter /FlateDecode ", compress=False)

    # --- a page ---
    def content(self, c, images_used):
        H = c.h
        out = []
        if c.bg:
            out.append(f"{colour(c.bg)} rg 0 0 {num(c.w)} {num(c.h)} re f")
        for op in c.ops:
            kind = op[0]
            if kind == "rect":
                _, x, y, w, h, fill, stroke, width = op
                if fill:
                    out.append(f"{colour(fill)} rg {num(x)} {num(H - y - h)} {num(w)} {num(h)} re f")
                if stroke:
                    out.append(f"{colour(stroke)} RG {num(width)} w {num(x)} {num(H - y - h)} {num(w)} {num(h)} re S")
            elif kind == "line":
                pts = op[1]
                path = f"{num(pts[0][0])} {num(H - pts[0][1])} m " + " ".join(
                    f"{num(x)} {num(H - y)} l" for x, y in pts[1:])
                out.append(f"{colour(op[2])} RG {num(op[3])} w 1 J 1 j {path} S")
            elif kind == "poly":
                pts = op[1]
                path = f"{num(pts[0][0])} {num(H - pts[0][1])} m " + " ".join(
                    f"{num(x)} {num(H - y)} l" for x, y in pts[1:])
                out.append(f"{colour(op[2])} rg {path} h f")
            elif kind == "text":
                _, x, y, t, size, col, bold, anchor = op
                x = draw.text_x(op)
                use = self.font_for(bold)
                if use:
                    s = use.encode(t)
                    fname = use.key
                else:
                    s = literal(t.encode("cp1252", "replace")).decode("latin-1")
                    fname = "FB" if bold else "FH"
                out.append(f"BT /{fname} {num(size)} Tf {colour(col)} rg 1 0 0 1 {num(x)} {num(H - y)} Tm {s} Tj ET")
            elif kind == "image":
                _, x, y, w, h, data, name = op
                img = self.image(data)
                if img:
                    images_used[img[1]] = img[0]
                    out.append(f"q {num(w)} 0 0 {num(h)} {num(x)} {num(H - y - h)} cm /{img[1]} Do Q")
                else:
                    self.failed.append(name or "picture")
                    box = draw.Canvas(c.w, c.h, bg=None)
                    size = max(8.0, min(h / 10, w / 14))
                    box.rect(x, y, w, h, fill="#e8e8e8", stroke="#9a9a9a", width=1)
                    box.text(x + w / 2, y + h / 2 + size / 3, draw.ellipsis(name or "picture", size, w - 2 * size),
                             size, "#555555", anchor="middle")
                    out.append(self.content(box, images_used))
        return "\n".join(out)

    # --- fonts, at the end (only the glyphs used) ---
    def font_objects(self):
        refs = {}
        for bold, use in self.fonts.items():
            if not use:
                continue
            f = use.font
            sub = f.subset(use.used)
            ff = self.stream(sub, f"/Length1 {len(sub)} ")
            tag = "".join(chr(65 + (b % 26)) for b in hashlib.sha256(sub).digest()[:6])
            k = 1000 / f.upem
            bbox = " ".join(num(v * k) for v in f.bbox)
            desc = self.add((f"<< /Type /FontDescriptor /FontName /{tag}+{f.name} /Flags 32 /FontBBox [{bbox}] "
                             f"/ItalicAngle {num(f.italic_angle)} /Ascent {num(f.ascent * k)} "
                             f"/Descent {num(f.descent * k)} /CapHeight {num(f.cap_height * k)} "
                             f"/StemV {120 if bold else 80} /FontFile2 {ff} 0 R >>").encode())
            widths = " ".join(f"{g} [{num(f.advances[g] * k)}]" for g in sorted(use.used))
            cid = self.add((f"<< /Type /Font /Subtype /CIDFontType2 /BaseFont /{tag}+{f.name} "
                            "/CIDSystemInfo << /Registry (Adobe) /Ordering (Identity) /Supplement 0 >> "
                            f"/FontDescriptor {desc} 0 R /W [{widths}] /CIDToGIDMap /Identity >>").encode())
            lines = []
            for g, ch in sorted(use.used.items()):
                lines.append(f"<{g:04X}> <{ch.encode('utf-16-be').hex().upper()}>")
            cmap = ("/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
                    "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def\n"
                    "/CMapName /Adobe-Identity-UCS def /CMapType 2 def\n"
                    "1 begincodespacerange <0000> <FFFF> endcodespacerange\n")
            for i in range(0, len(lines), 100):
                chunk = lines[i:i + 100]
                cmap += f"{len(chunk)} beginbfchar\n" + "\n".join(chunk) + "\nendbfchar\n"
            cmap += "endcmap CMapName currentdict /CMap defineresource pop end end"
            tu = self.stream(cmap.encode())
            refs[use.key] = self.add((f"<< /Type /Font /Subtype /Type0 /BaseFont /{tag}+{f.name} /Encoding /Identity-H "
                                      f"/DescendantFonts [{cid} 0 R] /ToUnicode {tu} 0 R >>").encode())
        return refs


def write(canvases, title="", failed=None):
    """The PDF's bytes: one page per canvas. `failed`, a list, gets the names of the pictures that could not be
    carried (each drawn as a framed box with its name)."""
    wr = Writer()
    catalog = wr.add()
    pages = wr.add()
    page_objs, font_slots = [], []
    for c in canvases:
        used = {}
        body = wr.content(c, used).encode("latin-1")
        content = wr.stream(body)
        page = wr.add()
        page_objs.append(page)
        font_slots.append((page, content, used, c))
    fonts = wr.font_objects()
    helv = {}
    if any(u is None for u in wr.fonts.values()) or not wr.fonts:
        helv = {"FH": wr.add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"),
                "FB": wr.add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")}
    font_dict = " ".join(f"/{k} {v} 0 R" for k, v in {**fonts, **helv}.items())
    for page, content, used, c in font_slots:
        xo = " ".join(f"/{n} {o} 0 R" for n, o in used.items())
        res = f"/Font << {font_dict} >>" + (f" /XObject << {xo} >>" if xo else "")
        wr.set(page, (f"<< /Type /Page /Parent {pages} 0 R /MediaBox [0 0 {num(c.w)} {num(c.h)}] "
                      f"/Resources << {res} >> /Contents {content} 0 R >>").encode())
    kids = " ".join(f"{p} 0 R" for p in page_objs)
    wr.set(pages, f"<< /Type /Pages /Kids [{kids}] /Count {len(page_objs)} >>".encode())
    wr.set(catalog, f"<< /Type /Catalog /Pages {pages} 0 R >>".encode())
    stamp = time.strftime("D:%Y%m%d%H%M%S")
    info = wr.add((f"<< /Title {pdf_string(title)} /Producer {pdf_string(PRODUCER)} /CreationDate ({stamp}) >>")
                  .encode())
    out = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, body in enumerate(wr.objects, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(wr.objects) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    if failed is not None:
        failed.extend(dict.fromkeys(wr.failed))
    out += (f"trailer\n<< /Size {len(wr.objects) + 1} /Root {catalog} 0 R /Info {info} 0 R >>\n"
            f"startxref\n{xref}\n%%EOF\n").encode()
    return bytes(out)
