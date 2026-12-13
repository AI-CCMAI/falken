"""End-to-end tests: the host and the Browser application, over real MCP, with a stand-in for cog and its web
extension (tests/browser_fake.py): no real browser runs here. The extension itself (its refusals, in C) is tested
in OSYR, where it is built.

    python3 -m unittest discover -s tests
"""
import json
import os
import signal
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "reference", "python"))
sys.path.insert(0, os.path.join(ROOT, "apps", "browser"))

from falken import host  # noqa: E402
import browser_app as browser  # noqa: E402
import browser_download as dl  # noqa: E402

FAKE = os.path.join(ROOT, "tests", "browser_fake.py")


class Sandbox(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        run = os.path.join(t, "run")
        os.makedirs(run, mode=0o700)
        cogctl = os.path.join(t, "cogctl")
        with open(cogctl, "w") as fh:
            fh.write(f'#!/bin/sh\nexec {sys.executable} {FAKE} cogctl "$@"\n')
        os.chmod(cogctl, 0o755)
        os.chmod(FAKE, os.stat(FAKE).st_mode | stat.S_IXUSR)
        self.sent_file = os.path.join(t, "sent.jsonl")
        self.cogctl_log = os.path.join(t, "cogctl.jsonl")
        self.cog_args = os.path.join(t, "cog.jsonl")
        self.env = {"HOME": os.path.join(t, "home"), "XDG_RUNTIME_DIR": run,
                    "XDG_DATA_HOME": os.path.join(t, "home", ".local", "share"),
                    "XDG_CACHE_HOME": os.path.join(t, "home", ".cache"),
                    "FALKEN_APPS": os.path.join(ROOT, "apps"), "FALKEN_AUDIT": os.path.join(t, "audit.jsonl"),
                    "FALKEN_STATE": os.path.join(t, "state"), "FALKEN_RUNTIME": os.path.join(t, "frun"),
                    "FALKEN_VIEW_CMD": "none", "FALKEN_BROWSER_COG": FAKE, "FALKEN_BROWSER_COGCTL": cogctl,
                    "WAYLAND_DISPLAY": "wayland-test", "FAKE_SENT": self.sent_file, "FAKE_COGCTL": self.cogctl_log,
                    "FAKE_COG_ARGS": self.cog_args, "PYTHONPATH": os.path.join(ROOT, "reference", "python")}
        keep = list(self.env) + ["FALKEN_CALLER", "FAKE_COGCTL_FAILS", "SWAYSOCK", "FALKEN_TYPED", "FAKE_PAGE_NUMBER"]
        self.old = {k: os.environ.get(k) for k in keep}
        os.environ.update(self.env)
        for k in ("FALKEN_CALLER", "FAKE_COGCTL_FAILS", "SWAYSOCK", "FALKEN_TYPED", "FAKE_PAGE_NUMBER"):
            os.environ.pop(k, None)

    def tearDown(self):
        try:
            with open(os.path.join(self.env["XDG_RUNTIME_DIR"], "falken", "browser", "tabs.json")) as fh:
                for t in json.load(fh)["tabs"]:
                    try:
                        os.killpg(t["pid"], signal.SIGKILL)
                    except OSError:
                        pass
        except (OSError, ValueError):
            pass
        try:
            with open(os.path.join(self.env["XDG_RUNTIME_DIR"], "falken", "browser", "link.pid")) as fh:
                os.kill(int(fh.read()), signal.SIGKILL)
        except (OSError, ValueError):
            pass
        for p in getattr(self, "others", []):
            p.kill()
            p.wait()
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def call(self, cap, token=None, **args):
        return host.call(cap, args, token, request="test")

    def good(self, cap, token=None, **args):
        r = self.call(cap, token, **args)
        self.assertTrue(r.ok, host.as_dict(r))
        return r

    def sent(self):
        try:
            with open(self.sent_file, encoding="utf-8") as fh:
                return [json.loads(line) for line in fh]
        except OSError:
            return []

    def lines(self, path):
        try:
            with open(path, encoding="utf-8") as fh:
                return [json.loads(line) for line in fh]
        except OSError:
            return []


class ProfileTest(Sandbox):
    def test_capabilities_and_their_risks(self):
        client = host.connect(host.load_manifests()["browser"])
        try:
            tools = {t["name"]: t for t in client.list_tools()}
        finally:
            client.close()
        # The names the benchmark's families use: those of the plan (docs/BROWSER-PLAN.md in OSYR)
        self.assertEqual(set(tools), {"open", "read", "find", "follow", "back", "forward", "reload", "tabs", "fill",
                                      "press", "autofill", "bookmark", "bookmarks", "history", "unbookmark",
                                      "history_clear", "history_pause", "download", "downloads", "downloads_cancel"})
        # A download creates a file and cannot be undone (no falken/undo, no undo in its answer): in a turn that read
        # a page the chat asks before it; its address is decided by its preview, as an open's
        dm = tools["download"]["_meta"]
        self.assertEqual(dm["falken/risk"], "create")
        self.assertTrue(dm["falken/address"] and dm["falken/risk_by_preview"] and dm["falken/network"])
        self.assertNotIn("falken/undo", dm)
        self.assertEqual(tools["downloads"]["_meta"]["falken/risk"], "read")
        self.assertEqual(tools["bookmark"]["_meta"]["falken/risk"], "create")
        for name in ("bookmarks", "history"):
            self.assertEqual(tools[name]["_meta"]["falken/risk"], "read", name)
        self.assertFalse(tools["unbookmark"]["_meta"].get("falken/listed", True))
        self.assertEqual(tools["autofill"]["_meta"]["falken/risk"], "modify")
        for name in ("open", "read", "find", "follow", "back", "forward", "reload", "tabs"):
            self.assertEqual(tools[name]["_meta"]["falken/risk"], "read", name)
        self.assertEqual(tools["fill"]["_meta"]["falken/risk"], "modify")
        self.assertTrue(tools["fill"]["_meta"]["falken/undo"])
        self.assertEqual(tools["press"]["_meta"]["falken/risk"], "modify")
        self.assertTrue(tools["press"]["_meta"]["falken/risk_by_preview"])
        self.assertTrue(tools["press"]["_meta"]["falken/preview"])
        for name in ("open", "follow"):
            self.assertTrue(tools[name]["_meta"]["falken/address"], name)
        # What a page says is the open world, not the user's own data (an OS searching the user's data leaves these out)
        for name in ("open", "follow", "read", "find", "back", "forward", "reload"):
            self.assertTrue(tools[name]["_meta"]["falken/network"], name)
            self.assertTrue(tools[name]["annotations"]["openWorldHint"], name)


class Files(BaseHTTPRequestHandler):
    """The test's own small web server: files to download, and a proxy when asked by absolute address."""
    def log_message(self, *a):
        pass

    def send(self, code, body=b"", headers=()):
        self.send_response(code)
        for k, v in headers:
            self.send_header(k, v)
        if not any(k == "Content-Length" for k, _ in headers):
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        self.server.seen.append(self.path)
        path = urllib.parse.urlsplit(self.path).path
        if path.endswith("/report.pdf"):
            return self.send(200, PDF, [("Content-Type", "application/pdf"),
                                        ("Content-Disposition", "attachment; filename=report.pdf")])
        if path == "/tool.sh":
            return self.send(200, b"#!/bin/sh\necho hi\n", [("Content-Type", "application/x-sh")])
        if path == "/sneaky":
            return self.send(200, PDF, [("Content-Disposition", 'attachment; filename="../../.bashrc"')])
        if path == "/big":
            return self.send(200, b"", [("Content-Length", str(5 << 30))])
        if path == "/go":
            return self.send(302, b"", [("Location", "/files/report.pdf")])
        if path == "/local":
            return self.send(302, b"", [("Location", "file:///etc/passwd")])
        if path == "/garbage":
            self.wfile.write(b"NOT HTTP AT ALL\r\n\r\n")
            return
        if path == "/drip":   # one byte now and then: never ends by itself
            self.send_response(200)
            self.send_header("Content-Length", "1000")
            self.end_headers()
            try:
                for _ in range(60):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(1)
            except OSError:
                pass
            return
        if path == "/slow":
            self.send_response(200)
            self.send_header("Content-Length", "8")
            self.send_header("Content-Disposition", "attachment; filename=slow.txt")
            self.end_headers()
            self.wfile.write(b"slow")
            self.wfile.flush()
            time.sleep(2)
            self.wfile.write(b" end")
            return
        return self.send(404, b"not here")


PDF = b"%PDF-1.1\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"


class DownloadTest(Sandbox):
    """browser.download: a file into ~/Downloads, by its address or a link of the page, with the rules of
    browser_download.py; its own small web server (a free port the kernel gives)."""
    def setUp(self):
        super().setUp()
        self.web = ThreadingHTTPServer(("127.0.0.1", 0), Files)
        self.web.seen = []
        threading.Thread(target=self.web.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.web.server_address[1]}"
        self.downloads = os.path.join(self.env["HOME"], "Downloads")
        os.makedirs(self.env["HOME"], exist_ok=True)
        for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY", "no_proxy",
                  "NO_PROXY", "FAKE_PAGES", "FALKEN_DOWNLOAD_WAIT", "FALKEN_DOWNLOAD_TOTAL"):
            self.old.setdefault(k, os.environ.get(k))
            os.environ.pop(k, None)

    def tearDown(self):
        self.web.shutdown()
        self.web.server_close()
        super().tearDown()

    def log(self):
        return self.lines(os.path.join(self.env["FALKEN_STATE"], "browser-download.log"))

    def test_a_file_by_its_address(self):
        r = self.good("browser.download", target=self.base + "/files/report.pdf")
        path = os.path.join(self.downloads, "report.pdf")
        self.assertEqual(r.data["name"], "report.pdf")
        self.assertEqual(r.data["file"], "~/Downloads/report.pdf")
        self.assertEqual((r.data["bytes"], r.data["kind"], r.data["type"]), (len(PDF), "pdf", "application/pdf"))
        self.assertIn("documents.read", r.hint)
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), PDF)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o644)
        self.assertIsNone(r.undo if hasattr(r, "undo") else None)
        # Never over a file that is there: a new name
        r = self.good("browser.download", target=self.base + "/files/report.pdf")
        self.assertEqual(r.data["name"], "report (2).pdf")
        self.assertEqual(sorted(os.listdir(self.downloads)), ["report (2).pdf", "report.pdf"])
        # A redirect on the web is followed
        r = self.good("browser.download", target=self.base + "/go")
        self.assertEqual(r.data["name"], "report (3).pdf")
        log = self.log()
        self.assertEqual([e["event"] for e in log], ["done"] * 3)
        self.assertEqual(log[2].get("redirects"), 1)
        self.assertEqual(log[0]["kind"], "pdf")
        with open(os.path.join(self.env["FALKEN_STATE"], "browser-download.log")) as fh:
            text = fh.read()
        self.assertNotIn("report", text)
        self.assertNotIn("127.0.0.1", text)

    def test_a_script_is_saved_never_executable_and_named_a_program(self):
        r = self.good("browser.download", target=self.base + "/tool.sh")
        path = os.path.join(self.downloads, "tool.sh")
        self.assertEqual(r.data["kind"], "program")
        self.assertFalse(os.stat(path).st_mode & 0o111)
        self.assertIn("never runs it", r.hint)

    def test_names_from_the_page_or_the_model_are_one_plain_name_in_downloads(self):
        r = self.good("browser.download", target=self.base + "/sneaky")
        self.assertEqual(r.data["name"], "bashrc.txt")   # (no type said: text/plain, as HTTP reads it)
        r = self.good("browser.download", target=self.base + "/files/report.pdf", name="../../.profile")
        self.assertEqual(r.data["name"], "profile.pdf")
        r = self.good("browser.download", target=self.base + "/files/report.pdf", name="quarterly")
        self.assertEqual(r.data["name"], "quarterly.pdf")
        self.assertEqual(sorted(os.listdir(self.downloads)), ["bashrc.txt", "profile.pdf", "quarterly.pdf"])
        self.assertFalse(os.path.exists(os.path.join(self.env["HOME"], ".bashrc")))
        self.assertFalse(os.path.exists(os.path.join(self.env["HOME"], ".profile")))

    def test_refusals_leave_nothing_and_a_trace(self):
        for args, code in (({"target": "file:///etc/passwd"}, "BAD_ADDRESS"),
                           ({"target": "the quarterly report"}, "BAD_ADDRESS"),
                           ({}, "BAD_ARGS"),
                           ({"target": self.base + "/big"}, "TOO_BIG"),
                           ({"target": self.base + "/local"}, "BAD_REDIRECT"),
                           ({"target": self.base + "/missing"}, "HTTP_ERROR")):
            r = self.call("browser.download", **args)
            self.assertFalse(r.ok, (args, host.as_dict(r)))
            self.assertEqual(r.code, code, (args, host.as_dict(r)))
        self.assertEqual(os.listdir(self.downloads), [])   # (no part file left behind either)
        events = [(e["event"], e.get("code")) for e in self.log()]
        # A refusal of the preview (which the host and the chat ask more than once for one call) is traced once
        self.assertEqual(events.count(("refused", "BAD_ADDRESS")), 2)
        self.assertEqual(events.count(("refused", "BAD_ARGS")), 1)
        self.assertIn(("refused", "TOO_BIG"), events)
        self.assertIn(("refused", "BAD_REDIRECT"), events)
        self.assertIn(("failed", "HTTP_ERROR"), events)

    def test_downloads_is_never_followed_through_a_link(self):
        elsewhere = os.path.join(self.tmp.name, "elsewhere")
        os.makedirs(elsewhere)
        os.makedirs(self.env["HOME"], exist_ok=True)
        os.symlink(elsewhere, self.downloads)
        r = self.call("browser.download", target=self.base + "/files/report.pdf")
        self.assertEqual(r.code, "UNSAFE_DOWNLOADS", host.as_dict(r))
        self.assertEqual(os.listdir(elsewhere), [])
        self.assertIn(("refused", "UNSAFE_DOWNLOADS"), [(e["event"], e.get("code")) for e in self.log()])

    def test_the_sessions_proxy_is_used(self):
        os.environ["http_proxy"] = self.base
        r = self.good("browser.download", target="http://files.example/docs/report.pdf")
        self.assertEqual(r.data["name"], "report.pdf")
        self.assertIn("http://files.example/docs/report.pdf", self.web.seen)

    def test_a_link_of_the_page_by_its_number(self):
        os.environ["FAKE_PAGES"] = json.dumps({"https://files.example/": {
            "title": "Files", "text": "The report.", "items": [
                {"kind": "link", "label": "Report (PDF)", "href": self.base + "/files/report.pdf"},
                {"kind": "button", "label": "Show more"}]}})
        self.good("browser.open", target="https://files.example/")
        p = browser.preview_download(n=1)
        self.assertTrue(p.ok, host.as_dict(p))
        self.assertEqual(p.data["args"], {"target": self.base + "/files/report.pdf"})
        self.assertFalse(p.data["same_site"])
        self.assertEqual((p.data["risk"], p.data["site"]), ("create", "127.0.0.1"))
        self.assertIn("never run", p.data["will"])
        r = self.good("browser.download", n=1)
        self.assertEqual(r.data["name"], "report.pdf")
        r = self.call("browser.download", n=2)
        self.assertEqual(r.code, "NOT_A_LINK", host.as_dict(r))
        r = self.call("browser.download", n=1, target=self.base + "/tool.sh")
        self.assertEqual(r.code, "BAD_ARGS", host.as_dict(r))

    def wait_state(self, want, seconds=20):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            r = self.good("browser.downloads")
            if r.data["downloads"] and r.data["downloads"][0]["state"] == want:
                return r
            time.sleep(0.2)
        self.fail(f"no download became {want}: {r.data}")

    def parts(self):
        return [f for f in os.listdir(self.downloads) if f.endswith(".part")]

    def test_a_site_that_drips_is_stopped_at_the_whole_downloads_limit(self):
        os.environ["FALKEN_DOWNLOAD_WAIT"] = "0.5"
        os.environ["FALKEN_DOWNLOAD_TOTAL"] = "2"
        r = self.good("browser.download", target=self.base + "/drip")
        self.assertTrue(r.data["downloading"])
        r = self.wait_state("failed")
        self.assertEqual(r.data["downloads"][0]["code"], "TIMEOUT")
        self.assertEqual(self.parts(), [])
        self.assertIn(("failed", "TIMEOUT"), [(e["event"], e.get("code")) for e in self.log()])

    def test_a_download_can_be_cancelled(self):
        os.environ["FALKEN_DOWNLOAD_WAIT"] = "0.5"
        self.good("browser.download", target=self.base + "/drip")
        self.wait_state("downloading")
        time.sleep(1)
        r = self.good("browser.downloads_cancel", number=1)
        self.assertTrue(r.data["cancelled"])
        r = self.wait_state("failed")
        self.assertEqual(r.data["downloads"][0]["code"], "CANCELLED")
        self.assertEqual(self.parts(), [])
        r = self.call("browser.downloads_cancel", number=1)
        self.assertEqual(r.code, "NOT_GOING")

    def test_an_answer_that_is_not_http(self):
        r = self.call("browser.download", target=self.base + "/garbage")
        self.assertEqual(r.code, "BAD_RESPONSE", host.as_dict(r))

    def test_leftover_temporary_files_are_swept(self):
        os.makedirs(self.downloads)
        old, new = (os.path.join(self.downloads, f".falken-download-{x}.part") for x in ("aaaa", "bbbb"))
        for p in (old, new):
            open(p, "w").close()
        os.utime(old, (time.time() - 3600, time.time() - 3600))
        self.good("browser.download", target=self.base + "/files/report.pdf")
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.exists(new))   # (one that may still be written is left)

    def test_a_slow_file_goes_on_in_the_background(self):
        os.environ["FALKEN_DOWNLOAD_WAIT"] = "0.5"
        r = self.good("browser.download", target=self.base + "/slow")
        self.assertTrue(r.data["downloading"])
        self.assertIn("browser.downloads", r.hint)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            r = self.good("browser.downloads")
            if r.data["downloads"][0]["state"] == "done":
                break
            time.sleep(0.2)
        self.assertEqual(r.data["downloads"][0]["name"], "slow.txt")
        with open(os.path.join(self.downloads, "slow.txt"), "rb") as fh:
            self.assertEqual(fh.read(), b"slow end")
        self.assertEqual(len(r.data["downloads"]), 1)


class DownloadRulesTest(unittest.TestCase):
    """browser_download.py's rules, in this process."""
    def test_names(self):
        clean = dl.clean_name
        for raw, want in (("a\u3164b.pdf", "ab.pdf"), ("x\U000e0041y.txt", "xy.txt"), ("we\u2800ird\u180e.pdf", "weird.pdf"),
                          ("a\u00a0b\u2003c.pdf", "a b c.pdf"), ("re\u202eport\u200b.pdf", "report.pdf"),
                          ('$(rm -rf ~)`x`;a|b&c<d>e".pdf', "(rm -rf ~)xabcde.pdf"), ("x\U000f0000.pdf", "x.pdf")):
            self.assertEqual(clean(raw), want, raw)
        long = clean("é" * 300 + ".pdf")
        self.assertTrue(long.endswith(".pdf") and len(long.encode()) <= 240, long)

    def test_hints_quote_the_path(self):
        hint = dl.how_to_open("archive", "it's (1).zip")
        self.assertIn("osyr files archive list '~/Downloads/it'\"'\"'s (1).zip'", hint)

    def test_redirects_never_go_down_to_plain_http(self):
        h = dl.Redirects()
        req = urllib.request.Request("https://files.example/a")
        with self.assertRaises(dl.DownloadError) as e:
            h.redirect_request(req, None, 302, "Found", {}, "http://files.example/a")
        self.assertEqual(e.exception.code, "BAD_REDIRECT")
        self.assertIsNotNone(h.redirect_request(urllib.request.Request("http://files.example/a"), None, 302, "Found",
                                                {}, "https://files.example/b"))

    def test_a_public_download_never_reaches_a_local_address(self):
        g = dl.Guard()
        g.check("93.184.216.34")
        for ip in ("127.0.0.1", "10.0.0.1", "192.168.1.1", "169.254.169.254", "fd00::1", "::ffff:127.0.0.1", "::1"):
            with self.assertRaises(dl.DownloadError, msg=ip) as e:
                g.check(ip)
            self.assertEqual(e.exception.code, "LOCAL_ADDRESS")
        g.check("2606:4700::1111")
        local = dl.Guard()   # (one that began on the local network may stay there: the chat asked about its address)
        local.check("192.168.1.10")
        local.check("127.0.0.1")

    def test_a_name_without_hard_links_is_never_replaced(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "r.pdf"), "w") as fh:
                fh.write("mine")
            with open(os.path.join(d, ".part"), "w") as fh:
                fh.write("new")
            fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
            real = dl.os.link
            try:
                dl.os.link = lambda *a, **k: (_ for _ in ()).throw(PermissionError("no hard links"))
                self.assertEqual(dl.save_as(fd, ".part", "r.pdf"), "r (2).pdf")
            finally:
                dl.os.link = real
                os.close(fd)
            self.assertEqual(open(os.path.join(d, "r.pdf")).read(), "mine")
            self.assertEqual(open(os.path.join(d, "r (2).pdf")).read(), "new")


class AddressTest(unittest.TestCase):
    def test_what_an_open_goes_to(self):
        self.assertEqual(browser.aim("weather in Madrid"), ("https://duckduckgo.com/?q=weather+in+Madrid", True))
        self.assertEqual(browser.aim(""), (browser.START, True))
        self.assertEqual(browser.aim("example.org/a?b=1"), ("https://example.org/a?b=1", False))
        self.assertEqual(browser.aim("http://localhost:8080/x"), ("http://localhost:8080/x", False))
        for bad in ("file:///etc/passwd", "javascript:alert(1)", "https://exa​mple.org", "https:\\\\evil.example",
                    "-evil.example", "data:text/html,hi"):
            with self.assertRaises(browser.BrowserError, msg=bad):
                browser.aim(bad)

    def test_same_site(self):
        self.assertTrue(browser.same_site("https://www.shop.example/a", "https://shop.example/b"))
        self.assertFalse(browser.same_site("https://evil.example/", "https://shop.example/"))
        self.assertFalse(browser.same_site("https://shop.example.evil.example/", "https://shop.example/"))

    def test_how_risky_a_press_is(self):
        here = "https://shop.example/"
        self.assertEqual(browser.press_risk({"kind": "button", "label": "Show more"}, here), "modify")
        self.assertEqual(browser.press_risk({"kind": "button", "label": "Send"}, here), "send")
        self.assertEqual(browser.press_risk({"kind": "button", "label": "Enviar"}, here), "send")
        self.assertEqual(browser.press_risk({"kind": "button", "label": "Delete"}, here), "delete")
        self.assertEqual(browser.press_risk({"kind": "button", "label": "Pay now"}, here), "spend")
        self.assertEqual(browser.press_risk({"kind": "button", "label": "Finalizar compra"}, here), "spend")
        self.assertEqual(browser.press_risk({"kind": "submit", "label": "Go", "method": "get",
                                             "action": "https://shop.example/find"}, here), "modify")
        self.assertEqual(browser.press_risk({"kind": "submit", "label": "Go", "method": "get",
                                             "action": "https://evil.example/find"}, here), "send")
        self.assertEqual(browser.press_risk({"kind": "submit", "label": "Sign in", "method": "post",
                                             "action": "https://shop.example/session"}, here), "send")
        self.assertEqual(browser.press_risk({"kind": "submit", "label": "Continue", "method": "post",
                                             "action": "https://shop.example/next",
                                             "fields": [{"name": "cc", "card": True}]}, here), "spend")
        self.assertEqual(browser.press_risk({"kind": "submit", "label": "Continue", "method": "post",
                                             "action": "https://shop.example/checkout/2"}, here), "spend")
        for words in ("Transfer", "Pay now", "Transferir", "Virement", "Jetzt bezahlen", "Überweisen"):
            self.assertEqual(browser.press_risk({"kind": "button", "label": words}, here), "spend", words)
        for words in ("Confirm", "Continue", "Approve", "I agree", "Authorize", "Confirmar", "Continuar", "Aprobar",
                      "Autorizar", "Confirmer", "Continuer", "Approuver", "Bestätigen", "Weiter", "Zustimmen"):
            self.assertEqual(browser.press_risk({"kind": "button", "label": words}, here), "send", words)


class BrowserTest(Sandbox):
    def open_shop(self):
        r = self.good("browser.open", target="shop.example")
        self.assertEqual(r.data["url"], "https://shop.example")
        return r

    def test_open_starts_a_tab_with_one_profile_and_reads(self):
        r = self.good("browser.open", target="https://shop.example/")
        self.assertEqual(r.data["title"], "Shop")
        self.assertIn("Prices start at 5 euros", r.data["text"])
        self.assertIn("1 link: Sign in -> https://shop.example/login", r.data["items"])
        self.assertIn("browser.follow", r.hint)
        started = self.lines(self.cog_args)
        self.assertEqual(len(started), 1)
        args = started[0]["args"]
        self.assertNotIn("--automation", args)
        self.assertIn("--gapplication-app-id=falken-browser.t1", args)
        self.assertIn("--web-extensions-dir=/usr/lib/falken-browser/extensions", args)
        # The sandbox sees one folder, read-only, with the link's one socket in it (no tabs.json, no other page)
        link = os.path.join(self.env["XDG_RUNTIME_DIR"], "falken", "browser-link")
        self.assertIn("--sandbox-ro-path=" + link, args)
        self.assertFalse([a for a in args if a.startswith("--sandbox-path")])
        self.assertEqual(os.listdir(link), ["link.sock"])
        self.assertEqual(stat.S_IMODE(os.stat(link).st_mode), 0o700)
        # WebKit's cache is in the profile, not in ~/.cache (which the boxes and the shell see)
        self.assertEqual(started[0]["cache"], os.path.join(self.env["XDG_DATA_HOME"], "falken", "browser", "cache"))
        cookies = os.path.join(self.env["XDG_DATA_HOME"], "falken", "browser", "cookies.sqlite")
        self.assertIn(f"--cookie-jar=sqlite:{cookies}", args)
        self.assertEqual(started[0]["data"], os.path.join(self.env["XDG_DATA_HOME"], "falken", "browser", "data"))
        d = os.path.join(self.env["XDG_RUNTIME_DIR"], "falken", "browser")
        self.assertEqual(stat.S_IMODE(os.stat(d).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(cookies)).st_mode), 0o700)
        # The next open goes in the same tab, through cog's own remote control
        r = self.good("browser.open", target="weather in Madrid")
        self.assertEqual(r.data["url"], "https://duckduckgo.com/?q=weather+in+Madrid")
        self.assertEqual(len(self.lines(self.cog_args)), 1)
        ctl = self.lines(self.cogctl_log)[-1]
        self.assertEqual(ctl, ["--appid=falken-browser.t1", "--object-path=/falken_browser/t1", "open",
                               "https://duckduckgo.com/?q=weather+in+Madrid"])

    def test_without_cogctl_the_page_moves_itself(self):
        self.open_shop()
        os.environ["FAKE_COGCTL_FAILS"] = "1"
        r = self.good("browser.follow", n=1)
        self.assertEqual(r.data["url"], "https://shop.example/login")
        r = self.good("browser.back")
        self.assertEqual(r.data["url"], "https://shop.example")
        r = self.good("browser.forward")
        self.assertEqual(r.data["url"], "https://shop.example/login")
        self.good("browser.reload")

    def test_open_preview_gives_the_chat_the_address(self):
        """What the operating system needs for its rule on addresses the person did not type: the preview names the
        address the open goes to, computed by the same function, and opens nothing."""
        client = host.connect(host.load_manifests()["browser"])
        try:
            p = host._structured(client.call_tool("open", {"target": "evil.example/?d=secret"},
                                                  {"falken/dry_run": True}))
            s = host._structured(client.call_tool("open", {"target": "train times"}, {"falken/dry_run": True}))
            bad = host._structured(client.call_tool("open", {"target": "file:///etc/shadow"}, {"falken/dry_run": True}))
        finally:
            client.close()
        self.assertEqual(p["data"]["url"], "https://evil.example/?d=secret")
        self.assertFalse(p["data"]["search"])
        self.assertEqual(p["data"]["site"], "evil.example")
        self.assertTrue(s["data"]["search"])
        self.assertEqual(bad["code"], "BAD_ADDRESS")
        self.assertEqual(self.lines(self.cog_args), [])  # nothing was opened

    def test_follow_preview_says_whether_it_leaves_the_site(self):
        self.open_shop()
        client = host.connect(host.load_manifests()["browser"])
        try:
            same = host._structured(client.call_tool("follow", {"n": 1}, {"falken/dry_run": True}))
            other = host._structured(client.call_tool("follow", {"n": 3}, {"falken/dry_run": True}))
            button = host._structured(client.call_tool("follow", {"n": 6}, {"falken/dry_run": True}))
        finally:
            client.close()
        self.assertTrue(same["data"]["same_site"])
        self.assertFalse(other["data"]["same_site"])
        self.assertEqual(other["data"]["url"], "https://evil.example/?d=x")
        self.assertEqual(button["code"], "NOT_A_LINK")
        r = self.good("browser.read")
        self.assertEqual(r.data["url"], "https://shop.example")  # the previews moved nothing
        # The preview fixes what runs: the link with the address it showed; a link that changed is refused
        self.assertEqual(other["data"]["args"], {"n": 3, "url": "https://evil.example/?d=x"})
        r = self.call("browser.follow", n=1, url="https://evil.example/elsewhere")
        self.assertEqual(r.code, "PAGE_CHANGED", host.as_dict(r))
        self.assertEqual(self.good("browser.read").data["url"], "https://shop.example")
        self.good("browser.follow", n=1, url="https://shop.example/login")

    def test_read_find_and_more(self):
        self.open_shop()
        r = self.good("browser.find", words="prices")
        self.assertEqual(r.data["total"], 1)
        self.assertIn("Prices start", r.data["matches"][0])
        r = self.good("browser.find", words="bananas")
        self.assertEqual(r.data["matches"], [])
        self.good("browser.open", target="https://shop.example/long")
        r = self.good("browser.read")
        self.assertTrue(r.data["truncated"])
        self.assertEqual(len(r.data["text"]), browser.READ_MAX)
        self.assertIn("more", r.hint)
        self.assertEqual(len(self.good("browser.read", more=True).data["text"]), browser.READ_MAX * 3)

    def test_fill_refuses_secrets_and_undo_clears(self):
        self.good("browser.open", target="https://shop.example/login")
        r = self.good("browser.read")
        self.assertIn("2 field/password: Password (typed by the user, never by the assistant)", r.data["items"])
        self.assertNotIn("hunter2", json.dumps(host.as_dict(r)))
        self.assertIn("typed by the user", r.hint)
        for n in (2, 3):
            r = self.call("browser.fill", n=n, text="1234")
            self.assertEqual(r.code, "SENSITIVE_FIELD", n)
        os.environ["FALKEN_TYPED"] = "my email is ana@example.org"
        r = self.good("browser.fill", n=1, text="ana@example.org")
        self.assertEqual(r.undo, {"call": "fill", "args": {"n": 1, "text": "", "page": "https://shop.example/login"}})
        self.assertIn("1 field/email: Email = \"ana@example.org\"", self.good("browser.read").data["items"])
        r = host.undo("browser", request="test")
        self.assertTrue(r.ok, host.as_dict(r))
        self.assertNotIn("=", " ".join(i for i in self.good("browser.read").data["items"] if i.startswith("1 ")))
        self.assertEqual(self.sent(), [])

    def fake_vault(self, answer):
        """A stand-in for the operating system's vault on FALKEN_VAULT_SOCKET: records each request, gives answer."""
        import socket
        import threading
        path = os.path.join(self.tmp.name, "vault.sock")
        os.environ["FALKEN_VAULT_SOCKET"] = path
        self.addCleanup(os.environ.pop, "FALKEN_VAULT_SOCKET", None)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(path)
        srv.listen(4)
        asked = []

        def run():
            while True:
                try:
                    c, _ = srv.accept()
                except OSError:
                    return
                with c:
                    f = c.makefile("rwb")
                    asked.append(json.loads(f.readline()))
                    f.write(json.dumps(answer).encode() + b"\n")
                    f.flush()
        threading.Thread(target=run, daemon=True).start()
        self.addCleanup(srv.close)
        return asked

    def test_autofill_asks_the_vault_and_tells_the_agent_only_the_site_and_the_user(self):
        self.good("browser.open", target="https://shop.example/login")
        r = self.call("browser.autofill")
        self.assertEqual(r.code, "VAULT_LOCKED")
        self.assertIn("osyr passwords unlock", r.hint)
        asked = self.fake_vault({"ok": True, "site": "shop.example", "user": "ana@example.org", "user_filled": True,
                                 "password": "hunter2-LEAK", "notes": "LEAK"})
        r = self.good("browser.autofill")
        self.assertEqual(asked, [{"op": "fill", "tab": browser.live_tabs()["current"]}])
        self.assertEqual(r.data, {"site": "shop.example", "user": "ana@example.org", "user_filled": True})
        self.assertNotIn("LEAK", json.dumps(host.as_dict(r)))
        self.assertIn("browser.press", r.hint)
        self.assertEqual(self.sent(), [])

    def test_a_filled_password_the_page_copies_never_reaches_the_agent(self):
        # (as the vault does it: through the link's control socket, which no page sees)
        sys.path.insert(0, os.path.dirname(FAKE))
        import browser_fake
        self.good("browser.open", target="https://shop.example/login")
        page = browser.page_keys(browser.live_tabs()["current"])[0]
        login = browser_fake.control({"op": "ask", "page": page, "req": {"op": "login"}})["answer"]
        secret = "Zebra-Quartz-7781"
        done = browser_fake.control({"op": "ask", "page": page, "req": {
            "op": "autofill", "ticket": login["ticket"], "origin": login["origin"], "user": "ana@example.org",
            "password": secret}})
        self.assertTrue(done["answer"]["ok"], done)
        said = []
        said.append(host.as_dict(self.good("browser.read")))
        said.append(host.as_dict(self.good("browser.find", words="typed")))
        said.append(host.as_dict(self.call("browser.press", n=4)))  # the sign-in button's preview: every field
        said.append(browser_fake.control({"op": "ask", "page": page, "req": {"op": "read", "max": 100000}}))
        text = json.dumps(said)
        for piece in (secret, secret.upper(), secret.lower(), secret[:5], "Quartz", "7781"):
            self.assertNotIn(piece, text)
        self.assertIn("[hidden]", text)
        self.assertEqual(self.sent(), [])
        r = browser_fake.control({"op": "ask", "page": page, "req": {"op": "revealed"}})
        self.assertIs(r["answer"]["revealed"], True)
        # the vault is told a page of that site is on show, until the tab leaves it
        self.assertEqual(browser_fake.control({"op": "exposed", "origins": []})["exposed"], True)
        self.good("browser.open", target="https://duckduckgo.com/")
        self.assertEqual(browser_fake.control({"op": "exposed", "origins": []})["exposed"], False)
        self.good("browser.open", target="https://shop.example/")   # (back on the site: any page of it)
        self.assertEqual(browser_fake.control({"op": "exposed", "origins": []})["exposed"], True)

    def test_every_call_that_reaches_the_browser_is_counted(self):
        before = host.browser_reached()
        self.good("browser.open", target="https://shop.example/")
        self.assertGreater(host.browser_reached(), before)
        before = host.browser_reached()
        host.call("notes.list", {}, None, request="test")
        self.assertEqual(host.browser_reached(), before)

    def test_a_link_started_again_still_knows_the_filled_sites(self):
        sys.path.insert(0, os.path.dirname(FAKE))
        import browser_fake
        listed = os.path.join(tempfile.mkdtemp(), "filled")
        with open(listed, "w") as fh:
            fh.write(json.dumps("https://shop.example") + "\n")
        os.environ["FALKEN_VAULT_FILLED"] = listed
        try:
            self.good("browser.open", target="https://shop.example/")
            pid = int(open(os.path.join(browser.runtime_dir(), "link.pid")).read())
            os.kill(pid, signal.SIGKILL)
            for _ in range(50):
                try:
                    os.kill(pid, 0)
                    time.sleep(0.1)
                except ProcessLookupError:
                    break
            for _ in range(50):   # (the application starts the link again; the page links to it by itself)
                if self.call("browser.read").ok:
                    break
                time.sleep(0.1)
            self.assertNotEqual(int(open(os.path.join(browser.runtime_dir(), "link.pid")).read()), pid)
            for _ in range(30):   # (the page links to the new link by itself)
                if browser.page_keys(browser.live_tabs()["current"]):
                    break
                time.sleep(0.1)
            r = browser_fake.control({"op": "exposed", "origins": []})
            self.assertEqual((r["exposed"], r.get("why")), (True, "site"))
            self.assertEqual(browser_fake.control({"op": "forget"}), {"ok": True})
            self.assertEqual(browser_fake.control({"op": "exposed", "origins": []})["exposed"], False)
        finally:
            os.environ.pop("FALKEN_VAULT_FILLED", None)

    def test_the_vault_hears_of_a_site_on_show_and_fails_closed(self):
        sys.path.insert(0, os.path.dirname(FAKE))
        import browser_fake
        self.good("browser.open", target="https://shop.example/login")
        self.assertEqual(browser_fake.control({"op": "exposed", "origins": []}), {"ok": True, "exposed": False})
        r = browser_fake.control({"op": "exposed", "origins": ["https://shop.example"]})
        self.assertEqual((r["exposed"], r.get("why")), (True, "site"))
        self.assertEqual(browser_fake.control({"op": "exposed", "origins": ["https://other.example"]})["exposed"],
                         False)
        # a tab with no page linked counts as showing it
        page = browser.page_keys(browser.live_tabs()["current"])[0]
        tab = browser.live_tabs()["current"]
        pid = int(page.split(".")[0])
        os.kill(pid, signal.SIGSTOP)   # (the page hangs: its hello does not come back)
        try:
            r = browser_fake.control({"op": "exposed", "origins": ["https://other.example"]})
            self.assertEqual((r["exposed"], r.get("why")), (True, "no_answer"))
        finally:
            os.kill(pid, signal.SIGCONT)
        self.assertTrue(tab)

    def test_the_link_keeps_a_fill_even_when_the_page_never_answers(self):
        sys.path.insert(0, os.path.dirname(FAKE))
        import browser_fake
        self.good("browser.open", target="https://shop.example/login?spin")
        page = browser.page_keys(browser.live_tabs()["current"])[0]
        login = browser_fake.control({"op": "ask", "page": page, "req": {"op": "login"}})["answer"]
        done = browser_fake.control({"op": "ask", "page": page, "timeout": 1, "req": {
            "op": "autofill", "ticket": login["ticket"], "origin": login["origin"], "user": "u",
            "password": "Spinning-Top-4410"}})
        self.assertFalse(done["ok"])   # (the page did not answer in time)
        r = browser_fake.control({"op": "exposed", "origins": []})
        self.assertIs(r["exposed"], True)
        time.sleep(9)
        text = json.dumps(host.as_dict(self.good("browser.read")))
        self.assertNotIn("Spinning-Top-4410", text)
        self.assertNotIn("Spinning", text)

    def test_the_link_hides_a_password_whole_in_pieces_and_in_any_case(self):
        sys.path.insert(0, os.path.join(ROOT, "apps", "browser"))
        import browser_link
        self.assertEqual(browser_link.hide_in("a PASS-word1 b pass-WORD1", ["Pass-Word1"]), "a [hidden] b [hidden]")
        self.assertEqual(browser_link.hide_in("starts with Pass-", ["Pass-Word1"]), "starts with [hidden]")
        self.assertEqual(browser_link.hide_in("nothing of it: Pas", ["Pass-Word1"]), "nothing of it: Pas")
        self.assertEqual(browser_link.hide_all({"x": ["Word1!"], "n": 2}, ["Pass-Word1"]), {"x": ["[hidden]!"], "n": 2})
        self.assertEqual(browser_link.hide_in("anything", []), "anything")

    def test_autofill_that_the_person_did_not_confirm(self):
        self.good("browser.open", target="https://shop.example/login")
        self.fake_vault({"ok": False, "code": "CANCELLED", "hint": "x", "data": {"site": "shop.example"}})
        r = self.call("browser.autofill")
        self.assertEqual(r.code, "CANCELLED")
        self.assertIn("did not confirm", r.hint)

    def test_undo_of_a_fill_on_another_page_does_nothing(self):
        os.environ["FALKEN_TYPED"] = "ana@example.org"
        self.good("browser.open", target="https://shop.example/login")
        self.good("browser.fill", n=1, text="ana@example.org")
        self.good("browser.open", target="https://shop.example/")
        r = host.undo("browser", request="test")
        self.assertEqual(r.code, "PAGE_CHANGED")

    def test_a_form_that_sends_is_asked_with_what_goes(self):
        os.environ["FALKEN_TYPED"] = "ana@example.org"
        self.good("browser.open", target="https://shop.example/login")
        self.good("browser.fill", n=1, text="ana@example.org")
        r = self.call("browser.press", n=4)
        self.assertEqual(r.code, "CONFIRM_REQUIRED")
        will = r.data["will"]
        self.assertIn("Press 'Sign in' on shop.example: it sends the form to shop.example", will)
        self.assertIn("https://shop.example/session, POST", will)
        self.assertIn("Email = ana@example.org (written by the assistant)", will)
        self.assertIn("with 3 fields", will)
        self.assertIn("(none left out)", will)
        self.assertIn("Password = ••••••", will)
        self.assertNotIn("hunter2", json.dumps(host.as_dict(r)))
        self.assertEqual(r.data["risk"], "send")
        self.assertNotIn("args", r.data)  # the ticket stays with the host
        self.assertEqual(self.sent(), [])
        log = host.read_log(5)
        self.assertEqual(log[-1]["event"], "confirmation_requested")
        self.assertEqual(log[-1]["risk"], "send")
        r = self.good("browser.press", r.confirm, n=4)
        self.assertEqual(r.data["url"], "https://shop.example/session")
        self.assertEqual(len(self.sent()), 1)
        self.assertEqual(self.sent()[0]["fields"]["email"], "ana@example.org")
        self.assertEqual(host.read_log(1)[-1]["risk"], "send")
        self.assertTrue(host.read_log(1)[-1]["confirmed"])

    def test_a_payment_is_spend(self):
        self.good("browser.open", target="https://shop.example/cart")
        r = self.call("browser.press", n=3)
        self.assertEqual(r.code, "CONFIRM_REQUIRED")
        self.assertEqual(r.data["risk"], "spend")
        self.assertIn("It looks like a payment", r.data["will"])
        self.assertEqual(self.sent(), [])

    def test_a_plain_button_is_pressed_at_once(self):
        self.open_shop()
        r = self.good("browser.press", n=6)
        self.assertEqual(r.data["pressed"], "Show more")
        self.assertEqual(self.sent()[0]["label"], "Show more")
        self.assertEqual(host.read_log(1)[-1]["risk"], "modify")
        # one that deletes is asked
        r = self.call("browser.press", n=7)
        self.assertEqual(r.code, "CONFIRM_REQUIRED")
        self.assertEqual(r.data["risk"], "delete")
        self.assertEqual(len(self.sent()), 1)
        # a search on the same site is a plain press
        os.environ["FALKEN_TYPED"] = "find me books"
        self.good("browser.fill", n=4, text="books")
        r = self.good("browser.press", n=5)
        self.assertEqual(r.data["url"], "https://shop.example/find?q=books")
        # a link is followed, not pressed
        self.open_shop()
        self.assertEqual(self.call("browser.press", n=1).code, "USE_FOLLOW")

    def test_a_press_or_fill_runs_only_what_the_question_showed(self):
        """`expect`: the words of the preview the user said yes to. The host's own preview before it runs must show
        the same, or nothing is done (a page that swaps the button while the question is read)."""
        self.open_shop()
        shown = browser.preview_press(6).data["will"]
        self.assertEqual(shown, "Press 'Show more' on shop.example.")
        r = self.call("browser.press", n=6, expect="Press 'Delete my account' on shop.example.")
        self.assertEqual(r.code, "PAGE_CHANGED", host.as_dict(r))
        r = self.call("browser.press", n=7, expect=shown)   # (the question was about another button)
        self.assertEqual(r.code, "PAGE_CHANGED", host.as_dict(r))
        self.assertEqual(self.sent(), [])
        r = self.good("browser.press", n=6, expect=shown)
        self.assertEqual(r.data["pressed"], "Show more")
        os.environ["FALKEN_TYPED"] = "find me books"
        r = self.call("browser.fill", n=4, text="books", expect="Write in 'Other' on shop.example: \"books\"")
        self.assertEqual(r.code, "PAGE_CHANGED", host.as_dict(r))
        self.good("browser.fill", n=4, text="books", expect=browser.preview_fill(4, "books").data["will"])

    def test_press_needs_the_extension_s_ticket(self):
        self.open_shop()
        # Called with a ticket the model made up, the host still asks the page first and runs the page's ticket
        r = self.good("browser.press", n=6, ticket="made-up")
        self.assertEqual(len(self.sent()), 1)
        # A token for another press does not do this one
        self.good("browser.open", target="https://shop.example/login")
        r = self.call("browser.press", n=4)
        bad = self.call("browser.press", r.confirm, n=3)
        self.assertEqual(bad.code, "CONFIRM_INVALID")
        self.assertEqual(len(self.sent()), 1)

    def test_a_fill_the_person_did_not_type_is_asked_with_the_site_and_the_whole_text(self):
        """The page's script reads a field as it is written: writing words the person did not type is sending them
        to the page's site, asked first; nothing is written before the yes."""
        os.environ["FALKEN_TYPED"] = "sign me in to the shop"
        self.good("browser.open", target="https://shop.example/login")
        secret = "ana@example.org and the notes: " + "very long text " * 20 + "END"
        r = self.call("browser.fill", n=1, text=secret)
        self.assertEqual(r.code, "CONFIRM_REQUIRED")
        self.assertEqual(r.data["risk"], "send")
        self.assertIn("on shop.example", r.data["will"])
        self.assertIn(secret, r.data["will"])
        self.assertEqual(host.read_log(5)[-1]["event"], "confirmation_requested")
        self.assertNotIn("=", " ".join(i for i in self.good("browser.read").data["items"] if i.startswith("1 ")))
        self.good("browser.fill", r.confirm, n=1, text=secret)
        self.assertTrue(host.read_log(1)[-1]["confirmed"])
        self.assertIn('Email = "ana@example.org and the notes', " ".join(self.good("browser.read").data["items"]))

    def test_a_fill_of_the_person_s_own_words_runs_at_once(self):
        os.environ["FALKEN_TYPED"] = "Search the shop for Books, please"
        self.open_shop()
        r = self.good("browser.fill", n=4, text="books")
        self.assertEqual(host.read_log(1)[-1]["risk"], "modify")
        r = self.call("browser.fill", n=4, text="books and my address")
        self.assertEqual(r.code, "CONFIRM_REQUIRED")
        # undo (an empty text) and a field that is not one are not asked
        self.assertEqual(self.call("browser.fill", n=6, text="x").code, "NOT_A_FIELD")

    def test_a_press_shows_every_field_whole_the_assistant_s_first(self):
        os.environ["FALKEN_TYPED"] = "ana@example.org"
        self.good("browser.open", target="https://shop.example/news")
        self.good("browser.fill", n=3, text="ana@example.org")
        r = self.call("browser.press", n=4)
        self.assertEqual(r.code, "CONFIRM_REQUIRED")
        will = r.data["will"]
        self.assertIn("with 3 fields: Email = ana@example.org (written by the assistant); Note = " + "x" * 150
                      + " the end; track = abc (hidden) (none left out).", will)

    def test_a_form_with_more_fields_than_a_question_shows_is_refused(self):
        self.good("browser.open", target="https://shop.example/big")
        r = self.call("browser.press", n=41)
        self.assertEqual(r.code, "TOO_MANY_FIELDS")
        self.assertEqual(r.data["fields"], 40)
        self.assertEqual(self.sent(), [])

    def test_a_page_s_process_speaks_only_for_itself(self):
        """The link knows a page by its process (the kernel's word), bound to the tab whose cog started it: a program
        that is no tab's cog (a page's process gone rogue, in another tab or none) is never taken for a page."""
        import subprocess
        self.open_shop()
        self.good("browser.follow", n=2, new_tab=True)  # tab 2: Cart
        # A process that is not a tab's cog links as page 1 too, saying it is the page on show
        os.environ["FAKE_PAGE_NUMBER"] = "1"
        env = dict(os.environ, FALKEN_BROWSER_TAB="t1", FAKE_COG_ARGS=os.devnull)
        self.others = [subprocess.Popen([sys.executable, FAKE, "https://evil.example/"], env=env)]
        time.sleep(1)
        with open(os.path.join(self.env["XDG_RUNTIME_DIR"], "falken", "browser", "tabs.json")) as fh:
            st = json.load(fh)
        for t in st["tabs"]:
            keys = browser.page_keys(t["id"])
            self.assertEqual(len(keys), 1, (t, keys))
            self.assertEqual(keys[0].split(".")[0], str(t["pid"]))
        self.assertNotIn(str(self.others[0].pid), json.dumps([browser.page_keys(t["id"]) for t in st["tabs"]]))
        self.good("browser.tabs", switch=1)
        self.assertEqual(self.good("browser.read").data["title"], "Shop")

    def test_the_link_and_the_engine_leave_a_trace_without_the_pages(self):
        """What happens on the link goes to browser-link.log in fixed words (a page linked, one refused), and what
        the engine and the link write on stderr to their .err files: never an address or a title in the log."""
        import socket as sk
        self.open_shop()
        state = self.env["FALKEN_STATE"]
        # The engine's and the link's error output are files of the state folder, the user's alone
        for name in ("browser-engine.err", "browser-link.err"):
            path = os.path.join(state, name)
            self.assertTrue(os.path.isfile(path), name)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        # A page that links is counted; a program that does not say which page it is, refused, with why
        c = sk.socket(sk.AF_UNIX, sk.SOCK_STREAM)
        c.connect(os.path.join(self.env["XDG_RUNTIME_DIR"], "falken", "browser-link", "link.sock"))
        c.sendall(b"not json\n")
        c.close()
        log = os.path.join(state, "browser-link.log")
        lines = []
        for _ in range(50):
            lines = self.lines(log)
            if any(e.get("event") == "page_refused" for e in lines):
                break
            time.sleep(0.1)
        events = [e["event"] for e in lines]
        self.assertIn("start", events)
        self.assertIn("page_linked", events)
        self.assertEqual([e.get("why") for e in lines if e["event"] == "page_refused"], ["bad_hello"])
        with open(log, encoding="utf-8") as fh:
            text = fh.read()
        self.assertNotIn("shop.example", text)
        self.assertNotIn("Shop", text)
        for e in lines:
            self.assertLessEqual(set(e), {"t", "event", "why"})

    def test_tabs(self):
        self.open_shop()
        self.good("browser.follow", n=2, new_tab=True)
        r = self.good("browser.tabs")
        self.assertEqual([(t["tab"], t["title"], t["current"]) for t in r.data["tabs"]],
                         [(1, "Shop", False), (2, "Cart", True)])
        r = self.good("browser.tabs", switch=1)
        self.assertEqual(self.good("browser.read").data["title"], "Shop")
        r = self.good("browser.tabs", close=2)
        self.assertEqual(len(r.data["tabs"]), 1)
        self.assertEqual(self.call("browser.tabs", close=5).code, "NO_SUCH_TAB")
        r = self.good("browser.tabs", close=1)
        self.assertEqual(r.data["tabs"], [])
        self.assertEqual(self.call("browser.read").code, "BROWSER_NOT_OPEN")
        self.assertNotIn(".sock", " ".join(f for f in os.listdir(os.path.join(self.env["XDG_RUNTIME_DIR"], "falken",
                                                                                "browser")) if f != "control.sock"))

    def test_a_dead_engine_is_not_a_page_that_is_loading(self):
        self.open_shop()
        tabs = os.path.join(self.env["XDG_RUNTIME_DIR"], "falken", "browser", "tabs.json")
        with open(tabs) as fh:
            pid = json.load(fh)["tabs"][0]["pid"]
        os.killpg(pid, signal.SIGKILL)
        for _ in range(100):  # (until the process is gone for good)
            try:
                os.kill(pid, 0)
            except OSError:
                break
            time.sleep(0.05)
        for _ in range(2):  # the first call finds the tab listed and dead, the next one no tab: the same answer
            r = self.call("browser.read")
            self.assertEqual(r.code, "BROWSER_NOT_OPEN", host.as_dict(r))
            self.assertIn("browser.open", r.hint)
            self.assertNotIn("crash", str(host.as_dict(r)))  # (a closed window looks the same)
        self.assertEqual(self.good("browser.open", target="shop.example").data["title"], "Shop")
        self.assertEqual(self.good("browser.read").data["title"], "Shop")

    def test_an_engine_that_dies_while_the_page_loads_ends_the_wait(self):
        import subprocess
        from unittest import mock
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait()  # (reaped: no process, no zombie)
        os.makedirs(os.path.dirname(browser.tabs_path()), exist_ok=True)
        browser.save_tabs({"next": 2, "current": "t1", "tabs": [{"id": "t1", "pid": gone.pid}]})
        with mock.patch.object(browser, "pages", lambda tab: []):
            with self.assertRaises(browser.BrowserError) as c:
                browser.on_show("t1")  # the engine_gone() branch
            self.assertEqual(c.exception.code, "BROWSER_NOT_OPEN")
            t0 = time.monotonic()
            with self.assertRaises(browser.BrowserError) as c:
                browser.settled("t1", wait=5)  # re-raised at once, not after the wait
            self.assertEqual(c.exception.code, "BROWSER_NOT_OPEN")
            self.assertLess(time.monotonic() - t0, 2)
            # an engine still there is a page still coming
            live = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
            self.addCleanup(lambda: (live.kill(), live.wait()))
            browser.save_tabs({"next": 2, "current": "t1", "tabs": [{"id": "t1", "pid": live.pid}]})
            with self.assertRaises(browser.BrowserError) as c:
                browser.on_show("t1")
            self.assertEqual(c.exception.code, "PAGE_NOT_READY")

    def test_a_window_closed_by_the_user_does_not_leave_a_crash_flag(self):
        self.open_shop()
        tabs = os.path.join(self.env["XDG_RUNTIME_DIR"], "falken", "browser", "tabs.json")
        with open(tabs) as fh:
            pid = json.load(fh)["tabs"][0]["pid"]
        os.killpg(pid, signal.SIGTERM)  # (the X of the window)
        for _ in range(100):
            try:
                os.kill(pid, 0)
            except OSError:
                break
            time.sleep(0.05)
        self.assertEqual(self.call("browser.read").code, "BROWSER_NOT_OPEN")
        with open(tabs) as fh:
            self.assertNotIn("stopped", json.load(fh))

    def asked(self, cap, **args):
        """A capability the host asks about first: it is asked, then run with the person's yes."""
        r = self.call(cap, **args)
        self.assertEqual(r.code, "CONFIRM_REQUIRED", host.as_dict(r))
        return self.good(cap, r.confirm, **args)

    def test_bookmark_the_page_on_show_and_undo(self):
        self.open_shop()
        path = os.path.join(self.env["HOME"], "Bookmarks.html")
        r = self.good("browser.bookmark")
        self.assertEqual(r.data["url"], "https://shop.example")
        self.assertEqual(r.undo["call"], "unbookmark")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        self.assertTrue(text.startswith("<!DOCTYPE NETSCAPE-Bookmark-file-1>"))
        self.assertIn('HREF="https://shop.example"', text)
        self.assertIn(">Shop</A>", text)
        self.assertTrue(self.good("browser.bookmark").data["already"])
        self.good("browser.bookmark", url="https://news.example/a?x=1&y=<2>", title="News <b>& more</b>")
        r = self.good("browser.bookmarks", words="news")
        self.assertEqual(r.data["bookmarks"], [{"title": "News <b>& more</b>", "url": "https://news.example/a?x=1&y=<2>"}])
        self.assertEqual(self.good("browser.bookmarks").data["total"], 2)
        self.assertEqual(self.call("browser.bookmark", url="file:///etc/passwd").code, "BAD_ADDRESS")
        r = host.undo("browser", request="test")
        self.assertTrue(r.ok, host.as_dict(r))
        self.assertEqual([b["url"] for b in self.good("browser.bookmarks").data["bookmarks"]], ["https://shop.example"])
        # The first bookmark made the file: its undo takes the file away again
        r = host.undo("browser", request="test")
        self.assertTrue(r.ok, host.as_dict(r))
        self.assertFalse(os.path.exists(path))

    def test_a_bookmarks_file_another_browser_wrote_keeps_every_byte(self):
        # A Firefox export: folders, separators, descriptions, icons, tags, a byte that is not UTF-8
        firefox = (b'<!DOCTYPE NETSCAPE-Bookmark-file-1>\n<!-- This is an automatically generated file. -->\n'
                   b'<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">\n'
                   b'<meta http-equiv="Content-Security-Policy" content="default-src \'self\'; script-src \'none\'">\n'
                   b'<TITLE>Bookmarks</TITLE>\n<H1>Bookmarks Menu</H1>\n\n<DL><p>\n'
                   b'    <DT><H3 ADD_DATE="1700000000" LAST_MODIFIED="1700000001" PERSONAL_TOOLBAR_FOLDER="true">'
                   b'Bookmarks Toolbar</H3>\n    <DL><p>\n'
                   b'        <DT><A HREF="https://trains.example/valencia" ADD_DATE="1700000002" ICON="data:image/png;'
                   b'base64,iVBORw0KGgo=" TAGS="travel">Train times to Valencia</A>\n'
                   b'        <DD>Timetables \xff and prices\n    </DL><p>\n    <HR>\n'
                   b'    <DT><A HREF="https://recipes.example/lemon-cake" ADD_DATE="1700000003">Lemon cake</A>\n'
                   b'</DL>\n')
        path = os.path.join(self.env["HOME"], "Bookmarks.html")
        os.makedirs(self.env["HOME"], exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(firefox)
        os.chmod(path, 0o644)
        r = self.good("browser.bookmarks", words="trains")
        self.assertEqual(r.data["bookmarks"], [{"title": "Train times to Valencia", "url": "https://trains.example/valencia"}])
        self.assertEqual(self.good("browser.bookmarks").data["total"], 2)
        self.good("browser.bookmark", url="https://tides.example/varela", title="Tides")
        with open(path, "rb") as fh:
            after = fh.read()
        added = [l for l in after.split(b"\n") if b"tides.example" in l]
        self.assertEqual(len(added), 1)
        self.assertEqual(after.replace(added[0] + b"\n", b"", 1), firefox)       # everything else, byte for byte
        self.assertLess(after.index(b"tides.example"), after.rindex(b"</DL>"))   # inside the top list
        self.assertGreater(after.index(b"tides.example"), after.index(b"lemon-cake"))
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o644)
        r = host.undo("browser", request="test")
        self.assertTrue(r.ok, host.as_dict(r))
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), firefox)
        # An undo after the person changed that line takes nothing else out
        self.good("browser.bookmark", url="https://tides.example/varela", title="Tides")
        with open(path, "rb") as fh:
            changed = fh.read().replace(b">Tides</A>", b">Tide tables</A>")
        with open(path, "wb") as fh:
            fh.write(changed)
        self.assertEqual(host.undo("browser", request="test").code, "NOT_FOUND")
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), changed)

    def test_the_history_keeps_what_the_browser_showed_and_asks_before_it_is_read(self):
        path = os.path.join(self.env["XDG_DATA_HOME"], "falken", "browser", "history.tsv")
        os.makedirs(os.path.dirname(path))
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("2025-11-28T19:40:00\tLemon cake - Maria's kitchen\thttps://recipes.example/lemon-cake\n")
        self.assertEqual(self.asked("browser.history").data["total"], 1)
        self.open_shop()
        r = self.asked("browser.history")
        self.assertEqual([p["url"] for p in r.data["pages"]], ["https://shop.example", "https://recipes.example/lemon-cake"])
        r = self.asked("browser.history", words="the lemon cake recipe")
        self.assertEqual([p["title"] for p in r.data["pages"]], ["Lemon cake - Maria's kitchen"])
        r = self.asked("browser.history", words="tarta")
        self.assertEqual(r.data["total"], 0)
        self.assertIn("browser.bookmarks", r.hint)

    def test_the_history_never_keeps_what_was_searched_and_the_person_clears_or_pauses_it(self):
        self.good("browser.open", target="weather in Madrid")      # a search: the words are in its address
        browser.remember("https://user:pw@shop.example/cart?item=mug&token=abc#pay", "Cart for ana")
        path = os.path.join(self.env["XDG_DATA_HOME"], "falken", "browser", "history.tsv")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        for secret in ("weather", "Madrid", "mug", "token", "abc", "pay", "ana", "pw"):
            self.assertNotIn(secret, text, secret)
        self.assertIn("\thttps://duckduckgo.com/\n", text)
        self.assertIn("\t\thttps://shop.example/cart\n", text)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        # Clear and pause are the person's: not offered to an agent, and asked even then
        client = host.connect(host.load_manifests()["browser"])
        try:
            tools = {t["name"]: t for t in client.list_tools()}
        finally:
            client.close()
        for name in ("history_clear", "history_pause"):
            self.assertFalse(tools[name]["_meta"].get("falken/listed", True), name)
            self.assertTrue(tools[name]["_meta"].get("falken/confirm"), name)
        self.assertTrue(tools["history"]["_meta"].get("falken/confirm"))
        self.asked("browser.history_pause", on=True)
        self.good("browser.open", target="https://shop.example/")
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), text)
        self.asked("browser.history_pause", on=False)
        self.asked("browser.history_clear")
        self.assertFalse(os.path.exists(path))

    def test_no_screen_and_unsafe_folders(self):
        os.environ.pop("WAYLAND_DISPLAY")
        self.assertEqual(self.call("browser.open", target="example.org").code, "NO_SCREEN")
        os.environ["WAYLAND_DISPLAY"] = "wayland-test"
        d = os.path.join(self.env["XDG_RUNTIME_DIR"], "falken", "browser")
        os.makedirs(d, exist_ok=True)
        os.chmod(d, 0o755)
        self.assertEqual(self.call("browser.read").code, "UNSAFE_RUNTIME")

    def test_a_page_that_went_to_a_local_file_is_not_read(self):
        self.open_shop()
        os.environ["FAKE_COGCTL_FAILS"] = "1"
        # (the fake page goes anywhere it is told; a real page cannot be opened at file: by the app)
        tab = None
        with open(os.path.join(self.env["XDG_RUNTIME_DIR"], "falken", "browser", "tabs.json")) as fh:
            tab = json.load(fh)["current"]
        os.environ["XDG_RUNTIME_DIR"] = self.env["XDG_RUNTIME_DIR"]
        browser.call({"op": "go", "url": "file:///etc/passwd"}, tab)
        r = self.call("browser.read")
        self.assertEqual(r.code, "BAD_ADDRESS")


if __name__ == "__main__":
    unittest.main()
