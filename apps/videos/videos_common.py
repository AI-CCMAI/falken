"""What Videos' application and its player share: the state folder, the remembered places, and the trace.

Nothing here knows a file's name except positions.json (the user's own state, never sent anywhere): the trace
(videos.log in Falken's state folder) holds fixed words and numbers, never a name, a folder or a title.
"""
import json
import os
import re
import secrets
import stat
import time

TRACE_MAX = 256 * 1024
TRACE_EVENTS = {"find", "play", "control", "playing", "show", "started", "ended"}
TRACE_ACTIONS = {"pause", "resume", "forward", "back", "goto", "louder", "quieter", "volume", "next", "previous",
                 "subtitles_on", "subtitles_off", "subtitles", "audio", "stop"}
TRACE_CODE = re.compile(r"[A-Z][A-Z0-9_]{0,39}")
MIN_LEFT = 30            # seconds: before this a video is not "left", it was only started
END_MARGIN = 30          # seconds from the end (or 5 %): after this it was watched to the end
MAX_POSITIONS = 500


def falken_state():
    return os.environ.get("FALKEN_STATE") or os.path.join(
        os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state"), "falken")


def state_dir():
    base = os.environ.get("VIDEOS_STATE") or os.path.join(falken_state(), "videos")
    return real_dir(base, private=True)


def real_dir(path, private=False):
    """Makes the folder if it is not there; refuses a link or a file in its place."""
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        os.makedirs(path, mode=0o700 if private else 0o777, exist_ok=True)
        mode = os.lstat(path).st_mode
    if not stat.S_ISDIR(mode):
        raise OSError(f"{os.path.basename(path)} is not a folder of its own")
    return path


def read_json(name, base=None):
    fd = os.open(os.path.join(base or state_dir(), name), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise OSError("not a regular file")
        return json.loads(fh.read().decode("utf-8"))


def write_json(name, value, base=None):
    path = os.path.join(base or state_dir(), name)
    tmp = f"{path}.{secrets.token_hex(6)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(json.dumps(value, ensure_ascii=False).encode("utf-8"))
    os.replace(tmp, path)


def fmt(seconds):
    s = max(0, int(seconds))
    h, m = divmod(s // 60, 60)
    return f"{h}:{m:02d}:{s % 60:02d}" if h else f"{m}:{s % 60:02d}"


# --- Where each video was left ---------------------------------------------------------

def finished(t, d):
    return bool(d) and (t >= d - END_MARGIN or t >= d * 0.95)


def positions():
    try:
        p = read_json("positions.json")
        return p if isinstance(p, dict) else {}
    except (OSError, ValueError):
        return {}


def remember(path, t, d):
    """Where this video was left; nothing when it was only started or watched to the end."""
    p = positions()
    if t < MIN_LEFT or finished(t, d):
        p.pop(path, None)
    else:
        p[path] = {"t": int(t), "d": int(d or 0), "at": int(time.time())}
    if len(p) > MAX_POSITIONS:
        for old in sorted(p, key=lambda k: p[k].get("at", 0))[:len(p) - MAX_POSITIONS]:
            del p[old]
    try:
        write_json("positions.json", p)
    except OSError:
        pass


def left_at(path, known=None):
    """Where it was left; `known` is positions() read once by a caller that asks about many."""
    e = (positions() if known is None else known).get(path)
    if isinstance(e, dict) and isinstance(e.get("t"), int) and e["t"] >= MIN_LEFT and not finished(e["t"], e.get("d", 0)):
        return e["t"]
    return None


# --- The trace -------------------------------------------------------------------------

def trace(event, code, seconds, **extra):
    """One line in videos.log: fixed words and numbers only (never a name). A write that fails is skipped."""
    entry = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event if event in TRACE_EVENTS else "?",
             "code": code if isinstance(code, str) and TRACE_CODE.fullmatch(code) else "?",
             "s": round(float(seconds), 2)}
    for k, v in extra.items():
        if k in ("n", "secs", "rc", "at", "start_ms") and isinstance(v, int) and not isinstance(v, bool):
            entry[k] = v
        elif k == "action" and v in TRACE_ACTIONS:
            entry[k] = v
        elif k == "hw" and v in ("yes", "no"):
            entry[k] = v
        elif k == "error" and isinstance(v, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]{0,60}", v):
            entry[k] = v
    path = os.path.join(falken_state(), "videos.log")
    try:
        real_dir(falken_state(), private=True)
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                     0o600)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                return
            if st.st_size > TRACE_MAX:
                os.replace(path, path + ".old")
            os.write(fd, (json.dumps(entry) + "\n").encode())
        finally:
            os.close(fd)
    except OSError:
        pass


# --- mpv's socket ----------------------------------------------------------------------

class IpcError(Exception):
    pass


class Ipc:
    """mpv's JSON IPC over its Unix socket: one command, its answer (events in between are skipped)."""

    def __init__(self, path, timeout=2.0):
        import socket
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(timeout)
        self.n = 0
        self.buf = b""
        try:
            self.sock.connect(path)
        except OSError as e:
            self.sock.close()
            raise IpcError(str(e))

    def command(self, *args):
        self.n += 1
        rid = self.n
        try:
            self.sock.sendall(json.dumps({"command": list(args), "request_id": rid}).encode() + b"\n")
            while True:
                while b"\n" not in self.buf:
                    chunk = self.sock.recv(65536)
                    if not chunk:
                        raise IpcError("closed")
                    self.buf += chunk
                line, self.buf = self.buf.split(b"\n", 1)
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if isinstance(msg, dict) and msg.get("request_id") == rid:
                    if msg.get("error") != "success":
                        raise IpcError(str(msg.get("error")))
                    return msg.get("data")
        except OSError as e:
            raise IpcError(str(e))

    def get(self, name, default=None):
        try:
            return self.command("get_property", name)
        except IpcError:
            return default

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass
