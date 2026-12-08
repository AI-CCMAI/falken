"""The browser's link: the one place where the pages' web extensions and the Browser application meet.

The application starts it (once, in the background) with the first tab, and it ends by itself when no tab is left.
It listens on two sockets:

- $XDG_RUNTIME_DIR/falken/browser-link/link.sock, the only thing in that folder. cog gives the folder to the web
  process's sandbox read-only (--sandbox-ro-path): a page's process can connect to this socket and nothing else of
  the user's runtime folder is there. Each page's extension connects, says which of its process's pages it is
  ({"page": N}) and then answers the requests it is sent, one JSON line for each. Who it is comes from the kernel,
  not from what it says: the process (SO_PEERCRED) is bound to the tab whose cog started it (its parents, up to that
  cog's process). A page's process can only ever speak for its own pages, in its own tab; it cannot reach another
  page, plant a socket or change the list of tabs.
- $XDG_RUNTIME_DIR/falken/browser/control.sock, in the application's private folder (tabs.json is there too), which
  the sandbox never sees. Only this user's programs are answered:
      {"op": "pages", "tab": "t1"}                          the pages of that tab ("<pid>.<page>")
      {"op": "ask", "page": "...", "req": {...}, "timeout": 5}  one request to a page, and its answer
      {"op": "exposed", "origins": [...]}  whether a tab shows a page of a site the vault filled (Link.exposed)
      {"op": "forget"}                      forgets the filled sites (after the vault's list was emptied)

A password the operating system's vault filled (an "autofill" request it sent here) is kept by the link while it
lives, and every copy of it, whole or in pieces of 4 characters or more, is replaced by "[hidden]" in every answer
of every page (hide_all): a page's own script may copy it into a text field, a hidden field or its text. That
catches plain copies only: a page of the filled site can still write the password encoded (reversed, spaced,
base64) for the agent to read. So the operating system marks every result of the browser after any fill (OSYR:
the agent's core, from the vault's list of fills), and "exposed" tells the vault whether a page of a filled site
may be on the screen (nothing then takes a picture of the screen for the agent). The filled sites are read again
from the vault's list (vault_filled_path) when the link starts, so a restart does not forget them; "forget"
empties the link's own list (the person's `osyr passwords forget-fills`).

Run as a program: python3 browser_link.py
"""
import json
import os
import socket
import stat
import sys
import threading
import time
import urllib.parse

LINE_MAX = 4 << 20   # bytes of one line
IDLE_END = 15        # seconds with no tab and no page before it ends
HELLO_WAIT = 5       # seconds a page has to say which page it is
DEPTH = 8            # parents walked up from a page's process to its tab's cog
LOG_MAX = 64 * 1024  # bytes of browser-link.log (then .old)
EVENTS = {"start", "end", "page_linked", "page_refused", "ask_failed"}
EXPOSED_WAIT = 1.5   # seconds for each page's hello when the vault asks whether a filled site is on show
SECRETS_KEPT = 20    # passwords the vault filled, hidden in every answer while the link lives
HIDDEN_MARK = "[hidden]"
PIECE = 4            # a copy of this many characters of a filled password, or more, is hidden too


def hide_in(text, secrets):
    """text with every copy of a filled password, whole or any piece of PIECE characters or more, in any case,
    replaced by HIDDEN_MARK. A page's own script can copy a password the vault filled into a text field, a hidden
    one or its text (a "show password" eye, a mirror): none of it may reach the agent."""
    if not secrets or not text:
        return text
    low = text.casefold()
    if len(low) != len(text):  # (a character whose case folding changes the length: whole matches only)
        low = text
    spans = []
    for s in secrets:
        sl = s.casefold() if len(s.casefold()) == len(s) else s
        size = min(len(sl), PIECE)
        for i in range(len(sl) - size + 1):
            piece = sl[i:i + size]
            at = low.find(piece)
            while at >= 0:
                spans.append((at, at + size))
                at = low.find(piece, at + 1)
    if not spans:
        return text
    spans.sort()
    out, last, start, end = [], 0, None, None
    for a, b in spans:
        if start is None:
            start, end = a, b
        elif a <= end:
            end = max(end, b)
        else:
            out += [text[last:start], HIDDEN_MARK]
            last, start, end = end, a, b
    out += [text[last:start], HIDDEN_MARK, text[end:]]
    return "".join(out)


def vault_filled_path():
    """The vault's list of the sites it filled in this session (OSYR: osyr passwords; one JSON string a line), or
    FALKEN_VAULT_FILLED."""
    return os.environ.get("FALKEN_VAULT_FILLED") or os.path.join(runtime_base(), "osyr", "passwords", "filled")


def vault_filled():
    """The origins in the vault's list (only a file of this user's)."""
    out = set()
    try:
        fd = os.open(vault_filled_path(), os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return out
    with os.fdopen(fd, encoding="utf-8") as fh:
        if os.fstat(fh.fileno()).st_uid != os.getuid():
            return out
        for line in fh:
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if isinstance(o, str) and o:
                out.add(o)
    return out


def page_origin(answer):
    """The origin of the page that answered (the reader says location.origin; from its url otherwise)."""
    if not isinstance(answer, dict):
        return ""
    o = answer.get("origin")
    if isinstance(o, str) and o and o != "null":
        return o
    try:
        u = urllib.parse.urlsplit(str(answer.get("url") or ""))
        if u.scheme in ("http", "https") and u.hostname:
            port = u.port
            default = {"http": 80, "https": 443}[u.scheme]
            return f"{u.scheme}://{u.hostname}" + (f":{port}" if port and port != default else "")
    except ValueError:
        pass
    return ""


def hide_all(value, secrets):
    """hide_in over every string of an answer (keys too), however deep."""
    if not secrets:
        return value
    if isinstance(value, str):
        return hide_in(value, secrets)
    if isinstance(value, list):
        return [hide_all(v, secrets) for v in value]
    if isinstance(value, dict):
        return {hide_in(k, secrets) if isinstance(k, str) else k: hide_all(v, secrets) for k, v in value.items()}
    return value


def runtime_base():
    base = os.environ.get("XDG_RUNTIME_DIR")
    if not base:
        raise SystemExit("no XDG_RUNTIME_DIR")
    return base


def browser_dir():
    return os.path.join(runtime_base(), "falken", "browser")


def link_dir():
    return os.path.join(runtime_base(), "falken", "browser-link")


def private(d, make=True):
    """A real folder of this user's that nobody else can enter (made if missing); False if it is not."""
    if make:
        try:
            os.mkdir(d, 0o700)
        except FileExistsError:
            pass
    try:
        st = os.lstat(d)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not stat.S_IMODE(st.st_mode) & 0o077


def log_path():
    return os.path.join(os.environ.get("FALKEN_STATE") or os.path.join(
        os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "falken"), "browser-link.log")


def note(event, why=None):
    """One line in Falken's state folder (browser-link.log) for what happens on the link: it started or ended, a
    page linked, a page was refused, a request to a page failed. Fixed words only, never an address, a title or what
    a page answered: a problem report counts them. Never fails the link."""
    if event not in EVENTS:
        return
    try:
        path = log_path()
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        try:
            if os.lstat(path).st_size > LOG_MAX:
                os.replace(path, path + ".old")
        except FileNotFoundError:
            pass
        entry = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event}
        if why:
            entry["why"] = why
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a") as fh:
            fh.write(json.dumps(entry) + "\n")
    except Exception:
        pass


def proc_stat(pid):
    """(parent, start time) of a process, or None when it is not there."""
    try:
        with open(f"/proc/{int(pid)}/stat") as fh:
            rest = fh.read().rsplit(")", 1)[1].split()
        return int(rest[1]), int(rest[19])
    except (OSError, ValueError, IndexError, TypeError):
        return None


def peer(sock):
    import struct
    pid, uid, _ = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
    return pid, uid


def tabs():
    """{cog pid: tab} of the tabs the application started (its list, in its private folder), still running."""
    try:
        with open(os.path.join(browser_dir(), "tabs.json"), encoding="utf-8") as fh:
            st = json.load(fh)
    except (OSError, ValueError):
        return {}
    out = {}
    for t in st.get("tabs") or [] if isinstance(st, dict) else []:
        if not isinstance(t, dict) or not isinstance(t.get("pid"), int) or not isinstance(t.get("id"), str):
            continue
        ps = proc_stat(t["pid"])
        if ps is None or (t.get("start") is not None and ps[1] != t.get("start")):
            continue  # ended, or its number now belongs to another program
        out[t["pid"]] = t["id"]
    return out


class Page:
    def __init__(self, conn, pid, start, number):
        self.conn, self.pid, self.start, self.number = conn, pid, start, number
        self.key = f"{pid}.{number}"
        self.lock = threading.Lock()
        self.buf = b""

    def alive(self):
        ps = proc_stat(self.pid)
        return ps is not None and ps[1] == self.start

    def tab(self, cogs):
        """The tab whose cog this page's process descends from (itself or a parent), or None."""
        if not self.alive():
            return None
        pid = self.pid
        for _ in range(DEPTH):
            if pid in cogs:
                return cogs[pid]
            ps = proc_stat(pid)
            if ps is None or ps[0] <= 1:
                return None
            pid = ps[0]
        return None

    def ask(self, req, timeout):
        with self.lock:
            self.conn.settimeout(max(0.1, min(float(timeout or 5), 30)))
            self.conn.sendall(json.dumps(req, ensure_ascii=False).encode("utf-8") + b"\n")
            while b"\n" not in self.buf:
                chunk = self.conn.recv(65536)
                if not chunk:
                    raise OSError("the page closed its link")
                self.buf += chunk
                if len(self.buf) > LINE_MAX:
                    raise OSError("too long an answer")
            line, self.buf = self.buf.split(b"\n", 1)
            return json.loads(line.decode("utf-8"))

    def close(self):
        try:
            self.conn.close()
        except OSError:
            pass


class Link:
    def __init__(self):
        self.pages = {}
        self.lock = threading.Lock()
        self.last_busy = time.monotonic()
        self.secrets = []  # the passwords the vault filled (only the vault's autofill gives them)
        self.filled = vault_filled()  # the origins the vault filled into: its list at start, and every fill since

    # --- The pages' side ---
    def page_came(self, conn):
        why = "not_user"
        try:
            pid, uid = peer(conn)
            ps = proc_stat(pid)
            if uid != os.getuid() or ps is None:
                raise OSError("not this user's program")
            why = "no_hello"
            conn.settimeout(HELLO_WAIT)
            buf = b""
            while b"\n" not in buf:
                chunk = conn.recv(256)
                if not chunk or len(buf) > 256:
                    raise OSError("no hello")
                buf += chunk
            line, rest = buf.split(b"\n", 1)
            why = "bad_hello"
            said = json.loads(line.decode("utf-8"))
            number = said.get("page") if isinstance(said, dict) else None
            if isinstance(number, bool) or not isinstance(number, int) or not 0 <= number < 1 << 63:
                raise OSError("no page number")
        except (OSError, ValueError, UnicodeDecodeError):
            note("page_refused", why)
            conn.close()
            return
        note("page_linked")
        page = Page(conn, pid, ps[1], number)
        page.buf = rest
        with self.lock:
            old = self.pages.pop(page.key, None)  # (the same page of the same process, linked again)
            self.pages[page.key] = page
        if old:
            old.close()

    # --- The application's side ---
    def answer(self, req):
        op = req.get("op") if isinstance(req, dict) else None
        if op == "pages":
            cogs = tabs()
            with self.lock:
                pages = list(self.pages.values())
            out = []
            for p in pages:
                if not p.alive():
                    self.drop(p)
                elif p.tab(cogs) == req.get("tab"):
                    out.append(p.key)
            return {"ok": True, "pages": sorted(out)}
        if op == "forget":
            with self.lock:
                self.filled = set()
            return {"ok": True}
        if op == "exposed":
            got = req.get("origins")
            return self.exposed(got if isinstance(got, list) else [])
        if op == "ask":
            with self.lock:
                p = self.pages.get(str(req.get("page")))
            if p is None:
                note("ask_failed", "gone")
                return {"ok": False, "error": "No such file or directory: the page is gone"}
            inner = req.get("req") if isinstance(req.get("req"), dict) else {}
            if inner.get("op") == "autofill":
                # Kept before the page gets it, whatever happens next: a page that never answers (or answers
                # late) has the password all the same
                self.keep(inner.get("password"), inner.get("origin"))
            try:
                answer = p.ask(inner, req.get("timeout"))
                with self.lock:
                    secrets = list(self.secrets)
                return {"ok": True, "answer": hide_all(answer, secrets)}
            except (OSError, ValueError, UnicodeDecodeError) as e:
                note("ask_failed", "timeout" if isinstance(e, socket.timeout) else "closed" if isinstance(e, OSError)
                     else "bad_answer")
                self.drop(p)  # (out of step, or gone: it links again by itself)
                return {"ok": False, "error": f"Connection refused: {e}"}
        return {"ok": False, "error": "unknown request"}

    def keep(self, password, origin):
        with self.lock:
            if isinstance(password, str) and password and password not in self.secrets:
                self.secrets = (self.secrets + [password])[-SECRETS_KEPT:]
            if isinstance(origin, str) and origin:
                self.filled.add(origin)

    def exposed(self, origins):
        """Whether a page of a site the vault filled may be on the screen: some tab shows (or may show) a page
        whose origin is one the vault filled into (the link's own list, and the ones the vault gives). The DOM
        cannot prove a password is not drawn (a canvas, an image, a frame), so the whole site counts, until the
        tab leaves it or closes. Fails closed: a tab with no linked page shown, or a page that does not answer,
        counts as showing it."""
        with self.lock:
            origins = set(self.filled) | {o for o in origins if isinstance(o, str) and o}
            pages = list(self.pages.values())
        if not origins:
            return {"ok": True, "exposed": False}
        cogs = tabs()
        shown = {tab: 0 for tab in cogs.values()}
        for p in pages:
            tab = p.tab(cogs) if p.alive() else None
            if tab is None:
                continue
            try:
                h = p.ask({"op": "hello"}, EXPOSED_WAIT)
            except (OSError, ValueError, UnicodeDecodeError):
                self.drop(p)
                return {"ok": True, "exposed": True, "why": "no_answer"}
            if not isinstance(h, dict) or not h.get("ok"):
                return {"ok": True, "exposed": True, "why": "no_answer"}
            if h.get("hidden") is True:
                continue   # (a page left for the back-forward cache: not drawn; checked again when it comes back)
            shown[tab] += 1
            o = page_origin(h)
            if not o or o in origins:
                return {"ok": True, "exposed": True, "why": "site"}
        if any(n == 0 for n in shown.values()):
            return {"ok": True, "exposed": True, "why": "no_page"}
        return {"ok": True, "exposed": False}

    def drop(self, p):
        with self.lock:
            if self.pages.get(p.key) is p:
                del self.pages[p.key]
        p.close()

    def control(self, conn):
        with conn:
            try:
                _, uid = peer(conn)
                if uid != os.getuid():
                    return
                f = conn.makefile("rwb")
                for line in f:
                    if len(line) > LINE_MAX:
                        return
                    self.last_busy = time.monotonic()
                    try:
                        out = self.answer(json.loads(line.decode("utf-8")))
                    except (ValueError, UnicodeDecodeError):
                        out = {"ok": False, "error": "bad request"}
                    f.write(json.dumps(out, ensure_ascii=False).encode("utf-8") + b"\n")
                    f.flush()
            except OSError:
                pass


def listen(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old = os.umask(0o077)
    try:
        s.bind(path)
    finally:
        os.umask(old)
    s.listen(64)
    return s


def accepting(sock, fn):
    def loop():
        while True:
            try:
                c, _ = sock.accept()
            except OSError:
                return
            threading.Thread(target=fn, args=(c,), daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()


def no_core():
    """The link keeps the passwords the vault filled (to hide them): no core file is written if it crashes. (It
    stays dumpable, so that the vault can check by /proc/PID/exe that it is the link; the user's other programs
    still cannot read its memory, as Yama allows that only to its parents.)"""
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    except (ImportError, ValueError, OSError):
        pass


def main():
    import fcntl
    no_core()
    base = os.path.join(runtime_base(), "falken")
    if not (private(base) and private(browser_dir()) and private(link_dir())):
        raise SystemExit("the browser's runtime folders are not private")
    lock = open(os.path.join(browser_dir(), "link.lock"), "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return 0  # another link already runs
    # Only the link's socket is in the folder the pages see
    for f in os.listdir(link_dir()):
        if f != "link.sock":
            p = os.path.join(link_dir(), f)
            try:
                os.unlink(p)
            except IsADirectoryError:
                pass
    link = Link()
    pages_sock = listen(os.path.join(link_dir(), "link.sock"))
    control_path = os.path.join(browser_dir(), "control.sock")
    control_sock = listen(control_path)
    mine = os.stat(control_path).st_ino
    with open(os.path.join(browser_dir(), "link.pid.tmp"), "w") as fh:
        fh.write(str(os.getpid()))
    os.replace(os.path.join(browser_dir(), "link.pid.tmp"), os.path.join(browser_dir(), "link.pid"))
    accepting(pages_sock, link.page_came)
    accepting(control_sock, link.control)
    note("start")
    while True:
        time.sleep(1)
        try:
            if os.stat(control_path).st_ino != mine:
                note("end", "replaced")
                return 0  # another link took its place
        except OSError:
            note("end", "gone")
            return 0  # the folder went (logged out, or a test ended)
        if tabs() or link.pages:
            link.last_busy = time.monotonic()
        elif time.monotonic() - link.last_busy > IDLE_END:
            for p in list(link.pages.values()):
                p.close()
            for path in (control_path, os.path.join(link_dir(), "link.sock")):
                try:
                    os.unlink(path)
                except OSError:
                    pass
            note("end", "idle")
            return 0


if __name__ == "__main__":
    sys.exit(main())
