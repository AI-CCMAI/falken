"""End-to-end tests: the host and the Music application, over real MCP (and its reading of tags).

    python3 -m unittest discover -s tests

No sound is made: the player plays with a command that only waits (MUSIC_PLAY_CMD), and the volume is left alone.
"""
import json
import os
import struct
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "reference", "python"))
sys.path.insert(0, os.path.join(ROOT, "apps", "music"))

from falken import host  # noqa: E402
import music_app as music  # noqa: E402

WAIT = json.dumps([sys.executable, "-c", "import time; time.sleep(60)", "{file}"])


def id3(frames, version=3):
    body = b""
    for fid, text in frames.items():
        data = b"\x03" + text.encode("utf-8") if version == 4 else b"\x01" + text.encode("utf-16")
        size = len(data)
        sz = (bytes([(size >> 21) & 127, (size >> 14) & 127, (size >> 7) & 127, size & 127]) if version == 4
              else struct.pack(">I", size))
        body += fid.encode() + sz + b"\x00\x00" + data
    n = len(body)
    return (b"ID3" + bytes([version, 0, 0]) + bytes([(n >> 21) & 127, (n >> 14) & 127, (n >> 7) & 127, n & 127])
            + body + b"\xff\xfb" + b"\x00" * 64)


def comments(pairs):
    out = struct.pack("<I", 6) + b"falken" + struct.pack("<I", len(pairs))
    for k, v in pairs.items():
        e = f"{k}={v}".encode()
        out += struct.pack("<I", len(e)) + e
    return out


def flac(pairs):
    block = comments(pairs)
    info = b"\x00" + (34).to_bytes(3, "big") + b"\x00" * 34
    return b"fLaC" + info + bytes([0x84]) + len(block).to_bytes(3, "big") + block


def opus(pairs):
    return b"OggS" + b"\x00" * 23 + b"OpusHead" + b"\x00" * 11 + b"OggS" + b"\x00" * 23 + b"OpusTags" + comments(pairs)


class Sandbox(unittest.TestCase):
    """Every test has its own music folder, state, log and player."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.dir = os.path.join(t, "Music")
        self.env = {"MUSIC_DIR": self.dir, "MUSIC_MEDIA": os.path.join(t, "media"),
                    "MUSIC_STATE": os.path.join(t, "state-music"), "XDG_CACHE_HOME": os.path.join(t, "cache"),
                    "MUSIC_PLAY_CMD": WAIT, "MUSIC_NO_SYSTEMD": "1", "MUSIC_VOLUME_CMD": "none",
                    "FALKEN_APPS": os.path.join(ROOT, "apps"), "FALKEN_AUDIT": os.path.join(t, "audit.jsonl"),
                    "FALKEN_STATE": os.path.join(t, "state"), "FALKEN_RUNTIME": os.path.join(t, "run"),
                    "FALKEN_VIEW_CMD": "none"}
        self.old = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        self.put("Joan Manuel Serrat/Mediterráneo/01 Mediterráneo.mp3",
                 id3({"TIT2": "Mediterráneo", "TPE1": "Joan Manuel Serrat", "TALB": "Mediterráneo", "TRCK": "1/10"}))
        self.put("Joan Manuel Serrat/Mediterráneo/02 Tío Alberto.mp3",
                 id3({"TIT2": "Tío Alberto", "TPE1": "Joan Manuel Serrat", "TALB": "Mediterráneo", "TRCK": "2"}, 4))
        self.put("Joan Manuel Serrat/Mediterráneo/03 Lucía.mp3", b"\xff\xfb" + b"\x00" * 64)  # no tags
        self.put("Rosalía/Motomami/Saoko.flac", flac({"TITLE": "Saoko", "ARTIST": "Rosalía", "ALBUM": "Motomami",
                                                      "TRACKNUMBER": "1"}))
        self.put("misc/Run Boy Run.opus", opus({"TITLE": "Run Boy Run", "ARTIST": "Woodkid"}))
        self.put("misc/notes.txt", b"not a song")

    def tearDown(self):
        try:
            music.order("stop")
            end = time.time() + 3
            while music.status() and time.time() < end:
                time.sleep(0.05)
        except OSError:
            pass
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def put(self, rel, data):
        p = os.path.join(self.dir, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as fh:
            fh.write(data)
        return p

    def call(self, target, token=None, **args):
        return host.call(target, args, token, request="test")

    def good(self, target, token=None, **args):
        r = self.call(target, token, **args)
        self.assertTrue(r.ok, host.as_dict(r))
        return r

    def sure(self, target, **args):
        r = self.call(target, **args)
        self.assertEqual(r.code, "CONFIRM_REQUIRED", host.as_dict(r))
        return self.good(target, r.confirm, **args)

    def wait_pos(self, n):
        end = time.time() + 3
        while time.time() < end:
            st = music.status()
            if st and st["pos"] == n:
                return st
            time.sleep(0.05)
        self.fail(f"the player did not get to song {n + 1}: {music.status()}")


class TestMusic(Sandbox):
    def test_tools_and_what_the_host_reads(self):
        client = host.connect(host.load_manifests()["music"])
        try:
            caps = {t["name"]: t for t in client.list_tools()}
        finally:
            client.close()
        listed = {n for n, c in caps.items() if (c.get("_meta") or {}).get("falken/listed", True)}
        self.assertEqual(listed, {"find", "play", "control", "playing", "show", "playlist", "delete"})
        self.assertEqual(caps["delete"]["_meta"]["falken/risk"], "delete")
        self.assertTrue(caps["show"]["_meta"]["falken/view"])

    def test_tags_from_the_files_or_their_folders(self):
        songs = {s["title"]: s for s in music.library()}
        self.assertEqual(set(songs), {"Mediterráneo", "Tío Alberto", "Lucía", "Saoko", "Run Boy Run"})
        self.assertEqual((songs["Mediterráneo"]["artist"], songs["Mediterráneo"]["track"]), ("Joan Manuel Serrat", 1))
        self.assertEqual(songs["Tío Alberto"]["album"], "Mediterráneo")          # ID3v2.4
        self.assertEqual((songs["Lucía"]["artist"], songs["Lucía"]["track"]), ("Joan Manuel Serrat", 3))  # folders
        self.assertEqual(songs["Saoko"]["artist"], "Rosalía")                     # FLAC
        self.assertEqual(songs["Run Boy Run"]["artist"], "Woodkid")               # Opus
        self.assertTrue(os.path.exists(os.path.join(self.env["XDG_CACHE_HOME"], "falken", "music-index.json")))
        self.assertEqual(len(music.library()), 5)                                  # from the cache

    def test_find(self):
        r = self.good("music.find")
        self.assertEqual(r.data["total"], 5)
        self.assertIn("Joan Manuel Serrat", r.say)
        r = self.good("music.find", words="algo de serrat")
        self.assertEqual([s["title"] for s in r.data["songs"]], ["Mediterráneo", "Tío Alberto", "Lucía"])
        r = self.good("music.find", words="rosalia")   # accents aside
        self.assertEqual(r.data["artists"], ["Rosalía"])
        r = self.good("music.find", words="beethoven")
        self.assertEqual(r.data["total"], 0)

    def test_play_skip_pause_and_stop(self):
        r = self.good("music.play", what="el álbum Mediterráneo", shuffle=False)
        self.assertEqual(r.data["songs"], 3)
        self.assertEqual(r.data["playing"]["title"], "Mediterráneo")
        self.assertIn("Playing the album Mediterráneo", r.say)
        st = music.status()
        self.assertEqual((st["pos"], len(st["queue"])), (0, 3))
        r = self.good("music.control", action="next")
        self.assertEqual(r.data["playing"]["title"], "Tío Alberto")
        self.assertEqual(self.wait_pos(1)["pos"], 1)
        r = self.good("music.playing")
        self.assertEqual((r.data["n"], r.data["of"], r.data["playing"]["title"]), (2, 3, "Tío Alberto"))
        self.good("music.control", action="pause")
        self.assertTrue(music.status()["paused"])
        self.assertIn("Paused", self.good("music.playing").say)
        self.good("music.control", action="resume")
        self.assertFalse(music.status()["paused"])
        self.good("music.control", action="previous")
        self.wait_pos(0)
        self.assertEqual(self.call("music.control", action="previous").code, "FIRST_SONG")
        self.good("music.control", action="stop")
        end = time.time() + 3
        while music.status() and time.time() < end:
            time.sleep(0.05)
        self.assertIsNone(music.status())
        self.assertEqual(self.call("music.control", action="next").code, "NOT_PLAYING")

    def test_a_new_order_replaces_what_plays(self):
        self.good("music.play", what="serrat")
        pid = music.status()["pid"]
        r = self.good("music.play", what="saoko")
        self.assertEqual(r.data["songs"], 1)
        end = time.time() + 3
        while time.time() < end and len(music.status()["queue"]) != 1:
            time.sleep(0.05)
        st = music.status()
        self.assertEqual((st["pid"], len(st["queue"])), (pid, 1))   # the same player, the new list

    def test_the_player_goes_on_by_itself_and_ends(self):
        os.environ["MUSIC_PLAY_CMD"] = json.dumps([sys.executable, "-c", "import time; time.sleep(0.3)", "{file}"])
        self.good("music.play", what="serrat", shuffle=False)
        end = time.time() + 5
        while music.status() and time.time() < end:
            time.sleep(0.05)
        self.assertIsNone(music.status())   # three songs played, then it ended

    def test_nothing_fits(self):
        r = self.call("music.play", what="beethoven")
        self.assertEqual(r.code, "NOT_FOUND")
        self.assertIsNone(music.status())

    def test_a_bit_of_everything(self):
        r = self.good("music.play", what="")
        self.assertEqual((r.data["songs"], r.data["from"]), (5, "a bit of everything"))

    def test_playlists_undo_and_delete(self):
        self.good("music.play", what="serrat", shuffle=False)
        r = self.good("music.playlist", name="Para correr")   # what is playing
        self.assertEqual((r.data["songs"], r.data["added"]), (3, 3))
        path = os.path.join(self.dir, "Playlists", "Para correr.m3u8")
        with open(path) as fh:
            text = fh.read()
        self.assertTrue(text.startswith("#EXTM3U\n") and "Mediterráneo.mp3" in text)
        r = self.good("music.playlist", name="para correr", what="woodkid")
        self.assertEqual((r.data["songs"], r.data["added"]), (4, 1))
        self.good("music.playlist", name="para correr", what="woodkid")   # already in it: nothing added
        host.undo("music")
        self.assertEqual(self.good("music.state", playlist="para correr").data["songs"], 3)
        r = self.good("music.play", what="para correr", shuffle=False)
        self.assertEqual((r.data["songs"], r.data["from"]), (3, "the playlist Para correr"))
        self.assertEqual(self.good("music.find", words="correr").data["playlists"], ["Para correr"])
        self.sure("music.delete", playlist="Para correr")
        self.assertFalse(os.path.exists(path))
        host.undo("music")
        self.assertTrue(os.path.exists(path))

    def test_the_screen(self):
        r = music.show(what="serrat")  # (the host's window is tested with Notes)
        self.assertEqual(r.view["kind"], "list")
        self.assertEqual([i["text"] for i in r.view["items"]][0], "Mediterráneo by Joan Manuel Serrat")
        self.good("music.play", what="rosalia")
        r = music.show()
        self.assertTrue(r.view["status"].startswith("Playing: Saoko"))
        self.good("music.playlist", name="Mix", what="saoko")
        r = music.show(what="playlists")
        self.assertEqual(r.view["items"][0]["choose"], {"call": "show", "args": {"what": "Mix"}})

    def test_sticks_are_looked_at_and_links_are_not_followed(self):
        stick = os.path.join(self.env["MUSIC_MEDIA"], "USB", "Old")
        os.makedirs(stick)
        with open(os.path.join(stick, "Bolero.mp3"), "wb") as fh:
            fh.write(id3({"TIT2": "Bolero", "TPE1": "Ravel"}))
        outside = os.path.join(self.tmp.name, "outside")
        os.makedirs(outside)
        with open(os.path.join(outside, "Secret.mp3"), "wb") as fh:
            fh.write(b"\xff\xfb")
        os.symlink(outside, os.path.join(self.dir, "link"))
        os.symlink(os.path.join(outside, "Secret.mp3"), os.path.join(self.dir, "Secret2.mp3"))
        titles = {s["title"] for s in music.library()}
        self.assertIn("Bolero", titles)
        self.assertFalse({"Secret", "Secret2"} & titles)

    def test_what_a_tag_says_reaches_the_agent_clean(self):
        self.put("x/evil.mp3", id3({"TIT2": "Bad\x1b[2Jsong‮" + "x" * 200, "TPE1": "Someone"}))
        s = next(s for s in music.library() if s["artist"] == "Someone")
        self.assertNotIn("\x1b", s["title"])
        self.assertNotIn("‮", s["title"])
        self.assertLessEqual(len(s["title"]), music.TITLE_SHOWN)

    def test_the_player_never_reads_a_name_as_an_option(self):
        import music_player
        os.environ.pop("MUSIC_PLAY_CMD")
        argv = music_player.command("/m/-i x.mp3")
        self.assertEqual(argv[argv.index("-i") + 1], "file:/m/-i x.mp3")
        self.assertEqual(argv[0], "ffmpeg")


if __name__ == "__main__":
    unittest.main()
