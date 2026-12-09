"""Videos — the user's videos, for Falken.

The videos are the user's own files: ~/Videos ($VIDEOS_DIR), ~/Downloads ($VIDEOS_DOWNLOADS) and the sticks plugged
in ($VIDEOS_MEDIA, by default /run/media/<user>). Nothing here changes a file. No streaming, no downloads, no DRM:
only files on this computer.

The agent plays, the user dictates: "play the film from yesterday", "forward two minutes", "subtitles in English",
"stop". A video plays full screen in mpv (videos_player.py starts it and outlives the command); the application
talks to mpv through its IPC socket. The place where each video was left is remembered, and playing a video that
was left offers to continue from there.

Traces (videos.log) hold codes and seconds only, never a file's name.
"""
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import videos_common as common  # noqa: E402
from videos_common import fmt  # noqa: E402

from falken.app import App  # noqa: E402
from falken.result import fail, ok  # noqa: E402

app = App("videos", "0.1.0", title="Videos",
          instructions="videos.play takes the user's words (a name or date) and plays full screen; if it says where "
                       "the video was left, ask whether to continue and call again with resume. Orders to the "
                       "video playing go to videos.control.")

EXTENSIONS = {".mp4", ".mkv", ".webm", ".avi", ".mov", ".m4v", ".mpg", ".mpeg", ".ts", ".m2ts", ".wmv", ".flv",
              ".ogv", ".3gp"}
MAX_FILES = 20000
WALK_ENTRIES = 200000    # files and folders looked at, videos or not
WALK_SECONDS = 5.0       # the longest a walk may take
MAX_LIST = 30
MAX_VIEW = 300
MAX_QUEUE = 500
SEVERAL = 8              # candidates offered when a request fits more than one video
TITLE_SHOWN = 100
STEP = 10                # percent, for louder and quieter
STOP = {"the", "a", "an", "my", "of", "from", "some", "something", "movie", "movies", "film", "films", "video",
        "videos", "play", "put", "on", "watch", "me", "show", "i", "want", "to", "see", "that", "this", "one",
        "el", "la", "los", "las", "lo", "de", "del", "un", "una", "pelicula", "peliculas", "video", "pon", "ponme",
        "poner", "ver", "quiero", "mira", "ese", "esa", "este", "esta", "que", "mi", "mis", "y", "and", "en",
        "serie", "series", "le", "les", "du", "des", "der", "die", "das", "von", "et", "und", "al", "para", "por",
        "favor", "please", "porfa", "pone", "ponla", "ponlo", "reproduce", "reproducir", "play", "continue",
        "continua", "sigue", "siguiendo", "viendo"}
EPISODE = re.compile(r"\d+|s\d+e\d+|e\d+|\d+x\d+|cap|capitulo|ep|episode|episodio|temporada|season|parte|part")
MONTHS = {"enero": 1, "january": 1, "febrero": 2, "february": 2, "marzo": 3, "march": 3, "abril": 4, "april": 4,
          "mayo": 5, "may": 5, "junio": 6, "june": 6, "julio": 7, "july": 7, "agosto": 8, "august": 8,
          "septiembre": 9, "setiembre": 9, "september": 9, "octubre": 10, "october": 10, "noviembre": 11,
          "november": 11, "diciembre": 12, "december": 12}
LANGS = {"en": "English", "es": "Spanish", "fr": "French", "de": "German", "it": "Italian", "pt": "Portuguese",
         "ca": "Catalan", "ja": "Japanese", "zh": "Chinese", "ru": "Russian", "ko": "Korean", "ar": "Arabic",
         "nl": "Dutch", "gl": "Galician", "eu": "Basque"}
ALIASES = {"en": "eng english ingles inglesa", "es": "spa esp spanish espanol castellano", "fr": "fre fra french "
           "frances", "de": "ger deu german aleman", "it": "ita italian italiano", "pt": "por portuguese portugues",
           "ca": "cat catalan", "ja": "jpn japanese japones", "zh": "chi zho chinese chino", "ru": "rus russian ruso",
           "ko": "kor korean coreano", "ar": "ara arabic arabe", "nl": "nld dut dutch holandes neerlandes",
           "gl": "glg galician gallego", "eu": "eus baq basque euskera vasco"}


def plain(text):
    """For comparing: lower case, no accents, words only."""
    text = unicodedata.normalize("NFKD", str(text or "").casefold().replace("_", " ").replace(".", " "))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(str(int(w)) if w.isdigit() else w for w in re.findall(r"\w+", text))


def clean(text, limit=TITLE_SHOWN):
    out = "".join(" " if unicodedata.category(c) in ("Cc", "Zl", "Zp") else c for c in str(text or "")
                  if not (unicodedata.category(c) == "Cf" and c != "‍"))
    out = " ".join(out.split())
    return out if len(out) <= limit else out[:limit - 1].rstrip() + "…"


def short_id(path):
    return hashlib.sha256(path.encode("utf-8", "surrogateescape")).hexdigest()[:8]


# --- Where videos are ------------------------------------------------------------------

def home():
    return os.path.expanduser("~")


def roots():
    """(folder, label): ~/Videos, ~/Downloads and every stick plugged in."""
    out = [(os.environ.get("VIDEOS_DIR") or os.path.join(home(), "Videos"), "Videos"),
           (os.environ.get("VIDEOS_DOWNLOADS") or os.path.join(home(), "Downloads"), "Downloads")]
    user = os.environ.get("USER") or os.environ.get("LOGNAME") or ""
    media = os.environ.get("VIDEOS_MEDIA") or (os.path.join("/run/media", user) if user else "")
    if media and os.path.isdir(media) and not os.path.islink(media):
        for name in sorted(os.listdir(media)):
            p = os.path.join(media, name)
            if os.path.isdir(p) and not os.path.islink(p):
                out.append((p, "USB " + name))
    return out


def library():
    """Every video: {id, path, title, where, mtime, words, series}; links are not followed."""
    out, seen, end = [], 0, time.monotonic() + WALK_SECONDS
    for root, label in roots():
        if not os.path.isdir(root) or os.path.islink(root):
            continue
        for folder, dirs, files in os.walk(root):
            seen += len(files) + len(dirs)
            if seen > WALK_ENTRIES or time.monotonic() > end:
                return out
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not os.path.islink(os.path.join(folder, d)))
            for f in sorted(files):
                if f.startswith(".") or os.path.splitext(f)[1].lower() not in EXTENSIONS:
                    continue
                p = os.path.join(folder, f)
                try:
                    st = os.lstat(p)
                except OSError:
                    continue
                if not os.path.isfile(p) or os.path.islink(p):
                    continue
                name = os.path.splitext(f)[0]
                rel = os.path.relpath(folder, root)
                words = plain(name + " " + (rel if rel != "." else ""))
                out.append({"id": short_id(p), "path": p, "title": clean(name.replace("_", " ")),
                            "where": label if rel == "." else f"{label}/{clean(rel, 40)}", "mtime": int(st.st_mtime),
                            "words": words, "series": (os.path.dirname(p), series_key(name))})
                if len(out) >= MAX_FILES:
                    return out
    return out


def series_key(name):
    return " ".join(w for w in plain(name).split() if not EPISODE.fullmatch(w))


def entry(v, n=None, pos=None):
    out = {"id": v["id"], "title": v["title"], "where": v["where"]}
    if n is not None:
        out = {"n": n, **out}
    left = common.left_at(v["path"], pos)
    if left:
        out["left_at"] = fmt(left)
    return out


# --- Finding: names and dates ----------------------------------------------------------

def day_start(t):
    lt = time.localtime(t)
    return int(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1)))


def date_range(words, now=None):
    """('yesterday', 'last week', 'August'...) read out of the words: (start, end, the words left) or None."""
    now = now or time.time()
    today = day_start(now)
    day = 86400
    ph = " ".join(words)
    rules = [(r"\banteayer\b|\bantes de ayer\b|\bthe day before yesterday\b", (today - 2 * day, today - day)),
             (r"\bayer\b|\byesterday\b", (today - day, today)),
             (r"\bhoy\b|\btoday\b", (today, today + day)),
             (r"\bsemana pasada\b|\blast week\b", (today - (time.localtime(now).tm_wday + 7) * day,
                                                   today - time.localtime(now).tm_wday * day)),
             (r"\besta semana\b|\bthis week\b", (today - time.localtime(now).tm_wday * day, today + day)),
             (r"\bmes pasado\b|\blast month\b", None),
             (r"\beste mes\b|\bthis month\b", None)]
    for rx, rng in rules:
        m = re.search(rx, ph)
        if not m:
            continue
        if rng is None:
            lt = time.localtime(now)
            y, mo = lt.tm_year, lt.tm_mon - (1 if "pasado" in m.group(0) or "last" in m.group(0) else 0)
            if mo < 1:
                y, mo = y - 1, 12
            ny, nmo = (y + 1, 1) if mo == 12 else (y, mo + 1)
            rng = (int(time.mktime((y, mo, 1, 0, 0, 0, 0, 0, -1))), int(time.mktime((ny, nmo, 1, 0, 0, 0, 0, 0, -1))))
        return rng[0], rng[1], (ph[:m.start()] + " " + ph[m.end():]).split()
    for i, w in enumerate(words):
        if w in MONTHS:
            lt = time.localtime(now)
            mo = MONTHS[w]
            y = lt.tm_year if mo <= lt.tm_mon else lt.tm_year - 1
            rest = words[:i] + words[i + 1:]
            if i + 1 < len(words) and re.fullmatch(r"20\d\d", words[i + 1]):   # "agosto 2024"
                y, rest = int(words[i + 1]), words[:i] + words[i + 2:]
            ny, nmo = (y + 1, 1) if mo == 12 else (y, mo + 1)
            return (int(time.mktime((y, mo, 1, 0, 0, 0, 0, 0, -1))), int(time.mktime((ny, nmo, 1, 0, 0, 0, 0, 0, -1))),
                    rest)
    return None


def parse(text):
    """(name words, date range or None) of what the user said."""
    words = plain(text).split()
    rng = date_range(words)
    if rng:
        words = rng[2]
    stop = {plain(s) for s in STOP}
    named = [w for w in words if w not in stop]
    return named, (rng[0], rng[1]) if rng else None


def matching(videos, text):
    """The videos every word fits (title or folder) and that date; failing that, those most words fit."""
    words, rng = parse(text)
    ids = {v["id"]: v for v in videos}
    if text.strip().lower() in ids:   # an id as it was given, before the words are normalised (digits)
        return [ids[text.strip().lower()]]
    pool = [v for v in videos if not rng or rng[0] <= v["mtime"] < rng[1]]
    if not words:
        return sorted(pool, key=lambda v: -v["mtime"]) if rng else []
    scored = []
    for v in pool:
        have = set(v["words"].split())
        hits = sum(1 for w in words if w in have or any(h.startswith(w) for h in have if len(w) >= 3))
        if hits:
            scored.append((hits, v))
    if not scored:
        return []
    best = max(h for h, _ in scored)
    if best < len(words) and best * 2 < len(words):
        return []
    return [v for h, v in scored if h == best]


def in_order(videos):
    return sorted(videos, key=lambda v: (plain(v["where"]), v["series"][1], plain(v["title"])))


# --- The player ------------------------------------------------------------------------

def status():
    """What the player says, if it is alive: {"pid", "queue", "sock"} or None."""
    try:
        st = common.read_json("status.json")
        pid = int(st["pid"])
        os.kill(pid, 0)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            if b"videos_player" not in fh.read():
                return None
    except OSError:
        pass
    return st


def ipc():
    st = status()
    if not st:
        raise common.IpcError("not playing")
    return common.Ipc(st["sock"])


def have_player():
    prefix = json.loads(os.environ["VIDEOS_MPV"]) if os.environ.get("VIDEOS_MPV") else ["mpv"]
    return bool(prefix) and bool(shutil.which(prefix[0]) or os.path.isfile(prefix[0]))


def wayland_env():
    """What mpv needs to find the screen when it is started by a systemd user unit."""
    env = {k: os.environ[k] for k in ("WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "DISPLAY", "SWAYSOCK", "XDG_SESSION_TYPE")
           if os.environ.get(k)}
    run = env.get("XDG_RUNTIME_DIR") or ""
    if "WAYLAND_DISPLAY" not in env and run and os.path.isdir(run):
        socks = sorted(f for f in os.listdir(run) if re.fullmatch(r"wayland-\d+", f))
        if socks:
            env["WAYLAND_DISPLAY"] = socks[0]
    return env


def stop_player(wait=4.0):
    """Closes the player: mpv is asked to quit; if the player is still there after a wait it is sent SIGTERM, and
    after another wait SIGKILL (it and the mpv of its own session)."""
    st = status()
    if not st:
        return
    try:
        c = common.Ipc(st["sock"])
        try:
            c.command("quit")
        finally:
            c.close()
    except (common.IpcError, KeyError, TypeError):
        pass
    for sig, seconds in ((None, wait), (signal.SIGTERM, 3.0), (signal.SIGKILL, 2.0)):
        if sig is not None and status():
            try:
                if sig == signal.SIGKILL:
                    os.killpg(int(st["pid"]), sig)   # the player started its own session: mpv is in it
                else:
                    os.kill(int(st["pid"]), sig)
            except OSError:
                pass
        end = time.time() + seconds
        while status() and time.time() < end:
            time.sleep(0.05)
        if not status():
            break
    if status():   # a player that will not die is not this one's any more
        for path in (os.path.join(common.state_dir(), "status.json"), st.get("sock") or ""):
            try:
                os.remove(path)
            except OSError:
                pass


START_WAIT = 20.0      # a slow laptop (AMD A8) took 9.3 s for systemd-run + Python + mpv; the wait ends when it answers
LAST_START = {"ms": 0}  # how long the last start took until mpv answered (for the trace: a number, never a name)


def start_player(queue, start=0):
    """Plays these videos full screen; what was playing stops. True once mpv answers (up to START_WAIT seconds:
    it returns as soon as the player is alive, and the time it took goes to the trace)."""
    stop_player()
    t0 = time.monotonic()   # (after the old player is stopped: only the new one's start is timed)
    state = common.state_dir()
    try:
        os.remove(os.path.join(state, "final.json"))
    except OSError:
        pass
    common.write_json("queue.json", {"paths": [v["path"] for v in queue], "start": int(start), "at": time.time()})
    player = os.path.join(os.path.dirname(os.path.abspath(__file__)), "videos_player.py")
    passed = {k: v for k, v in os.environ.items() if k.startswith("VIDEOS_") or k in ("FALKEN_STATE", "XDG_STATE_HOME")}
    passed["VIDEOS_STATE"] = state
    passed.update(wayland_env())
    argv = [sys.executable, player]
    started = False
    if shutil.which("systemd-run") and os.environ.get("VIDEOS_NO_SYSTEMD") != "1":
        r = subprocess.run(["systemd-run", "--user", "--quiet", "--collect", "--unit",
                            f"falken-videos-{os.urandom(3).hex()}"] + [f"--setenv={k}={v}" for k, v in passed.items()]
                           + argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=20)
        started = r.returncode == 0
    if not started:
        subprocess.Popen(argv, env=dict(os.environ, **passed), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    alive = wait_alive()
    LAST_START["ms"] = int((time.monotonic() - t0) * 1000)
    return alive


def wait_alive(seconds=None):
    end = time.time() + (START_WAIT if seconds is None else seconds)
    while time.time() < end:
        st = status()
        if st:
            try:
                c = common.Ipc(st["sock"])
                c.close()
                return True
            except common.IpcError:
                pass
        time.sleep(0.05)
    return False


def volume(step=None, level=None):
    """The computer's volume, changed by a step or set to a level (as the volume keys do); its value, or None."""
    if os.environ.get("VIDEOS_VOLUME_CMD") == "none":
        return None
    if level is not None:
        argvs = [["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", f"{level / 100:.2f}"],
                 ["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{level}%"]]
    else:
        argvs = [["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", f"{abs(step)}%{'+' if step > 0 else '-'}"],
                 ["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{'+' if step > 0 else '-'}{abs(step)}%"]]
    for argv in argvs:
        if shutil.which(argv[0]):
            if subprocess.run(argv, capture_output=True, timeout=10).returncode == 0:
                if argv[0] == "wpctl":
                    subprocess.run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"], capture_output=True, timeout=10)
                    out = subprocess.run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], capture_output=True,
                                         text=True, timeout=10).stdout
                    m = re.search(r"([\d.]+)", out)
                    return round(float(m.group(1)) * 100) if m else None
                return level
    return None


def title_of(path):
    return clean(os.path.splitext(os.path.basename(path))[0].replace("_", " "))


def now_playing():
    """What mpv is showing: {"path", "title", "pos", "queue", "t", "d", "paused", "tracks"} or None."""
    st = status()
    if not st:
        return None
    try:
        c = common.Ipc(st["sock"])
    except common.IpcError:
        return None
    try:
        queue = st.get("queue", [])
        pos = c.get("playlist-pos")
        if not isinstance(pos, int) or not 0 <= pos < len(queue):
            return None
        tracks = c.get("track-list") or []
        return {"path": queue[pos], "title": title_of(queue[pos]), "pos": pos, "queue": queue,
                "t": float(c.get("time-pos") or 0), "d": float(c.get("duration") or 0), "paused": bool(c.get("pause")),
                "tracks": [x for x in tracks if isinstance(x, dict)],
                "sub_on": c.get("sub-visibility") is not False and c.get("sid") not in (False, "no", None)}
    finally:
        c.close()


def language_of(code_or_text):
    """The canonical language a code or a name stands for (spa, español, Spanish -> es), or None."""
    for w in plain(code_or_text).split():
        for k, names in ALIASES.items():
            if w == k or w in names.split():
                return k
    return None


def language_name(tr):
    k = language_of(tr.get("lang") or "") or language_of(tr.get("title") or "")
    return LANGS.get(k) or clean(tr.get("lang") or tr.get("title") or "unknown", 30)


def languages(tracks, kind):
    out = []
    for tr in tracks:
        if tr.get("type") == kind:
            name = language_name(tr)
            if name not in out:
                out.append(name)
    return out


# --- Traces ----------------------------------------------------------------------------

def traced(event):
    """Every call leaves a line: its code and seconds, the action and the numbers (never a name)."""
    def wrap(fn):
        def run(*args, **kw):
            t0 = time.monotonic()
            try:
                r = fn(*args, **kw)
            except Exception as e:
                common.trace(event, "CRASH", time.monotonic() - t0, action=kw.get("action"), error=type(e).__name__)
                raise
            info = {}
            if isinstance(r.data, dict):
                info = r.data.pop("_trace", {}) or {}
            common.trace(event, r.code, time.monotonic() - t0, action=kw.get("action"), **info)
            return r
        run.__name__ = fn.__name__
        run.__doc__ = fn.__doc__
        return run
    return wrap


# --- Capabilities ----------------------------------------------------------------------

WHAT = {"type": "string", "title": "what",
        "description": "the user's own words: a name ('Casablanca'), 'the film from yesterday', 'the series', or an id "
                       "from videos.find"}
NEXT = ("To play: videos.play with their words or an id. While it plays: videos.control (pause, forward, back, "
        "go to a minute, volume, next, subtitles, language, stop).")


@app.capability(
    risk="read", idempotent=True, name="find",
    description="look in the user's videos without playing them: which videos they have by name or date (the film "
                "from yesterday), and what they left half watched",
    params={"words": {"type": "string", "title": "words", "description": "part of a name, or a date in words; "
                                                                          "nothing for what there is"}})
@traced("find")
def find(words=None):
    videos = library()
    pos = common.positions()
    if not videos:
        folders = ", ".join(label for _, label in roots()[:2])
        return ok({"videos": [], "total": 0}, say=f"There are no videos yet: they go in {folders} (or on a USB stick).",
                  hint="Tell the user where to put their videos.", )
    if not (words and str(words).strip()):
        newest = sorted(videos, key=lambda v: -v["mtime"])
        left = [v for v in newest if common.left_at(v["path"], pos)]
        data = {"total": len(videos), "videos": [entry(v, i, pos) for i, v in enumerate(newest[:10], 1)],
                "half_watched": [entry(v, None, pos) for v in left[:5]]}
        return ok(data, say=f"{len(videos)} videos" + (f", {len(left)} left half watched" if left else "") + ".",
                  hint=NEXT)
    found = matching(videos, words)
    if not found:
        return ok({"videos": [], "total": 0}, say=f"Nothing found for '{clean(words, 60)}'.",
                  hint="Try other words, or videos.find with no words to see what there is.")
    found = in_order(found) if len(found) > 1 and not parse(words)[1] else found
    data = {"videos": [entry(v, i, pos) for i, v in enumerate(found[:MAX_LIST], 1)], "total": len(found)}
    hint = NEXT + (f" There are {len(found)}: the first {MAX_LIST} are here." if len(found) > MAX_LIST else "")
    return ok(data, say=f"{len(found)} videos fit.", hint=hint)


@app.capability(
    risk="modify", name="play",
    description="play a video full screen: the one the user names, or 'the film from yesterday'. It finds and plays in "
                "one step; what was playing stops. If the video was left half watched it says where and asks "
                "whether to continue: ask the user, then call again with resume",
    params={"what": WHAT,
            "resume": {"type": "boolean", "description": "true to continue where it was left, false to start from the "
                                                         "beginning; only after the user answered"}})
@traced("play")
def play(what=None, resume=None):
    videos = library()
    pos = common.positions()
    text = str(what or "").strip()
    if not videos:
        return fail("NO_VIDEOS", "There are no videos yet: they go in the Videos or Downloads folder (or on a USB "
                                 "stick).")
    if not common_words(text):
        # nothing said: what was left half watched, newest first
        left = sorted((v for v in videos if common.left_at(v["path"], pos)),
                      key=lambda v: -pos.get(v["path"], {}).get("at", 0))
        if not left:
            newest = sorted(videos, key=lambda v: -v["mtime"])[:SEVERAL]
            return fail("NEED_NAME", "Ask the user which video: these are the newest.",
                        {"videos": [entry(v, i, pos) for i, v in enumerate(newest, 1)]})
        found = left[:1]
    else:
        found = matching(videos, text)
    if not found:
        return fail("NOT_FOUND", f"No video fits '{clean(text, 60)}': tell the user, and offer what there is "
                    "(videos.find with no words).", {"what": clean(text, 60)})
    keys = {v["series"] for v in found}
    if len(found) > 1 and len(keys) > 1:
        shown = sorted(found, key=lambda v: -v["mtime"])[:SEVERAL]
        return fail("SEVERAL", f"{len(found)} videos fit: ask the user which one, then videos.play with its id.",
                    {"videos": [entry(v, i, pos) for i, v in enumerate(shown, 1)], "total": len(found)})
    queue = in_order(found) if len(found) > 1 else found
    if len(found) == 1:   # the other episodes of its folder come after it, so that "next" has an answer
        v = found[0]
        same = [x for x in videos if x["series"] == v["series"] and x["path"] != v["path"] and x["series"][1]]
        queue = [v] + [x for x in in_order(same) if plain(x["title"]) > plain(v["title"])]
    queue = queue[:MAX_QUEUE]
    first = queue[0]
    left = common.left_at(first["path"], pos)
    if left and resume is None:
        return ok({"asks": "resume", "id": first["id"], "left_at": fmt(left), "_trace": {"secs": left}},
                  say=f"{first['title']}: you left it at {fmt(left)}. Continue from there or start from the "
                      "beginning?",
                  hint="Ask the user; then videos.play again with this id and resume true (continue) or false "
                       "(from the beginning). Nothing is playing yet.")
    if not have_player():
        return fail("NO_PLAYER", "There is no video player on this computer: tell the user.")
    start = left if (left and resume) else 0
    if left and resume is False:
        common.remember(first["path"], 0, 0)   # from the beginning: the old place is not kept
    if not start_player(queue, start):
        common.trace("play", "NO_PLAYER", 0, start_ms=LAST_START["ms"])
        return fail("NO_PLAYER", "The video could not be started: tell the user; nothing is playing (is a screen "
                                 "connected?).")
    say = f"Playing {first['title']}" + (f" from {fmt(start)}" if start else "") + (
        f" (1 of {len(queue)})" if len(queue) > 1 else "") + "."
    return ok({"playing": entry(first, None, pos), "videos": len(queue), "_trace": {"n": len(queue), "secs": start,
                                                                  "start_ms": LAST_START["ms"]}}, say=say,
              hint="It is playing now, full screen: say only what is playing, in a few words. To pause, skip or "
                   "change anything: videos.control.")


def common_words(text):
    words, rng = parse(text)
    return words or (["date"] if rng else [])


def number(seconds, minutes):
    if seconds is None and minutes is None:
        return None
    return float(seconds or 0) + 60 * float(minutes or 0)


@app.capability(
    risk="modify", name="control",
    description="change the video that is playing: pause, resume, forward or back some seconds or minutes, go to a "
                "minute, louder, quieter, volume to a level, next or previous video, subtitles on or off, choose the "
                "subtitle or the audio language, or stop",
    params={"action": {"type": "string", "enum": ["pause", "resume", "forward", "back", "goto", "louder", "quieter",
                                                  "volume", "next", "previous", "subtitles_on", "subtitles_off",
                                                  "subtitles", "audio", "stop"],
                       "description": "what to do; subtitles and audio choose a language"},
            "seconds": {"type": "number", "description": "for forward, back and goto: seconds (goto: the place in "
                                                         "seconds from the start)"},
            "minutes": {"type": "number", "description": "for forward, back and goto: minutes (half an hour is 30; "
                                                         "an hour and a half is 90)"},
            "level": {"type": "number", "description": "for volume: 0 to 100"},
            "language": {"type": "string", "description": "for subtitles and audio: the language the user said "
                                                          "(English, español, French)"}},
    required=["action"])
@traced("control")
def control(action, seconds=None, minutes=None, level=None, language=None):
    if action in ("louder", "quieter", "volume"):
        if action == "volume":
            if level is None or not 0 <= float(level) <= 100:
                return fail("BAD_ARGS", "volume needs a level from 0 to 100.")
            got = volume(level=int(level))
        else:
            got = volume(step=STEP if action == "louder" else -STEP)
        return ok({"volume": got}, say=("Louder" if action == "louder" else "Quieter" if action == "quieter"
                                        else "Volume set") + (f": volume {got}%." if got is not None else "."))
    now = now_playing()
    if not now:
        return fail("NOT_PLAYING", "No video is playing. If they meant music: music.control. To play a video: "
                                   "videos.play.")
    t, d = now["t"], now["d"]
    try:
        c = common.Ipc(status()["sock"])
    except (common.IpcError, TypeError):
        return fail("NOT_PLAYING", "No video is playing. If they meant music: music.control. To play a video: "
                                   "videos.play.")
    try:
        if action == "stop":
            left = int(t)
            try:
                common.write_json("final.json", {"path": now["path"], "t": t, "d": d})
            except OSError:
                pass
            c.close()
            stop_player()
            return ok({"stopped": True, "left_at": fmt(left)},
                      say="Stopped." + (f" It was left at {fmt(left)}; playing it again offers to continue."
                                        if left >= common.MIN_LEFT and not common.finished(left, d) else ""))
        if action in ("pause", "resume"):
            if now["paused"] == (action == "pause"):
                return ok({"paused": now["paused"]}, say="It is already " + ("paused." if now["paused"] else "playing."))
            c.command("set_property", "pause", action == "pause")
            return ok({"paused": action == "pause"}, say="Paused." if action == "pause" else "Playing again.")
        if action in ("forward", "back", "goto"):
            n = number(seconds, minutes)
            if n is None or (action != "goto" and n <= 0) or n < 0:
                return fail("BAD_ARGS", f"{action} needs how many seconds or minutes.")
            if action == "goto":
                target = n
            else:
                target = t + n if action == "forward" else max(0.0, t - n)
            if d and target >= d - 1:
                return fail("PAST_END", f"The video is {fmt(d)} long: it cannot go to {fmt(target)}.",
                            {"length": fmt(d)})
            c.command("seek", target, "absolute")
            return ok({"at": fmt(target), "_trace": {"secs": int(n)}}, say=f"Now at {fmt(target)}"
                      + (f" of {fmt(d)}." if d else "."))
        if action in ("next", "previous"):
            pos, n = now["pos"], len(now["queue"])
            if action == "next" and pos + 1 >= n:
                return fail("LAST_VIDEO", "This is the last video of the list: tell the user; to play another, "
                                          "videos.play.")
            if action == "previous" and pos == 0:
                return fail("FIRST_VIDEO", "This is the first video of the list.")
            c.command("playlist-next" if action == "next" else "playlist-prev", "force")
            want = pos + (1 if action == "next" else -1)
            end = time.time() + 4
            while time.time() < end and c.get("playlist-pos") != want:
                time.sleep(0.05)
            return ok({"playing": {"title": title_of(now["queue"][want])}},
                      say=("Next: " if action == "next" else "Back to: ") + title_of(now["queue"][want]) + ".")
        if action in ("subtitles_on", "subtitles_off", "subtitles"):
            subs = [x for x in now["tracks"] if x.get("type") == "sub"]
            if action == "subtitles_off":
                c.command("set_property", "sub-visibility", False)
                return ok({"subtitles": "off"}, say="Subtitles off.")
            if not subs:
                return fail("NO_SUBTITLES", "This video has no subtitles.")
            if action == "subtitles" and language:
                tr = pick(subs, language)
                if not tr:
                    return fail("NO_TRACK", f"No subtitles in '{clean(language, 30)}': there are "
                                f"{', '.join(languages(now['tracks'], 'sub'))}.",
                                {"subtitles": languages(now["tracks"], "sub")})
            else:
                tr = next((x for x in subs if x.get("selected")), subs[0])
            c.command("set_property", "sid", tr["id"])
            c.command("set_property", "sub-visibility", True)
            return ok({"subtitles": language_name(tr)}, say=f"Subtitles on: {language_name(tr)}.")
        if action == "audio":
            audios = [x for x in now["tracks"] if x.get("type") == "audio"]
            if not language or not str(language).strip():
                return fail("BAD_ARGS", "audio needs the language.", {"audio": languages(now["tracks"], "audio")})
            tr = pick(audios, language)
            if not tr:
                return fail("NO_TRACK", f"No audio in '{clean(language, 30)}': there are "
                            f"{', '.join(languages(now['tracks'], 'audio')) or 'no other'}.",
                            {"audio": languages(now["tracks"], "audio")})
            c.command("set_property", "aid", tr["id"])
            return ok({"audio": language_name(tr)}, say=f"Audio in {language_name(tr)}.")
    except common.IpcError:
        return fail("NOT_PLAYING", "The player did not answer: tell the user; if it stopped, videos.play starts it again.")
    finally:
        c.close()
    return fail("BAD_ARGS", "Unknown action.")


def pick(tracks, language):
    want = language_of(language) or plain(language)
    for tr in tracks:
        if language_of(tr.get("lang") or "") == want or language_of(tr.get("title") or "") == want:
            return tr
        if not language_of(language) and want and want in plain(tr.get("title") or "").split():
            return tr
    return None


@app.capability(
    risk="read", idempotent=True, name="playing",
    description="what video is playing now, where it is, and which subtitle and audio languages it has: for what is "
                "this, how long is left, in what languages",
    params={})
@traced("playing")
def playing():
    now = now_playing()
    if not now:
        return ok({"playing": None}, say="No video is playing.")
    subs, audios = languages(now["tracks"], "sub"), languages(now["tracks"], "audio")
    data = {"playing": {"title": now["title"]}, "at": fmt(now["t"]), "length": fmt(now["d"]) if now["d"] else None,
            "paused": now["paused"], "n": now["pos"] + 1, "of": len(now["queue"]), "subtitles": subs, "audio": audios,
            "subtitles_on": now["sub_on"]}
    say = ("Paused: " if now["paused"] else "Playing: ") + now["title"] + f", at {fmt(now['t'])}" + (
        f" of {fmt(now['d'])}" if now["d"] else "") + "."
    return ok(data, say=say)


@app.capability(
    risk="read", idempotent=True, view=True, name="show",
    description="put the list of videos on the user's screen when they ask to see it: what there is, what matches "
                "their words, or what is playing and what comes next",
    params={"what": {**WHAT, "description": "part of a name or a date in words; without it, what is playing, or all "
                                            "the videos"}})
@traced("show")
def show(what=None):
    text = str(what or "").strip()
    pos = common.positions()
    if not text:
        now = now_playing()
        if now:
            items = [{"ref": str(i), "text": title_of(p)} for i, p in enumerate(now["queue"][:MAX_VIEW], 1)]
            line = ("Paused: " if now["paused"] else "Playing: ") + now["title"] + f" · {fmt(now['t'])}"
            return ok({"playing": {"title": now["title"]}}, say="What is playing is on the screen.",
                      view={"kind": "list", "title": "Videos", "status": line, "items": items})
    videos = library()
    found = matching(videos, text) if text else sorted(videos, key=lambda v: -v["mtime"])
    found = found[:MAX_VIEW]
    items = []
    for i, v in enumerate(found, 1):
        left = common.left_at(v["path"], pos)
        items.append({"ref": str(i), "text": v["title"], "detail": v["where"] + (f" · left at {fmt(left)}" if left else ""),
                      "choose": {"call": "play", "args": {"what": v["id"]}}})
    data = {"videos": [entry(v, i, pos) for i, v in enumerate(found[:MAX_LIST], 1)], "total": len(found)}
    return ok(data, say=f"{len(found)} videos are on the screen.",
              hint="They are on the user's screen now, with these numbers: to play one, videos.play with its id. " + NEXT,
              view={"kind": "list", "title": clean(text, 60) or "Videos", "status": f"{len(found)} videos" if found
                    else "nothing", "items": items})


if __name__ == "__main__":
    app.run()
    sys.exit(0)
