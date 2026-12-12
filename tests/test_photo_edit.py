"""Photo editing in Photos: the words read (crop, light, turn, size), and the edits end to end through the host over
real MCP, on small photos generated here (Pillow draws them; no one's photo).

    python3 -m unittest tests.test_photo_edit

Without Pillow the end-to-end tests are skipped (the words are still tested) and the application answers NO_ENGINE.
"""
import hashlib
import io
import json
import os
import random
import stat
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "reference", "python"))
sys.path.insert(0, os.path.join(ROOT, "apps", "photos"))

from falken import host  # noqa: E402
import photos_app as photos  # noqa: E402
import photos_edit as pe  # noqa: E402

try:
    from PIL import Image, ImageDraw, ImageStat
    from PIL.TiffImagePlugin import IFDRational
except ImportError:  # pragma: no cover
    Image = None

TODAY = "2026-12-06"
GPS = (36.7213, -4.4214)


def picture(w=240, h=160, noise=False):
    """A small scene: sky, sea, sand, a red and white tower on the left, a white plate bottom right."""
    img = Image.new("RGB", (w, h), (90, 150, 220))
    d = ImageDraw.Draw(img)
    d.rectangle([0, h // 2, w, int(h * 0.7)], fill=(30, 100, 150))
    d.rectangle([0, int(h * 0.7), w, h], fill=(220, 195, 140))
    for i in range(5):
        d.rectangle([w // 6, h // 5 + i * h // 10, w // 6 + w // 14, h // 5 + (i + 1) * h // 10],
                    fill=(200, 30, 30) if i % 2 else (245, 245, 245))
    d.rectangle([int(w * 0.6), int(h * 0.8), int(w * 0.75), int(h * 0.88)], fill=(250, 250, 250))
    if noise:
        rnd = random.Random(7)
        px = img.load()
        for y in range(h):
            for x in range(0, w, 1):
                r, g, b = px[x, y]
                n = rnd.randint(-40, 40)
                px[x, y] = (max(0, min(255, r + n)), max(0, min(255, g - n)), max(0, min(255, b + n)))
    return img


def exif_block(taken="2025:08:12 18:03:00", gps=GPS, orientation=None, makernote=False):
    ex = Image.Exif()
    ex[0x010F] = "Generated"
    if orientation:
        ex[0x0112] = orientation
    sub = {0x9003: taken}
    if makernote:
        sub[0x927C] = b"MAKERNOTE-SECRET" * 4
    ex[0x8769] = sub
    if gps:
        def dms(v):
            v = abs(v)
            d = int(v)
            m = int((v - d) * 60)
            return tuple(IFDRational(x) for x in (d, m, round((v - d - m / 60) * 3600, 2)))
        ex[0x8825] = {1: "N", 2: dms(gps[0]), 3: "W", 4: dms(gps[1])}
    return ex.tobytes()


def jpeg_bytes(img, **kw):
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90, exif=exif_block(**kw))
    return buf.getvalue()


def opened(path):
    with open(path, "rb") as fh:
        return Image.open(io.BytesIO(fh.read()))


def sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha1(fh.read()).hexdigest()


def info_of(path):
    """What Photos' own Exif reader finds in a file: {"taken", "gps"}."""
    with open(path, "rb") as fh:
        head = fh.read()
    block = photos.jpeg_exif(head) or photos.png_exif(head) or photos.webp_exif(head)
    return photos.tiff_info(block) if block else {}


class WordsTest(unittest.TestCase):
    def test_parts_said_in_words(self):
        self.assertEqual(pe.region("the left half"), {"box": [0.0, 0.0, 0.5, 1.0]})
        self.assertEqual(pe.region("la mitad izquierda"), {"box": [0.0, 0.0, 0.5, 1.0]})
        self.assertEqual(pe.region("top right corner"), {"box": [0.5, 0.0, 1.0, 0.5]})
        self.assertAlmostEqual(pe.region("el tercio de abajo")["box"][1], 2 / 3)
        self.assertEqual(pe.region("square"), {"ratio": [1, 1], "at": [0.5, 0.5]})
        self.assertEqual(pe.region("cuadrada"), {"ratio": [1, 1], "at": [0.5, 0.5]})
        self.assertEqual(pe.region("16:9")["ratio"], [16.0, 9.0])
        self.assertEqual(pe.region("4:3 on the left")["at"], [0.0, 0.5])
        self.assertEqual(pe.region("a bit tighter"), {"box": [0.1, 0.1, 0.9, 0.9]})
        self.assertEqual(pe.region("without the bottom"), {"box": [0.0, 0.0, 1.0, 0.75]})
        self.assertEqual(pe.region("quita la mitad derecha"), {"box": [0.0, 0.0, 0.5, 1.0]})
        self.assertEqual(pe.region("the centre"), {"box": [0.25, 0.25, 0.75, 0.75]})
        self.assertEqual(pe.region("keep the middle 60%"), {"box": [0.2, 0.2, 0.8, 0.8]})
        with self.assertRaises(pe.EditError) as e:
            pe.region("around her face")
        self.assertEqual(e.exception.code, "NOT_POSSIBLE")
        with self.assertRaises(pe.EditError):
            pe.region("nice")
        with self.assertRaises(pe.EditError):
            pe.region("square", ratios=False)  # a blur is a part, not a shape

    def test_a_thing_in_the_picture_is_not_a_place(self):
        # Run of 8 Dec 2026: a crop said as the thing to keep was read from its place words alone (the edges
        # trimmed, the whole photo, the centre) and the wrong part was cropped with no word said
        for said in ("el diagrama de infraestructura, sin los bordes de la ventana",
                     "la zona central donde está el diagrama, ajustado para que se vean todos los elementos",
                     "the diagram in the middle, without the title bar", "the licence plate"):
            with self.assertRaises(pe.EditError) as e:
                pe.region(said)
            self.assertEqual(e.exception.code, "NOT_POSSIBLE", said)
            self.assertIn("by its place", str(e.exception))
        for said in ("un poco más cerrado", "solo la mitad derecha de la foto", "keep the upper two thirds",
                     "la parte de arriba", "the right side of the picture", "the right 60%", "vertical para stories"):
            pe.region(said)  # places, shapes and sizes still read

    def test_places_said_otherwise_are_not_things(self):
        # Review of 8 Dec 2026: places with a word the lists lacked were refused as things in the picture
        read = {"the right-hand side": [0.5, 0.0, 1.0, 1.0], "left hand side": [0.0, 0.0, 0.5, 1.0],
                "upper left quadrant": [0.0, 0.0, 0.5, 0.5], "bottom strip": [0.0, 0.5, 1.0, 1.0],
                "la franja de arriba": [0.0, 0.0, 1.0, 0.5], "el centro, un poco más cerca": [0.25, 0.25, 0.75, 0.75],
                "everything except the edges": [0.1, 0.1, 0.9, 0.9], "ambos lados": [0.1, 0.1, 0.9, 0.9],
                "quita un poco de cada lado": [0.1, 0.1, 0.9, 0.9]}
        for said, box in read.items():
            self.assertEqual(pe.region(said), {"box": box}, said)
        for said in ("first third", "last third", "la segunda mitad", "primer tercio", "último tercio", "nice"):
            with self.assertRaises(pe.EditError) as e:
                pe.region(said)
            self.assertEqual(e.exception.code, "BAD_ARGS", said)  # not read: said so, never "a thing"
        for said in ("the tower", "la torre"):
            with self.assertRaises(pe.EditError) as e:
                pe.region(said)
            self.assertEqual(e.exception.code, "NOT_POSSIBLE", said)

    def test_more_or_less(self):
        self.assertEqual(pe.amount("more light"), 1.2)
        self.assertEqual(pe.amount("less dark"), 1.2)
        self.assertEqual(pe.amount("menos oscura"), 1.2)
        self.assertEqual(pe.amount("no tan oscura"), 1.2)
        self.assertEqual(pe.amount("un poco más de luz"), 1.1)
        self.assertEqual(pe.amount("much more"), 1.4)
        self.assertEqual(pe.amount("darker"), 0.8)
        self.assertEqual(pe.amount("less colour"), 0.8)
        self.assertEqual(pe.amount("+30%"), 1.3)
        self.assertEqual(pe.amount("-10%"), 0.9)
        self.assertEqual(pe.amount("20% less"), 0.8)
        with self.assertRaises(pe.EditError):
            pe.amount("nice")

    def test_turns_and_sizes(self):
        self.assertEqual(pe.turn("right"), ("rotate", 90))
        self.assertEqual(pe.turn("a la izquierda"), ("rotate", 270))
        self.assertEqual(pe.turn("upside down"), ("rotate", 180))
        self.assertEqual(pe.turn("-90"), ("rotate", 270))
        self.assertEqual(pe.turn("3 degrees"), ("straighten", 3.0))
        self.assertEqual(pe.turn("2 degrees left"), ("straighten", -2.0))
        with self.assertRaises(pe.EditError):
            pe.turn("45")
        self.assertEqual(pe.size_wanted("for mail"), (1600, 500, None))
        self.assertEqual(pe.size_wanted("para mandarla por WhatsApp"), (1600, 300, None))
        self.assertEqual(pe.size_wanted("1280 px, 200 KB"), (1280, 200, None))
        self.assertEqual(pe.size_wanted("2 MB"), (None, 2048, None))
        self.assertEqual(pe.size_wanted("half"), (None, None, 0.5))
        with self.assertRaises(pe.EditError):
            pe.size_wanted("5 KB")
        with self.assertRaises(pe.EditError):
            pe.size_wanted("bigger")


@unittest.skipIf(Image is None, "Pillow is not installed")
class EditTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.pics = os.path.join(t, "home", "Pictures")
        os.makedirs(self.pics)
        self.state = os.path.join(t, "state")
        self.env = {"PHOTOS_DIR": self.pics, "HOME": os.path.join(t, "home"),
                    "XDG_CACHE_HOME": os.path.join(t, "cache"), "FALKEN_APPS": os.path.join(ROOT, "apps"),
                    "FALKEN_AUDIT": os.path.join(t, "audit.jsonl"), "FALKEN_STATE": self.state,
                    "FALKEN_RUNTIME": os.path.join(t, "run"), "FALKEN_VIEW_CMD": "none", "PHOTOS_TODAY": TODAY}
        self.old = {k: os.environ.get(k) for k in list(self.env) + ["FALKEN_CALLER"]}
        os.environ.update(self.env)
        os.environ.pop("FALKEN_CALLER", None)
        # The lighthouse: stored on its side (Exif orientation 6), as a phone writes it; upright it is 240x160
        stored = picture().transpose(Image.Transpose.ROTATE_90)
        self.photo = self.put("Lighthouse 2025/IMG_0501.jpg", jpeg_bytes(stored, orientation=6))
        self.put("Beach 2025/IMG_0101.jpg", jpeg_bytes(picture(), gps=None))
        self.put("Beach 2025/IMG_0102.jpg", jpeg_bytes(picture(), gps=None))
        self.mark = sha(self.photo)

    def tearDown(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def put(self, rel, data):
        path = os.path.join(self.pics, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
        return path

    def call(self, target, **args):
        return host.call(target, args, None, request="test", views=False)

    def good(self, target, **args):
        r = self.call(target, **args)
        self.assertTrue(r.ok, host.as_dict(r))
        return r

    def copy(self, ext=".jpg"):
        return os.path.join(self.pics, "Lighthouse 2025", "IMG_0501-edited" + ext)

    def test_tools(self):
        client = host.connect(host.load_manifests()["photos"])
        try:
            tools = {t["name"]: t for t in client.list_tools()}
        finally:
            client.close()
        self.assertEqual(tools["edit"]["_meta"]["falken/risk"], "modify")
        self.assertTrue(tools["edit"]["_meta"]["falken/undo"])
        self.assertEqual(tools["edit"]["_meta"]["falken/postcondition"]["call"], "edited")
        self.assertTrue(tools["compare"]["_meta"]["falken/view"])
        self.assertEqual(tools["compare"]["_meta"]["falken/risk"], "read")
        self.assertFalse(tools["edit_revert"]["_meta"]["falken/listed"])
        self.assertFalse(tools["edited"]["_meta"]["falken/listed"])
        self.assertEqual(list(tools["edit"]["inputSchema"]["properties"])[0], "photo")

    def test_show_a_number_after_an_edit_is_the_edited_copy(self):
        # pilot 5, 12 Dec 2026: "photos.show 1" after the edit put the original on the screen
        self.good("photos.find", words="lighthouse")
        self.good("photos.edit", photo="1", look="black_and_white")
        r = self.good("photos.show", numbers="1")
        self.assertEqual(r.data["photos"][0]["photo"], "Lighthouse 2025/IMG_0501-edited.jpg", r.data)
        self.assertIn("EDITED copy", r.hint)
        self.assertIn("edited copy", r.say)
    def test_show_without_numbers_after_an_edit_is_the_edited_copy_and_a_number_after_it_too(self):
        self.good("photos.find", words="lighthouse")
        self.good("photos.edit", photo="1", look="black_and_white")
        r = self.good("photos.show")
        self.assertEqual([p["photo"] for p in r.data["photos"]], ["Lighthouse 2025/IMG_0501-edited.jpg"], r.data)
        self.assertIn("EDITED", r.hint)
        self.assertIn("edited copy", r.data["looked_for"])
        for _ in range(2):  # (and again: the list now holds the copy)
            r = self.good("photos.show", numbers="1")
            self.assertEqual(r.data["photos"][0]["photo"], "Lighthouse 2025/IMG_0501-edited.jpg", r.data)

    def test_show_a_number_of_another_photo_is_not_swapped(self):
        self.good("photos.find", words="beach")
        self.good("photos.edit", photo="lighthouse", look="black_and_white")
        r = self.good("photos.show", numbers="1")
        self.assertEqual(r.data["photos"][0]["photo"], "Beach 2025/IMG_0101.jpg", r.data)
        self.assertNotIn("EDITED", r.hint)

    def test_crop_keeps_the_original_its_date_its_place_and_turns_it_upright(self):
        r = self.good("photos.edit", photo="lighthouse", crop="the left half")
        self.assertTrue(r.verified)
        self.assertEqual(sha(self.photo), self.mark)  # the photo itself is never written
        self.assertIn("the original is unchanged", r.say)
        self.assertIn("photos.compare", r.hint)
        im = opened(self.copy())
        self.assertEqual(im.size, (120, 160))  # the left half of the upright picture
        self.assertEqual(im.getexif().get(0x0112), 1)
        px = im.convert("RGB").getpixel((45, 40))
        self.assertGreater(px[0], 200)  # the tower is on the left, as the user sees the photo
        got = info_of(self.copy())
        self.assertEqual(got["taken"].strftime("%Y-%m-%d %H:%M"), "2025-08-12 18:03")
        self.assertEqual(got["gps"], GPS)  # never touched unless asked
        self.assertEqual(r.data["location"], "kept")
        self.assertEqual(r.data["edited"], "Lighthouse 2025/IMG_0501-edited.jpg")

    def test_undo_goes_back_one_edit_at_a_time_to_no_copy(self):
        self.good("photos.edit", photo="lighthouse", crop="square")
        first = sha(self.copy())
        self.good("photos.edit", look="black_and_white")  # the photo being edited, without saying it again
        self.assertEqual(opened(self.copy()).mode, "L")
        self.good("photos.edit", format="png")
        self.assertFalse(os.path.exists(self.copy()))
        self.assertTrue(os.path.exists(self.copy(".png")))
        u = host.undo("photos", request="test")
        self.assertTrue(u.ok and u.verified, host.as_dict(u))
        self.assertTrue(os.path.exists(self.copy()) and not os.path.exists(self.copy(".png")))
        self.assertEqual(opened(self.copy()).mode, "L")
        self.assertTrue(host.undo("photos", request="test").ok)
        self.assertEqual(sha(self.copy()), first)  # made again from the original: the same bytes
        u = host.undo("photos", request="test")
        self.assertTrue(u.ok, host.as_dict(u))
        self.assertIn("no edited copy", u.say)
        self.assertFalse(os.path.exists(self.copy()))
        self.assertEqual(host.undo("photos", request="test").code, "NOTHING_TO_UNDO")
        self.assertEqual(sha(self.photo), self.mark)

    def test_remove_location_only_from_the_copy(self):
        r = self.good("photos.edit", photo="lighthouse", remove_location=True)
        self.assertEqual(r.data["location"], "removed")
        self.assertIn("keeps its location", r.hint)
        got = info_of(self.copy())
        self.assertNotIn("gps", got)
        self.assertIn("taken", got)  # the date stays
        self.assertEqual(info_of(self.photo)["gps"], GPS)
        r = self.good("photos.edit", light="more")  # it stays removed in later edits
        self.assertNotIn("gps", info_of(self.copy()))
        r = self.good("photos.edit", photo="beach 2025 0101", remove_location=True)
        self.assertIn("no location to remove", r.say)

    def test_smaller_for_sending(self):
        self.put("Big/IMG_0900.jpg", jpeg_bytes(picture(2000, 1500, noise=True)))
        r = self.good("photos.edit", photo="big", size="for whatsapp")
        path = os.path.join(self.pics, "Big", "IMG_0900-edited.jpg")
        self.assertLessEqual(os.path.getsize(path), 300 * 1024)
        self.assertEqual(max(opened(path).size), 1600)
        self.assertIn("still carries where it was taken", r.hint)  # offered, never done unasked
        self.assertEqual(info_of(path)["gps"], GPS)
        r = self.good("photos.edit", size="60 KB")
        self.assertLessEqual(os.path.getsize(path), 60 * 1024)
        self.assertEqual(r.data["kb"], round(os.path.getsize(path) / 1024))
        r = self.good("photos.edit", size="half")
        self.assertEqual(opened(path).size, (1000, 750))  # a new size replaces the one before

    def test_convert_and_a_transparent_png(self):
        self.good("photos.edit", photo="lighthouse", format="webp")
        with open(self.copy(".webp"), "rb") as fh:
            head = fh.read(12)
        self.assertEqual((head[:4], head[8:12]), (b"RIFF", b"WEBP"))
        self.assertEqual(info_of(self.copy(".webp"))["gps"], GPS)
        logo = Image.new("RGBA", (40, 40), (0, 0, 0, 0))
        ImageDraw.Draw(logo).ellipse([5, 5, 35, 35], fill=(200, 0, 0, 255))
        buf = io.BytesIO()
        logo.save(buf, "PNG")
        self.put("Logos/logo.png", buf.getvalue())
        self.good("photos.edit", photo="logo", format="jpeg")
        im = opened(os.path.join(self.pics, "Logos", "logo-edited.jpg"))
        self.assertEqual(im.format, "JPEG")
        self.assertGreater(min(im.getpixel((1, 1))), 240)  # the transparent part is white, not black

    def test_light_colour_looks(self):
        base = ImageStat.Stat(opened(self.photo).convert("L")).mean[0]
        self.good("photos.edit", photo="lighthouse", light="less dark")
        self.assertGreater(ImageStat.Stat(opened(self.copy()).convert("L")).mean[0], base + 10)
        self.good("photos.edit", start_over=True, light="darker")
        self.assertLess(ImageStat.Stat(opened(self.copy()).convert("L")).mean[0], base - 10)
        self.good("photos.edit", start_over=True, look="sepia")
        r, g, b = ImageStat.Stat(opened(self.copy()).convert("RGB")).mean
        self.assertTrue(r > g > b, (r, g, b))
        r = self.good("photos.edit", start_over=True, auto=True, contrast="more", saturation="a bit less")
        self.assertEqual(r.data["edits"], ["auto-improved", "contrast +20%", "saturation -10%"])
        r = self.good("photos.edit", start_over=True)
        self.assertFalse(os.path.exists(self.copy()))
        self.assertTrue(host.undo("photos", request="test").ok)  # start over is undone too
        self.assertTrue(os.path.exists(self.copy()))

    def test_turn_straighten_mirror(self):
        self.good("photos.edit", photo="lighthouse", rotate="right")
        self.assertEqual(opened(self.copy()).size, (160, 240))
        self.good("photos.edit", start_over=True, rotate="3")  # a small angle straightens
        w, h = opened(self.copy()).size
        self.assertTrue(w < 240 and h < 160 and abs(w / h - 1.5) < 0.1, (w, h))
        self.good("photos.edit", start_over=True, flip="horizontal")
        px = opened(self.copy()).convert("RGB").getpixel((240 - 240 // 6 - 8, 160 // 5 + 160 // 20))
        self.assertGreater(px[0], 200)  # the tower is on the right now
        self.assertEqual(self.call("photos.edit", straighten=45).code, "BAD_ARGS")

    def test_blur_a_part_and_a_caption(self):
        self.good("photos.edit", photo="lighthouse", blur="bottom right corner")
        after = opened(self.copy()).convert("RGB")
        from PIL import ImageOps
        upright = ImageOps.exif_transpose(opened(self.photo)).convert("RGB")
        box = (130, 90, 230, 150)  # around the plate
        self.assertLess(ImageStat.Stat(after.crop(box)).stddev[0], ImageStat.Stat(upright.crop(box)).stddev[0] * 0.8)
        top = (0, 0, 240, 60)
        self.assertLess(abs(ImageStat.Stat(after.crop(top)).mean[2] - ImageStat.Stat(upright.crop(top)).mean[2]), 3)
        r = self.good("photos.edit", start_over=True, text="Faro, agosto 2025", text_at="top")
        after = opened(self.copy()).convert("RGB")
        changed = ImageStat.Stat(Image.eval(after.crop(top), lambda v: v)).stddev[0]
        self.assertGreater(changed, ImageStat.Stat(upright.crop(top)).stddev[0] + 5)
        self.assertIn("text added", r.say)
        self.assertEqual(self.call("photos.edit", crop="around the face").code, "NOT_POSSIBLE")

    def test_a_crop_of_the_whole_photo_is_refused(self):
        # Run of 8 Dec 2026: "cropped to 100% x 100%" was answered as done, and nothing had been cropped
        r = self.call("photos.edit", photo="lighthouse", crop="todo")
        self.assertEqual(r.code, "BAD_ARGS")
        self.assertIn("whole photo", r.hint)
        self.assertFalse(os.path.exists(self.copy()))
        r = self.call("photos.edit", photo="lighthouse", crop="the diagram in the centre")
        self.assertEqual(r.code, "NOT_POSSIBLE")
        self.assertFalse(os.path.exists(self.copy()))

    def test_a_caption_in_colour_and_said_as_it_is(self):
        # Run of 8 Dec 2026: the answer said the text "always comes out black" of a white one, and a red one
        # was asked for on a black and white copy
        r = self.good("photos.edit", photo="lighthouse", look="black_and_white", text="firewall", text_at="top")
        self.assertIn("white with a dark outline, at the top", r.say)
        r = self.good("photos.edit", start_over=True, look="black_and_white", text="firewall", text_color="red")
        self.assertIn("red, at the bottom", r.say)
        img = opened(self.copy()).convert("RGB")
        red = sum(1 for p in img.getdata() if p[0] > 180 and p[1] < 90 and p[2] < 90)
        self.assertGreater(red, 20)  # a red text on the black and white photo (gray otherwise)
        self.assertEqual(self.call("photos.edit", text="x", text_color="purple").code, "BAD_ARGS")
        self.assertEqual(pe.colour_of("rojo"), "red")
        self.assertEqual(self.call("photos.edit", text_color="red").code, "BAD_ARGS")  # no text to colour

    def test_which_photo(self):
        r = self.call("photos.edit", photo="beach", crop="square")
        self.assertEqual(r.code, "WHICH_PHOTO")
        self.assertEqual(len(r.data["photos"]), 2)
        r = self.good("photos.edit", photo="2", crop="square")  # a number of the ones just listed
        self.assertTrue(os.path.exists(os.path.join(self.pics, "Beach 2025", "IMG_0102-edited.jpg")))
        self.good("photos.find", words="beach")  # the copy is found with them now: 3, the copy after its photo
        r = self.good("photos.edit", photo="3", light="more")  # the copy itself: its photo is edited again
        self.assertEqual(r.data["photo"], "Beach 2025/IMG_0102.jpg")
        self.assertEqual(r.data["edits"], ["cropped to a square", "light +20%"])
        self.assertFalse(os.path.exists(os.path.join(self.pics, "Beach 2025", "IMG_0102-edited-edited.jpg")))
        self.good("photos.find", words="beach")
        self.assertEqual(self.call("photos.edit", crop="square").code, "WHICH_PHOTO")  # 3 found since
        self.assertEqual(self.call("photos.edit", photo="sunset", crop="square").code, "NOT_FOUND")
        self.assertEqual(self.call("photos.edit", photo="lighthouse").code, "BAD_ARGS")  # nothing to change

    def test_a_copy_changed_by_something_else_is_left_alone(self):
        self.good("photos.edit", photo="lighthouse", crop="square")
        with open(self.copy(), "ab") as fh:
            fh.write(b"changed elsewhere")
        mark = sha(self.copy())
        r = self.good("photos.edit", light="more")
        self.assertEqual(sha(self.copy()), mark)
        self.assertTrue(r.data["edited"].endswith("IMG_0501-edited-2.jpg"))
        self.assertTrue(host.undo("photos", request="test").ok)
        self.assertTrue(host.undo("photos", request="test").ok)
        self.assertEqual(sha(self.copy()), mark)  # undo never deletes what it did not write

    def test_compare_shows_before_and_after(self):
        self.assertEqual(self.call("photos.compare", photo="lighthouse").code, "NOT_EDITED")
        self.good("photos.edit", photo="lighthouse", look="sepia")
        r = self.good("photos.compare")
        self.assertEqual([p["ref"] for p in r.view["parts"]], ["1", "2"])
        # every ref fits the view's margin whole (the demo of 8 Dec 2026 showed 'fore' and 'fter')
        from falken import view as fview
        self.assertTrue(all(len(p["ref"]) <= fview.GUTTER for p in r.view["parts"]))
        self.assertTrue(r.view["parts"][0]["text"].startswith("Before") and r.view["parts"][1]["text"].startswith("After"))
        self.assertEqual(r.view["parts"][0]["image"], self.photo)
        self.assertEqual(r.view["parts"][1]["image"], self.copy())
        self.assertIn("sepia", r.view["parts"][1]["text"])
        self.assertEqual(self.call("photos.compare").code, "OK")

    def test_no_thumbnail_or_makers_notes_in_the_copy(self):
        self.put("Cam/IMG_0700.jpg", jpeg_bytes(picture(), makernote=True))
        self.good("photos.edit", photo="cam", blur="all")
        with open(os.path.join(self.pics, "Cam", "IMG_0700-edited.jpg"), "rb") as fh:
            data = fh.read()
        self.assertNotIn(b"MAKERNOTE-SECRET", data)
        self.assertEqual(data.count(b"\xff\xd8"), 1)  # one picture in the file: no small one of before

    def test_the_trace_has_no_names_places_or_words(self):
        self.good("photos.edit", photo="lighthouse", crop="square", text="Secret caption", remove_location=True)
        self.call("photos.edit", photo="lighthouse", crop="around the face")
        self.good("photos.compare")
        path = os.path.join(self.state, "photos.log")
        with open(path) as fh:
            raw = fh.read()
        lines = [json.loads(x) for x in raw.splitlines()]
        self.assertEqual([x["event"] for x in lines], ["edit", "edit", "compare"])
        self.assertEqual([x["code"] for x in lines], ["OK", "NOT_POSSIBLE", "OK"])
        self.assertEqual(lines[0]["ops"], "crop,text,remove_location")
        self.assertEqual(lines[0]["gps"], "removed")
        for word in ("IMG_0501", "Lighthouse", "Secret", "36.7", "4.42", self.pics):
            self.assertNotIn(word, raw)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_remove_location_also_from_xmp_and_iptc(self):
        """A place can be outside the GPS directory: XMP (tag 700, in a TIFF or in a JPEG's Exif) and IPTC. The copy
        never takes them, and the answer says the location was removed."""
        xmp = (b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
               b'<rdf:Description xmlns:exif="http://ns.adobe.com/exif/1.0/" exif:GPSLatitude="40,25.0N"/></rdf:RDF>'
               b'</x:xmpmeta>')
        ex = Image.Exif()
        ex[700] = xmp
        ex[33723] = b"\x1c\x02\x5a\x00\x06Madrid"
        ex[34377] = b"8BIM-Madrid"
        buf = io.BytesIO()
        picture().save(buf, "JPEG", exif=ex.tobytes())
        self.put("Viaje/IMG_0800.jpg", buf.getvalue())
        buf = io.BytesIO()
        picture().save(buf, "TIFF", tiffinfo={700: xmp})
        self.put("Escaneos/scan_0900.tif", buf.getvalue())
        for words, copy, asked in (("viaje", "Viaje/IMG_0800-edited.jpg", True),
                                   ("escaneos", "Escaneos/scan_0900-edited.png", True),
                                   ("viaje", "Viaje/IMG_0800-edited.jpg", False)):
            args = {"remove_location": True} if asked else {"light": "more"}
            r = self.good("photos.edit", photo=words, start_over=True, **args)
            with open(os.path.join(self.pics, copy), "rb") as fh:
                data = fh.read()
            for leak in (b"GPSLatitude", b"Madrid", b"8BIM", b"xmpmeta"):
                self.assertNotIn(leak, data, (copy, leak))
            self.assertEqual(r.data["location"], "removed", copy)
            if asked:
                self.assertIn("location removed", r.say)
        # the TIFF's own structure (strips) is not carried as if it were the photo's description
        self.assertNotIn(0x0111, opened(os.path.join(self.pics, "Escaneos/scan_0900-edited.png")).getexif())

    def test_only_photo_formats_are_decoded(self):
        self.put("Raro/IMG_0950.jpg", b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 10 10\nshowpage\n")
        self.assertEqual(self.call("photos.edit", photo="raro", light="more").code, "CANNOT_READ")

    def test_writing_safely(self):
        # A new name is linked, never replaced: something put there meanwhile stays as it was
        planted = self.put("Otros/planted.jpg", b"not ours")
        with self.assertRaises(FileExistsError):
            photos.write_new(planted, b"ours")
        with open(planted, "rb") as fh:
            self.assertEqual(fh.read(), b"not ours")
        self.assertEqual([f for f in os.listdir(os.path.dirname(planted)) if f.endswith(".tmp")], [])
        # A failure is said without the user's folders
        self.assertEqual(photos.why(PermissionError(13, "Permission denied", "/home/ana/Fotos/x.jpg")),
                         "Permission denied")
        self.assertNotIn("/", photos.why(OSError("/home/ana/Fotos/x.jpg is odd")))
        # A copy someone changed is no longer taken for ours: editing it is editing it as a photo of its own
        self.good("photos.edit", photo="lighthouse", crop="square")
        with open(self.copy(), "ab") as fh:
            fh.write(b"changed")
        self.assertEqual(photos.original_of(self.copy())[0], self.copy())
        # A photo that grew past the limit after it was looked at is refused, not read whole
        old = photos.MAX_PHOTO
        photos.MAX_PHOTO = 100
        try:
            h = photos.load_history(photos.edit_id(self.photo), self.photo)
            with self.assertRaises(pe.EditError) as e:
                photos.make_copy(h)
            self.assertEqual(e.exception.code, "TOO_BIG")
        finally:
            photos.MAX_PHOTO = old

    def test_without_pillow(self):
        saved = pe.Image
        pe.Image = None
        try:
            r = photos.edit(photo="lighthouse", crop="square")
        finally:
            pe.Image = saved
        self.assertEqual(r.code, "NO_ENGINE")
        self.assertIn("Pillow", r.hint)
        self.assertFalse(os.path.exists(self.copy()))


if __name__ == "__main__":
    unittest.main()
