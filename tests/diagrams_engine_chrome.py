#!/usr/bin/env python3
"""A stand-in for cog in the Diagrams editor's live test (tests/test_diagrams.py, EditorLiveTest): started by the
helper exactly as cog would be (--gapplication-app-id=... --proxy=URL --ignore-host=127.0.0.1:PORT URL), it opens the URL
in headless Chromium (OSYR_CHROME, or Playwright's chrome-headless-shell) driven over the DevTools pipe, and plays a
person: waits for draw.io to show the diagram, clicks the drawing, selects everything, duplicates it (Ctrl+A,
Ctrl+D), saves (Ctrl+S), tries to reach another site from the page, then presses draw.io's Exit. What it saw goes
to $FAKE_OUT as JSON: console messages, every request for something not of the helper's address, the steps done.
"""
import glob
import json
import os
import signal
import subprocess
import sys
import time

OUT = os.environ.get("FAKE_OUT")
LOG = {"steps": [], "console": [], "outside": [], "errors": []}


def chrome():
    if os.environ.get("OSYR_CHROME"):
        return os.environ["OSYR_CHROME"]
    found = sorted(glob.glob(os.path.expanduser(
        "~/.cache/ms-playwright/chromium_headless_shell-*/*/chrome-headless-shell")))
    return found[-1] if found else None


def save_log():
    if OUT:
        with open(OUT, "w") as fh:
            json.dump(LOG, fh, indent=1)


class CDP:
    def __init__(self, proc, w, r):
        self.proc, self.w, self.r, self.n, self.buf, self.events = proc, w, r, 0, b"", []

    def _read(self, deadline):
        while b"\0" not in self.buf:
            if time.monotonic() > deadline:
                raise TimeoutError("DevTools did not answer")
            chunk = os.read(self.r, 1 << 20)
            if not chunk:
                raise EOFError("the browser closed")
            self.buf += chunk
        msg, self.buf = self.buf.split(b"\0", 1)
        return json.loads(msg)

    def call(self, method, params=None, session=None, wait=30):
        self.n += 1
        m = {"id": self.n, "method": method, "params": params or {}}
        if session:
            m["sessionId"] = session
        os.write(self.w, json.dumps(m).encode() + b"\0")
        deadline = time.monotonic() + wait
        while True:
            a = self._read(deadline)
            if a.get("id") == self.n:
                if "error" in a:
                    raise RuntimeError(f"{method}: {a['error']}")
                return a.get("result", {})
            self.note(a)

    def note(self, ev):
        m, p = ev.get("method"), ev.get("params", {})
        if m == "Runtime.consoleAPICalled":
            LOG["console"].append(" ".join(str(a.get("value", a.get("description", ""))) for a in p.get("args", [])))
        elif m == "Log.entryAdded":
            LOG["console"].append(p["entry"].get("level", "") + ": " + p["entry"].get("text", ""))
        elif m == "Runtime.exceptionThrown":
            LOG["errors"].append(p["exceptionDetails"].get("text", "") + " " +
                                 str(p["exceptionDetails"].get("exception", {}).get("description", ""))[:300])
        elif m == "Network.requestWillBeSent":
            url = p["request"]["url"]
            if not (url.startswith(ORIGIN) or url.startswith("data:") or url.startswith("blob:")):
                LOG["outside"].append(url)


def main(argv):
    global ORIGIN
    url = argv[-1]
    ORIGIN = url.split("/", 3)[0] + "//" + url.split("/", 3)[2]
    proxy = next(a.split("=", 1)[1] for a in argv if a.startswith("--proxy="))
    exe = chrome()
    if not exe:
        LOG["errors"].append("no headless browser")
        save_log()
        return 2
    r_in, w_in = os.pipe()
    r_out, w_out = os.pipe()

    def child():
        a, b = os.dup(r_in), os.dup(w_out)   # (dup first: a pipe may already be 3 or 4)
        os.dup2(a, 3)
        os.dup2(b, 4)
        import ctypes
        ctypes.CDLL(None).prctl(1, signal.SIGKILL, 0, 0, 0)

    profile = os.path.join(os.environ.get("XDG_CACHE_HOME") or "/tmp", "chrome")
    proc = subprocess.Popen([exe, "--headless", "--no-sandbox", "--disable-gpu", "--remote-debugging-pipe",
                             f"--user-data-dir={profile}", "--no-first-run", f"--proxy-server={proxy}",
                             "--window-size=1280,900", "about:blank"],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            close_fds=False, preexec_fn=child)
    os.close(r_in)
    os.close(w_out)
    signal.signal(signal.SIGTERM, lambda *_: (proc.kill(), save_log(), os._exit(0)))
    c = CDP(proc, w_in, r_out)
    try:
        t = c.call("Target.createTarget", {"url": "about:blank"})
        s = c.call("Target.attachToTarget", {"targetId": t["targetId"], "flatten": True})["sessionId"]
        for d in ("Runtime", "Log", "Network", "Page"):
            c.call(f"{d}.enable", session=s)
        c.call("Page.navigate", {"url": url}, session=s)
        LOG["steps"].append("navigated")

        def ev(expr):
            res = c.call("Runtime.evaluate", {"expression": expr, "returnByValue": True}, session=s)
            return res.get("result", {}).get("value")
        state = os.path.join(os.environ["FALKEN_RUNTIME"], "diagrams-editor", "editor.json")
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            try:
                if json.load(open(state)).get("phase") == "open":
                    break
            except (OSError, ValueError):
                pass
            c.call("Runtime.evaluate", {"expression": "1"}, session=s)
            time.sleep(0.5)
        else:
            raise TimeoutError("draw.io never showed the diagram")
        LOG["steps"].append("shown")
        LOG["cells_shown"] = ev("document.getElementById('editor').contentDocument"
                                ".querySelectorAll('.geDiagramContainer svg g g').length")
        time.sleep(1.5)
        c.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": 700, "y": 450, "button": "left",
                                            "clickCount": 1}, session=s)
        c.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": 700, "y": 450, "button": "left",
                                            "clickCount": 1}, session=s)

        def key(k, code, vk):
            for t in ("rawKeyDown", "keyUp"):
                c.call("Input.dispatchKeyEvent", {"type": t, "modifiers": 2, "key": k, "code": code,
                                                  "windowsVirtualKeyCode": vk}, session=s)
            time.sleep(0.6)
        key("a", "KeyA", 65)
        key("d", "KeyD", 68)
        LOG["steps"].append("duplicated")
        rec = os.path.join(os.environ.get("DOCUMENTS_DIR") or "", ".versions", "order-handling.drawio",
                           "unsaved.recovery")
        for _ in range(20):   # draw.io's autosave, kept apart by the helper
            if os.path.exists(rec):
                break
            time.sleep(0.3)
        LOG["recovery_kept"] = os.path.exists(rec)
        key("s", "KeyS", 83)
        time.sleep(2.5)
        LOG["steps"].append("saved")
        res = c.call("Runtime.evaluate", {"expression": "fetch('http://example.com/x').then(() => 'reached', "
                                                        "e => 'blocked: ' + e)", "awaitPromise": True,
                                          "returnByValue": True}, session=s)
        LOG["fetch_outside"] = res.get("result", {}).get("value")
        # the address in this process's command line, used again (as another process reading it would)
        res = c.call("Runtime.evaluate", {"expression": f"fetch({json.dumps(url)}, {{credentials: 'omit', "
                                                        "redirect: 'manual'}).then(r => r.status, e => 'error ' + e)",
                                          "awaitPromise": True, "returnByValue": True}, session=s)
        LOG["argv_again"] = res.get("result", {}).get("value")
        # a link in the diagram: window.open and draw.io's openLink open nothing, the page stays
        ev("(function(){var w = document.getElementById('editor').contentWindow; w.open('http://example.com/x', "
           "'_blank'); if (w.Graph) { w.Graph.prototype.openLink('http://example.com/y', '_self'); } "
           "var a = w.document.createElement('a'); a.href = 'http://example.com/z'; w.document.body.appendChild(a); "
           "a.click(); return 1;})()")
        time.sleep(1.5)
        LOG["after_link"] = ev("location.pathname === '/' && "
                               "document.getElementById('editor').contentWindow.location.pathname"
                               ".endsWith('/drawio/index.html') ? 'same page' : location.href")
        LOG["status"] = ev("(document.getElementById('editor').contentDocument.querySelector('.geStatus') || "
                           "{}).textContent")
        ev("document.getElementById('editor').contentWindow.postMessage(JSON.stringify({action: 'exit'}), "
           "location.origin)")
        LOG["steps"].append("exit asked")
        save_log()
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:   # the helper ends this process after draw.io's exit
            c.call("Runtime.evaluate", {"expression": "1"}, session=s)
            time.sleep(0.3)
        LOG["errors"].append("the helper did not end the engine after exit")
    except Exception as e:  # noqa: BLE001
        LOG["errors"].append(f"{type(e).__name__}: {e}")
    finally:
        save_log()
        proc.kill()
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
