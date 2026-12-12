"""Diagrams' editor: one diagram of Documents in draw.io, for the person to change by hand with the mouse.

diagrams.edit starts this helper (python3 -I -B diagrams_editor.py --diagram ID --lib FALKEN_LIB) and returns once
the editor shows the diagram. The helper:

- listens on 127.0.0.1 only, on a port the kernel picks, and answers only paths under /<token>/, a secret made for
  this launch (32 random bytes) and given to the engine in its address; a Host header that is not that address, a
  request through the proxy (an absolute address), a POST whose Origin is not that address, anything else: 403;
- serves draw.io's static files (FALKEN_DRAWIO_DIR, default /usr/share/drawio: OSYR's package/drawio) inside their
  folder only (no '..', no hidden names, no link out of it, regular files only), the bridge page and its script, and
  the diagram it was started for, as it is in the file now;
- starts the browser engine (FALKEN_DIAGRAMS_ENGINE, default cog: OSYR's WPE WebKit) on the bridge page, with this
  helper as the engine's proxy for every address but 127.0.0.1 (so a link to anywhere else gets a 403 and the
  engine resolves no name), a profile of its own in the runtime folder (taken away at the end), and an app id
  falken-diagrams-editor.<random> (OSYR's sway rules: windows named falken- are never typed into by the assistant);
- every answer carries a Content-Security-Policy that lets the page load and connect to nothing but this address
  (with data: and blob: for its own pictures), and draw.io runs with lockdown, stealth, no plugins, no service
  worker and no storage services (embed=1&proto=json, and package/drawio's PreConfig.js);
- confines itself, after the engine has started, with Landlock (when the kernel has it; a kernel without it is
  logged and the rest still holds): it may read the system's files, draw.io's and its own code, and write only in
  Documents (the diagram and its kept versions) and its runtime folder; it may make no new TCP connection and bind
  no other port (Landlock ABI 4 and later);
- writes a save only through diagrams_app.save_by_hand, the application's own path: only the file it was started
  for, read back first as any draw.io file from elsewhere is (size, no DOCTYPE or entity, a drawing that can be
  read), the version before kept in Documents/.versions;
- ends when the engine ends (the window closed) or draw.io says exit (its Exit button), and records what
  happened (saves, errors) in its state file, which diagrams.read and diagrams.edit report.

The bridge page holds draw.io in a frame and speaks its embed protocol: init -> load (the xml), save -> POST save
-> status (saved) or dialog (refused: the person sees why; the change stays in the editor), exit -> POST event.
What goes wrong is shown to the person in the editor and written on stderr (Falken's diagrams-editor.err).
"""
import argparse
import ctypes
import fcntl
import html
import http.server
import json
import os
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
APP_ID = "falken-diagrams-editor"
DEFAULT_DRAWIO = "/usr/share/drawio"
READY_WAIT = 20.0          # seconds diagrams.edit waits for the editor to show the diagram (a request has 30)
FIRST_WORKSPACE = 3        # (1 is the assistant's, 2 the browser's)
MAX_BODY = (10 << 20) + 4096
LANGS = {"es": "es", "en": "en", "ca": "ca", "de": "de", "fr": "fr", "it": "it", "pt": "pt"}
MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8", ".json": "application/json", ".xml": "application/xml",
        ".txt": "text/plain; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png", ".gif": "image/gif",
        ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".ico": "image/x-icon", ".webp": "image/webp",
        ".woff": "font/woff", ".woff2": "font/woff2", ".ttf": "font/ttf", ".otf": "font/otf",
        ".wasm": "application/wasm", ".mp3": "audio/mpeg"}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
       "font-src 'self' data:; connect-src 'self' data: blob:; frame-src 'self'; worker-src 'self' blob:; "
       "media-src 'self' data: blob:; manifest-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'; "
       "frame-ancestors 'self'")
PARAMS = ("embed=1&proto=json&spin=1&saveAndExit=0&lockdown=1&stealth=1&pwa=0&plugins=0&gapi=0&od=0&db=0&gh=0&gl=0"
          "&tr=0&libraries=1")


def log(*words):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), "diagrams-editor:", *words, file=sys.stderr, flush=True)


# --- What the application asks -------------------------------------------------------------------

def drawio_dir():
    return os.environ.get("FALKEN_DRAWIO_DIR") or DEFAULT_DRAWIO


def engine():
    return os.environ.get("FALKEN_DIAGRAMS_ENGINE") or "cog"


def has_screen():
    """A Wayland display this session can open a window on: its socket is there (in a test session with no
    compositor, WAYLAND_DISPLAY may be set and nothing listens)."""
    name = os.environ.get("WAYLAND_DISPLAY")
    if not name:
        return False
    path = name if os.path.isabs(name) else os.path.join(os.environ.get("XDG_RUNTIME_DIR") or "", name)
    try:
        return stat.S_ISSOCK(os.stat(path).st_mode)
    except OSError:
        return False


def installed():
    """None when the editor can be opened, else why not (in words for the agent)."""
    root = drawio_dir()
    if not (os.path.isfile(os.path.join(root, "index.html")) and os.path.isfile(os.path.join(root, "js", "app.min.js"))):
        return "the draw.io editor is not installed on this system"
    if not shutil.which(engine()):
        return "this system has no browser engine to show the editor in"
    return None


def folder():
    """The helper's runtime folder (Falken's runtime folder/diagrams-editor, the user's alone)."""
    from falken import host
    path = os.path.join(host.runtime_dir(), "diagrams-editor")
    host.own_private_dir(path)
    return path


def state_path():
    return os.path.join(folder(), "editor.json")


def read_state():
    try:
        with open(state_path(), encoding="utf-8") as fh:
            st = json.load(fh)
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def write_state(st):
    path = state_path()
    tmp = f"{path}.{secrets.token_hex(4)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(st, fh)
    os.replace(tmp, path)


def is_open():
    """Whether a helper runs now: it holds the lock for as long as it lives (no stale number to be wrong about)."""
    try:
        fd = os.open(os.path.join(folder(), "editor.lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


def status(pid=None):
    """The last editor's state ({} when none, or another diagram's when pid is given), with "open" now."""
    try:
        st = read_state()
    except OSError:
        return {}
    if not st or (pid is not None and st.get("id") != pid):
        return {}
    st["open"] = is_open() and st.get("phase") in ("starting", "open")
    return st


def focus(st):
    if st.get("app_id") and shutil.which("swaymsg") and os.environ.get("SWAYSOCK"):
        sway('[app_id="^' + st["app_id"].replace(".", "\\.") + '$"]', "focus")


def start(pid, lib):
    """Starts the helper for the diagram pid and waits for the editor to show it. (state, None) or (None, why)."""
    st0 = read_state()
    err = None
    try:
        from falken import host
        err = host.error_pipe("diagrams-editor")
    except Exception:  # noqa: BLE001 (the editor opens without its log rather than not at all)
        err = None
    try:
        proc = subprocess.Popen([sys.executable, "-I", "-B", os.path.abspath(__file__), "--diagram", pid, "--lib", lib],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL if err is None else err, start_new_session=True, close_fds=True)
    except OSError as e:
        return None, f"the editor's helper did not start ({e})"
    finally:
        if err is not None:
            os.close(err)
    deadline = time.monotonic() + READY_WAIT
    while time.monotonic() < deadline:
        st = read_state()
        fresh = st.get("helper") == proc.pid and st != st0
        if fresh and st.get("phase") == "open":
            return st, None
        if fresh and st.get("phase") in ("failed", "closed"):
            return None, st.get("error") or "the editor closed at once"
        code = proc.poll()
        if code is not None:
            st = read_state()
            if st.get("helper") == proc.pid and st.get("phase") == "open":
                return st, None
            return None, (st.get("error") if st.get("helper") == proc.pid else None) or \
                f"the editor's helper stopped (exit status {code})"
        time.sleep(0.15)
    st = read_state()
    st["slow"] = True   # alive, but draw.io has not shown the diagram yet
    return st, None


# --- sway ------------------------------------------------------------------------------------------

def sway(*args):
    if not (os.environ.get("SWAYSOCK") and shutil.which("swaymsg")):
        return None
    try:
        p = subprocess.run(["swaymsg", *args], capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    return p.stdout if p.returncode == 0 else None


def workspaces():
    try:
        return json.loads(sway("-t", "get_workspaces") or "")
    except ValueError:
        return []


def to_free_workspace():
    """Goes to the first workspace without windows from 3 on, so the editor has a screen of its own (as `osyr app
    run` opens a program). (the workspace it was on, the one it went to), or (None, None) without sway."""
    ws = workspaces()
    if not ws:
        return None, None
    before = next((w.get("num") for w in ws if w.get("focused")), None)
    used = {w.get("num") for w in ws}
    n = next(i for i in range(FIRST_WORKSPACE, 100) if i not in used)
    return (before, n) if sway("workspace", "number", str(n)) is not None else (None, None)


# --- Landlock --------------------------------------------------------------------------------------

LL_CREATE, LL_ADD, LL_RESTRICT = 444, 445, 446
LL_VERSION = 1
FS_EXECUTE, FS_WRITE_FILE, FS_READ_FILE, FS_READ_DIR = 1, 2, 4, 8
FS_REMOVE_DIR, FS_REMOVE_FILE, FS_MAKE_CHAR, FS_MAKE_DIR, FS_MAKE_REG = 16, 32, 64, 128, 256
FS_MAKE_SOCK, FS_MAKE_FIFO, FS_MAKE_BLOCK, FS_MAKE_SYM, FS_REFER, FS_TRUNCATE, FS_IOCTL_DEV = \
    512, 1024, 2048, 4096, 8192, 16384, 32768
NET_BIND_TCP, NET_CONNECT_TCP = 1, 2


class _PathBeneath(ctypes.Structure):
    _pack_ = 1
    _layout_ = "ms"   # (packed: 12 bytes, as the kernel's __attribute__((packed)); the same with either layout)
    _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]


def confine(read_only, read_write):
    """Landlock: reading (and running) only under read_only and read_write, writing only under read_write, and with
    ABI 4 or later no TCP bind or connect at all (the listening socket is already bound). Returns the ABI used, or 0
    when the kernel has no Landlock (logged; the helper still listens on 127.0.0.1 only)."""
    libc = ctypes.CDLL(None, use_errno=True)
    syscall = libc.syscall
    syscall.restype = ctypes.c_long
    abi = syscall(LL_CREATE, None, ctypes.c_size_t(0), ctypes.c_uint32(LL_VERSION))
    if abi < 1:
        log("no Landlock in this kernel: the helper is not confined (it still listens on 127.0.0.1 only)")
        return 0
    fs = (FS_MAKE_SYM << 1) - 1
    if abi >= 2:
        fs |= FS_REFER
    if abi >= 3:
        fs |= FS_TRUNCATE
    if abi >= 5:
        fs |= FS_IOCTL_DEV
    net = NET_BIND_TCP | NET_CONNECT_TCP if abi >= 4 else 0
    attr = (ctypes.c_uint64 * 3)(fs, net, 0)
    size = 8 if abi < 4 else 16
    rfd = syscall(LL_CREATE, ctypes.byref(attr), ctypes.c_size_t(size), ctypes.c_uint32(0))
    if rfd < 0:
        raise OSError(ctypes.get_errno(), "landlock_create_ruleset")
    try:
        read = FS_EXECUTE | FS_READ_FILE | FS_READ_DIR
        write = fs
        for paths, access in ((read_only, read), (read_write, write)):
            for p in paths:
                try:
                    fd = os.open(p, os.O_PATH | os.O_CLOEXEC)
                except OSError:
                    continue
                try:
                    allowed = access if stat.S_ISDIR(os.fstat(fd).st_mode) else \
                        access & (FS_EXECUTE | FS_READ_FILE | FS_WRITE_FILE | FS_TRUNCATE | FS_IOCTL_DEV)
                    rule = _PathBeneath(allowed, fd)
                    if syscall(LL_ADD, ctypes.c_int(rfd), ctypes.c_int(1), ctypes.byref(rule), ctypes.c_uint32(0)):
                        raise OSError(ctypes.get_errno(), f"landlock_add_rule {p}")
                finally:
                    os.close(fd)
        if libc.prctl(38, 1, 0, 0, 0):   # PR_SET_NO_NEW_PRIVS
            raise OSError(ctypes.get_errno(), "PR_SET_NO_NEW_PRIVS")
        if syscall(LL_RESTRICT, ctypes.c_int(rfd), ctypes.c_uint32(0)):
            raise OSError(ctypes.get_errno(), "landlock_restrict_self")
    finally:
        os.close(rfd)
    return abi


# --- The bridge ----------------------------------------------------------------------------------

BRIDGE_JS = r"""'use strict';
// Falken Diagrams: the bridge between draw.io (embed=1, proto=json, in the frame) and the helper that serves it.
(function () {
  var frame = null, shown = false, title = document.documentElement.getAttribute('data-title') || '';
  function post(path, body, type) {
    return fetch(path, {method: 'POST', cache: 'no-store', credentials: 'same-origin',
                        headers: {'Content-Type': type || 'application/json'}, body: body});
  }
  function tell(event, extra) {
    var o = extra || {}; o.event = event;
    return post('event', JSON.stringify(o)).catch(function () {});
  }
  function show(text) {
    var m = document.getElementById('msg'); m.textContent = text; m.hidden = false;
  }
  function send(msg) { frame.contentWindow.postMessage(JSON.stringify(msg), location.origin); }
  function save(xml, exit) {
    if (typeof xml !== 'string') { return; }
    send({action: 'spinner', show: true, message: 'Saving'});
    post('save', xml, 'application/xml').then(function (r) {
      return r.json().catch(function () { return {ok: false, message: 'The helper answered ' + r.status + '.'}; });
    }).then(function (a) {
      send({action: 'spinner', show: false});
      if (a.ok) {
        send({action: 'status', message: a.message || 'Saved', modified: false});
        if (exit) { tell('exit', {modified: false}); }
      } else {
        send({action: 'dialog', title: 'Not saved', message: a.message || 'The diagram was not saved.',
              button: 'OK', modified: true});
      }
    }).catch(function (e) {
      send({action: 'spinner', show: false});
      send({action: 'dialog', title: 'Not saved', button: 'OK', modified: true,
            message: 'The diagram could not be saved: the editor\'s helper does not answer (' + e + '). ' +
                     'Your changes are still here: keep this window open and ask for help.'});
    });
  }
  window.addEventListener('message', function (e) {
    if (!frame || e.source !== frame.contentWindow || e.origin !== location.origin || typeof e.data !== 'string') {
      return;
    }
    var m;
    try { m = JSON.parse(e.data); } catch (x) { return; }
    if (!m || typeof m !== 'object') { return; }
    if (m.event === 'init') {
      fetch('diagram', {cache: 'no-store', credentials: 'same-origin'}).then(function (r) {
        if (!r.ok) { throw new Error('the helper answered ' + r.status); }
        return r.text();
      }).then(function (xml) {
        send({action: 'load', xml: xml, autosave: 0, title: title, modified: 'unsavedChanges'});
      }).catch(function (err) {
        show('The diagram could not be opened: ' + err + '. Close this window and ask again.');
        tell('error', {message: 'load: ' + err});
      });
    } else if (m.event === 'load') {
      if (!shown) { shown = true; tell('ready'); }
    } else if (m.event === 'save') {
      save(m.xml, !!m.exit);
    } else if (m.event === 'exit') {
      tell('exit', {modified: !!m.modified});
    }
  });
  window.addEventListener('DOMContentLoaded', function () {
    frame = document.getElementById('editor');
    frame.src = frame.getAttribute('data-src');
  });
})();
"""


def bridge_html(title, lang):
    t = html.escape(title, quote=True)
    src = html.escape(f"drawio/index.html?{PARAMS}&lang={lang}", quote=True)
    return (f'<!DOCTYPE html>\n<html lang="{lang}" data-title="{t}"><head><meta charset="utf-8">'
            f'<title>{t} - Diagrams editor</title>'
            '<style>html,body{margin:0;height:100%;overflow:hidden;background:#fff}'
            'iframe{border:0;width:100%;height:100%;display:block}'
            '#msg{position:fixed;top:0;left:0;right:0;padding:12px;background:#b00020;color:#fff;'
            'font:16px sans-serif;z-index:9}</style>'
            '<script src="bridge.js"></script></head><body><div id="msg" hidden></div>'
            f'<iframe id="editor" title="draw.io" data-src="{src}"></iframe></body></html>').encode("utf-8")


def person_lang():
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        v = (os.environ.get(var) or "").split(".")[0].replace("-", "_").lower()
        if v:
            if v.startswith("pt_br"):
                return "pt-br"
            return LANGS.get(v.split("_")[0], "en")
    return "en"


class Bridge(http.server.ThreadingHTTPServer):
    """The helper's web server: one diagram, one token, 127.0.0.1 only. save(bytes) -> {"ok", "code", "message"}
    writes (diagrams_app.save_by_hand); events land in self.events and on_event."""
    daemon_threads = True

    def __init__(self, pid, title, root, read, save, token=None, lang="en", on_event=None):
        super().__init__(("127.0.0.1", 0), Handler)
        self.pid, self.title, self.root, self.read, self.save_fn = pid, title, os.path.realpath(root), read, save
        self.token = token or secrets.token_urlsafe(32)
        self.lang, self.on_event = lang, on_event
        self.port = self.server_address[1]
        self.origin = f"http://127.0.0.1:{self.port}"
        self.saves, self.refused, self.events = 0, 0, []
        self.lock = threading.Lock()

    def url(self):
        return f"{self.origin}/{self.token}/"


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "falken-diagrams"
    sys_version = ""
    protocol_version = "HTTP/1.0"

    def log_message(self, fmt, *args):   # (every page load is no news; refusals and errors are logged apart)
        pass

    def send(self, code, body=b"", ctype="text/plain; charset=utf-8", cache="no-store"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", cache)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def refuse(self, why):
        s = self.server
        with s.lock:
            s.refused += 1
            n = s.refused
        if n <= 20:
            log(f"refused {self.command} ({why})")
        self.send(403, b"refused")

    def route(self):
        """The part of the path after /<token>/, or None (refused: answered here)."""
        s = self.server
        if self.headers.get("Host") != f"127.0.0.1:{s.port}":
            host = urllib.parse.urlsplit(self.path).hostname if "://" in self.path else self.headers.get("Host")
            self.refuse(f"another site: {str(host)[:80]}")
            return None
        path = self.path.split("?", 1)[0].split("#", 1)[0]
        parts = path.split("/", 2)
        if len(parts) < 3 or parts[0] != "" or not secrets.compare_digest(parts[1].encode(), s.token.encode()):
            self.refuse("no token")
            return None
        return parts[2]

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        rest = self.route()
        if rest is None:
            return
        s = self.server
        try:
            if rest == "":
                return self.send(200, bridge_html(s.title, s.lang), "text/html; charset=utf-8")
            if rest == "bridge.js":
                return self.send(200, BRIDGE_JS.encode("utf-8"), MIME[".js"])
            if rest == "diagram":
                return self.send(200, s.read(), "application/xml")
            if rest.startswith("drawio/"):
                return self.static(rest[len("drawio/"):])
            return self.send(404, b"not here")
        except Exception as e:  # noqa: BLE001 (told, with its frames in the log, never raised into the server)
            log(f"GET failed: {type(e).__name__}: {e}")
            traceback.print_exc(file=sys.stderr)
            return self.send(500, b"error")

    def static(self, rel):
        s = self.server
        rel = urllib.parse.unquote(rel)
        names = rel.split("/")
        if not rel or "\0" in rel or "\\" in rel or any(n in ("", ".", "..") or n.startswith(".") for n in names):
            return self.refuse("a path outside draw.io's files")
        p = os.path.realpath(os.path.join(s.root, *names))
        if not p.startswith(s.root + os.sep):
            return self.refuse("a link outside draw.io's files")
        try:
            fd = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            return self.send(404, b"not found")
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            return self.send(404, b"not found")
        with os.fdopen(fd, "rb") as fh:
            data = fh.read()
        return self.send(200, data, MIME.get(os.path.splitext(p)[1].lower(), "application/octet-stream"),
                         cache="private, max-age=3600")

    def body(self):
        try:
            n = int(self.headers.get("Content-Length") or -1)
        except ValueError:
            n = -1
        if n < 0:
            return None, (411, "no length")
        if n > MAX_BODY:
            return None, (413, "too big")
        return self.rfile.read(n), None

    def do_POST(self):
        rest = self.route()
        if rest is None:
            return
        s = self.server
        if self.headers.get("Origin") != s.origin:
            return self.refuse("a POST from another origin")
        data, err = self.body()
        if rest == "save":
            if err:
                msg = ("The diagram is too big to keep (10 MB at most). Nothing was written." if err[0] == 413
                       else "The editor sent no diagram. Nothing was written.")
                log(f"save refused: {err[1]}")
                return self.answer({"ok": False, "code": "TOO_BIG" if err[0] == 413 else "BAD_REQUEST",
                                    "message": msg}, err[0])
            try:
                a = s.save_fn(data)
            except Exception as e:  # noqa: BLE001
                log(f"save failed: {type(e).__name__}: {e}")
                traceback.print_exc(file=sys.stderr)
                a = {"ok": False, "code": "CANNOT_WRITE",
                     "message": f"The diagram could not be written ({type(e).__name__}). Nothing changed."}
            if a.get("ok"):
                with s.lock:
                    s.saves += 1
            else:
                log(f"save refused: {a.get('code')}: {a.get('message')}")
            return self.answer(a)
        if rest == "event":
            if err:
                return self.send(err[0], b"refused")
            try:
                ev = json.loads(data.decode("utf-8"))
                name = str(ev.get("event"))[:20]
            except (ValueError, UnicodeDecodeError, AttributeError):
                return self.send(400, b"not JSON")
            if name == "error":
                log("the editor page: " + str(ev.get("message"))[:300])
            s.events.append(name)
            if s.on_event:
                s.on_event(name, ev)
            return self.answer({"ok": True})
        return self.send(404, b"not here")

    def answer(self, obj, code=200):
        self.send(code, json.dumps(obj).encode("utf-8"), "application/json")


# --- The helper ------------------------------------------------------------------------------------

def run(pid, lib):
    sys.path.insert(0, lib)
    sys.path.insert(0, HERE)
    import diagrams_app as D
    from falken import host

    lock = os.open(os.path.join(folder(), "editor.lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("another editor is open")
        return 3
    st = {"id": pid, "helper": os.getpid(), "phase": "starting", "started": time.time(), "saves": 0}
    write_state(st)

    def fail(why):
        log(why)
        st.update(phase="failed", error=why, ended=time.time())
        write_state(st)
        return 1

    if not D.valid_id(pid) or not D.regular(D.path_of(pid)):
        return fail("the diagram is not a file of Documents")
    try:
        title = D.Opened({"id": pid, "path": D.path_of(pid)}).title or pid
    except Exception as e:  # noqa: BLE001
        return fail(f"the diagram cannot be read as a draw.io diagram ({e})")
    why = installed()
    if why:
        return fail(why)

    def read():
        return D.read_bytes(D.path_of(pid))

    def save(data):
        r = D.save_by_hand(pid, data)
        return {"ok": r.ok, "code": r.code, "message": r.say if r.ok else r.hint}

    done = threading.Event()

    def on_event(name, ev):
        if name == "ready" and st["phase"] == "starting":
            st["phase"] = "open"
            write_state(st)
        elif name == "exit":
            done.set()

    srv = Bridge(pid, title, drawio_dir(), read, save, lang=person_lang(), on_event=on_event)
    profile = os.path.join(folder(), "profile-" + secrets.token_hex(6))
    os.mkdir(profile, 0o700)
    for sub in ("data", "cache", "config"):
        os.mkdir(os.path.join(profile, sub), 0o700)
    env = dict(os.environ, XDG_DATA_HOME=os.path.join(profile, "data"), XDG_CACHE_HOME=os.path.join(profile, "cache"),
               XDG_CONFIG_HOME=os.path.join(profile, "config"))
    app_id = f"{APP_ID}.e{secrets.token_hex(4)}"
    before, ws = to_free_workspace()
    err = host.error_pipe("diagrams-engine")

    def child():
        ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0)   # PR_SET_PDEATHSIG: it goes when the helper goes

    try:
        proc = subprocess.Popen([shutil.which(engine()), f"--gapplication-app-id={app_id}",
                                 f"--proxy={srv.origin}/", "--ignore-host=127.0.0.1", srv.url()],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL if err is None else err, env=env, preexec_fn=child)
    except OSError as e:
        shutil.rmtree(profile, ignore_errors=True)
        return fail(f"the browser engine did not start ({e})")
    finally:
        if err is not None:
            os.close(err)
    st.update(app_id=app_id, engine=proc.pid, workspace=ws)
    write_state(st)
    time.localtime()   # (the time zone, read before the files are closed to this process)
    docs = os.path.realpath(D.documents_dir())
    stdlib = os.path.dirname(os.__file__)
    try:
        abi = confine([d for d in ("/usr", "/lib", "/lib64", "/etc/localtime", stdlib, sys.prefix,
                                   os.path.realpath(drawio_dir()), HERE, lib) if os.path.exists(d)],
                      [docs, folder()])
        st["landlock"] = abi
    except OSError as e:
        log(f"Landlock refused ({e}): the helper is not confined (it still listens on 127.0.0.1 only)")
        st["landlock"] = 0
    write_state(st)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    while proc.poll() is None and not done.is_set():
        done.wait(0.25)
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    srv.shutdown()
    if st["phase"] == "starting":
        st["error"] = f"the editor closed before it showed the diagram (engine exit status {proc.returncode})"
        log(st["error"])
    st.update(phase="closed", saves=srv.saves, ended=time.time())
    write_state(st)
    shutil.rmtree(profile, ignore_errors=True)
    if before is not None and ws is not None:
        now = next((w.get("num") for w in workspaces() if w.get("focused")), None)
        if now == ws:
            sway("workspace", "number", str(before))
    log(f"closed: {srv.saves} save(s), {srv.refused} request(s) refused")
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(description="the Diagrams editor's helper (started by diagrams.edit)")
    p.add_argument("--diagram", required=True)
    p.add_argument("--lib", required=True, help="the folder of the Falken library (falken/)")
    a = p.parse_args(argv)
    try:
        return run(a.diagram, a.lib)
    except Exception as e:  # noqa: BLE001 (logged with its frames; the state says failed)
        log(f"stopped: {type(e).__name__}: {e}")
        traceback.print_exc(file=sys.stderr)
        try:
            st = read_state()
            if st.get("helper") == os.getpid():
                st.update(phase="failed", error=f"the editor's helper stopped ({type(e).__name__})", ended=time.time())
                write_state(st)
        except Exception:  # noqa: BLE001
            pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
