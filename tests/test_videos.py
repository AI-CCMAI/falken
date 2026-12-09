"""End-to-end tests: the host and the Videos application, over real MCP, with a fake mpv (tests/videos_fake_mpv.py).

    python3 -m unittest discover -s tests

No window, no sound: mpv is replaced by a program that reads the same command line and answers the same IPC.
"""
import json
import os
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "reference", "python"))
sys.path.insert(0, os.path.join(ROOT, "apps", "videos"))

from falken import host  # noqa: E402
import videos_app as videos  # noqa: E402
import videos_common as vcommon  # noqa: E402

FAKE = json.dumps([sys.executable, os.path.join(ROOT, "tests", "videos_fake_mpv.py")])
TRACKS = [{"type": "video", "id": 1}, {"type": "audio", "id": 1, "lang": "eng"}, {"type": "audio", "id": 2, "lang": "spa"},
          {"type": "sub", "id": 1, "lang": "eng"}, {"type": "sub", "id": 2, "lang": "spa", "title": "Español"}]


class Sandbox(unittest.TestCase):
    """Every test has its own folders, state, log and player."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.env = {"VIDEOS_DIR": os.path.join(t, "Videos"), "VIDEOS_DOWNLOADS": os.path.join(t, "Downloads"),
                    "VIDEOS_MEDIA": os.path.join(t, "media"), "VIDEOS_STATE": os.path.join(t, "state-videos"),
                    "VIDEOS_MPV": FAKE, "VIDEOS_NO_SYSTEMD": "1", "VIDEOS_VOLUME_CMD": "none",
                    "FALKEN_APPS": os.path.join(ROOT, "apps"), "FALKEN_AUDIT": os.path.join(t, "audit.jsonl"),
                    "FALKEN_STATE": os.path.join(t, "state"), "FALKEN_RUNTIME": os.path.join(t, "run"),
                    "FALKEN_VIEW_CMD": "none", "HOME": t}
        self.old = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        self.put("Videos/Casablanca (1942).mkv", tracks=True)
        self.put("Videos/El Viaje de Chihiro.mp4")
        self.put("Videos/Series/Dark S01E01.mkv")
        self.put("Videos/Series/Dark S01E02.mkv")
        self.put("Videos/Series/Dark S01E03.mkv")
        self.yesterday = self.put("Downloads/clip_boda_ana.mp4", age_days=1)
        self.put("Downloads/notes.txt")
        self.put("media/STICK/Vacaciones/Playa 2025.mp4")

    def tearDown(self):
        try:
            videos.stop_player()
        except OSError:
            pass
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def put(self, rel, tracks=False, age_days=0):
        p = os.path.join(self.tmp.name, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as fh:
            fh.write(b"\x00" * 64)
        if tracks:
            with open(p + ".tracks.json", "w") as fh:
                json.dump(TRACKS, fh)
        if age_days:
            t = time.time() - age_days * 86400
            os.utime(p, (t, t))
        return p

    def call(self, target, token=None, **args):
        return host.call(target, args, token, request="test")

    def good(self, target, **args):
        r = self.call(target, None, **args)
        self.assertTrue(r.ok, host.as_dict(r))
        return r

    def mpv(self, *cmd):
        c = vcommon.Ipc(videos.status()["sock"])
        try:
            return c.command(*cmd)
        finally:
            c.close()

    def wait(self, test, what, seconds=4):
        end = time.time() + seconds
        while time.time() < end:
            if test():
                return
            time.sleep(0.05)
        self.fail(what)

    def gone(self):
        self.wait(lambda: videos.status() is None, "the player did not end")


class TestVideos(Sandbox):
    def test_tools(self):
        client = host.connect(host.load_manifests()["videos"])
        try:
            caps = {t["name"]: t for t in client.list_tools()}
        finally:
            client.close()
        self.assertEqual(set(caps), {"find", "play", "control", "playing", "show"})
        self.assertTrue(caps["show"]["_meta"]["falken/view"])

    def test_the_videos_are_found_in_all_the_places(self):
        r = self.good("videos.find")
        self.assertEqual(r.data["total"], 7)   # not the .txt
        r = self.good("videos.find", words="pelicula casablanca")
        self.assertEqual([v["title"] for v in r.data["videos"]], ["Casablanca (1942)"])
        r = self.good("videos.find", words="el viaje de chihíro")        # accents aside
        self.assertEqual(r.data["videos"][0]["title"], "El Viaje de Chihiro")
        r = self.good("videos.find", words="playa")                       # on a stick
        self.assertEqual(r.data["videos"][0]["where"], "USB STICK/Vacaciones")
        self.assertEqual(self.good("videos.find", words="beethoven").data["total"], 0)

    def test_by_date_in_words(self):
        for words in ("la película de ayer", "the video from yesterday", "pon el de ayer"):
            r = self.good("videos.find", words=words)
            self.assertEqual([v["title"] for v in r.data["videos"]], ["clip boda ana"], words)
        r = self.good("videos.find", words="boda ayer")
        self.assertEqual(r.data["total"], 1)
        r = self.good("videos.find", words="casablanca ayer")
        self.assertEqual(r.data["total"], 0)
        a, b, rest = videos.date_range("esta semana".split())
        self.assertLess(a, time.time())
        self.assertLess(time.time(), b)
        a, b, rest = videos.date_range("agosto 2024 playa".split())
        self.assertEqual((time.localtime(a).tm_mon, time.localtime(a).tm_year, rest), (8, 2024, ["playa"]))

    def test_play_pause_seek_and_stop(self):
        r = self.good("videos.play", what="casablanca")
        self.assertEqual(r.data["videos"], 1)
        self.assertIn("Playing Casablanca", r.say)
        self.assertEqual(self.good("videos.control", action="pause").data["paused"], True)
        self.assertEqual(self.mpv("get_property", "pause"), True)
        self.assertIn("already paused", self.good("videos.control", action="pause").say)
        self.good("videos.control", action="resume")
        self.assertEqual(self.mpv("get_property", "pause"), False)
        self.good("videos.control", action="goto", minutes=10)
        self.assertAlmostEqual(self.mpv("get_property", "time-pos"), 600, delta=3)
        self.good("videos.control", action="forward", minutes=2, seconds=30)
        self.assertAlmostEqual(self.mpv("get_property", "time-pos"), 750, delta=3)
        self.good("videos.control", action="back", seconds=50)
        self.assertAlmostEqual(self.mpv("get_property", "time-pos"), 700, delta=3)
        self.assertEqual(self.call("videos.control", action="forward").code, "BAD_ARGS")
        self.assertEqual(self.call("videos.control", action="goto", minutes=500).code, "PAST_END")
        p = self.good("videos.playing")
        self.assertEqual((p.data["of"], p.data["audio"], p.data["subtitles"]), (1, ["English", "Spanish"],
                                                                                 ["English", "Spanish"]))
        self.good("videos.control", action="stop")
        self.gone()
        self.assertEqual(self.call("videos.control", action="pause").code, "NOT_PLAYING")
        self.assertEqual(self.call("videos.playing").data["playing"], None)

    def test_subtitles_and_languages(self):
        self.good("videos.play", what="casablanca")
        self.assertEqual(self.good("videos.control", action="subtitles", language="español").data["subtitles"], "Spanish")
        self.assertEqual(self.mpv("get_property", "sid"), 2)
        self.good("videos.control", action="subtitles_off")
        self.assertEqual(self.mpv("get_property", "sub-visibility"), False)
        self.good("videos.control", action="subtitles_on")
        self.assertEqual(self.mpv("get_property", "sub-visibility"), True)
        self.good("videos.control", action="audio", language="Spanish")
        self.assertEqual(self.mpv("get_property", "aid"), 2)
        self.good("videos.control", action="audio", language="eng")
        self.assertEqual(self.mpv("get_property", "aid"), 1)
        r = self.call("videos.control", action="audio", language="japonés")
        self.assertEqual((r.code, r.data["audio"]), ("NO_TRACK", ["English", "Spanish"]))
        self.assertEqual(self.call("videos.control", action="audio").code, "BAD_ARGS")
        self.good("videos.play", what="chihiro")
        self.assertEqual(self.call("videos.control", action="subtitles_on").code, "NO_SUBTITLES")

    def test_the_episodes_of_a_folder_follow_each_other(self):
        r = self.good("videos.play", what="dark s01e01")
        self.assertEqual(r.data["videos"], 3)
        self.assertEqual(self.call("videos.control", action="previous").code, "FIRST_VIDEO")
        self.assertIn("Dark S01E02", self.good("videos.control", action="next").say)
        self.assertEqual(self.mpv("get_property", "playlist-pos"), 1)
        self.assertIn("Dark S01E01", self.good("videos.control", action="previous").say)
        self.good("videos.control", action="next")
        self.good("videos.control", action="next")
        self.assertEqual(self.call("videos.control", action="next").code, "LAST_VIDEO")
        r = self.good("videos.play", what="dark")                 # the whole series, in order
        self.assertEqual(r.data["videos"], 3)

    def test_several_fit_and_the_user_chooses(self):
        self.put("Videos/Playa Brava.mp4")                         # "playa" fits two videos with different names
        r = self.call("videos.play", what="playa")
        self.assertEqual(r.code, "SEVERAL")
        self.assertEqual(sorted(v["title"] for v in r.data["videos"]), ["Playa 2025", "Playa Brava"])
        self.assertIsNone(videos.status())                        # nothing started
        pick = [v["id"] for v in r.data["videos"] if "Brava" in v["title"]][0]
        self.assertGreaterEqual(len(pick), 8)
        self.assertIn("Playa Brava", self.good("videos.play", what=pick).say)
        self.assertEqual(self.call("videos.play", what="nothing like this").code, "NOT_FOUND")

    def test_an_id_made_of_digits_is_still_an_id(self):
        v = {"id": "00123456", "path": "/x/a.mp4", "title": "a", "where": "Videos", "mtime": 0, "words": "a",
             "series": ("/x", "a")}
        self.assertEqual(videos.matching([v], "00123456"), [v])
        self.assertEqual(videos.matching([v], "123456"), [])

    def test_the_walk_has_a_limit(self):
        old = videos.WALK_ENTRIES
        videos.WALK_ENTRIES = 3
        try:
            for i in range(10):
                self.put(f"Videos/junk/{i}.txt")
            self.assertLess(len(videos.library()), 7)
        finally:
            videos.WALK_ENTRIES = old

    def test_positions_are_read_once_for_a_list(self):
        reads = []
        real = vcommon.positions
        vcommon.positions = lambda: reads.append(1) or real()
        try:
            videos.find()
            videos.show()
        finally:
            vcommon.positions = real
        self.assertEqual(len(reads), 2)

    def test_the_command_line_of_mpv(self):
        import videos_player
        old = os.environ.pop("VIDEOS_MPV")
        try:
            argv = videos_player.mpv_argv(["/a.mp4", "/b.mp4"], 90, "/s.sock")
        finally:
            os.environ["VIDEOS_MPV"] = old
        for flag in ("--no-config", "--ytdl=no", "--load-scripts=no", "--access-references=no", "--hwdec=auto-safe",
                     "--fullscreen", "--input-ipc-server=/s.sock"):
            self.assertIn(flag, argv)
        self.assertEqual(argv[0], "mpv")
        self.assertEqual(argv[argv.index("--{"):], ["--{", "--start=90", "/a.mp4", "--}", "/b.mp4"])

    def test_a_player_that_will_not_close_is_killed(self):
        self.good("videos.play", what="chihiro")
        pid = videos.status()["pid"]
        os.kill(pid, 19)                                           # SIGSTOP: it cannot answer or end by itself
        old = videos.stop_player.__defaults__
        videos.stop_player.__defaults__ = (0.3,)
        try:
            videos.stop_player()
        finally:
            videos.stop_player.__defaults__ = old
        self.assertIsNone(videos.status())

    def test_where_it_was_left_is_offered_and_remembered(self):
        self.good("videos.play", what="casablanca")
        self.good("videos.control", action="goto", minutes=40)
        r = self.good("videos.control", action="stop")
        self.assertTrue(r.data["left_at"].startswith("40:0"))
        self.gone()
        self.assertAlmostEqual(vcommon.left_at(os.path.join(self.tmp.name, "Videos", "Casablanca (1942).mkv")), 2400,
                               delta=3)
        r = self.good("videos.play", what="casablanca")           # it asks, it does not play
        self.assertEqual((r.data["asks"], r.data["left_at"][:4]), ("resume", "40:0"))
        self.assertIsNone(videos.status())
        r = self.good("videos.find")
        self.assertTrue(r.data["half_watched"][0]["left_at"].startswith("40:0"))
        r = self.good("videos.play", what=r.data["half_watched"][0]["id"], resume=True)
        self.assertIn("from 40:0", r.say)
        self.assertAlmostEqual(self.mpv("get_property", "time-pos"), 2400, delta=3)
        self.good("videos.control", action="stop")
        self.gone()
        self.good("videos.play", what="casablanca", resume=False)
        self.assertLess(self.mpv("get_property", "time-pos"), 5)
        self.good("videos.control", action="stop")
        self.gone()                                               # stopped at the start: nothing is left
        self.assertEqual(self.good("videos.play", what="casablanca").data.get("asks"), None)

    def test_with_nothing_said_it_offers_what_was_left(self):
        self.assertEqual(self.call("videos.play").code, "NEED_NAME")
        self.good("videos.play", what="chihiro")
        self.good("videos.control", action="goto", seconds=900)
        self.good("videos.control", action="stop")
        self.gone()
        r = self.good("videos.play")
        self.assertEqual(r.data["asks"], "resume")

    def test_watched_to_the_end_is_forgotten(self):
        os.environ["FAKE_MPV_LENGTH"] = "3"
        try:
            self.good("videos.play", what="chihiro")
            self.gone()
        finally:
            os.environ.pop("FAKE_MPV_LENGTH")
        self.assertIsNone(vcommon.left_at(os.path.join(self.tmp.name, "Videos", "El Viaje de Chihiro.mp4")))

    def test_closing_the_window_keeps_the_place(self):
        self.good("videos.play", what="chihiro")
        self.good("videos.control", action="goto", minutes=20)
        time.sleep(1.2)                                           # the player looks every half second
        self.mpv("quit")                                          # the user pressed q
        self.gone()
        self.assertAlmostEqual(vcommon.left_at(os.path.join(self.tmp.name, "Videos", "El Viaje de Chihiro.mp4")), 1200,
                               delta=3)

    def test_a_new_order_replaces_what_plays(self):
        self.good("videos.play", what="chihiro")
        pid = videos.status()["pid"]
        self.good("videos.play", what="casablanca")
        self.assertNotEqual(videos.status()["pid"], pid)
        self.assertEqual(self.good("videos.playing").data["playing"]["title"], "Casablanca (1942)")

    def test_the_screen(self):
        r = videos.show()   # (the host's window is tested with Notes)
        self.assertEqual(len(r.view["items"]), 7)
        self.assertEqual(r.view["items"][0]["choose"]["call"], "play")
        r = videos.show(what="dark")
        self.assertEqual(len(r.view["items"]), 3)
        self.good("videos.play", what="chihiro")
        self.assertIn("Playing: El Viaje", videos.show().view["status"])

    def test_no_player_and_links(self):
        os.environ["VIDEOS_MPV"] = json.dumps(["/nonexistent/mpv"])
        self.assertEqual(self.call("videos.play", what="chihiro").code, "NO_PLAYER")
        os.symlink(os.path.join(self.tmp.name, "Videos", "Series"), os.path.join(self.tmp.name, "Videos", "link"))
        self.assertEqual(self.good("videos.find").data["total"], 7)  # a link is not followed

    def test_a_slow_player_is_waited_for_and_the_start_is_traced(self):
        self.assertGreaterEqual(videos.START_WAIT, 20.0)
        clock = {"t": 1000.0}
        real_time, real_status = videos.time, videos.status

        class Clock:
            monotonic = staticmethod(lambda: clock["t"])
            time = staticmethod(lambda: clock["t"])

            @staticmethod
            def sleep(s):
                clock["t"] += s
        sock = os.path.join(self.tmp.name, "sock")
        videos.time = Clock
        videos.status = lambda: {"sock": sock} if clock["t"] > 1009.3 else None
        real_ipc = vcommon.Ipc
        vcommon.Ipc = type("I", (), {"__init__": lambda self, p: None, "close": lambda self: None})
        try:
            self.assertTrue(videos.wait_alive())                 # 9.3 s: the 8 s wait of before gave up
            self.assertTrue(9.3 <= clock["t"] - 1000 < 9.5)      # and it returned as soon as it was alive
            clock["t"] = 2000.0
            videos.status = lambda: None
            self.assertFalse(videos.wait_alive())
            self.assertTrue(20 <= clock["t"] - 2000 < 20.2)
        finally:
            videos.time, videos.status, vcommon.Ipc = real_time, real_status, real_ipc
        self.good("videos.play", what="casablanca")
        with open(os.path.join(self.env["FALKEN_STATE"], "videos.log")) as fh:
            lines = [json.loads(x) for x in fh if x.strip()]
        plays = [x for x in lines if x["event"] == "play" and "start_ms" in x]
        self.assertTrue(plays and isinstance(plays[-1]["start_ms"], int), lines[-3:])

    def test_the_trace_has_codes_and_seconds_never_names(self):
        self.good("videos.play", what="casablanca")
        self.good("videos.control", action="goto", minutes=40)
        self.good("videos.control", action="subtitles", language="español")
        self.good("videos.find", words="chihiro")
        log = os.path.join(self.env["FALKEN_STATE"], "videos.log")

        def started():
            # The player writes "started" from its own poll (every 0.5 s), so stopping at once could beat it.
            try:
                with open(log) as fh:
                    return '"started"' in fh.read()
            except OSError:
                return False
        self.wait(started, "the player never left its 'started' line")
        self.good("videos.control", action="stop")
        self.gone()
        with open(log) as fh:
            raw = fh.read()
        for name in ("Casablanca", "casablanca", "Chihiro", "chihiro", "español", "Videos", "1942", self.tmp.name):
            self.assertNotIn(name, raw)
        lines = [json.loads(l) for l in raw.splitlines()]
        self.assertTrue({"play", "control", "find", "started", "ended"} <= {l["event"] for l in lines})
        self.assertIn("goto", {l.get("action") for l in lines})
        self.assertTrue(any(l.get("secs") == 2400 for l in lines))
        self.assertTrue(any(l["event"] == "ended" and l["code"] == "EXIT" and l["rc"] == 0 for l in lines))
        self.assertTrue(all(l["code"] == "OK" or l["code"].isupper() for l in lines))


class TestWords(unittest.TestCase):
    def test_languages(self):
        for said, code in (("español", "es"), ("Spanish", "es"), ("spa", "es"), ("castellano", "es"),
                           ("English", "en"), ("inglés", "en"), ("fre", "fr"), ("klingon", None)):
            self.assertEqual(videos.language_of(said), code, said)

    def test_names_and_dates_are_taken_out_of_the_words(self):
        self.assertEqual(videos.parse("pon la película de Casablanca")[0], ["casablanca"])
        self.assertEqual(videos.parse("play the movie Casablanca please")[0], ["casablanca"])
        words, rng = videos.parse("pon la película de ayer")
        self.assertEqual(words, [])
        self.assertEqual(rng[1] - rng[0], 86400)
        self.assertEqual(videos.plain("Capítulo 03_Año.Nuevo"), "capitulo 3 ano nuevo")
        self.assertEqual(videos.series_key("Dark S01E02"), "dark")
        self.assertEqual(videos.series_key("Friends 1x05"), "friends")


if __name__ == "__main__":
    unittest.main()
