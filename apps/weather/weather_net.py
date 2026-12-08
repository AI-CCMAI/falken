"""What Weather and Maps share: one JSON answer fetched with News' limits, the state folder, the clock of the
tests, the system's locale, and the trace.

Fetching (get_json) is news_net.fetch: http and https only, the server's name looked up once and every address a
public one, at most 4 redirects, never https to http, 2 MB, a time limit; with a User-Agent of OSYR's own ("OSYR/1":
Nominatim's policy asks for one that names the application, and nothing about the person). In tests and the
benchmark NEWS_TEST_SERVER sends every request to a small server on 127.0.0.1: no network.

The trace (trace): one line per step in weather.log or maps.log in Falken's state folder: fixed step names, counts,
seconds, an error's class, a status. Never a place, an address, a coordinate or a word the person said.
"""
import fcntl
import json
import os
import re
import secrets
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "news"))

import news_net as nn  # noqa: E402

USER_AGENT = "OSYR/1"
ACCEPT = "application/json"
TIMEOUT = 8.0
STEPS = {"geocode", "forecast", "now", "home", "morning", "line", "search", "show", "route", "open", "rate",
         "cache", "fetch", "forget"}
EVENTS = {"start", "ok", "fail", "slow", "skip", "notice", "crash"}
EXTRA = {"cached", "status", "code", "mode", "results", "waited", "days"}
WORD = re.compile(r"[a-z0-9_-]{1,24}")
CODE = re.compile(r"[A-Z][A-Z0-9_]{0,31}")
RUN = {"name": "call"}
_lock = threading.Lock()


class ServiceError(Exception):
    """A failure with a code for the answer and a hint in words; never an address or a place in either."""

    def __init__(self, code, hint=""):
        super().__init__(code)
        self.code = code
        self.hint = hint


def now():
    v = os.environ.get("NEWS_NOW")  # (tests: a fixed clock, seconds since the epoch)
    return float(v) if v else time.time()


def state_dir(app):
    return os.path.join(nn.falken_state(), app)


def read_json(path, default):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        with os.fdopen(fd, encoding="utf-8") as fh:
            v = json.load(fh)
        return v if isinstance(v, type(default)) else default
    except (OSError, ValueError):
        return default


def write_json(path, value):
    nn.real_dir(os.path.dirname(path))
    tmp = f"{path}.{secrets.token_hex(4)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(value, fh, ensure_ascii=False)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def locale():
    """(language, region) as News reads them (NEWS_LOCALE for tests, LC_ALL, LC_MESSAGES, LANG, then the time zone,
    /etc/localtime included)."""
    return nn.locale()


def left(deadline):
    """Seconds until a monotonic deadline (None: no deadline), or ServiceError TIMEOUT when it has passed."""
    if deadline is None:
        return None
    r = deadline - time.monotonic()
    if r <= 0.05:
        raise ServiceError("TIMEOUT", "The service took too long to answer.")
    return r


def get_json(url, deadline=None):
    """The JSON a service answers, or ServiceError: TIMEOUT, NO_NETWORK, SERVICE_ERROR (an HTTP status, in
    .status), RATE_LIMITED (429), BAD_ANSWER, TOO_BIG. The whole request, the name look-up included (which has no
    limit of its own), is given up at the deadline: it runs in a daemon thread that is left behind."""
    box = {}
    wait = left(deadline)
    wait = TIMEOUT + 1 if wait is None else min(wait, TIMEOUT + 1)

    def work():
        try:
            box["got"] = nn.fetch(url, deadline, timeout=TIMEOUT, user_agent=USER_AGENT, accept=ACCEPT)
        except BaseException as e:  # (said below, in the caller's thread)
            box["err"] = e
    t = threading.Thread(target=work, daemon=True)
    t.start()
    t.join(wait)
    if t.is_alive():
        raise ServiceError("TIMEOUT", "The service took too long to answer.")
    if "err" in box:
        e = box["err"]
        if not isinstance(e, nn.NewsError):
            raise e
        status = getattr(e, "status", 0)
        if e.code == "SITE_ERROR" and status == 429:
            code, hint = "RATE_LIMITED", "The free service says there were too many requests; try again in a minute."
        elif e.code == "SITE_ERROR":
            code, hint = "SERVICE_ERROR", f"The service answered with an error ({status})."
        elif e.code == "TIMEOUT":
            code, hint = "TIMEOUT", "The service took too long to answer."
        elif e.code == "TOO_BIG":
            code, hint = "TOO_BIG", "The service sent more than is read."
        else:
            code, hint = "NO_NETWORK", "The service could not be reached: is there a network?"
        err = ServiceError(code, hint)
        err.status = status
        raise err
    try:
        v = json.loads(box["got"]["data"].decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise ServiceError("BAD_ANSWER", "The service sent something that is not what it should be.") from None
    if not isinstance(v, (dict, list)):
        raise ServiceError("BAD_ANSWER", "The service sent something that is not what it should be.")
    return v


def rate_wait(path, gap, clock=time.time, sleep=time.sleep, deadline=None):
    """Waits until `gap` seconds have passed since the last request any process made (the time kept in `path`, under a
    lock), then records now. Returns the seconds waited. Nominatim's policy: at most one request a second. The lock
    and the wait both end at the deadline (ServiceError TIMEOUT)."""
    nn.real_dir(os.path.dirname(path))
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                left(deadline)
                time.sleep(0.05)
        try:
            last = float(os.read(fd, 64).decode() or 0)
        except ValueError:
            last = 0.0
        wait = max(0.0, last + gap - clock())
        if wait > 0:
            if deadline is not None and time.monotonic() + wait >= deadline:
                raise ServiceError("TIMEOUT", "The service took too long to answer.")
            sleep(min(wait, gap))
        os.lseek(fd, 0, os.SEEK_SET)
        os.ftruncate(fd, 0)
        os.write(fd, repr(clock()).encode())
        return wait
    finally:
        os.close(fd)


def trace(log, event, step=None, seconds=None, n=None, error=None, **extra):
    """One line in <log>.log: fixed words, numbers and an error's class; anything else is left out. A write that
    fails is skipped (a trace never costs the application its work)."""
    entry = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "pid": os.getpid(),
             "run": RUN["name"] if WORD.fullmatch(str(RUN["name"])) else "?", "event": event if event in EVENTS else "?"}
    if step:
        entry["step"] = step if step in STEPS else "?"
    if seconds is not None:
        entry["s"] = round(float(seconds), 2)
    if n is not None:
        entry["n"] = int(n)
    if error is not None:
        if isinstance(error, str) and nn.ERROR_CLASS.fullmatch(error):
            entry["error"] = error
        else:
            entry["error"] = getattr(error, "code", None) or (type(error).__name__ if nn.ERROR_CLASS.fullmatch(
                type(error).__name__) else "?")
    for k, v in extra.items():
        if k not in EXTRA:
            continue
        if k == "code":
            if isinstance(v, str) and CODE.fullmatch(v):
                entry[k] = v
        elif isinstance(v, (bool, int)):
            entry[k] = v
        elif isinstance(v, float):
            entry[k] = round(v, 2)
        elif isinstance(v, str) and WORD.fullmatch(v):
            entry[k] = v
    path = os.path.join(nn.falken_state(), log + ".log")
    with _lock:
        try:
            nn.real_dir(os.path.dirname(path))
            nn.append_rotating(path, (json.dumps(entry) + "\n").encode())
        except OSError:
            pass
