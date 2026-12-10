"""End-to-end tests: the host and the Photos application, over real MCP (and its reading of photos' own data and
of dates in words); the window's pictures (sixel) at the end.

    python3 -m unittest discover -s tests
"""
import base64
import hashlib
import json
import os
import re
import shutil
import stat
import struct
import sys
import tempfile
import unittest
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "reference", "python"))
sys.path.insert(0, os.path.join(ROOT, "apps", "photos"))

from falken import host, picture, view  # noqa: E402
import photos_app as photos  # noqa: E402

TODAY = "2026-12-06"
T0 = date(2026, 12, 6)

# A real JPEG of 16x8 pixels (ffmpeg's test pattern), without any Exif block
BASE_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAgAAAQABAAD//gAQTGF2YzYwLjMxLjEwMgD/2wBDAAg+Pkk+SVVVVVVVVWRdZGhoaGRkZGRoaGhwcHCDg4Nw"
    "cHBoaHBwfHyDg4+Tj4eHg4eTk5ubm7q6srLZ2eD/////xABqAAEBAQAAAAAAAAAAAAAAAAAHAgYBAQEBAQAAAAAAAAAAAAAAAAUH"
    "AwYQAAEDBAMBAAAAAAAAAAAAAAIRAAEyMRMDUSFhQREAAQMCBgMBAQAAAAAAAAAAAQACERIDcVEzMSEEoWGB0RP/wAARCAAIABAD"
    "ARIAAhIAAxIA/9oADAMBAAIRAxEAPwDLxrLFHX3xpI0C1LN1jSQTzORywUgGokXuoaQ4xw2B7qJPiEF291GQY2xK2Vb8M/Ksn19u"
    "1caJIgYj9VnOmk7Qr/pHM00/N1r1Nl//2Q==")


def tiff(taken=None, gps=None, e=">"):
    """An Exif block written by hand: IFD0 pointing to an Exif IFD (DateTimeOriginal) and a GPS IFD."""
    def ifd(entries, start):
        body, extra = struct.pack(e + "H", len(entries)), b""
        data_at = start + 2 + 12 * len(entries) + 4
        for tag, typ, cnt, val in entries:
            if len(val) <= 4:
                body += struct.pack(e + "HHI", tag, typ, cnt) + val.ljust(4, b"\0")
            else:
                body += struct.pack(e + "HHII", tag, typ, cnt, data_at + len(extra))
                extra += val + (b"\0" if len(val) % 2 else b"")
        return body + b"\0\0\0\0" + extra

    def rationals(*xs):
        return b"".join(struct.pack(e + "II", int(round(x * 10000)), 10000) for x in xs)

    def dms(v):
        v = abs(v)
        d = int(v)
        m = int((v - d) * 60)
        return rationals(d, m, (v - d - m / 60) * 3600)

    exif_e = [(0x9003, 2, 20, taken.encode() + b"\0")] if taken else []
    gps_e = []
    if gps:
        lat, lon = gps
        gps_e = [(1, 2, 2, (b"N" if lat >= 0 else b"S") + b"\0"), (2, 5, 3, dms(lat)),
                 (3, 2, 2, (b"E" if lon >= 0 else b"W") + b"\0"), (4, 5, 3, dms(lon))]
    n0 = bool(exif_e) + bool(gps_e)
    at = 8 + 2 + 12 * n0 + 4
    exif_b = ifd(exif_e, at) if exif_e else b""
    gps_at = at + len(exif_b)
    gps_b = ifd(gps_e, gps_at) if gps_e else b""
    ifd0 = ([(0x8769, 4, 1, struct.pack(e + "I", at))] if exif_e else []) + \
        ([(0x8825, 4, 1, struct.pack(e + "I", gps_at))] if gps_e else [])
    head = (b"MM\0\x2a" if e == ">" else b"II\x2a\0") + struct.pack(e + "I", 8)
    return head + ifd(ifd0, 8) + exif_b + gps_b


def jpeg(taken=None, gps=None, e=">"):
    """BASE_JPEG with an APP1 Exif block put right after its start."""
    if not taken and not gps:
        return BASE_JPEG
    app1 = b"Exif\0\0" + tiff(taken, gps, e)
    return BASE_JPEG[:2] + b"\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + BASE_JPEG[2:]


def digest(folder):
    """A mark of every file under a folder (but the albums'), to see that the photos were not touched."""
    out = {}
    for d, dirs, files in os.walk(folder):
        dirs[:] = [x for x in dirs if x != "Albums"]
        for f in files:
            with open(os.path.join(d, f), "rb") as fh:
                out[os.path.join(d, f)] = hashlib.sha1(fh.read()).hexdigest()
    return out


class Sandbox(unittest.TestCase):
    """Every test has its own Pictures, cache, log and state, and the same day."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.pics = os.path.join(t, "home", "Pictures")
        os.makedirs(self.pics)
        self.env = {"PHOTOS_DIR": self.pics, "HOME": os.path.join(t, "home"),
                    "XDG_CACHE_HOME": os.path.join(t, "cache"), "FALKEN_APPS": os.path.join(ROOT, "apps"),
                    "FALKEN_AUDIT": os.path.join(t, "audit.jsonl"), "FALKEN_STATE": os.path.join(t, "state"),
                    "FALKEN_RUNTIME": os.path.join(t, "run"), "FALKEN_VIEW_CMD": "none", "PHOTOS_TODAY": TODAY}
        self.old = {k: os.environ.get(k) for k in list(self.env) + ["FALKEN_CALLER"]}
        os.environ.update(self.env)
        os.environ.pop("FALKEN_CALLER", None)

    def tearDown(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def put(self, rel, data=None, **kw):
        path = os.path.join(self.pics, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data if data is not None else jpeg(**kw))
        return path

    def trip(self):
        """A beach trip in August 2025, a Christmas dinner (date in the name only), and an older August."""
        self.put("Playa 2025/IMG_0001.jpg", taken="2025:08:12 18:03:00", gps=(36.7213, -4.4214))
        self.put("Playa 2025/IMG_0002.jpg", taken="2025:08:13 10:30:00")
        self.put("Playa 2025/IMG_0003.jpg", taken="2025:08:14 20:15:00", e="<")
        self.put("Navidad/IMG_20251224_213000.jpg")
        self.put("Varias/pueblo.jpg", taken="2024:08:02 12:00:00")

    def call(self, target, token=None, **args):
        return host.call(target, args, token, request="test")

    def good(self, target, token=None, **args):
        r = self.call(target, token, **args)
        self.assertTrue(r.ok, host.as_dict(r))
        return r

    def names(self, r):
        return [p["photo"] for p in r.data["photos"]]

    def album(self, name):
        with open(os.path.join(self.pics, "Albums", name + ".m3u8"), encoding="utf-8") as fh:
            return fh.read()


class ProfileTest(Sandbox):
    def test_tools_and_what_the_host_reads(self):
        client = host.connect(host.load_manifests()["photos"])
        try:
            tools = {t["name"]: t for t in client.list_tools()}
        finally:
            client.close()
        self.assertEqual(set(tools), {"find", "show", "albums", "album_add", "album_remove", "album_delete",
                                      "state", "revert", "edit", "compare", "edited", "edit_revert"})
        listed = {n for n, t in tools.items() if t["_meta"].get("falken/listed", True)}
        self.assertEqual(listed, {"find", "show", "albums", "album_add", "album_remove", "album_delete", "edit",
                                  "compare"})
        self.assertEqual(tools["album_delete"]["_meta"]["falken/risk"], "delete")
        self.assertTrue(tools["album_delete"]["_meta"]["falken/preview"])
        self.assertTrue(tools["show"]["_meta"]["falken/view"])
        for name in ("find", "show", "albums"):
            self.assertEqual(tools[name]["_meta"]["falken/risk"], "read")
        for name in ("album_add", "album_remove", "album_delete"):
            self.assertEqual(tools[name]["_meta"]["falken/postcondition"]["call"], "state")


class ExifTest(unittest.TestCase):
    """What a photo says about itself, read by hand."""

    def test_date_and_gps_both_byte_orders(self):
        for e in (">", "<"):
            with self.subTest(e=e):
                got = photos.tiff_info(tiff("2025:08:12 18:03:07", (36.7213, -4.4214), e))
                self.assertEqual(got["taken"].isoformat(), "2025-08-12T18:03:07")
                self.assertAlmostEqual(got["gps"][0], 36.7213, places=3)
                self.assertAlmostEqual(got["gps"][1], -4.4214, places=3)
        self.assertEqual(photos.tiff_info(tiff(gps=(-33.9, 151.2)))["gps"], (-33.9, 151.2))

    def test_the_block_is_found_in_a_jpeg_and_broken_ones_are_harmless(self):
        block = photos.jpeg_exif(jpeg("2025:08:12 18:03:00"))
        self.assertEqual(photos.tiff_info(block)["taken"].year, 2025)
        self.assertIsNone(photos.jpeg_exif(BASE_JPEG))
        for junk in (b"", b"MM\0*", b"MM\0*\xff\xff\xff\xff", b"II*\0\x08\0\0\0\xff\xff" + b"\0" * 20,
                     tiff("0000:00:00 00:00:00"), os.urandom(300)):
            self.assertIsInstance(photos.tiff_info(junk), dict)
        self.assertEqual(photos.tiff_info(tiff("0000:00:00 00:00:00")), {})

    def test_dates_in_names(self):
        self.assertEqual(photos.name_time("IMG_20250812_180300.jpg").isoformat(), "2025-08-12T18:03:00")
        self.assertEqual(photos.name_time("IMG-20250812-WA0001.jpg").isoformat(), "2025-08-12T00:00:00")
        self.assertEqual(photos.name_time("2024-12-24 21.30.00.png").isoformat(), "2024-12-24T21:30:00")
        self.assertIsNone(photos.name_time("IMG_0001.jpg"))
        self.assertIsNone(photos.name_time("20251399.jpg"))


class PeriodTest(unittest.TestCase):
    """When, in words (English and Spanish, some French and German)."""

    def first(self, text):
        ranges, left = photos.read_period(text, T0)
        return (ranges[0][0], ranges[0][1], ranges[0][2]) if ranges else None, left

    def test_months_seasons_years(self):
        cases = {
            "August": (date(2026, 8, 1), date(2026, 9, 1), "August 2026"),
            "agosto": (date(2026, 8, 1), date(2026, 9, 1), "August 2026"),
            "agosto de 2024": (date(2024, 8, 1), date(2024, 9, 1), "August 2024"),
            "August 2025": (date(2025, 8, 1), date(2025, 9, 1), "August 2025"),
            "2025": (date(2025, 1, 1), date(2026, 1, 1), "2025"),
            "last summer": (date(2026, 6, 1), date(2026, 9, 1), "summer 2026"),
            "el verano pasado": (date(2026, 6, 1), date(2026, 9, 1), "summer 2026"),
            "summer 2024": (date(2024, 6, 1), date(2024, 9, 1), "summer 2024"),
            "verano de 2024": (date(2024, 6, 1), date(2024, 9, 1), "summer 2024"),
            "invierno 2025": (date(2025, 12, 1), date(2026, 3, 1), "winter 2025-2026"),
            "last year": (date(2025, 1, 1), date(2026, 1, 1), "last year (2025)"),
            "el año pasado": (date(2025, 1, 1), date(2026, 1, 1), "last year (2025)"),
            "este mes": (date(2026, 12, 1), date(2026, 12, 7), "this month"),
            "last month": (date(2026, 11, 1), date(2026, 12, 1), "last month"),
            "ayer": (date(2026, 12, 5), date(2026, 12, 6), "yesterday"),
            "12 August 2025": (date(2025, 8, 12), date(2025, 8, 13), "12 August 2025"),
            "12 de agosto": (date(2026, 8, 12), date(2026, 8, 13), "12 August 2026"),
            "2025-08-12": (date(2025, 8, 12), date(2025, 8, 13), "12 August 2025"),
            "août 2023": (date(2023, 8, 1), date(2023, 9, 1), "August 2023"),
        }
        for text, want in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.first(text), (want, ""))

    def test_a_month_without_its_year_can_be_any_years(self):
        ranges, _ = photos.read_period("December", T0)
        self.assertEqual([r[2] for r in ranges[:3]], ["December 2026", "December 2025", "December 2024"])
        ranges, _ = photos.read_period("summer", T0)
        self.assertEqual(ranges[0][2], "summer 2026")

    def test_words_are_left_and_bad_days_refused(self):
        self.assertEqual(self.first("la playa en agosto")[1], "la playa en")
        self.assertEqual(self.first("beach")[0], None)
        with self.assertRaises(ValueError):
            photos.read_period("30 de febrero de 2025", T0)


class PhotosTest(Sandbox):
    def test_find_by_month_says_which_year(self):
        self.trip()
        r = self.good("photos.find", when="August")
        self.assertEqual(self.names(r), ["Playa 2025/IMG_0001.jpg", "Playa 2025/IMG_0002.jpg",
                                         "Playa 2025/IMG_0003.jpg"])
        self.assertEqual(r.data["looked_for"], "August 2025")
        self.assertIn("No year was said", r.hint)
        self.assertEqual(r.data["photos"][0]["taken"], "Tue 2025-08-12 18:03")
        self.assertEqual(r.data["photos"][0]["gps"], "36.72130, -4.42140")
        self.assertIn("coordinates only", r.hint)
        r = self.good("photos.find", when="agosto de 2024")
        self.assertEqual(self.names(r), ["Varias/pueblo.jpg"])
        r = self.good("photos.find", when="last summer")  # summer 2026: none
        self.assertEqual(r.data["photos"], [])

    def test_find_by_words_in_folders_and_names(self):
        self.trip()
        for words in ("beach", "playa", "fotos de la playa", "the beach photos"):
            with self.subTest(words=words):
                self.assertEqual(self.good("photos.find", words=words).data["total"], 3)
        r = self.good("photos.find", words="beach August 2025")  # a date among the words
        self.assertEqual(r.data["looked_for"], "'beach', August 2025")
        self.assertEqual(r.data["total"], 3)
        r = self.good("photos.find", words="christmas")
        self.assertEqual(self.names(r), ["Navidad/IMG_20251224_213000.jpg"])
        self.assertEqual(r.data["photos"][0]["date_from"], "file name")
        r = self.good("photos.find", words="cumpleaños")
        self.assertEqual(r.data["photos"], [])
        self.assertIn("names of folders and files", r.hint)
        r = self.call("photos.find", when="banana")
        self.assertEqual(r.code, "BAD_ARGS")
        self.assertIn("last summer", r.hint)

    def test_a_photo_with_no_date_of_its_own(self):
        path = self.put("Descargas/sin fecha.jpg", data=BASE_JPEG)
        os.utime(path, (1754000000, 1754000000))  # 2025-07-31/08-01
        r = self.good("photos.find", words="descargas")
        self.assertEqual(r.data["photos"][0]["date_from"], "file time")
        self.assertIn("file's time", r.hint)

    def test_album_add_undo_and_the_photos_never_change(self):
        self.trip()
        before = digest(self.pics)
        self.good("photos.find", words="beach")
        r = self.good("photos.album_add", album="Verano 2025")
        self.assertTrue(r.verified)
        self.assertEqual(r.data["photos"], 3)
        self.assertIn("New album 'Verano 2025' with 3 photos", r.say)
        text = self.album("Verano 2025")
        self.assertEqual(text.splitlines(), ["#EXTM3U", "#PLAYLIST:Verano 2025", "../Playa 2025/IMG_0001.jpg",
                                             "../Playa 2025/IMG_0002.jpg", "../Playa 2025/IMG_0003.jpg"])
        self.good("photos.find", words="navidad")
        r = self.good("photos.album_add", album="verano 2025", numbers="1")  # the same album, said otherwise
        self.assertEqual(r.data["photos"], 4)
        r = self.good("photos.album_add", album="verano 2025", numbers="all")
        self.assertEqual(r.data["added"], 0)
        self.assertIn("in it already", r.hint)
        self.assertEqual(self.good("photos.albums").data["albums"], [{"name": "Verano 2025", "photos": 4}])
        self.assertTrue(host.undo("photos", request="test").ok)  # the one that added nothing
        self.assertTrue(host.undo("photos", request="test").ok)
        self.assertEqual(len(self.album("Verano 2025").splitlines()), 5)
        u = host.undo("photos", request="test")
        self.assertTrue(u.ok, host.as_dict(u))
        self.assertFalse(os.path.exists(os.path.join(self.pics, "Albums", "Verano 2025.m3u8")))
        self.assertEqual(digest(self.pics), before)

    def test_numbers_and_remove(self):
        self.trip()
        self.good("photos.find", words="playa")
        self.good("photos.album_add", album="Mejores", numbers="1, 3")
        self.assertEqual(self.album("Mejores").splitlines()[2:], ["../Playa 2025/IMG_0001.jpg",
                                                                  "../Playa 2025/IMG_0003.jpg"])
        self.assertEqual(self.call("photos.album_add", album="Mejores", numbers="7").code, "BAD_ARGS")
        r = self.good("photos.album_remove", album="mejores", numbers="1")
        self.assertTrue(r.verified)
        self.assertEqual(self.album("Mejores").splitlines()[2:], ["../Playa 2025/IMG_0003.jpg"])
        self.assertEqual(self.call("photos.album_remove", album="mejores", numbers="1").code, "WOULD_EMPTY")
        self.assertEqual(self.call("photos.album_remove", album="nada", numbers="1").code, "NOT_FOUND")
        self.assertTrue(host.undo("photos", request="test").ok)
        self.assertEqual(len(self.album("Mejores").splitlines()), 4)

    def test_an_album_needs_photos_found_first(self):
        r = self.call("photos.album_add", album="Vacío")
        self.assertEqual(r.code, "NOTHING_FOUND_YET")
        self.assertIn("photos.find", r.hint)

    def test_delete_asks_and_undo_brings_it_back(self):
        self.trip()
        self.good("photos.find", words="playa")
        self.good("photos.album_add", album="Playa")
        before = digest(self.pics)
        r = self.call("photos.album_delete", album="playa")
        self.assertEqual(r.code, "CONFIRM_REQUIRED")
        self.assertEqual(r.data["will"], "Delete the album 'Playa' (3 photos; the photos themselves stay where "
                                         "they are)")
        r = self.good("photos.album_delete", r.confirm, album="playa")
        self.assertTrue(r.verified)
        self.assertFalse(os.path.exists(os.path.join(self.pics, "Albums", "Playa.m3u8")))
        self.assertEqual(digest(self.pics), before)
        self.assertTrue(host.undo("photos", request="test").ok)
        self.assertEqual(len(self.album("Playa").splitlines()), 5)

    def test_the_view_has_the_pictures(self):
        self.trip()
        r = host.call("photos.show", {"words": "playa"}, request="test", views=False)
        self.assertTrue(r.ok, host.as_dict(r))
        self.assertEqual(r.view["kind"], "document")
        self.assertEqual([p["ref"] for p in r.view["parts"]], ["1", "2", "3"])
        self.assertEqual(r.view["parts"][0]["image"], os.path.join(self.pics, "Playa 2025", "IMG_0001.jpg"))
        self.assertIn("Tue 12 Aug 2025 18:03", r.view["parts"][0]["text"])
        self.assertIn("on the screen", r.say)
        one = host.call("photos.show", {"numbers": "2"}, request="test", views=False)  # of the last ones
        self.assertEqual([p["image"] for p in one.view["parts"]],
                         [os.path.join(self.pics, "Playa 2025", "IMG_0002.jpg")])
        self.good("photos.album_add", album="Playa")  # "these": all of what was shown, not the one
        self.assertEqual(len(self.album("Playa").splitlines()), 5)
        album = host.call("photos.show", {"album": "playa"}, request="test", views=False)
        self.assertEqual(album.view["title"], "Playa")
        self.assertEqual(len(album.view["parts"]), 3)
        out = host.call("photos.show", {"words": "playa"}, request="test")  # no screen here
        self.assertEqual(out.code, "NO_VIEW")
        # the window draws it; with no pictures in the terminal, a part shows its file's name
        text = view.frame(r.view, 70, 20, plain=True)
        self.assertIn("▣ Tue 12 Aug 2025 18:03 · Playa 2025/IMG_0001.jpg", text)

    def test_a_number_with_no_list_shows_nothing(self):
        # Run of 8 Dec 2026: "number 1" with nothing found or shown before was the oldest of the newest photos,
        # an older screenshot, put on the screen as if it were the edited copy asked for
        self.trip()
        r = host.call("photos.show", {"numbers": "1"}, request="test", views=False)
        self.assertEqual(r.code, "NOTHING_FOUND_YET")
        self.assertIn("photos.compare", r.hint)
        self.assertIsNone(r.view)
        self.good("photos.find", words="playa")
        r = host.call("photos.show", {"numbers": "1"}, request="test", views=False)
        self.assertTrue(r.ok, host.as_dict(r))

    def test_the_list_found_last_expires(self):
        # 9 Dec 2026: a show with no words put up the search of the day before
        self.trip()
        self.good("photos.find", words="playa")
        r = host.call("photos.show", {}, request="test", views=False)
        self.assertEqual(len(r.data["photos"]), 3)               # still "these"
        old = os.path.getmtime(photos.last_path()) - 2 * 3600
        os.utime(photos.last_path(), (old, old))
        self.assertEqual(photos.recall(), (None, None))
        self.assertEqual(self.call("photos.album_add", album="Viejo").code, "NOTHING_FOUND_YET")
        r = host.call("photos.show", {}, request="test", views=False)
        self.assertEqual(r.data["looked_for"], "the newest photos")
        self.assertEqual(r.data["total"], 5)

    def test_using_the_list_slides_its_half_hour(self):
        self.trip()
        self.good("photos.find", words="playa")
        made = os.path.getmtime(photos.last_path())
        old = made - 40 * 60
        os.utime(photos.last_path(), (old, old))                  # made 40 minutes ago
        self.assertEqual(photos.recall(), (None, None))
        os.utime(photos.last_path(), (made - 20 * 60,) * 2)       # 20 minutes ago: still these
        r = host.call("photos.show", {"numbers": "2"}, request="test", views=False)
        self.assertTrue(r.ok, host.as_dict(r))                    # used: its half hour starts again
        self.assertAlmostEqual(os.path.getmtime(photos.last_path()), made - 20 * 60, delta=1)   # (made-at unchanged)
        def used_ago(minutes):
            with open(photos.last_path()) as fh:
                got = json.load(fh)
            got["used"] = __import__("time").time() - minutes * 60
            with open(photos.last_path(), "w") as fh:
                json.dump(got, fh)
            os.utime(photos.last_path(), (old, old))               # (made long ago)
        used_ago(25)
        self.assertEqual(len(photos.recall()[0]), 3)               # made 40 min ago, used 25 min ago
        self.good("photos.album_add", album="Playa")               # used again: now
        self.assertEqual(len(photos.recall()[0]), 3)
        used_ago(35)
        self.assertEqual(photos.recall(), (None, None))

    def test_without_a_number_which_photo_still_asks(self):
        self.trip()
        self.good("photos.find", words="playa")
        r = self.call("photos.edit", rotate="90")
        self.assertEqual(r.code, "WHICH_PHOTO", host.as_dict(r))

    def test_the_newest_photo_is_the_newest_file(self):
        self.trip()
        newest = self.put("Capturas/Captura.jpg", taken="2020:01:01 10:00:00")   # an old date, a file made now
        for rel in ("Playa 2025/IMG_0001.jpg", "Playa 2025/IMG_0002.jpg", "Playa 2025/IMG_0003.jpg",
                    "Navidad/IMG_20251224_213000.jpg", "Varias/pueblo.jpg"):
            os.utime(os.path.join(self.pics, rel), (1754000000, 1754000000))
        r = host.call("photos.show", {}, request="test", views=False)
        self.assertEqual(r.data["photos"][-1]["photo"], "Capturas/Captura.jpg")
        r = self.good("photos.find")
        self.assertEqual(self.names(r)[-1], "Capturas/Captura.jpg")
        self.assertEqual(photos.newest_files(photos.scan([self.pics]), 1)[0]["path"], newest)

    def test_the_windows_calls_do_not_change_which_are_these(self):
        self.trip()
        self.good("photos.find", words="playa")
        client = host.connect(host.load_manifests()["photos"], {"FALKEN_CALLER": "view"})
        try:
            body = host._structured(client.call_tool("show", {"words": "navidad"}))
        finally:
            client.close()
        self.assertTrue(body["ok"])
        self.assertEqual(len(body["view"]["parts"]), 1)
        self.good("photos.album_add", album="Playa")
        self.assertEqual(len(self.album("Playa").splitlines()), 5)

    def test_index_is_kept_and_follows_changes(self):
        self.trip()
        self.good("photos.find", when="2025")
        index_file = os.path.join(self.env["XDG_CACHE_HOME"], "falken", "photos-index.json")
        with open(index_file, encoding="utf-8") as fh:
            index = json.load(fh)["photos"]
        self.assertEqual(len(index), 5)
        path = os.path.join(self.pics, "Playa 2025", "IMG_0002.jpg")
        self.assertEqual(index[path]["t"], "2025-08-13 10:30:00")
        self.put("Playa 2025/IMG_0002.jpg", taken="2023:01:02 03:04:05")
        st = os.stat(path)
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 10 ** 9))
        r = self.good("photos.find", when="2023")
        self.assertEqual(self.names(r), ["Playa 2025/IMG_0002.jpg"])
        os.remove(path)
        self.good("photos.find")
        with open(index_file, encoding="utf-8") as fh:
            self.assertNotIn(path, json.load(fh)["photos"])

    def test_a_folder_the_user_names(self):
        usb = os.path.join(self.env["HOME"], "USB", "DCIM")
        os.makedirs(usb)
        with open(os.path.join(usb, "DSC_0001.JPG"), "wb") as fh:
            fh.write(jpeg("2025:05:01 09:00:00"))
        r = self.good("photos.find", folder="usb")
        self.assertEqual(self.names(r), ["DCIM/DSC_0001.JPG"])
        self.assertEqual(self.good("photos.find", folder="USB", when="May 2025").data["total"], 1)
        self.assertEqual(self.call("photos.find", folder="/etc").code, "BAD_ARGS")
        self.assertEqual(self.call("photos.find", folder="../../..").code, "BAD_ARGS")

    def test_links_are_not_followed(self):
        outside = os.path.join(self.tmp.name, "secret.jpg")
        with open(outside, "wb") as fh:
            fh.write(jpeg("2025:08:12 10:00:00"))
        os.makedirs(os.path.join(self.pics, "Playa"))
        os.symlink(outside, os.path.join(self.pics, "Playa", "link.jpg"))
        os.symlink(self.tmp.name, os.path.join(self.pics, "everything"))
        self.assertEqual(self.good("photos.find", when="2025").data["photos"], [])
        self.put("Playa/real.jpg", taken="2025:08:12 10:00:00")
        self.good("photos.find", words="playa")
        os.symlink(self.tmp.name, os.path.join(self.pics, "Albums"))
        r = self.call("photos.album_add", album="X")
        self.assertEqual(r.code, "NOT_A_FOLDER")
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "X.m3u8")))

    def test_names_reach_the_agent_cleaned_and_cut(self):
        folder = "Fiesta‮​ " + "muy " * 40
        self.put(folder + "/a\x1b[31m.jpg", taken="2025:08:12 10:00:00")
        r = self.good("photos.find", words="fiesta")
        name = r.data["photos"][0]["photo"]
        self.assertLessEqual(len(name), photos.NAME_SHOWN)
        self.assertTrue(name.startswith("…") and name.endswith("a[31m.jpg"))
        self.assertFalse(any(unicodedata_category(c) in ("Cc", "Cf") for c in name))


def unicodedata_category(c):
    import unicodedata
    return unicodedata.category(c)


# --- The window's pictures ---------------------------------------------------------------------

def unsixel(text):
    """(w, h, palette, {(x, y): colour}) of a sixel text: a small reader, to check the writer."""
    assert text.startswith("\x1bP") and text.endswith("\x1b\\"), text[:20]
    body = text[text.index("q") + 1:-2]
    m = re.match(r'"1;1;(\d+);(\d+)', body)
    w, h = int(m.group(1)), int(m.group(2))
    body = body[m.end():]
    pal, px, x, y, color, i = {}, {}, 0, 0, None, 0
    while i < len(body):
        c = body[i]
        if c == "#":
            m = re.match(r"#(\d+)(?:;2;(\d+);(\d+);(\d+))?", body[i:])
            color = int(m.group(1))
            if m.group(2):
                pal[color] = tuple(int(v) for v in m.group(2, 3, 4))
            i += m.end()
            continue
        if c in "$-":
            x, y, i = 0, y + (6 if c == "-" else 0), i + 1
            continue
        rep = 1
        if c == "!":
            m = re.match(r"!(\d+)(.)", body[i:])
            rep, c, i = int(m.group(1)), m.group(2), i + m.end()
        else:
            i += 1
        bits = ord(c) - 63
        for _ in range(rep):
            for k in range(6):
                if bits >> k & 1:
                    assert (x, y + k) not in px, "two colours on one pixel"
                    px[(x, y + k)] = color
            x += 1
    return w, h, pal, px


class PictureTest(unittest.TestCase):
    def test_sixel_of_a_small_picture(self):
        w, h = 7, 8  # (not a multiple of six rows)
        rgb = bytearray()
        for y in range(h):
            for x in range(w):
                rgb += bytes((128, 128, 128) if y == 7 else (255, 0, 0) if x < 4 else (0, 0, 255))
        text = picture.sixel(w, h, bytes(rgb))
        self.assertTrue(text.isascii())
        sw, sh, pal, px = unsixel(text)
        self.assertEqual((sw, sh), (w, h))
        self.assertEqual(len(px), w * h)  # every pixel, once
        self.assertEqual(pal[px[(0, 0)]], (100, 0, 0))
        self.assertEqual(pal[px[(6, 5)]], (0, 0, 100))
        self.assertEqual(pal[px[(3, 7)]][0], pal[px[(3, 7)]][1])  # a grey
        self.assertAlmostEqual(pal[px[(3, 7)]][0], 50, delta=3)
        self.assertIn("!4", text)  # runs are coded

    def test_crop_and_ppm(self):
        rgb = bytes(range(4 * 3 * 3))
        self.assertEqual(picture.crop(4, 3, rgb, 1, 5), (4, 2, rgb[12:]))
        self.assertEqual(picture.read_ppm(b"P6\n4 3\n255\n" + rgb), (4, 3, rgb))
        self.assertIsNone(picture.read_ppm(b"P6\n4 3\n255\n" + rgb[:-1]))
        self.assertIsNone(picture.read_ppm(b"<html>"))

    def test_load_gives_ffmpeg_an_open_file_never_a_name(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        fake = os.path.join(tmp.name, "ffmpeg")
        argv_file = os.path.join(tmp.name, "argv.json")
        with open(fake, "w") as fh:  # reads the photo from the fd it is given and answers a 4x2 PPM
            fh.write(f"#!{sys.executable}\nimport json, os, sys\n"
                     "fd = int(sys.argv[sys.argv.index('-i') + 1].split(':')[1])\n"
                     "data = os.read(fd, 1 << 20)\n"
                     f"json.dump({{'argv': sys.argv[1:], 'start': data[:3].hex()}}, open({argv_file!r}, 'w'))\n"
                     "sys.stdout.buffer.write(b'P6\\n4 2\\n255\\n' + bytes(24))\n")
        # (an answer that is not the BMP asked for: the fixed palette, from a second, plain PPM run)
        os.chmod(fake, 0o755)
        photo = os.path.join(tmp.name, "-rf name; with spaces.jpg")
        with open(photo, "wb") as fh:
            fh.write(BASE_JPEG)
        old = os.environ.get("FALKEN_FFMPEG")
        os.environ["FALKEN_FFMPEG"] = fake
        try:
            self.assertEqual(picture.load(photo, 40, 20), (4, 2, bytes([picture.quantize(bytes(3))[0]]) * 8,
                                                           picture.PALETTE))
            with open(argv_file) as fh:
                got = json.load(fh)
            self.assertEqual(got["start"], "ffd8ff")
            self.assertNotIn(photo, got["argv"])
            self.assertEqual(got["argv"][got["argv"].index("-f") + 1], "jpeg_pipe")
            self.assertIn("scale=40:20:force_original_aspect_ratio=decrease,format=rgb24", got["argv"])
            link = os.path.join(tmp.name, "link.jpg")
            os.symlink(photo, link)
            self.assertIsNone(picture.load(link, 40, 20))          # a link
            self.assertIsNone(picture.load("relative.jpg", 40, 20))  # not an absolute path
            text = os.path.join(tmp.name, "notes.jpg")
            with open(text, "w") as fh:
                fh.write("#EXTM3U\nfile:///etc/passwd\n")
            self.assertIsNone(picture.load(text, 40, 20))          # not a picture's first bytes
        finally:
            if old is None:
                os.environ.pop("FALKEN_FFMPEG", None)
            else:
                os.environ["FALKEN_FFMPEG"] = old

    @unittest.skipUnless(picture.ffmpeg(), "no ffmpeg here")
    def test_load_with_the_real_ffmpeg(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        photo = os.path.join(tmp.name, "p.jpg")
        with open(photo, "wb") as fh:
            fh.write(jpeg("2025:08:12 10:00:00"))
        w, h, idx, palette = picture.load(photo, 64, 64)
        self.assertEqual((w, h), (64, 32))  # its shape kept
        self.assertEqual(len(idx), w * h)
        self.assertTrue(picture.sixel(w, h, idx, palette).startswith("\x1bP"))

    def test_layout_leaves_rows_for_pictures_and_the_viewer_places_them(self):
        doc = {"kind": "document", "title": "Playa", "status": "2 photos",
               "parts": [{"ref": "1", "text": "Tue 12 Aug 2025 · IMG_0001.jpg", "image": "/p/IMG_0001.jpg"},
                         {"ref": "2", "text": "Wed 13 Aug 2025 · IMG_0002.jpg", "image": "/p/IMG_0002.jpg"},
                         {"ref": "3", "text": "Thu 14 Aug 2025 · IMG_0003.jpg", "image": "/p/IMG_0003.jpg"}]}
        lines = view.layout(doc, 60, pictures=4)
        self.assertEqual([ln.image for ln in lines[:4]], [("/p/IMG_0001.jpg", i, 4) for i in range(4)])
        self.assertEqual(lines[0].ref, "1")
        self.assertEqual(lines[4].text, "Tue 12 Aug 2025 · IMG_0001.jpg")
        self.assertEqual(lines[5].text, "")  # between two parts
        self.assertEqual(lines[6].image, ("/p/IMG_0002.jpg", 0, 4))
        out = view.frame(doc, 60, 20, plain=True, pictures=4).split("\n")
        self.assertEqual(out[3].strip(), "1")  # the number beside the picture, and nothing else there
        self.assertEqual(out[4], "")
        v = view.Viewer("photos")
        v.resize(60, 20)
        v.set_result(doc, None, 0)
        self.assertEqual(v.picture_rows(), 0)  # a terminal with no pictures
        self.assertIn("▣", v.render())
        v.sixel = True
        self.assertEqual(v.picture_rows(), 6)  # half of the body each
        self.assertEqual(v.placements(), [(3, "/p/IMG_0001.jpg", 0, 6, 6), (11, "/p/IMG_0002.jpg", 0, 6, 6)])
        v.handle(("key", "down"))
        v.handle(("key", "down"))
        self.assertEqual(v.placements()[0], (3, "/p/IMG_0001.jpg", 2, 4, 6))  # only the rows on the screen
        self.assertEqual(view.read_probe(b"\x1b[6;20;10t\x1b[?62;4;22cq"), (True, (10, 20), b"q"))
        self.assertEqual(view.read_probe(b"\x1b[?62;22c"), (False, None, b""))
        self.assertEqual(view.read_probe(b"\x1b[?1;0;1024S\x1b[?62;4c"), (True, None, b""))
        self.assertEqual(view.read_registers(b"\x1b[6;20;10t\x1b[?1;0;1024S\x1b[?62;4c"), 1024)
        self.assertIsNone(view.read_registers(b"\x1b[?1;3;0S\x1b[?62;4c"))  # (an error: not known)
        self.assertIsNone(view.read_registers(b"\x1b[?62;4c"))


def bmp24(w, h, pixel):
    """A 24-bit BMP of w x h whose (x, y) pixel is pixel(x, y) = (r, g, b): a fixture ffmpeg reads (bmp_pipe)."""
    stride = (w * 3 + 3) & ~3
    body = bytearray()
    for y in range(h - 1, -1, -1):
        row = bytearray()
        for x in range(w):
            r, g, b = pixel(x, y)
            row += bytes((b, g, r))
        body += row + bytes(stride - len(row))
    head = struct.pack("<2sIHHI", b"BM", 54 + len(body), 0, 0, 54)
    dib = struct.pack("<IiiHHIIiiII", 40, w, h, 1, 24, 0, len(body), 2835, 2835, 0, 0)
    return head + dib + bytes(body)


def gradient(x, y, w=192, h=96):
    """A sky: dark blue to orange, the picture a fixed palette draws in bands."""
    t = (x / (w - 1) + y / (h - 1)) / 2
    return (round(16 + 239 * t), round(48 + 96 * t), round(96 - 32 * t))


def shown(text):
    """The rgb (0..255) of every pixel of a sixel text, read back."""
    w, h, pal, px = unsixel(text)
    out = bytearray(w * h * 3)
    for (x, y), c in px.items():
        out[(y * w + x) * 3:(y * w + x) * 3 + 3] = bytes(round(v * 255 / 100) for v in pal[c])
    return bytes(out)


def rms(a, b, w, h, block=1):
    """The colour error of b against a (0..255): of each pixel, or of the means of block x block squares
    (what the eye sees, which a dither keeps)."""
    total = n = 0
    for by in range(0, h - block + 1, block):
        for bx in range(0, w - block + 1, block):
            for c in range(3):
                sa = sum(a[((by + j) * w + bx + i) * 3 + c] for j in range(block) for i in range(block))
                sb = sum(b[((by + j) * w + bx + i) * 3 + c] for j in range(block) for i in range(block))
                total += ((sa - sb) / block / block) ** 2
                n += 1
    return (total / n) ** 0.5


class PhotoQualityTest(unittest.TestCase):
    """The photo's own palette, dithered (ffmpeg's palettegen and paletteuse), and the fixed one as a fallback."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def fixture(self, w, h, pixel, name="sky.bmp"):
        path = os.path.join(self.tmp.name, name)
        with open(path, "wb") as fh:
            fh.write(bmp24(w, h, pixel))
        return path

    def test_read_bmp_bottom_up_and_padded(self):
        pal = bytes((0, 0, 255, 0, 0, 255, 0, 0, 255, 0, 0, 0))  # BGRA: red, green, blue
        rows = [bytes((2, 2, 2, 0)), bytes((0, 1, 0, 0))]       # bottom row first, 3 pixels and a pad byte
        head = struct.pack("<2sIHHI", b"BM", 0, 0, 0, 54 + 12)
        dib = struct.pack("<IiiHHIIiiII", 40, 3, 2, 1, 8, 0, 8, 0, 0, 3, 0)
        w, h, idx, palette = picture.read_bmp(head + dib + pal + b"".join(rows))
        self.assertEqual((w, h, idx), (3, 2, bytes((0, 1, 0, 2, 2, 2))))
        self.assertEqual(palette, [(255, 0, 0), (0, 255, 0), (0, 0, 255)])
        self.assertIsNone(picture.read_bmp(head + dib + pal + rows[0]))  # cut short
        self.assertIsNone(picture.read_bmp(b"P6\n1 1\n255\n\0\0\0"))

    @unittest.skipUnless(picture.ffmpeg(), "no ffmpeg here")
    def test_the_photo_has_its_own_palette_dithered(self):
        w, h = 192, 96
        path = self.fixture(w, h, gradient)
        got = picture.load(path, w, h)
        self.assertEqual(len(got), 4)
        gw, gh, idx, palette = got
        self.assertEqual((gw, gh), (w, h))
        self.assertLessEqual(len(palette), picture.COLORS)
        fixed = len(set(picture.quantize(bmp_rgb(w, h, gradient))))
        self.assertGreater(len(set(idx)), 3 * fixed)  # many more colours than the fixed palette finds
        # a terminal with 16 registers: 16 colours at most, dithered (neighbours differ well inside a band)
        gw, gh, idx16, pal16 = picture.load(path, w, h, colors=16)
        self.assertLessEqual(len(pal16), 16)
        self.assertLessEqual(len(set(idx16)), 16)
        changes = sum(idx16[y * w + x] != idx16[y * w + x + 1] for y in range(h) for x in range(w - 1))
        self.assertGreater(changes, 20 * h)  # bands would change colour about 16 times a row

    @unittest.skipUnless(picture.ffmpeg(), "no ffmpeg here")
    def test_colour_error_on_a_gradient_is_lower_than_the_fixed_palette(self):
        w, h = 192, 96
        rgb = bmp_rgb(w, h, gradient)
        before = shown(picture.sixel(w, h, rgb))                      # the fixed palette
        gw, gh, idx, palette = picture.load(self.fixture(w, h, gradient), w, h)
        after = shown(picture.sixel(gw, gh, idx, palette))
        b1, a1 = rms(rgb, before, w, h), rms(rgb, after, w, h)
        b4, a4 = rms(rgb, before, w, h, 4), rms(rgb, after, w, h, 4)
        self.assertLess(a1, b1 / 3, (b1, a1))
        self.assertLess(a4, 2.0, (b4, a4))   # seen from a little away, the sky as it is
        self.assertGreater(b4, 5.0)

    @unittest.skipUnless(picture.ffmpeg(), "no ffmpeg here")
    def test_a_window_full_of_photo_is_fast(self):
        import time
        w, h = 1000, 700
        noise = hashlib.sha256(b"grain").digest() * 4

        def pixel(x, y):
            r, g, b = gradient(x, y, w, h)
            n = noise[(x * 7 + y * 13) % len(noise)] % 9 - 4
            return (max(0, min(255, r + n)), max(0, min(255, g + n)), max(0, min(255, b + n)))
        path = self.fixture(w, h, pixel)
        t = time.monotonic()
        pw, ph, idx, palette = picture.load(path, w, h)
        for top in range(0, ph - 17, 18):   # as the window draws it: a band of rows at a time
            picture.sixel(*picture.crop(pw, ph, idx, top, 18), palette)
        self.assertLess(time.monotonic() - t, 6.0)   # about 0.8 s on the server, 2-3 s on a slow laptop

    def test_without_palettegen_the_fixed_palette(self):
        fake = os.path.join(self.tmp.name, "ffmpeg")
        with open(fake, "w") as fh:  # an ffmpeg with no palettegen: that run fails, the plain one answers a PPM
            fh.write(f"#!{sys.executable}\nimport sys\n"
                     "if any('palettegen' in a for a in sys.argv):\n"
                     "    sys.stderr.write('No such filter: palettegen'); sys.exit(1)\n"
                     "sys.stdout.buffer.write(b'P6\\n2 1\\n255\\n' + bytes((255, 0, 0, 0, 0, 255)))\n")
        os.chmod(fake, 0o755)
        photo = os.path.join(self.tmp.name, "p.jpg")
        with open(photo, "wb") as fh:
            fh.write(BASE_JPEG)
        old = os.environ.get("FALKEN_FFMPEG")
        os.environ["FALKEN_FFMPEG"] = fake
        try:
            w, h, idx, palette = picture.load(photo, 40, 20)
        finally:
            if old is None:
                os.environ.pop("FALKEN_FFMPEG", None)
            else:
                os.environ["FALKEN_FFMPEG"] = old
        self.assertIs(palette, picture.PALETTE)
        self.assertEqual([palette[i] for i in idx], [(255, 0, 0), (0, 0, 255)])


def bmp_rgb(w, h, pixel):
    return b"".join(bytes(pixel(x, y)) for y in range(h) for x in range(w))


if __name__ == "__main__":
    unittest.main()
