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

    def test_a_name_written_as_in_a_link(self):
        # 8 Dec 2026 report: the model put a two-word sheet's chart as '![](sheets://Monthly%20sales/chart)', as a
        # Markdown link writes a space, and slides.new answered NOT_FOUND (the sheet 'Monthly%20sales')
        self.good("sheets.new", title="Monthly sales", columns="Month, Value", rows="Jan | 1024\nFeb | 2456\nMar | 2938")
        self.good("sheets.chart", sheet="Monthly sales", kind="bar")
        self.good("slides.new", title="Report", slides="## Sales\n![](sheets://Monthly%20sales/chart)\n- Up in March")
        deck = slides.load(self.path("Documents", "report.odp"))
        self.assertEqual(deck["slides"][1]["picture"]["chart"]["sheet"], "Monthly sales")
        self.assertEqual(self.call("slides.change", presentation="Report", slide=2,
                                   picture="sheets://Monthly%20sales/chart/1").code, "NO_CHANGE")  # the same chart
        # a photo too
        with open(self.path("Pictures", "my cat.png"), "wb") as f:
            f.write(draw.to_png(draw.Canvas(8, 8, bg="#336699"), 1))
        self.good("slides.add", presentation="Report", slides="## Cat\n![](my%20cat.png)")
        self.assertEqual(slides.load(self.path("Documents", "report.odp"))["slides"][2]["picture"]["name"], "my cat.png")
        # what names nothing either way is still not found, with the name as it was written
        r = self.call("slides.add", presentation="Report", slides="## Dog\n![](my%20dog.png)")
        self.assertEqual((r.code, r.data["picture"]), ("NOT_FOUND", "my%20dog.png"))
        r = self.call("slides.add", presentation="Report", slides="## X\n![](sheets://Weekly%20sales/chart)")
        self.assertEqual(r.code, "NOT_FOUND")
        # an escape that is not UTF-8 is not read as one
        self.assertIsNone(slides.unescaped("sheets://Monthly%ffsales/chart"))
        self.assertIsNone(slides.unescaped("Monthly sales"))

    def test_a_chart_written_as_a_point(self):
        # Demo of 8 Dec 2026: slides.add got '- ![](sheets://Ventas/chart)', and slide 6 showed those words as a
        # point. A picture written as a point, or inside one, is the slide's picture
        self.good("sheets.new", title="Ventas", columns="Mes, Ventas", rows="Enero | 1024\nFebrero | 2456")
        self.good("sheets.chart", sheet="Ventas", kind="bar")
        self.good("slides.new", title="Solar", slides="## Paneles\n- Ahorro")
        r = self.good("slides.add", presentation="solar", slides="## Ventas por mes\n- ![](sheets://Ventas/chart)")
        s = slides.load(self.path("Documents", "solar.odp"))["slides"][r.data["added"][0] - 1]
        self.assertEqual((s["picture"]["chart"]["sheet"], s["points"]), ("Ventas", []))
        r = self.good("slides.add", presentation="solar",
                      slides="## Mes a mes\n- Así fueron ![](sheets://ventas/chart) las ventas\n* ![x](sheets://Ventas/chart)")
        s = slides.load(self.path("Documents", "solar.odp"))["slides"][r.data["added"][0] - 1]
        self.assertEqual(s["points"], [(1, "Así fueron las ventas")])
        self.assertEqual(s["picture"]["chart"]["sheet"], "Ventas")
        self.assertNotIn("![", json.dumps([s["points"] for s in slides.load(self.path("Documents", "solar.odp"))["slides"]]))
        # (review) any other picture inside a point, or one in backticks, stays the point's words
        r = self.good("slides.add", presentation="solar", slides="## Markdown\n- An image is written ![alt](image.png) "
                      "in Markdown\n- A chart: `![](sheets://Ventas/chart)`")
        s = slides.load(self.path("Documents", "solar.odp"))["slides"][r.data["added"][0] - 1]
        self.assertNotIn("picture", s)
        self.assertEqual(s["points"], [(1, "An image is written ![alt](image.png) in Markdown"),
                                       (1, "A chart: ![](sheets://Ventas/chart)")])
        # a new presentation is not on the screen, and its answer says so
        r = self.good("slides.new", title="Otra", slides="## A\n- b")
        self.assertIn("not on the screen", r.say)
        # slides.add tells the model not to pick a presentation on a guess
        add = next(t for t in host.describe_app("slides")["tools"] if t["name"] == "add")
        self.assertIn("never add to another presentation on a guess", add["description"])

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


# --- The review of 8 Dec 2026: limits, speed and pictures --------------------------------------------------

def chunk(tag, body):
    return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)


def png_file(w, h, depth, ctype, rows, interlace=False, filters=(0, 1, 2, 3, 4), plte=b"", trns=b""):
    """A PNG written the long way (each filter done by hand, Adam7 by hand): rows are lists of samples."""
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ctype]
    nb = depth // 8
    bpp = channels * nb

    def raw_bytes(sub):
        out, prev, k = bytearray(), None, 0
        for samples in sub:
            line = b"".join(v.to_bytes(nb, "big") for v in samples)
            prev = prev if prev is not None else bytes(len(line))
            f = filters[k % len(filters)]
            k += 1
            enc = bytearray()
            for i, x in enumerate(line):
                a = line[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                if f == 0:
                    pred = 0
                elif f == 1:
                    pred = a
                elif f == 2:
                    pred = b
                elif f == 3:
                    pred = (a + b) // 2
                else:
                    p = a + b - c
                    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                    pred = a if pa <= pb and pa <= pc else b if pb <= pc else c
                enc.append((x - pred) & 255)
            out += bytes([f]) + enc
            prev = line
        return bytes(out)
    if interlace:
        data = b""
        for x0, y0, dx, dy in draw.ADAM7:
            sub = [[rows[y][x * channels + ch] for x in range(x0, w, dx) for ch in range(channels)]
                   for y in range(y0, h, dy)]
            if sub and sub[0]:
                data += raw_bytes(sub)
    else:
        data = raw_bytes(rows)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, depth, ctype, 0, 0, int(interlace)))
            + (chunk(b"PLTE", plte) if plte else b"") + (chunk(b"tRNS", trns) if trns else b"")
            + chunk(b"IDAT", zlib.compress(data)) + chunk(b"IEND", b""))


def old_wrap(text, size, width):
    """How lines were broken before (trying every cut): the new way must break at the same places."""
    lines = []
    for para in str(text).split("\n"):
        words = para.split()
        if not words:
            lines.append("")
            continue
        cur = ""
        for w in words:
            trial = (cur + " " + w) if cur else w
            if draw.measure(trial, size) <= width:
                cur = trial
                continue
            if cur:
                lines.append(cur)
            while draw.measure(w, size) > width and len(w) > 1:
                k = len(w)
                while k > 1 and draw.measure(w[:k], size) > width:
                    k -= 1
                lines.append(w[:k])
                w = w[k:]
            cur = w
        lines.append(cur)
    return lines


class ReviewLimitsTest(unittest.TestCase):
    def test_wrap_and_ellipsis_are_linear_and_cut_where_they_did(self):
        import random
        import time
        rnd = random.Random(8)
        alphabet = "abcdefghijklmnopqrstuvwxyzñáéíóú€ WWWiii.."
        for _ in range(150):
            text = "".join(rnd.choice(alphabet) for _ in range(rnd.randint(0, 160)))
            width = rnd.choice([30, 80, 200])
            # float sums in another order can differ in the last bit: compare away from a tie
            self.assertEqual(draw.wrap(text, 12, width + 1e-9), old_wrap(text, 12, width + 1e-9), text)
            cut = draw.ellipsis(text, 10, width)
            self.assertLessEqual(draw.measure(cut, 10), width + 1e-6)
        for n in (2000, 50000):
            t = time.monotonic()
            lines = draw.wrap("x" * n, 24, 600)
            self.assertLess(time.monotonic() - t, 1.0)
            self.assertEqual("".join(lines), "x" * n)
            self.assertTrue(all(draw.measure(t_, 24) <= 600 for t_ in lines))
            t = time.monotonic()
            self.assertTrue(draw.ellipsis("y" * n, 10, 100).endswith("…"))
            self.assertLess(time.monotonic() - t, 1.0)

    def test_png_kinds_read_here(self):
        import random
        rnd = random.Random(3)
        for depth, ctype in ((8, 0), (8, 2), (8, 3), (8, 4), (8, 6), (16, 0), (16, 2), (16, 4), (16, 6)):
            for interlace in (False, True):
                w, h = 11, 9
                ch = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ctype]
                top = 7 if ctype == 3 else (1 << depth) - 1
                rows = [[rnd.randint(0, top) for _ in range(w * ch)] for _ in range(h)]
                plte = bytes(rnd.randint(0, 255) for _ in range(24)) if ctype == 3 else b""
                trns = bytes([0, 128, 255, 7]) if ctype == 3 else b""
                png = png_file(w, h, depth, ctype, rows, interlace, plte=plte, trns=trns)
                got = draw.png_decode(png)
                self.assertIsNotNone(got, (depth, ctype, interlace))
                gw, gh, rgb, alpha = got
                hi = (lambda v: v >> 8) if depth == 16 else (lambda v: v)
                want_rgb, want_a = bytearray(), bytearray()
                for r in rows:
                    for x in range(w):
                        px = [hi(v) for v in r[x * ch:(x + 1) * ch]] if ctype != 3 else r[x:x + 1]
                        if ctype == 3:
                            want_rgb += plte[3 * px[0]:3 * px[0] + 3]
                            want_a.append(trns[px[0]] if px[0] < len(trns) else 255)
                        elif ctype in (0, 4):
                            want_rgb += bytes([px[0]] * 3)
                            if ctype == 4:
                                want_a.append(px[1])
                        else:
                            want_rgb += bytes(px[:3])
                            if ctype == 6:
                                want_a.append(px[3])
                self.assertEqual((gw, gh, rgb), (w, h, bytes(want_rgb)), (depth, ctype, interlace))
                self.assertEqual(alpha, bytes(want_a) if want_a else None, (depth, ctype, interlace))

    def test_a_decompression_bomb_is_refused_without_unpacking_it(self):
        import resource
        import time
        bomb = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(bytes(300 << 20), 9)) + chunk(b"IEND", b""))
        before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        t = time.monotonic()
        self.assertIsNone(draw.png_decode(bomb))
        self.assertLess(time.monotonic() - t, 1.0)
        self.assertLess(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before, 50 << 10)  # (KB) not 300 MB
        short = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 4, 4, 8, 2, 0, 0, 0))
                 + chunk(b"IDAT", zlib.compress(bytes(20))) + chunk(b"IEND", b""))
        self.assertIsNone(draw.png_decode(short))
        # one with transparency must be read here to go in a PDF: refused, named, drawn as a box
        rgba_bomb = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(bytes(300 << 20), 9)) + chunk(b"IEND", b""))
        c = draw.Canvas(50, 50)
        c.image(0, 0, 50, 50, rgba_bomb, "bomb.png")
        failed = []
        self.assertTrue(pdf_objects(pdf.write([c], failed=failed)))
        self.assertEqual(failed, ["bomb.png"])

    def test_pngs_the_pdf_carries(self):
        import random
        rnd = random.Random(5)
        w, h = 6, 5
        rgb16 = png_file(w, h, 16, 2, [[rnd.randint(0, 65535) for _ in range(3 * w)] for _ in range(h)])
        rgba16 = png_file(w, h, 16, 6, [[rnd.randint(0, 65535) for _ in range(4 * w)] for _ in range(h)])
        inter = png_file(w, h, 8, 2, [[rnd.randint(0, 255) for _ in range(3 * w)] for _ in range(h)], True)
        opaque = png_file(w, h, 8, 6, [[rnd.randint(0, 255) if i % 4 != 3 else 255 for i in range(4 * w)]
                                       for _ in range(h)])
        grey1 = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 8, 2, 1, 0, 0, 0, 0))
                 + chunk(b"IDAT", zlib.compress(b"\0\xaa\0\x55")) + chunk(b"IEND", b""))
        for name, png, want in (("rgb16", rgb16, b"/BitsPerComponent 16"), ("rgba16", rgba16, b"/SMask"),
                                ("inter", inter, b"/ColorSpace /DeviceRGB"), ("grey1", grey1, b"/BitsPerComponent 1"),
                                ("opaque", opaque, b"/ColorSpace /DeviceRGB")):
            c = draw.Canvas(40, 40)
            c.image(0, 0, 40, 40, png, name)
            failed = []
            objs = pdf_objects(pdf.write([c], failed=failed))
            self.assertEqual(failed, [], name)
            images = [b for b in objs.values() if b"/Subtype /Image" in b]
            self.assertTrue(any(want in b for b in images), name)
            if name == "opaque":  # all of it opaque: no mask
                self.assertFalse(any(b"/SMask" in b for b in images))
            if name == "inter":
                body = next(b for b in images if b"/DeviceRGB" in b)
                self.assertEqual(stream_of(body), draw.png_decode(inter)[2])
        # a transparent picture of 1 bit is not read here: named, and drawn as a framed box
        trns1 = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 8, 2, 1, 0, 0, 0, 0))
                 + chunk(b"tRNS", b"\0\0") + chunk(b"IDAT", zlib.compress(b"\0\xaa\0\x55")) + chunk(b"IEND", b""))
        c = draw.Canvas(40, 40)
        c.image(0, 0, 40, 40, trns1, "dots.png")
        c.image(0, 0, 40, 40, trns1, "dots.png")
        failed = []
        pdf.write([c], failed=failed)
        self.assertEqual(failed, ["dots.png"])

    def test_big_transparent_png_goes_into_the_pdf(self):
        w, h = 2600, 1700  # 4.4 million pixels: more than the drawing on the screen reads
        line = b"\0" + b"\x20\x40\x60\x80" * w
        png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
               + chunk(b"IDAT", zlib.compress(line * h)) + chunk(b"IEND", b""))
        c = draw.Canvas(400, 300)
        c.image(0, 0, 400, 300, png, "screenshot.png")
        failed = []
        objs = pdf_objects(pdf.write([c], failed=failed))
        self.assertEqual(failed, [])
        self.assertTrue(any(b"/SMask" in b for b in objs.values()))

    def test_charts_thin_out_many_points(self):
        import time
        pts = [(f"d{i}", float(i % 7)) for i in range(5000)]
        thin = draw.thin(pts, 200)
        self.assertEqual(len(thin), 200)
        self.assertEqual(thin[0], ("d0", sum(i % 7 for i in range(25)) / 25))
        self.assertEqual(draw.thin(pts[:50], 200), pts[:50])
        for kind in ("line", "bar"):
            t = time.monotonic()
            draw.to_png(draw.chart_canvas(kind, "t", pts, 480, 300), 2)
            self.assertLess(time.monotonic() - t, 3.0, kind)

    def test_a_huge_point_in_a_file_is_cut_before_it_is_drawn(self):
        import time
        for text in ("x" * 100000, ("word " * 20000).strip()):
            deck = {"title": "t", "look": "plain",
                    "slides": [{"kind": "points", "title": "T" * 5000, "notes": "",
                                "points": [(1, text)] + [(2, "p")] * 500}]}
            read = slides.read_odp(slides.odp_bytes(deck))
            self.assertTrue(read["own"])
            t = time.monotonic()
            data = slides.deck_pdf(read)
            self.assertLess(time.monotonic() - t, 3.0)
            self.assertTrue(data.startswith(b"%PDF"))
            s = slides.drawn(read["slides"][0])
            self.assertLessEqual(sum(len(t_) for _, t_ in s["points"]), slides.DRAW_CHARS)
            self.assertLessEqual(len(s["points"]), slides.DRAW_POINTS)
            self.assertTrue(s["points"][-1][1].endswith("…") and s["title"].endswith("…"))
        small = {"kind": "points", "title": "T", "notes": "", "points": [(1, "a"), (2, "b")]}
        self.assertEqual(slides.drawn(small), small)


class ReviewAppsTest(SlidesWithChartsTest):
    def test_a_long_chart_is_averaged_and_said(self):
        rows = "\n".join(f"day {i} | {i % 17}" for i in range(450))
        self.good("sheets.new", title="Daily", columns="Day, Amount", rows=rows)
        self.good("sheets.chart", sheet="Daily", kind="line", values="Amount", labels="Day")
        r = self.good("slides.new", title="Year", slides="## All\n![](sheets://Daily/chart)")
        self.assertIn("450 points", r.hint or "")
        self.assertIn(f"averaged into {slides.MAX_CHART_POINTS}", r.hint)
        deck = slides.load(self.path("Documents", "year.odp"))
        pic = deck["slides"][1]["picture"]
        self.assertEqual(len(pic["chart"]["points"]), slides.MAX_CHART_POINTS)
        self.assertNotIn("averaged", pic)
        r = self.good("slides.add", presentation="year", slides="## Again\n![](sheets://Daily/chart)")
        self.assertIn("450 points", r.hint or "")

    def test_a_picture_the_pdf_cannot_carry_is_named_or_given_to_libreoffice(self):
        dots = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 8, 2, 1, 0, 0, 0, 0))
                + chunk(b"tRNS", b"\0\0") + chunk(b"IDAT", zlib.compress(b"\0\xaa\0\x55")) + chunk(b"IEND", b""))
        with open(self.path("Pictures", "dots.png"), "wb") as fh:
            fh.write(dots)
        self.good("slides.new", title="Dots", slides="## Dots\n- a point\n![](dots)")
        r = self.good("slides.export", presentation="dots", format="pdf")
        self.assertEqual(r.data["made_by"], "falken")
        self.assertIn("'dots.png' could not be put in the PDF", r.hint)
        self.assertIn("LibreOffice is not there", r.hint)
        fake = self.path("convert.py")
        with open(fake, "w") as fh:
            fh.write("import os, sys, json\nsrc, out = sys.argv[1], sys.argv[sys.argv.index('--out') + 1]\n"
                     "p = os.path.join(out, os.path.splitext(os.path.basename(src))[0] + '.pdf')\n"
                     "open(p, 'wb').write(b'%PDF-1.4 from the box\\n%%EOF\\n')\n"
                     "print(json.dumps({'ok': True, 'data': {'output': p}}))\n")
        os.environ["FALKEN_CONVERT"] = json.dumps([sys.executable, fake])
        r = self.good("slides.export", presentation="dots", format="pdf")
        self.assertEqual(r.data["made_by"], "libreoffice")
        self.assertIn("so LibreOffice made this PDF", r.hint)
        with open(r.data["path"], "rb") as fh:
            self.assertIn(b"from the box", fh.read())
        with open(os.path.join(self.env["FALKEN_STATE"], "office.log")) as fh:
            events = [json.loads(x) for x in fh]
        self.assertTrue(any(e["step"] == "libreoffice" and e["event"] == "fallback" and e.get("pictures_lost") == 1
                            for e in events), events)

    def test_a_sheet_too_big_for_a_pdf_is_refused_and_a_far_cell_costs_nothing(self):
        import time
        sys.path.insert(0, os.path.join(ROOT, "apps", "sheets"))
        import sheets_odf as O
        import sheets_render as R
        book = O.Workbook()
        sh = O.Sheet("S")
        book.sheets.append(sh)
        sh.put(1, 1, O.Cell("text", "a"))
        sh.put(2000, 50, O.Cell("number", 5.0))
        t = time.monotonic()
        data = R.sheet_pdf(book, "x", O.shown, lambda c: c.kind == "number", lambda s, c: [], lambda s, c: "")
        self.assertLess(time.monotonic() - t, 3.0)
        self.assertTrue(data.startswith(b"%PDF"))
        sh.put(20000, 3, O.Cell("number", 1.0))
        with self.assertRaises(R.TooBig) as e:
            R.sheet_pdf(book, "x", O.shown, lambda c: True, lambda s, c: [], lambda s, c: "")
        self.assertIn(f"more than {R.MAX_PDF_PAGES} pages", e.exception.what)
        many = O.Sheet("M")
        for i in range(R.MAX_PDF_CELLS + 1):
            many.cells[(1 + i // 10, 1 + i % 10)] = O.Cell("number", 1.0)
        book.sheets = [many]
        with self.assertRaises(R.TooBig) as e:
            R.sheet_pdf(book, "x", O.shown, lambda c: True, lambda s, c: [], lambda s, c: "")
        self.assertIn("filled cells", e.exception.what)
        far = O.Workbook()
        tab = O.Sheet("Long")
        far.sheets.append(tab)
        tab.put(1, 1, O.Cell("text", "Amount"))
        tab.put(20000, 1, O.Cell("number", 1.0))
        with open(self.path("Documents", "long.ods"), "wb") as fh:
            fh.write(O.to_bytes(far, "Long"))
        r = self.call("sheets.export", sheet="long", format="pdf")
        self.assertEqual(r.code, "TOO_BIG", host.as_dict(r))
        self.assertIn("A CSV or Excel copy carries it all", host.as_dict(r)["hint"])
        self.assertFalse(os.path.exists(self.path("Documents", "long.pdf")))

    def test_the_chart_cache_is_pruned_and_names_its_parts(self):
        sys.path.insert(0, os.path.join(ROOT, "apps", "sheets"))
        import sheets_render as R
        old = R.KEEP_CHARTS
        R.KEEP_CHARTS = 3
        try:
            for i in range(6):
                R.chart_png("bar", f"t{i}", [("a", 1.0), ("b", float(i))])
                os.utime(R.chart_png("bar", f"t{i}", [("a", 1.0), ("b", float(i))]), (1000 + i, 1000 + i))
            R.prune(R.cache_dir(), 3)
        finally:
            R.KEEP_CHARTS = old
        names = os.listdir(R.cache_dir())
        self.assertEqual(len([n for n in names if n.startswith("chart-")]), 3)
        self.assertFalse([n for n in names if n.endswith(".part")])
