"""Tests of the host's window for views (falken.view).

    python3 -m unittest discover -s tests
"""
import contextlib
import fcntl
import io
import json
import os
import pty
import re
import select
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIB = os.path.join(ROOT, "reference", "python")
sys.path.insert(0, LIB)

from falken import host, view  # noqa: E402

DOC = {"kind": "document", "title": "Compra", "status": "changed 2026-12-04 18:40",
       "parts": [{"ref": "1", "text": "Para el sábado, en el mercado."},
                 {"ref": "2", "text": "- pan"}, {"ref": "3", "text": "- leche"},
                 {"ref": "4", "text": "Preguntar por el queso de oveja."}]}
LIST = {"kind": "list", "title": "Notes", "status": "3 notes",
        "items": [{"ref": "1", "text": "Compra", "detail": "2026-12-04 18:40"},
                  {"ref": "2", "text": "Ideas"}, {"ref": "3", "text": "Viaje", "detail": "ayer"}]}


def doc(*texts):
    return {"kind": "document", "title": "T", "parts": [{"ref": str(i), "text": t}
                                                         for i, t in enumerate(texts, 1)]}


def rows(text):
    return text.split("\n")


def assert_fits(test, text, w, h):
    lines = rows(text)
    test.assertEqual(len(lines), h)
    for ln in lines:
        test.assertLessEqual(view.text_width(ln), w, repr(ln))
    test.assertNotIn("\x1b", text)


class FrameTest(unittest.TestCase):
    def plain(self, v, w=60, h=20, **kw):
        out = view.frame(v, w, h, plain=True, **kw)
        assert_fits(self, out, w, h)
        return rows(out)

    def test_invisible_format_characters_are_dropped_like_control_ones(self):
        text = "a\u200bb\u202ec\u2066d\ufeffe\x1b[31mf\tg"
        got = "".join(ch for ch, _ in view.cells_of(text))
        self.assertEqual(got, "abcde[31mf    g")  # (the escape itself is gone, as before)

    def test_document_layout(self):
        r = self.plain(DOC)
        self.assertEqual(r[0], "")
        self.assertEqual(r[1], "     Compra")
        self.assertEqual(r[2], "")
        self.assertEqual(r[3], "   1 Para el sábado, en el mercado.")
        self.assertEqual(r[4], "")                      # blank between paragraphs
        self.assertEqual(r[5], "   2 • pan")
        self.assertEqual(r[6], "   3 • leche")          # tight list
        self.assertEqual(r[7], "")
        self.assertEqual(r[8], "   4 Preguntar por el queso de oveja.")
        self.assertEqual(r[18], "")
        self.assertTrue(r[19].startswith("     changed 2026-12-04 18:40"))
        self.assertTrue(r[19].endswith("N numbers · Esc close"))
        self.assertEqual(len(r[19]), 58)  # ends 2 columns before the edge

    def test_footer_drops_status_when_it_does_not_fit(self):
        r = self.plain(DOC, w=40, h=12)
        self.assertNotIn("changed", r[11])
        self.assertTrue(r[11].endswith("N numbers · Esc close"))
        self.assertEqual(len(r[11]), 38)
        r = self.plain(DOC, back=True)
        self.assertIn("← back · N numbers · Esc close", r[19])

    def test_wide_and_accented_text_fits(self):
        v = doc("日本語のテキストはとても長い文章です。" * 4, "áéíóú ñ " * 20, "é" * 50)
        for w in (30, 47, 60):
            self.plain(v, w=w, h=24)
        r = self.plain(v, w=40, h=24)
        self.assertIn("日本語", r[3])

    def test_numbers_off_keeps_columns(self):
        on, off = self.plain(DOC), self.plain(DOC, numbers=False)
        for a, b in zip(on[3:9], off[3:9]):
            self.assertEqual(a[5:], b[5:])
            self.assertEqual(b[:5].strip(), "")
        self.assertEqual(off[1], on[1])

    def test_wrapping(self):
        long = " ".join(f"word{i}" for i in range(30))
        r = self.plain(doc(long), w=40, h=16)
        body = [ln for ln in r[3:14] if ln.strip()]
        self.assertGreater(len(body), 2)
        self.assertTrue(body[0].startswith("   1 word0"))
        self.assertTrue(all(ln.startswith("     ") for ln in body[1:]))
        self.assertEqual(" ".join(ln[5:] for ln in body).split(), long.split())
        # hanging indent of a list item
        r = self.plain(doc("- " + long), w=40, h=16)
        body = [ln for ln in r[3:14] if ln.strip()]
        self.assertTrue(body[0].startswith("   1 • word0"))
        self.assertTrue(all(ln.startswith("       w") for ln in body[1:]), body)
        # nested items keep their indentation
        r = self.plain(doc("    - deep"), w=60, h=10)
        self.assertEqual(r[3], "   1     • deep")
        # a word longer than the line is cut
        r = self.plain(doc("x" * 100), w=40, h=16)
        body = [ln for ln in r[3:14] if ln.strip()]
        self.assertEqual("".join(ln[5:] for ln in body), "x" * 100)
        self.assertLessEqual(max(map(len, body)), 38)

    def test_markdown_subset(self):
        v = doc("## Heading *x*", "- plain\n  continued", "- [ ] todo", "- [x] done", "1. first",
                "Some **bold** and __bold__ and *it* and _it_ and `code` text", "snake_case_word 2 * 3 * 4",
                "```\nlet a = 1\n\nlet b = 2\n```", "> quoted text", "---", "** unbalanced")
        r = self.plain(v, w=70, h=40)
        text = "\n".join(r)
        self.assertIn("   1 Heading x", text)
        self.assertNotIn("##", text)
        self.assertIn("2 • plain continued", text)
        self.assertIn("☐ todo", text)
        self.assertIn("☑ done", text)
        self.assertIn("1. first", text)
        self.assertIn("Some bold and bold and it and it and code text", text)
        self.assertNotIn("**bold", text)
        self.assertIn("snake_case_word 2 * 3 * 4", text)
        self.assertNotIn("```", text)
        self.assertIn("   8 let a = 1\n\n     let b = 2", text)
        self.assertIn("│ quoted text", text)
        self.assertIn("─" * 63, text)
        self.assertIn("** unbalanced", text)

    def test_attributes_in_styled_mode(self):
        out = view.frame(doc("**b** *i* `c`", "# H"), 60, 12)
        self.assertIn("\x1b[1mb", out)
        self.assertIn("\x1b[3mi", out)
        self.assertIn("\x1b[2mc", out)
        self.assertEqual(len(rows(out)), 12)
        self.assertTrue(all(ln.endswith("\x1b[K") for ln in rows(out)))

    def test_a_table_is_drawn_as_aligned_columns(self):
        r = self.plain(doc("| Proveedor | Precio |\n|---|---|\n| A | 100 € |\n| Bricolaje Sur | 1.200 € |"), w=60, h=12)
        self.assertEqual(r[3][5:], "Proveedor      Precio")
        self.assertEqual(r[4][5:], "─" * 22)
        self.assertEqual(r[5][5:], "A              100 €")
        self.assertEqual(r[6][5:], "Bricolaje Sur  1.200 €")
        self.assertEqual(view.blocks("| a | b \\| c |")[0], ("table", ([["a", "b | c"]], False)))
        narrow = self.plain(doc("| " + "x" * 50 + " | " + "y" * 50 + " |"), w=40, h=12)
        self.assertLessEqual(len(narrow[3]), 40)
        self.assertIn("…", narrow[3])
        styled = view.frame(doc("| H |\n|---|\n| v |"), 40, 12)
        self.assertIn("\x1b[1mH", styled)

    def test_code_block_is_cut_not_wrapped(self):
        r = self.plain(doc("```\n" + "y" * 100 + "\n```"), w=40, h=12)
        self.assertEqual(r[3][5:], "y" * 32 + "…")
        self.assertEqual(r[4], "")

    def test_empty_states(self):
        self.assertIn("(empty)", "\n".join(self.plain({"kind": "document", "title": "A", "parts": []})))
        r = self.plain({"kind": "list", "title": "A", "items": []})
        self.assertIn("(nothing here)", "\n".join(r))
        self.assertTrue(r[19].rstrip().endswith("Enter open · Esc close"))

    def test_list_selection_and_detail(self):
        r = self.plain(LIST)
        self.assertTrue(r[3].startswith("   1 Compra"))
        self.assertTrue(r[3].endswith("2026-12-04 18:40"))
        self.assertEqual(len(r[3]), 58)
        self.assertEqual(r[4], "   2 Ideas")
        self.assertTrue(r[5].endswith("ayer"))
        styled = rows(view.frame(LIST, 60, 20, selected=1))
        self.assertIn("\x1b[7m", styled[4])
        self.assertNotIn("\x1b[7m", styled[3])
        # the selection scrolls into view
        many = {"kind": "list", "title": "L", "items": [{"ref": str(i), "text": f"item{i}"}
                                                          for i in range(1, 41)]}
        r = self.plain(many, h=12, selected=30)
        self.assertIn("item31", "\n".join(r))

    def test_scroll_clamped(self):
        v = doc(*[f"para {i}" for i in range(1, 30)])
        r = self.plain(v, h=12, scroll=1000)
        self.assertIn("para 29", "\n".join(r))
        r = self.plain(v, h=12, scroll=2)
        self.assertIn("   2 para 2", r[3])

    def test_changed_parts_are_marked(self):
        r = rows(view.frame(DOC, 60, 20, marked=[3]))
        self.assertIn("▌", r[8])
        self.assertIn("\x1b[2m\x1b[7m4\x1b[0m\x1b[1m▌", r[8])
        self.assertNotIn("▌", r[3])

    def test_tiny_windows_never_crash(self):
        for w, h in ((1, 1), (5, 3), (20, 7), (29, 30), (80, 5)):
            for v in (DOC, LIST, None):
                assert_fits(self, view.frame(v, w, h, plain=True), w, h)
                view.frame(v, w, h, message="x" * 50)

    def test_message_is_centred_and_dim(self):
        r = self.plain(None, message="This cannot be shown.")
        row = next(ln for ln in r if "cannot" in ln)
        self.assertEqual(len(row) - len(row.lstrip()), (60 - 21) // 2)
        self.assertIn("\x1b[2m", view.frame(None, 60, 20, message="x"))

    def test_framed_style_moves_only_the_frame(self):
        """FALKEN_VIEW_STYLE=framed: status beside the title, dim rules under it and above the footer, keys in
        bold; the body is where the default frame puts it, and only bold, dim, italic and reverse are used."""
        plain_rows = self.plain(DOC)
        framed = view.frame(DOC, 60, 20, plain=True, framed=True)
        assert_fits(self, framed, 60, 20)
        r = rows(framed)
        self.assertTrue(r[1].startswith("     Compra") and r[1].endswith(DOC["status"]))
        self.assertEqual(r[2].strip(), "─" * 58)
        self.assertEqual(r[18].strip(), "─" * 58)
        self.assertEqual(r[3:18], plain_rows[3:18])
        self.assertNotIn(DOC["status"], r[19])
        styled = view.frame(DOC, 60, 20, framed=True)
        self.assertIn("\x1b[1mEsc", styled.replace("\x1b[0m", ""))
        self.assertEqual(set(re.findall(r"\x1b\[([0-9;]*)m", styled)) - {"0", "1", "2", "3", "7", ""}, set())
        self.assertEqual(view.frame(DOC, 60, 20, plain=True, framed=False), "\n".join(plain_rows))


class RuntimeFolderTest(unittest.TestCase):
    """The fallback folder in /tmp is used only if it is the user's own, real and private."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = (dict(os.environ), tempfile.tempdir)
        for k in ("FALKEN_RUNTIME", "XDG_RUNTIME_DIR"):
            os.environ.pop(k, None)
        tempfile.tempdir = self.tmp.name
        self.path = os.path.join(self.tmp.name, f"falken-{os.getuid()}")

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.old[0])
        tempfile.tempdir = self.old[1]
        self.tmp.cleanup()

    def test_it_is_made_private_and_then_used(self):
        self.assertEqual(host.runtime_dir(), self.path)
        self.assertEqual(os.stat(self.path).st_mode & 0o7777, 0o700)
        self.assertEqual(host.runtime_dir(), self.path)

    def test_a_link_or_a_wider_folder_is_refused(self):
        os.mkdir(self.path, 0o755)
        os.chmod(self.path, 0o755)
        with self.assertRaises(OSError) as e:
            host.runtime_dir()
        self.assertIn("private folder", str(e.exception))
        os.rmdir(self.path)
        other = os.path.join(self.tmp.name, "other")
        os.mkdir(other, 0o700)
        os.symlink(other, self.path)
        with self.assertRaises(OSError):
            host.runtime_dir()

    def test_a_view_that_cannot_use_it_says_so(self):
        os.mkdir(self.path, 0o755)
        os.chmod(self.path, 0o755)
        self.assertIn("no safe place", host.open_view("notes", "Notes", "browse", {}))
        self.assertEqual(host.read_view_request("notes"), None)


class InputTest(unittest.TestCase):
    def test_parse(self):
        ev, rest = view.parse_input(b"\x1b[A\x1b[B\x1b[5~\x1b[6~\x1b[H\x1b[4~\x1b[1;5C\x1bOD q\r\x7f")
        self.assertEqual([e[1] for e in ev], ["up", "down", "pgup", "pgdn", "home", "end", "right",
                                              "left", " ", "q", "enter", "backspace"])
        self.assertEqual(rest, b"")
        ev, rest = view.parse_input(b"\x1b[<64;10;5M\x1b[<0;3;7M\x1b[<0;3;7m")
        self.assertEqual(ev, [("mouse", 64, 10, 5, True), ("mouse", 0, 3, 7, True),
                              ("mouse", 0, 3, 7, False)])
        self.assertEqual(view.parse_input(b"\x1b"), ([], b"\x1b"))
        self.assertEqual(view.parse_input(b"\x1b", final=True), ([("key", "esc")], b""))
        self.assertEqual(view.parse_input(b"\x1b[<6"), ([], b"\x1b[<6"))


class AppTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.demo = os.path.join(t, "demo")
        os.makedirs(self.demo)
        self.env = {"FALKEN_APPS": os.path.join(ROOT, "tests", "apps"),
                    "FALKEN_RUNTIME": os.path.join(t, "run"), "DEMO_DIR": self.demo}
        self.old = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        self.write_doc("alpha", "Alpha intro.\n\n- one\n- two\n\nLast paragraph.")
        self.write_doc("beta", "Beta text.")
        self.procs = []
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait()
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def write_doc(self, name, text):
        with open(os.path.join(self.demo, name + ".md"), "w", encoding="utf-8") as fh:
            fh.write(text)

    def request(self, call, **args):
        host.write_view_request("demo", {"call": call, "args": args})

    def once(self, w=60, h=20):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = view.main(["demo", "--once", "--plain", "--width", str(w), "--height", str(h)])
        return code, out.getvalue()

    def spawn_cmd(self, *extra, **kw):
        env = dict(os.environ)
        env["PYTHONPATH"] = LIB
        p = subprocess.Popen([sys.executable, "-m", "falken.view", "demo", *extra], env=env, **kw)
        self.procs.append(p)
        return p

    def wait_for(self, cond, secs=3):
        end = time.monotonic() + secs
        while time.monotonic() < end:
            if cond():
                return True
            time.sleep(0.05)
        return cond()

    # --- --once ---------------------------------------------------------------

    def test_once_plain_document(self):
        self.request("doc", name="alpha")
        code, out = self.once()
        self.assertEqual(code, 0)
        assert_fits(self, out.rstrip("\n"), 60, 20)
        r = rows(out)
        self.assertEqual(r[1], "     Alpha")
        self.assertEqual(r[3], "   1 Alpha intro.")
        self.assertEqual(r[5], "   2 • one")
        self.assertEqual(r[6], "     • two")  # one part: the number is on its first line
        self.assertIn("3 parts", r[19])

    def test_once_plain_list(self):
        self.request("index")
        code, out = self.once()
        self.assertEqual(code, 0)
        self.assertIn("Documents", out)
        self.assertIn("alpha", out)
        self.assertIn("Enter open", out)

    def test_once_refuses_other_capabilities(self):
        self.request("poke")
        code, out = self.once()
        self.assertIn("This cannot be shown.", out)
        self.request("nothing")
        self.assertIn("This cannot be shown.", self.once()[1])

    def test_once_shows_the_hint_of_an_error(self):
        self.request("doc", name="missing")
        self.assertIn("No such document.", self.once()[1])

    def test_unknown_app(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(view.main(["nope", "--once"]), 2)
            self.assertEqual(view.main(["nope", "--headless"]), 2)

    # --- --headless -----------------------------------------------------------

    def test_headless_lock_and_close(self):
        self.request("doc", name="alpha")
        first = self.spawn_cmd("--headless", stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        self.assertTrue(self.wait_for(lambda: host.view_alive("demo")))
        second = self.spawn_cmd("--headless", stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        self.assertEqual(second.wait(timeout=5), 0)
        self.assertIsNone(first.poll())
        host.write_view_request("demo", {"close": True})
        self.assertEqual(first.wait(timeout=5), 0)
        self.assertFalse(host.view_alive("demo"))

    def test_headless_exits_when_the_request_is_deleted(self):
        self.request("doc", name="alpha")
        p = self.spawn_cmd("--headless", stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        self.assertTrue(self.wait_for(lambda: host.view_alive("demo")))
        os.unlink(host.view_request_path("demo"))
        self.assertEqual(p.wait(timeout=5), 0)

    def test_headless_exits_when_its_owner_is_gone(self):
        self.request("doc", name="alpha")
        owner = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.procs.append(owner)
        old = os.environ.get("FALKEN_VIEW_OWNER")
        os.environ["FALKEN_VIEW_OWNER"] = str(owner.pid)
        try:
            p = self.spawn_cmd("--headless", stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        finally:
            if old is None:
                del os.environ["FALKEN_VIEW_OWNER"]
            else:
                os.environ["FALKEN_VIEW_OWNER"] = old
        self.assertTrue(self.wait_for(lambda: host.view_alive("demo")))
        time.sleep(0.8)
        self.assertIsNone(p.poll())  # the owner lives: so does the view
        owner.kill()
        owner.wait()
        self.assertEqual(p.wait(timeout=5), 0)
        self.assertFalse(host.view_alive("demo"))

    # --- the interactive program under a pseudo-terminal -----------------------

    def start_tty(self, rows_=24, cols=80):
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows_, cols, 0, 0))
        env = dict(os.environ, PYTHONPATH=LIB, TERM="xterm-256color")
        p = subprocess.Popen([sys.executable, "-m", "falken.view", "demo"], stdin=slave, stdout=slave,
                             stderr=slave, env=env, start_new_session=True)
        self.procs.append(p)
        os.close(slave)
        self.addCleanup(os.close, master)
        self.master, self.buf = master, ""
        return p

    def expect(self, needle, secs=5):
        """Reads the terminal until `needle` shows up after what was read before."""
        end = time.monotonic() + secs
        start = self.mark
        while time.monotonic() < end:
            at = self.buf.find(needle, start)
            if at >= 0:
                self.mark = at + len(needle)
                return
            ready, _, _ = select.select([self.master], [], [], 0.1)
            if ready:
                try:
                    self.buf += os.read(self.master, 65536).decode("utf-8", "replace")
                except OSError:
                    break
        self.fail(f"{needle!r} did not appear; got {self.buf[start:][-300:]!r}")

    def send(self, data):
        os.write(self.master, data)

    def run_tty(self, call, **args):
        self.request(call, **args)
        self.mark = 0
        return self.start_tty()

    def test_tty_q_closes(self):
        p = self.run_tty("doc", name="alpha")
        self.expect("Alpha")
        self.assertIn("\x1b[?1049h", self.buf)
        self.send(b"q")
        self.assertEqual(p.wait(timeout=5), 0)
        self.assertEqual(host.read_view_request("demo"), {"close": True})
        self.expect("\x1b[?1049l")
        self.assertIn("\x1b[?25h", self.buf)

    def test_tty_follows_the_request_file(self):
        p = self.run_tty("doc", name="alpha")
        self.expect("Alpha intro.")
        self.request("doc", name="beta")
        self.expect("Beta text.")
        self.write_doc("beta", "Beta text.\n\nA new paragraph.")
        self.expect("A new paragraph.")
        self.send(b"q")
        self.assertEqual(p.wait(timeout=5), 0)

    def test_tty_list_choose_and_back(self):
        p = self.run_tty("index")
        self.expect("Documents")
        self.send(b"\r")
        self.expect("Alpha intro.")
        self.assertEqual(host.read_view_request("demo"), {"call": "doc", "args": {"name": "alpha"}})
        self.send(b"\x7f")
        self.expect("Documents")
        self.send(b"\x1b[B\x1b[C")  # down, right: the second document
        self.expect("Beta text.")
        self.expect("back")
        self.send(b"\x1b")
        self.assertEqual(p.wait(timeout=5), 0)

    def test_tty_resize_and_scroll(self):
        self.write_doc("long", "\n\n".join(f"Paragraph number {i}" for i in range(1, 60)))
        p = self.run_tty("doc", name="long")
        self.expect("Paragraph number 1")
        self.send(b"G")
        self.expect("Paragraph number 59")
        fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack("HHHH", 12, 50, 0, 0))
        os.kill(p.pid, 28)  # SIGWINCH
        self.send(b"G")
        self.expect("Paragraph number 59")
        self.expect("59 parts")
        self.send(b"q")
        self.assertEqual(p.wait(timeout=5), 0)

    def test_tty_sigterm_restores_the_terminal(self):
        p = self.run_tty("doc", name="alpha")
        self.expect("Alpha")
        p.terminate()
        self.assertEqual(p.wait(timeout=5), 0)
        self.expect("\x1b[?1049l")

    def test_tty_mouse_click_chooses(self):
        p = self.run_tty("index")
        self.expect("Documents")
        self.send(b"\x1b[<0;10;5M")  # row 5 = the second item
        self.expect("Beta text.")
        self.send(b"q")
        self.assertEqual(p.wait(timeout=5), 0)


class ErrorFileTest(unittest.TestCase):
    """A window's crash leaves its traceback in the state folder (views.err), capped, never through a link."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.environ.get("FALKEN_STATE")
        os.environ["FALKEN_STATE"] = os.path.join(self.tmp.name, "state")

    def tearDown(self):
        if self.old is None:
            os.environ.pop("FALKEN_STATE", None)
        else:
            os.environ["FALKEN_STATE"] = self.old
        self.tmp.cleanup()

    def test_capped_private_and_no_link(self):
        fd = host.error_file("views")
        os.write(fd, b"x" * (host.ERR_MAX + 10))
        os.close(fd)
        path = os.path.join(os.environ["FALKEN_STATE"], "views.err")
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        os.close(host.error_file("views"))  # past the cap: the old one steps aside
        self.assertEqual(os.path.getsize(path), 0)
        self.assertEqual(os.path.getsize(path + ".old"), host.ERR_MAX + 10)
        os.unlink(path)
        os.symlink(os.path.join(self.tmp.name, "elsewhere"), path)
        self.assertIsNone(host.error_file("views"))
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "elsewhere")))

    def test_a_crash_of_the_window_is_written_down(self):
        real = view._main

        def broken(argv=None):
            raise ValueError("boom")
        view._main = broken
        try:
            with self.assertRaises(ValueError):
                view.main(["notes"])
        finally:
            view._main = real
        with open(os.path.join(os.environ["FALKEN_STATE"], "views.err"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("falken.view crashed", text)
        self.assertIn("Traceback (most recent call last)", text)
        self.assertIn("ValueError", text)

    def test_a_fifo_in_place_of_the_file_is_skipped(self):
        os.makedirs(os.environ["FALKEN_STATE"], mode=0o700)
        os.mkfifo(os.path.join(os.environ["FALKEN_STATE"], "views.err"))
        self.assertIsNone(host.error_file("views"))

    def test_the_cap_holds_while_the_program_runs(self):
        fd = host.error_pipe("views")
        for _ in range(8):
            os.write(fd, b"y" * (host.ERR_MAX // 4))
        os.close(fd)
        path = os.path.join(os.environ["FALKEN_STATE"], "views.err")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not os.path.exists(path + ".old"):
            time.sleep(0.05)
        time.sleep(0.2)
        self.assertTrue(os.path.exists(path + ".old"))
        self.assertLessEqual(os.path.getsize(path), host.ERR_MAX)
        self.assertLessEqual(os.path.getsize(path + ".old"), host.ERR_MAX)

    def test_start_apart_routes_stderr_to_the_err_file(self):
        host.start_apart([sys.executable, "-c", "import sys; sys.stderr.write('hello-err\\n')"],
                         dict(os.environ), err_name="views")
        path = os.path.join(os.environ["FALKEN_STATE"], "views.err")
        deadline = time.monotonic() + 10
        text = ""
        while time.monotonic() < deadline and "hello-err" not in text:
            time.sleep(0.05)
            if os.path.exists(path):
                with open(path, encoding="utf-8") as fh:
                    text = fh.read()
        self.assertIn("hello-err", text)

    def test_a_failing_write_does_not_hide_the_crash(self):
        real, real_file = view._main, host.error_file

        def broken(argv=None):
            raise ValueError("boom")

        def full(name):
            raise OSError(28, "No space left on device")
        view._main, host.error_file = broken, full
        try:
            with self.assertRaises(ValueError):
                view.main(["notes"])
        finally:
            view._main, host.error_file = real, real_file


class ViewCommandTest(unittest.TestCase):
    def test_foot_says_errors_only(self):
        # Report of 8 Dec 2026: every window left foot's warning about the compositor in views.err, which the
        # problem report counted as error output
        from unittest import mock
        env = {k: v for k, v in os.environ.items() if k != "FALKEN_VIEW_CMD"}
        env["WAYLAND_DISPLAY"] = "wayland-1"
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("shutil.which", return_value="/usr/bin/foot"):
            cmd = host.view_command("notes", "Notes")
        self.assertEqual(cmd[:2], ["foot", "--log-level=error"])
        self.assertIn("Notes", cmd)


if __name__ == "__main__":
    unittest.main()
