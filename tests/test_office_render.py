"""Tests of the office's own drawing (falken.ttf, falken.draw, falken.pdf) and of what it is for: a sheet's chart on a
slide ('sheets://<sheet>/chart'), the slides on the screen and their PDF, with no LibreOffice.

    python3 -m unittest discover -s tests

The PDF is checked with an independent reader of its structure here (objects, cross-reference table, fonts, pages);
with PDFTOTEXT set to a pdftotext command (poppler), the text of every PDF is read back with it too.
"""
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "reference", "python"))
sys.path.insert(0, os.path.join(ROOT, "apps", "slides"))

from falken import draw, host, pdf, ttf  # noqa: E402
import slides_app as slides  # noqa: E402

HAS_FONT = ttf.find() is not None
MONTHS = ("2026-01-05 | food | 120\n2026-01-20 | petrol | 60\n2026-02-03 | food | 340\n"
          "2026-03-01 | rent | 95,5\n2026-04-11 | cinema | 410")


def pdf_objects(data):
    """{number: body} of a PDF, and its cross-reference table checked against where each object really is."""
    m = re.search(rb"startxref\s+(\d+)\s+%%EOF\s*$", data)
    assert m, "no startxref"
    xref = int(m.group(1))
    assert data[xref:xref + 4] == b"xref", "startxref does not point at the table"
    head = re.match(rb"xref\n0 (\d+)\n", data[xref:])
    n = int(head.group(1))
    entries = data[xref + head.end():xref + head.end() + 20 * n]
    objs = {}
    for i in range(1, n):
        off = int(entries[20 * i:20 * i + 10])
        assert data[off:].startswith(f"{i} 0 obj".encode()), f"object {i} is not where the table says"
        end = data.index(b"endobj", off)
        objs[i] = data[off:end]
    return objs


def stream_of(body):
    raw = body[body.index(b"stream\n") + 7:body.rindex(b"\nendstream")]
    return zlib.decompress(raw) if b"/FlateDecode" in body.split(b"stream\n")[0] else raw


def png_pixels(data):
    w, h, pix, _ = draw.png_decode(data, 10 ** 8)
    return w, h, pix


@unittest.skipUnless(HAS_FONT, "no DejaVu Sans on this system")
class FontTest(unittest.TestCase):
    def test_widths_glyphs_and_accents(self):
        f = ttf.load()
        self.assertEqual(f.upem, 2048)
        # an accented letter written as two characters (e + combining accent) is the same glyph as the one letter
        self.assertEqual(f.gids("é"), f.gids("é"))
        self.assertGreater(f.advance("WWW"), f.advance("iii"))
        self.assertTrue(f.outline(f.gid("ñ")))
        self.assertEqual(f.outline(f.gid(" ")), [])

    def test_subset_keeps_the_numbers_and_only_those_glyphs(self):
        f = ttf.load()
        keep = f.gids("Año ¿qué?")
        sub = ttf.Font(f.subset(keep))
        self.assertEqual(sub.num_glyphs, f.num_glyphs)
        for g in keep:
            self.assertEqual(sub.outline(g), f.outline(g))
        self.assertEqual(sub.outline(f.gid("Z")), [])
        self.assertLess(len(f.subset(keep)), len(f.data) / 4)
        self.assertEqual(ttf.checksum(f.subset(keep)), 0xB1B0AFBA)  # the whole file's checksum, as the format says


class DrawTest(unittest.TestCase):
    def test_wrap_and_ellipsis(self):
        lines = draw.wrap("one two three four five six seven", 12, 60)
        self.assertGreater(len(lines), 1)
        self.assertTrue(all(draw.measure(t, 12) <= 60 for t in lines))
        self.assertEqual(" ".join(lines), "one two three four five six seven")
        cut = draw.ellipsis("a very long label for a bar", 10, 50)
        self.assertTrue(cut.endswith("…") and draw.measure(cut, 10) <= 50)

    def test_short_numbers_and_ticks(self):
        self.assertEqual([draw.short_number(v) for v in (0, 2.5, 120, 1200, 45000, 3500000)],
                         ["0", "2.5", "120", "1,200", "45k", "3.5M"])
        self.assertEqual(draw.nice_step(410), 100)

    def test_charts_of_each_kind(self):
        pts = [("January", 120.0), ("February", 340.0), ("March", -20.0)]
        for kind in ("bar", "line", "pie"):
            c = draw.chart_canvas(kind, "Spent", pts)
            texts = [op[3] for op in c.ops if op[0] == "text"]
            self.assertIn("Spent", texts)
            svg = draw.to_svg(c)
            self.assertTrue(svg.startswith("<svg") and svg.endswith("</svg>"))
            png = draw.to_png(c, 1)
            self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
            w, h, pix = png_pixels(png)
            self.assertEqual((w, h), (480, 300))
            blue = bytes(draw.rgb(draw.SERIES[0]))
            self.assertIn(blue, bytes(pix), kind)  # the first colour is drawn
        bars = [op for op in draw.chart_canvas("bar", "", pts).ops if op[0] == "rect"]
        self.assertEqual(len(bars), 3)
        pie = draw.chart_canvas("pie", "", pts)
        self.assertNotIn("March", [op[3] for op in pie.ops if op[0] == "text"])  # a pie shows what is above zero
        many = draw.chart_canvas("pie", "", [(f"k{i}", 1.0) for i in range(12)])
        self.assertIn("Other", [op[3] for op in many.ops if op[0] == "text"])  # never a ninth colour
        empty = draw.chart_canvas("bar", "Nothing", [])
        self.assertIn("(no numbers to draw)", [op[3] for op in empty.ops if op[0] == "text"])

    def test_svg_escapes_text(self):
        c = draw.Canvas(100, 50)
        c.text(1, 20, '<b>&"x"</b>', 10, "#000000")
        self.assertIn("&lt;b&gt;&amp;&quot;x&quot;&lt;/b&gt;", draw.to_svg(c))

    def test_png_reading(self):
        c = draw.Canvas(20, 10, bg="#ff0000")
        png = draw.to_png(c, 1)
        w, h, pix, alpha = draw.png_decode(png)
        self.assertEqual((w, h, pix[:3], alpha), (20, 10, b"\xff\0\0", None))
        self.assertIsNone(draw.png_decode(b"not a png"))
        self.assertIsNone(draw.png_decode(png, max_pixels=10))

    @unittest.skipUnless(HAS_FONT, "no DejaVu Sans on this system")
    def test_text_is_drawn(self):
        c = draw.Canvas(60, 30, bg="#ffffff")
        c.text(5, 20, "Año", 14, "#000000")
        _, _, pix = png_pixels(draw.to_png(c, 1))
        dark = sum(1 for i in range(0, len(pix), 3) if pix[i] < 128)
        self.assertGreater(dark, 20)

    def test_a_jpeg_is_a_framed_box(self):
        c = draw.Canvas(100, 60, bg="#ffffff")
        c.image(10, 10, 80, 40, b"\xff\xd8\xff\xe0" + b"\0" * 20, "beach.jpg")
        _, _, pix = png_pixels(draw.to_png(c, 1))
        self.assertIn(bytes(draw.rgb("#e8e8e8")), bytes(pix))

    def test_trace_has_fixed_words_only(self):
        with tempfile.TemporaryDirectory() as t:
            old = os.environ.get("FALKEN_STATE")
            os.environ["FALKEN_STATE"] = t
            try:
                draw.trace("ok", "chart_png", kind="bar", bytes=10, s=0.5, why="My Secret Title", app="slides")
                draw.trace("weird", "not_a_step", error=ValueError("the person's words"))
                with open(os.path.join(t, "office.log")) as fh:
                    lines = [json.loads(x) for x in fh]
                self.assertEqual(os.stat(os.path.join(t, "office.log")).st_mode & 0o077, 0)
            finally:
                if old is None:
                    os.environ.pop("FALKEN_STATE")
                else:
                    os.environ["FALKEN_STATE"] = old
        self.assertEqual({k: lines[0][k] for k in ("event", "step", "kind", "bytes", "app")},
                         {"event": "ok", "step": "chart_png", "kind": "bar", "bytes": 10, "app": "slides"})
        self.assertNotIn("why", lines[0])  # not a fixed word
        self.assertEqual((lines[1]["event"], lines[1]["step"], lines[1]["error"]), ("?", "?", "ValueError"))


class PdfTest(unittest.TestCase):
    def test_structure_fonts_and_pictures(self):
        c1 = draw.chart_canvas("bar", "Gastos de año ¿€?", [("Ene", 1.0), ("Feb", 2.0)])
        c2 = draw.Canvas(200, 100)
        png = draw.to_png(draw.Canvas(4, 4, bg="#00ff00"), 1)
        c2.image(10, 10, 50, 50, png, "green")
        c2.image(70, 10, 50, 50, b"\xff\xd8\xff\xc0\x00\x11\x08\x00\x10\x00\x20\x03" + b"\0" * 20, "photo.jpg")
        data = pdf.write([c1, c2], title="Año")
        objs = pdf_objects(data)
        pages = [b for b in objs.values() if b"/Type /Page " in b]
        self.assertEqual(len(pages), 2)
        self.assertIn(b"/MediaBox [0 0 480 300]", pages[0])
        images = [b for b in objs.values() if b"/Subtype /Image" in b]
        self.assertTrue(any(b"/DCTDecode" in b and b"/Width 32 /Height 16" in b for b in images))
        self.assertTrue(any(b"/Predictor 15" in b for b in images))
        self.assertIn(b"/Title <FEFF0041" + "ño".encode("utf-16-be").hex().upper().encode(), data)
        if HAS_FONT:
            fonts = [b for b in objs.values() if b"/Subtype /Type0" in b]
            self.assertEqual(len(fonts), 2)  # regular and bold, only the letters used
            maps = [stream_of(b) for b in objs.values() if b"beginbfchar" in (stream_of(b) if b"stream" in b else b"")]
            self.assertTrue(any("ñ".encode("utf-16-be").hex().upper().encode() in m for m in maps))
            files = [b for b in objs.values() if b"/Length1" in b]
            self.assertEqual(len(files), 2)
            self.assertEqual(stream_of(files[0])[:4], b"\0\1\0\0")
        tool = os.environ.get("PDFTOTEXT")
        if tool:
            with tempfile.NamedTemporaryFile(suffix=".pdf") as fh:
                fh.write(data)
                fh.flush()
                text = subprocess.run([tool, fh.name, "-"], capture_output=True, text=True).stdout
            self.assertIn("Gastos de año ¿€?", text)

    def test_without_the_font_helvetica_and_latin1(self):
        old = os.environ.get("FALKEN_FONT_DIR")
        os.environ["FALKEN_FONT_DIR"] = "none"
        try:
            c = draw.Canvas(200, 50)
            c.text(5, 20, "Año €", 12, "#000000")
            c.text(5, 40, "日本", 12, "#000000", bold=True)
            data = pdf.write([c])
            png = draw.to_png(c, 1)
        finally:
            if old is None:
                os.environ.pop("FALKEN_FONT_DIR")
            else:
                os.environ["FALKEN_FONT_DIR"] = old
        objs = pdf_objects(data)
        self.assertTrue(any(b"/BaseFont /Helvetica " in b for b in objs.values()))
        page = stream_of(next(b for b in objs.values() if b"stream" in b and b"/Length1" not in b))
        self.assertIn(b"(A\xf1o \x80) Tj", page)
        self.assertIn(b"(??) Tj", page)
        self.assertEqual(png[:4], b"\x89PNG")

    def test_png_with_transparency_gets_a_mask(self):
        def chunk(tag, body):
            return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body))
        rgba = b"".join(b"\0" + b"\xff\0\0\x80" * 2 for _ in range(2))
        png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 6, 0, 0, 0))
               + chunk(b"IDAT", zlib.compress(rgba)) + chunk(b"IEND", b""))
        c = draw.Canvas(50, 50)
        c.image(0, 0, 50, 50, png, "a")
        objs = pdf_objects(pdf.write([c]))
        self.assertTrue(any(b"/SMask" in b for b in objs.values()))
        _, _, pix = png_pixels(draw.to_png(c, 1))
        self.assertEqual(pix[:3], bytes([255, 127, 127]))  # half red over white


class SlidesWithChartsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.env = {"HOME": t, "DOCUMENTS_DIR": os.path.join(t, "Documents"), "SHEETS_DIR": os.path.join(t, "Documents"),
                    "DOWNLOADS_DIR": os.path.join(t, "Downloads"), "PHOTOS_DIR": os.path.join(t, "Pictures"),
                    "XDG_CACHE_HOME": os.path.join(t, "cache"), "FALKEN_APPS": os.path.join(ROOT, "apps"),
                    "FALKEN_AUDIT": os.path.join(t, "audit.jsonl"), "FALKEN_STATE": os.path.join(t, "state"),
                    "FALKEN_RUNTIME": os.path.join(t, "run"), "FALKEN_VIEW_CMD": "none",
                    "FALKEN_CONVERT": json.dumps(["/nonexistent/osyr"]), "SLIDES_PDFTOPPM": "none",
                    "SHEETS_TODAY": "2026-04-10"}
        self.old = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        for d in ("Documents", "Downloads", "Pictures"):
            os.makedirs(os.path.join(t, d))

    def tearDown(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def call(self, target, token=None, **args):
        return host.call(target, args, token, request="test", views=False)

    def good(self, target, **args):
        r = self.call(target, **args)
        self.assertTrue(r.ok, host.as_dict(r))
        return r

    def path(self, *parts):
        return os.path.join(self.tmp.name, *parts)

    def sheet(self, chart="bar"):
        self.good("sheets.new", title="Expenses", columns="Date, What, Amount", rows=MONTHS)
        if chart:
            self.good("sheets.chart", sheet="Expenses", kind=chart, title="Spent by month")

    def test_a_chart_of_a_sheet_on_a_slide(self):
        self.sheet()
        md = ("## Where it goes\n- Rent weighs most\n![](sheets://Expenses/chart)\n"
              "## Alone\n![](sheets://Expenses/chart)")
        r = self.good("slides.new", title="Budget", slides=md)
        odp = self.path("Documents", "budget.odp")
        with zipfile.ZipFile(odp) as z:
            names = z.namelist()
            content = z.read("content.xml").decode()
            manifest = z.read("META-INF/manifest.xml").decode()
            specs = [json.loads(z.read(n)) for n in names if n.startswith("Charts/")]
            pngs = [z.read(n) for n in names if n.endswith(".png")]
        self.assertEqual(len(specs), 2)  # beside the points, and alone: two sizes
        self.assertEqual(specs[0]["points"], [["2026-01", 180.0], ["2026-02", 340.0], ["2026-03", 95.5],
                                              ["2026-04", 410.0]])
        self.assertEqual(specs[0]["sheet"], "Expenses")
        for n in names:
            if n.startswith(("Pictures/", "Charts/")):
                self.assertIn(f'manifest:full-path="{n}"', manifest)
        # SVG first, then the PNG for programs that do not read SVG
        self.assertEqual(len(re.findall(r'<draw:image xlink:href="Pictures/[0-9a-f]{16}\.svg"[^>]*/><draw:image '
                                        r'xlink:href="Pictures/[0-9a-f]{16}\.png"', content)), 2)
        self.assertTrue(all(p[:4] == b"\x89PNG" for p in pngs))
        # read back as its own: it can still be changed, and the chart is still a chart
        deck = slides.load(odp)
        self.assertTrue(deck["own"])
        self.assertEqual(deck["slides"][1]["picture"]["chart"]["kind"], "bar")
        self.assertIn("Picture: Chart: Spent by month", self.good("slides.read", presentation="budget").data["slides"]["2"])
        self.good("slides.change", presentation="budget", slide=2, title="Where the money goes")
        # putting the same chart again changes nothing; a pie of it is another picture
        self.assertEqual(self.call("slides.change", presentation="budget", slide=3,
                                   picture="sheets://Expenses/chart").code, "NO_CHANGE")
        self.good("sheets.chart", sheet="Expenses", kind="pie", labels="What")
        self.good("slides.change", presentation="budget", slide=3, picture="sheets://Expenses/chart")
        self.assertEqual(slides.load(odp)["slides"][2]["picture"]["chart"]["kind"], "pie")
        self.good("slides.change", presentation="budget", slide=3, picture="sheets://Expenses/chart/1")
        self.assertEqual(slides.load(odp)["slides"][2]["picture"]["chart"]["kind"], "bar")
        # in words too
        self.good("slides.add", presentation="budget", slides="## In words\n![](the chart of Expenses)")
        self.assertEqual(slides.load(odp)["slides"][3]["picture"]["chart"]["kind"], "pie")

    def test_what_is_said_when_there_is_no_chart(self):
        self.sheet(chart=None)
        r = self.call("slides.new", title="Budget", slides="## A\n![](sheets://Expenses/chart)")
        self.assertEqual(r.code, "NO_CHART")
        self.assertIn("sheets.chart", r.hint)
        r = self.call("slides.new", title="Budget", slides="## A\n![](sheets://Nothing/chart)")
        self.assertEqual(r.code, "NOT_FOUND")
        r = self.call("slides.new", title="Budget", slides="## A\n![](sheets://Expenses/chart/3)")
        self.assertEqual(r.code, "NO_CHART")
        self.good("sheets.chart", sheet="Expenses", kind="line")
        self.assertEqual(self.call("slides.new", title="Budget", slides="## A\n![](sheets://Expenses/chart/3)").code,
                         "NO_SUCH_CHART")
        self.assertEqual(self.call("slides.new", title="Budget", slides="## A\n![](sheets://Expenses/Nope/chart)").code,
                         "NO_SUCH_TAB")
        self.assertEqual([f for f in os.listdir(self.path("Documents")) if not f.startswith(".")], ["Expenses.ods"])
        # words that are not a sheet are a photo's name, as before
        self.assertEqual(self.call("slides.new", title="Budget", slides="## A\n![](chart of the tides)").code,
                         "NOT_FOUND")

    def test_a_forged_chart_is_a_picture_or_nothing(self):
        self.sheet()
        self.good("slides.new", title="Budget", slides="## A\n![](sheets://Expenses/chart)")
        odp = self.path("Documents", "budget.odp")
        with zipfile.ZipFile(odp) as z:
            parts = {n: z.read(n) for n in z.namelist()}
        key = next(n for n in parts if n.startswith("Charts/"))
        bad = json.loads(parts[key])
        bad["points"] = [["x", "not a number"]]
        parts[key] = json.dumps(bad).encode()
        forged = self.path("Downloads", "forged.odp")
        with zipfile.ZipFile(forged, "w") as z:
            for n, d in parts.items():
                z.writestr(n, d)
        deck = slides.load(forged)
        self.assertFalse(deck["slides"][1]["picture"].get("chart"))  # its PNG, as any picture
        self.assertFalse(deck["own"])

    def test_show_and_pdf_with_charts_and_photos(self):
        self.sheet()
        photo = draw.to_png(draw.Canvas(40, 30, bg="#336699"), 1)
        with open(self.path("Pictures", "beach.png"), "wb") as fh:
            fh.write(photo)
        md = ("## Chart\n- Rent weighs most\n![](sheets://Expenses/chart)\n## Photo\n![](beach)\n"
              "## Año ñandú\n- ¿Qué pasó? ¡Mucho! áéíóú €")
        self.good("slides.new", title="Budget", slides=md, look="dark")
        r = self.good("slides.show", presentation="budget")
        self.assertTrue(r.view["paged"])
        imgs = [p["image"] for p in r.view["parts"]]
        self.assertEqual(len(imgs), 4)
        with open(imgs[2], "rb") as fh:
            _, _, pix = png_pixels(fh.read())
        self.assertIn(bytes(draw.rgb("#336699")), bytes(pix))  # the photo is on its slide
        self.assertIn(bytes(draw.rgb(slides.LOOKS["dark"][0])), bytes(pix))  # the dark look
        with open(imgs[1], "rb") as fh:
            _, _, pix = png_pixels(fh.read())
        self.assertIn(bytes(draw.rgb(draw.SERIES_DARK[0])), bytes(pix))  # the chart, in the look's colours
        r = self.good("slides.export", presentation="budget", format="pdf")
        with open(r.data["path"], "rb") as fh:
            data = fh.read()
        objs = pdf_objects(data)
        self.assertEqual(sum(1 for b in objs.values() if b"/Type /Page " in b), 4)
        self.assertEqual(sum(1 for b in objs.values() if b"/Subtype /Image" in b), 1)  # the chart is drawn, not pasted
        with open(os.path.join(self.env["FALKEN_STATE"], "office.log")) as fh:
            log = fh.read()
        steps = {(e["step"], e["event"]) for e in map(json.loads, log.splitlines())}
        self.assertTrue({("chart_ref", "ok"), ("chart_png", "ok"), ("chart_svg", "ok"), ("slide_png", "ok"),
                         ("show", "ok"), ("slides_pdf", "ok"), ("export", "ok")} <= steps, steps)
        for private in ("Budget", "Expenses", "Rent", "beach", "Año", "Spent"):
            self.assertNotIn(private, log)
        tool = os.environ.get("PDFTOTEXT")
        if tool:
            text = subprocess.run([tool, r.data["path"], "-"], capture_output=True, text=True).stdout
            self.assertIn("¿Qué pasó? ¡Mucho! áéíóú €", text)
            self.assertIn("Spent by month", text)


class PagedViewTest(unittest.TestCase):
    def test_keys_turn_the_slides(self):
        from falken import view
        v = view.Viewer("slides")
        v.size = (80, 24)
        v.sixel = True
        parts = [{"ref": str(i), "text": f"slide {i}", "image": f"/x/slide-{i}.png"} for i in (1, 2, 3)]
        v.set_result({"kind": "document", "title": "t", "parts": parts, "paged": True}, None, 0)
        starts = sorted({k for k, ln in enumerate(v.lines()) if ln.ref})
        self.assertEqual(len(starts), 3)
        self.assertEqual(v.picture_rows(), view.body_height(24) - 2)  # each slide as big as the window
        v.handle(("key", "pgdn"))
        self.assertEqual(v.scroll, starts[1])
        v.handle(("key", " "))
        v.handle(("key", "right"))
        last = v.scroll
        self.assertGreater(last, starts[1])  # the last one (as far as the window can go)
        v.handle(("key", "pgdn"))
        self.assertEqual(v.scroll, last)
        v.handle(("key", "pgup"))
        self.assertLess(v.scroll, starts[2])
        v.handle(("key", "left"))
        self.assertEqual(v.scroll, 0)


if __name__ == "__main__":
    unittest.main()
