"""Music — the user's songs, for Falken.

The songs are the user's own files: ~/Music (or $MUSIC_DIR) and the sticks plugged in ($MUSIC_MEDIA, by default
/run/media/<user>). Nothing here changes a song. Who sings and which album come from the file's own tags (ID3,
FLAC and Ogg comments), or from its folders (Artist/Album/03 Title.mp3) when it has none. A playlist is a standard
.m3u8 file in ~/Music/Playlists: any music program reads it (principle 2).

The agent plays, the user dictates: "play something by Serrat", "next", "louder", "what is playing?", "make a
playlist for running with these". Playing goes on after the command ends: a small player of its own
(music_player.py) plays the list one song after another and takes the orders this application leaves it.

Nothing is lost: a change to a playlist keeps it as it was in ~/Music/Playlists/.versions, and each answer says how
to undo it. Deleting a playlist is asked to the user first (the host does that).
"""
import hashlib
import json
import os
import random
import re
import secrets
import shutil
import signal
import stat
import struct
import subprocess
import sys
import time
import unicodedata

from falken.app import App
from falken.result import fail, ok

app = App("music", "0.1.0", title="Music",
          instructions="To play something, give music.play the user's own words (an artist, a song, an album, a "
                       "playlist, or nothing for a bit of everything): it finds and plays in one step. Orders to "
                       "the music already playing (pause, next, louder, stop) go to music.control.")

EXTENSIONS = {".mp3", ".flac", ".ogg", ".oga", ".opus", ".m4a", ".aac", ".wav", ".wv"}
MAX_FILES = 50000        # songs looked at
MAX_LIST = 30            # songs in one answer
MAX_VIEW = 300           # lines in the window
MAX_QUEUE = 2000         # songs in what is playing
TITLE_SHOWN = 80         # characters of a title, an artist or an album the agent is given
TAG_BYTES = 256 * 1024   # of a file read for its tags
MAX_VERSIONS = 200
STEP = 10                # percent, for louder and quieter
STOP = {"the", "a", "an", "my", "of", "by", "from", "some", "something", "song", "songs", "music", "play", "me",
        "el", "la", "los", "las", "de", "del", "un", "una", "algo", "alguna", "canción", "cancion", "canciones",
        "música", "musica", "pon", "ponme", "mi", "mis", "le", "les", "du", "des", "quelque", "chose", "der", "die",
        "das", "von", "etwas", "lied", "lieder", "musik", "y", "and", "et", "und"}
ANYTHING = {"", "anything", "everything", "all", "random", "whatever", "lo que sea", "cualquier cosa", "todo",
            "algo", "de todo", "un poco de todo", "n importe quoi", "tout", "irgendwas", "alles"}


# --- Where things are ------------------------------------------------------------------

def music_dir():
    return os.environ.get("MUSIC_DIR") or os.path.join(os.path.expanduser("~"), "Music")


def playlists_dir():
    return os.path.join(music_dir(), "Playlists")


def versions_dir():
    return os.path.join(playlists_dir(), ".versions")


def media_dir():
    user = os.environ.get("USER") or os.environ.get("LOGNAME") or ""
    return os.environ.get("MUSIC_MEDIA") or (os.path.join("/run/media", user) if user else "")


def state_dir():
    base = os.environ.get("MUSIC_STATE") or os.path.join(
        os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state"), "falken",
        "music")
    return real_dir(base, private=True)


def cache_path():
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(real_dir(os.path.join(base, "falken"), private=True), "music-index.json")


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


def read_file(path, binary=False):
    """A regular file, opened without following a link."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise OSError("not a regular file")
        data = fh.read()
    return data if binary else data.decode("utf-8")


def write_file(path, data):
    """Through a new file nothing could have planted, then put in its place."""
    tmp = f"{path}.{secrets.token_hex(6)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o666)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data if isinstance(data, bytes) else data.encode("utf-8"))
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def clean(text, limit=TITLE_SHOWN):
    """What a tag or a file name says, as the agent is given it: no control or invisible characters, cut."""
    out = "".join(" " if unicodedata.category(c) in ("Cc", "Zl", "Zp") else c for c in str(text or "")
                  if not (unicodedata.category(c) == "Cf" and c != "‍"))
    out = " ".join(out.split())
    return out if len(out) <= limit else out[:limit - 1].rstrip() + "…"


def plain(text):
    """For comparing: lower case, no accents, words only."""
    text = unicodedata.normalize("NFKD", str(text or "").casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(re.findall(r"\w+", text))


def short_id(path):
    return hashlib.sha256(path.encode("utf-8", "surrogateescape")).hexdigest()[:6]


# --- Tags ------------------------------------------------------------------------------

def _text_frame(body):
    if not body:
        return ""
    enc, raw = body[0], body[1:]
    try:
        if enc == 0:
            text = raw.decode("latin-1")
        elif enc == 1:
            text = raw.decode("utf-16")
        elif enc == 2:
            text = raw.decode("utf-16-be")
        else:
            text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return ""
    return text.replace("\x00", "/").strip("/ ")


def _syncsafe(b):
    return (b[0] << 21) | (b[1] << 14) | (b[2] << 7) | b[3]


def id3_tags(data):
    """ID3v2.2, 2.3 and 2.4 at the start of an MP3: title, artist, album, track."""
    if len(data) < 10 or data[:3] != b"ID3":
        return {}
    version, flags, size = data[3], data[5], _syncsafe(data[6:10])
    end = min(len(data), 10 + size)
    pos = 10
    if flags & 0x40 and version >= 3:  # an extended header
        ext = _syncsafe(data[10:14]) if version == 4 else struct.unpack(">I", data[10:14])[0] + 4
        pos += ext
    names = ({"TT2": "title", "TP1": "artist", "TP2": "album_artist", "TAL": "album", "TRK": "track"}
             if version == 2 else
             {"TIT2": "title", "TPE1": "artist", "TPE2": "album_artist", "TALB": "album", "TRCK": "track"})
    out = {}
    while pos < end:
        if version == 2:
            if pos + 6 > end:
                break
            fid, fsize, head = data[pos:pos + 3].decode("latin-1"), int.from_bytes(data[pos + 3:pos + 6], "big"), 6
        else:
            if pos + 10 > end:
                break
            fid = data[pos:pos + 4].decode("latin-1")
            fsize = _syncsafe(data[pos + 4:pos + 8]) if version == 4 else struct.unpack(">I", data[pos + 4:pos + 8])[0]
            head = 10
        if not fid.strip("\x00") or fsize <= 0:
            break
        if fid in names:
            out[names[fid]] = _text_frame(data[pos + head:pos + head + fsize])
        pos += head + fsize
    return out


def comment_tags(data):
    """Vorbis comments (FLAC, Ogg Vorbis, Opus) found in the start of a file."""
    pos = -1
    if data[:4] == b"fLaC":
        p = 4
        while p + 4 <= len(data):
            kind, size = data[p] & 0x7F, int.from_bytes(data[p + 1:p + 4], "big")
            if kind == 4:
                pos = p + 4
                break
            if data[p] & 0x80:
                break
            p += 4 + size
    else:
        for mark in (b"\x03vorbis", b"OpusTags"):
            i = data.find(mark)
            if i >= 0:
                pos = i + len(mark)
                break
    if pos < 0:
        return {}
    out = {}
    try:
        n = struct.unpack("<I", data[pos:pos + 4])[0]
        pos += 4 + n
        count = struct.unpack("<I", data[pos:pos + 4])[0]
        pos += 4
        for _ in range(min(count, 500)):
            n = struct.unpack("<I", data[pos:pos + 4])[0]
            entry = data[pos + 4:pos + 4 + n].decode("utf-8", "replace")
            pos += 4 + n
            key, _, value = entry.partition("=")
            key = key.upper()
            want = {"TITLE": "title", "ARTIST": "artist", "ALBUMARTIST": "album_artist", "ALBUM": "album",
                    "TRACKNUMBER": "track"}.get(key)
            if want and value and want not in out:
                out[want] = value
    except struct.error:
        pass
    return out


def from_path(path, root):
    """What the folders say: Artist/Album/03 - Title.mp3."""
    rel = os.path.relpath(path, root).split(os.sep)
    name = os.path.splitext(rel[-1])[0]
    m = re.match(r"^\s*(\d{1,3})[\s.\-_]+(.*)$", name)
    track, title = (int(m.group(1)), m.group(2)) if m and m.group(2).strip() else (None, name)
    out = {"title": title.replace("_", " ").strip()}
    if track is not None:
        out["track"] = track
    if len(rel) >= 2:
        out["album"] = rel[-2]
    if len(rel) >= 3:
        out["artist"] = rel[-3]
    if " - " in out["title"] and "artist" not in out:  # "Serrat - Mediterráneo.mp3"
        out["artist"], out["title"] = [s.strip() for s in out["title"].split(" - ", 1)]
    return out


def tags_of(path, root):
    out = from_path(path, root)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as fh:
            data = fh.read(TAG_BYTES)
        found = id3_tags(data) or comment_tags(data)
    except OSError:
        found = {}
    for k, v in found.items():
        if k == "track":
            m = re.match(r"\s*(\d+)", str(v))
            if m:
                out["track"] = int(m.group(1))
        elif str(v).strip():
            out[k] = str(v).strip()
    if not out.get("artist") and out.get("album_artist"):
        out["artist"] = out["album_artist"]
    out.pop("album_artist", None)
    return out


# --- The library -----------------------------------------------------------------------

def roots():
    """The folders songs are looked for in: ~/Music, and every stick plugged in."""
    out = [music_dir()]
    media = media_dir()
    if media and os.path.isdir(media) and not os.path.islink(media):
        for name in sorted(os.listdir(media)):
            p = os.path.join(media, name)
            if os.path.isdir(p) and not os.path.islink(p):
                out.append(p)
    return out


def song_files():
    """(path, root, size, mtime) of every song, links not followed."""
    out = []
    for root in roots():
        if not os.path.isdir(root) or os.path.islink(root):
            continue
        for folder, dirs, files in os.walk(root):
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not os.path.islink(os.path.join(folder, d)))
            for f in sorted(files):
                if os.path.splitext(f)[1].lower() not in EXTENSIONS:
                    continue
                p = os.path.join(folder, f)
                try:
                    st = os.lstat(p)
                except OSError:
                    continue
                if stat.S_ISREG(st.st_mode):
                    out.append((p, root, st.st_size, int(st.st_mtime)))
                if len(out) >= MAX_FILES:
                    return out
    return out


def library():
    """Every song with its tags; what was read before is kept in a cache by size and time."""
    try:
        cache = json.loads(read_file(cache_path()))
        if not isinstance(cache, dict):
            cache = {}
    except (OSError, ValueError):
        cache = {}
    songs, fresh, changed = [], {}, False
    for path, root, size, mtime in song_files():
        key = f"{size}:{mtime}"
        known = cache.get(path)
        if isinstance(known, dict) and known.get("key") == key and isinstance(known.get("tags"), dict):
            tags = known["tags"]
        else:
            tags, changed = tags_of(path, root), True
        fresh[path] = {"key": key, "tags": tags}
        songs.append(song(path, tags))
    if changed or len(fresh) != len(cache):
        try:
            write_file(cache_path(), json.dumps(fresh, ensure_ascii=False))
        except OSError:
            pass  # a cache that cannot be written only makes the next answer slower
    return songs


def song(path, tags):
    title = clean(tags.get("title") or os.path.splitext(os.path.basename(path))[0])
    return {"id": short_id(path), "path": path, "title": title, "artist": clean(tags.get("artist") or ""),
            "album": clean(tags.get("album") or ""), "track": tags.get("track") if isinstance(tags.get("track"), int)
            else None, "words": plain(" ".join([title, tags.get("artist") or "", tags.get("album") or "",
                                                os.path.basename(os.path.dirname(path))]))}


def in_order(songs):
    return sorted(songs, key=lambda s: (plain(s["artist"]), plain(s["album"]), s["track"] or 0, plain(s["title"])))


def search_words(text):
    words = [w for w in plain(text).split() if w not in {plain(s) for s in STOP}]
    return words or plain(text).split()


def matching(songs, text):
    """The songs every word fits (in title, artist, album or folder); failing that, those most words fit."""
    words = search_words(text)
    if not words:
        return songs
    ids = {s["id"]: s for s in songs}
    if len(words) == 1 and words[0] in ids:
        return [ids[words[0]]]
    scored = []
    for s in songs:
        have = set(s["words"].split())
        hits = sum(1 for w in words if w in have or any(h.startswith(w) for h in have if len(w) >= 4))
        if hits:
            scored.append((hits, s))
    if not scored:
        return []
    best = max(h for h, _ in scored)
    if best < len(words) and best * 2 < len(words):
        return []
    return [s for h, s in scored if h == best]


def entry(s, n=None):
    out = {"id": s["id"], "title": s["title"]}
    if n is not None:
        out = {"n": n, **out}
    if s["artist"]:
        out["artist"] = s["artist"]
    if s["album"]:
        out["album"] = s["album"]
    return out


def said(s):
    return f"{s['title']}" + (f" by {s['artist']}" if s["artist"] else "")


def groups(found, key):
    out = {}
    for s in found:
        if s[key]:
            out[s[key]] = out.get(s[key], 0) + 1
    return sorted(out.items(), key=lambda kv: (-kv[1], plain(kv[0])))


# --- Playlists -------------------------------------------------------------------------

def playlist_names():
    folder = playlists_dir()
    if not os.path.isdir(folder) or os.path.islink(folder):
        return []
    return sorted((os.path.splitext(f)[0] for f in os.listdir(folder)
                   if f.lower().endswith((".m3u8", ".m3u")) and not f.startswith(".")), key=plain)


def playlist_file(name):
    """The file of a playlist named like this (capitals and accents aside), or None."""
    want = plain(name)
    for f in sorted(os.listdir(playlists_dir())) if os.path.isdir(playlists_dir()) else []:
        if f.lower().endswith((".m3u8", ".m3u")) and plain(os.path.splitext(f)[0]) == want:
            return os.path.join(playlists_dir(), f)
    return None


def safe_name(name):
    name = clean(name, 60).replace("/", " ").replace("\\", " ").strip(". ")
    return name


def read_playlist(path):
    """The songs a playlist names that are still there, and how many it names."""
    base = os.path.dirname(path)
    paths = []
    for line in read_file(path).splitlines():
        line = line.strip().lstrip("﻿")
        if not line or line.startswith("#"):
            continue
        if line.startswith("file://"):
            line = line[7:]
        paths.append(os.path.normpath(os.path.join(base, line)))
    known = {s["path"]: s for s in library()}
    return [known[p] for p in paths if p in known], len(paths)


def playlist_text(paths):
    return "#EXTM3U\n" + "".join(p + "\n" for p in paths)


def keep_version(name, path):
    """What a playlist was before a change (None: it was not there); its stamp undoes the change."""
    folder = real_dir(versions_dir())
    base, n = time.strftime("%Y%m%d-%H%M%S"), 0
    while os.path.lexists(os.path.join(folder, f"{base}-{n:02d}.json")):
        n += 1
    stamp = f"{base}-{n:02d}"
    before = read_file(path) if path and os.path.exists(path) else None
    write_file(os.path.join(folder, stamp + ".json"),
               json.dumps({"name": name, "file": os.path.basename(path) if path else None, "text": before},
                          ensure_ascii=False))
    files = sorted(f for f in os.listdir(folder) if f.endswith(".json"))
    for old in files[:-MAX_VERSIONS]:
        os.remove(os.path.join(folder, old))
    return stamp


# --- The player ------------------------------------------------------------------------

def status():
    """What the player says it is doing, if it is alive: {"queue", "pos", "paused", "pid"} or None."""
    try:
        st = json.loads(read_file(os.path.join(state_dir(), "status.json")))
        pid = int(st["pid"])
        os.kill(pid, 0)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            if b"music_player" not in fh.read():
                return None
    except OSError:
        pass  # no /proc: the pid is trusted
    return st


def order(cmd, **extra):
    """Leaves the player an order and wakes it."""
    st = status()
    if not st:
        return False
    write_file(os.path.join(state_dir(), "order.json"), json.dumps({"cmd": cmd, "at": time.time(), **extra}))
    try:
        os.kill(int(st["pid"]), signal.SIGUSR1)
    except OSError:
        return False
    return True


def start_player(queue):
    """Plays these songs: the player that is running takes them; if none is, one is started that outlives this
    command (a systemd user unit when there is one, otherwise a process of its own session)."""
    write_file(os.path.join(state_dir(), "queue.json"),
               json.dumps({"paths": [s["path"] for s in queue], "at": time.time()}))
    if order("new"):
        return True
    player = os.path.join(os.path.dirname(os.path.abspath(__file__)), "music_player.py")
    env = dict(os.environ, MUSIC_STATE=state_dir())
    argv = [sys.executable, "-s", player]
    if shutil.which("systemd-run") and os.environ.get("MUSIC_NO_SYSTEMD") != "1":
        r = subprocess.run(["systemd-run", "--user", "--quiet", "--collect", "--unit",
                            f"falken-music-{secrets.token_hex(3)}", f"--setenv=MUSIC_STATE={state_dir()}"]
                           + [f"--setenv={k}={v}" for k, v in os.environ.items() if k.startswith("MUSIC_PLAY")]
                           + argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=20)
        if r.returncode == 0:
            return wait_alive()
    subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, close_fds=True)
    return wait_alive()


def wait_alive(seconds=5.0):
    end = time.time() + seconds
    while time.time() < end:
        if status():
            return True
        time.sleep(0.05)
    return False


def volume(step):
    """The computer's volume, up or down a step (as the volume keys do); its new value, or None."""
    if os.environ.get("MUSIC_VOLUME_CMD") == "none":
        return None
    for argv in (["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", f"{abs(step)}%{'+' if step > 0 else '-'}"],
                 ["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{'+' if step > 0 else '-'}{abs(step)}%"]):
        if shutil.which(argv[0]):
            if subprocess.run(argv, capture_output=True, timeout=10).returncode == 0:
                if step > 0 and argv[0] == "wpctl":
                    subprocess.run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"], capture_output=True, timeout=10)
                if argv[0] == "wpctl":
                    out = subprocess.run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], capture_output=True,
                                         text=True, timeout=10).stdout
                    m = re.search(r"([\d.]+)", out)
                    return round(float(m.group(1)) * 100) if m else None
                return None
    return None


def now_playing(st=None):
    st = st or status()
    if not st:
        return None
    known = {s["path"]: s for s in library()}
    queue = [known.get(p) or song(p, from_path(p, os.path.dirname(p))) for p in st.get("queue", [])]
    pos = int(st.get("pos", 0))
    if not 0 <= pos < len(queue):
        return None
    return {"song": queue[pos], "pos": pos, "queue": queue, "paused": bool(st.get("paused"))}


# --- Capabilities ----------------------------------------------------------------------

WHAT = {"type": "string", "title": "what",
        "description": "the user's own words: an artist, a song, an album or a playlist (Serrat, Mediterráneo, "
                       "the running playlist); nothing for a bit of everything"}
WHAT_NEXT = ("To play: music.play with their words or an id. While it plays: music.control (pause, next, louder, "
             "stop).")


@app.capability(
    risk="read", idempotent=True, name="find",
    description="look in the user's music without playing it: which songs, artists or albums they have, and their "
                "playlists. For questions like do I have anything by Serrat, which albums do I have",
    params={"words": {"type": "string", "title": "words", "description": "an artist, a song or an album; nothing "
                                                                         "for what there is"}})
def find(words=None):
    songs = library()
    lists = playlist_names()
    if not songs and not lists:
        return ok({"songs": [], "total": 0}, say=f"There is no music yet: songs go in {music_dir()} (or on a stick).",
                  hint="Tell the user where to put their songs.")
    if not (words and str(words).strip()):
        artists = groups(songs, "artist")
        data = {"total": len(songs), "artists": [{"artist": a, "songs": n} for a, n in artists[:MAX_LIST]],
                "playlists": [clean(p) for p in lists]}
        say = (f"{len(songs)} songs" + (f", by {', '.join(a for a, _ in artists[:6])}" if artists else "")
               + (f"; playlists: {', '.join(clean(p) for p in lists[:6])}" if lists else "") + ".")
        return ok(data, say=say, hint=WHAT_NEXT)
    found = in_order(matching(songs, words))
    named = [clean(p) for p in lists if all(w in plain(p).split() for w in search_words(words))]
    if not found and not named:
        return ok({"songs": [], "total": 0}, say=f"Nothing found for '{clean(words, 60)}'.",
                  hint="Try other words, or music.find with no words to see what there is.")
    data = {"songs": [entry(s, i) for i, s in enumerate(found[:MAX_LIST], 1)], "total": len(found),
            "artists": [a for a, _ in groups(found, "artist")[:10]], "albums": [a for a, _ in groups(found, "album")[:10]]}
    if named:
        data["playlists"] = named
    hint = WHAT_NEXT
    if len(found) > MAX_LIST:
        hint = f"There are {len(found)}: the first {MAX_LIST} are here. " + hint
    say = (f"{len(found)} songs" + (f" by {', '.join(data['artists'][:3])}" if data["artists"] else "")
           + (f"; playlists: {', '.join(named)}" if named else "") + ".")
    return ok(data, say=say, hint=hint)


@app.capability(
    risk="modify", name="play",
    description="play music: an artist, a song, an album or a playlist the user names, or a bit of everything. It "
                "finds and plays in one step; what was playing stops",
    params={"what": WHAT,
            "shuffle": {"type": "boolean", "description": "mixed up instead of in album order; without it, mixed "
                                                          "up only for a bit of everything or a whole artist"}})
def play(what=None, shuffle=None):
    songs = library()
    text = str(what or "").strip()
    source = None
    path = playlist_file(text) if text else None
    if path is None and text and plain(text).split()[-1:] in (["playlist"], ["lista"]):
        path = playlist_file(" ".join(plain(text).split()[:-1]))
    if path is None and text and plain(text).split()[:1] in (["playlist"], ["lista"]):
        path = playlist_file(" ".join(plain(text).split()[1:]))
    if path:
        queue, named = read_playlist(path)
        source = f"the playlist {clean(os.path.splitext(os.path.basename(path))[0])}"
        if not queue:
            return fail("EMPTY", f"None of the {named} songs of {source} is here now.", {"playlist": source})
    elif plain(text) in {plain(a) for a in ANYTHING}:
        queue = list(songs)
        source = "a bit of everything"
        shuffle = True if shuffle is None else shuffle
    else:
        queue = in_order(matching(songs, text))
        if not queue:
            return fail("NOT_FOUND", f"No song fits '{clean(text, 60)}': tell the user, and offer what there is "
                        "(music.find with no words).", {"what": clean(text, 60)})
        artists = groups(queue, "artist")
        albums = groups(queue, "album")
        if len(queue) == 1:
            source = said(queue[0])
        elif len(albums) == 1 and len(artists) <= 1:
            source = f"the album {albums[0][0]}"
        elif len(artists) == 1:
            source = artists[0][0]
            shuffle = True if shuffle is None else shuffle
        else:
            source = f"{len(queue)} songs"
    if not queue:
        return fail("NO_MUSIC", f"There is no music yet: songs go in {music_dir()} (or on a stick).")
    if shuffle:
        random.shuffle(queue)
    queue = queue[:MAX_QUEUE]
    if not start_player(queue):
        return fail("NO_PLAYER", "The music could not be started: tell the user; nothing is playing.")
    return ok({"playing": entry(queue[0]), "songs": len(queue), "from": source},
              say=f"Playing {source}: {said(queue[0])}" + (f" (1 of {len(queue)})" if len(queue) > 1 else "") + ".",
              hint="It is playing now: say only what is playing, in a few words. To pause, skip or change the "
                   "volume: music.control.")


@app.capability(
    risk="modify", name="control",
    description="change the music that is playing: pause it, go on, skip to the next song or back to the previous "
                "one, louder, quieter, or stop it",
    params={"action": {"type": "string", "enum": ["pause", "resume", "next", "previous", "louder", "quieter",
                                                  "stop"],
                       "description": "what to do"}},
    required=["action"])
def control(action):
    if action in ("louder", "quieter"):
        level = volume(STEP if action == "louder" else -STEP)
        return ok({"volume": level}, say=("Louder" if action == "louder" else "Quieter")
                  + (f": volume {level}%." if level is not None else "."))
    st = status()
    if not st:
        return fail("NOT_PLAYING", "Nothing is playing. To play something: music.play. If they meant a video that is playing: "
                    "videos.control.")
    if action == "stop":
        order("stop")
        return ok({"stopped": True}, say="Music stopped.")
    if action == "pause" and st.get("paused"):
        return ok({"paused": True}, say="It is already paused.")
    if action == "resume" and not st.get("paused"):
        return ok({"paused": False}, say="It is already playing.")
    pos = int(st.get("pos", 0))
    if action == "next" and pos + 1 >= len(st.get("queue", [])):
        return fail("LAST_SONG", "This is the last song: tell the user; to play more, music.play.")
    if action == "previous" and pos == 0:
        return fail("FIRST_SONG", "This is the first song.")
    order(action)
    want = {"next": pos + 1, "previous": pos - 1}.get(action, pos)
    end = time.time() + 3
    while time.time() < end:  # the player answers in a moment
        st = status() or st
        if int(st.get("pos", 0)) == want and (action not in ("pause", "resume")
                                              or bool(st.get("paused")) == (action == "pause")):
            break
        time.sleep(0.05)
    now = now_playing(st)
    what = said(now["song"]) if now else ""
    say = {"pause": "Paused.", "resume": f"Playing again: {what}.", "next": f"Next: {what}.",
           "previous": f"Back to: {what}."}[action]
    return ok({"playing": entry(now["song"]) if now else None, "paused": bool(st.get("paused"))}, say=say)


@app.capability(
    risk="read", idempotent=True, name="playing",
    description="what is playing now and what comes after: for what is this song, who sings this",
    params={})
def playing():
    now = now_playing()
    if not now:
        return ok({"playing": None}, say="Nothing is playing.")
    s, pos, queue = now["song"], now["pos"], now["queue"]
    data = {"playing": entry(s), "n": pos + 1, "of": len(queue), "paused": now["paused"],
            "next": [entry(x) for x in queue[pos + 1:pos + 4]]}
    say = ("Paused: " if now["paused"] else "Playing: ") + said(s) + (f", from {s['album']}" if s["album"] else "")
    return ok(data, say=say + f" ({pos + 1} of {len(queue)}).")


@app.capability(
    risk="read", idempotent=True, view=True, name="show",
    description="put music on the user's screen when they ask to see it: what is playing and what comes next, an "
                "artist's or an album's songs, or the playlists",
    params={"what": {**WHAT, "description": "an artist, an album or a playlist to see; playlists for the list of "
                                            "them; without it, what is playing"}})
def show(what=None):
    text = str(what or "").strip()
    if not text:
        now = now_playing()
        if now:
            items = [{"ref": str(i), "text": said(s), "detail": s["album"]}
                     for i, s in enumerate(now["queue"][:MAX_VIEW], 1)]
            status_line = ("Paused: " if now["paused"] else "Playing: ") + said(now["song"])
            return ok({"playing": entry(now["song"]), "n": now["pos"] + 1}, say="What is playing is on the screen.",
                      hint="It is on the user's screen now, with these numbers.",
                      view={"kind": "list", "title": "Music", "status": status_line, "items": items})
        text = ""
    if plain(text) in ("playlists", "listas", "playlist", "listas de reproduccion"):
        lists = playlist_names()
        items = [{"ref": str(i), "text": clean(p), "choose": {"call": "show", "args": {"what": p}}}
                 for i, p in enumerate(lists, 1)]
        return ok({"playlists": [clean(p) for p in lists]}, say="The playlists are on the screen.",
                  view={"kind": "list", "title": "Playlists", "status": f"{len(lists)} playlists", "items": items})
    path = playlist_file(text) if text else None
    if path:
        queue, _ = read_playlist(path)
        title = clean(os.path.splitext(os.path.basename(path))[0])
    else:
        songs = library()
        queue = in_order(matching(songs, text)) if text else in_order(songs)
        title = clean(text, 60) if text else "All the music"
    items = [{"ref": str(i), "text": said(s), "detail": s["album"]} for i, s in enumerate(queue[:MAX_VIEW], 1)]
    data = {"songs": [entry(s, i) for i, s in enumerate(queue[:MAX_LIST], 1)], "total": len(queue)}
    return ok(data, say=f"{title} is on the screen ({len(queue)} songs).",
              hint="It is on the user's screen now, with these numbers: to play one, music.play with its id. "
                   + WHAT_NEXT,
              view={"kind": "list", "title": title, "status": f"{len(queue)} songs" if queue else "nothing",
                    "items": items})


WRITTEN = {"call": "state", "args": {"playlist": "$result.data.playlist"},
           "expect": {"ok": True, "data": {"songs": "$result.data.songs"}}}


@app.capability(
    risk="create", name="playlist",
    description="make a playlist, or add songs to one: with the songs the user names, or with no songs what is "
                "playing now",
    params={"name": {"type": "string", "title": "name", "description": "the playlist's name, in the user's words"},
            "what": {**WHAT, "description": "the songs to put in it: an artist, an album, a song or ids; without "
                                            "it, what is playing"}},
    required=["name"], postcondition=WRITTEN)
def playlist(name, what=None):
    name = safe_name(name)
    if not plain(name):
        return fail("BAD_ARGS", "The playlist needs a name.")
    text = str(what or "").strip()
    if text:
        songs = library()
        ids = [w for w in re.split(r"[\s,]+", text) if re.fullmatch(r"[0-9a-f]{6}", w)]
        by_id = {s["id"]: s for s in songs}
        adding = ([by_id[i] for i in ids if i in by_id] if ids and all(i in by_id for i in ids)
                  else in_order(matching(songs, text)))
        if not adding:
            return fail("NOT_FOUND", f"No song fits '{clean(text, 60)}'.", {"what": clean(text, 60)})
    else:
        now = now_playing()
        if not now:
            return fail("NOT_PLAYING", "Nothing is playing: say which songs go in it.")
        adding = now["queue"]
    real_dir(playlists_dir())
    path = playlist_file(name) or os.path.join(playlists_dir(), name + ".m3u8")
    if os.path.islink(path):
        return fail("NOT_A_FILE", "That playlist is a link: it is not changed.")
    old = []
    existed = os.path.exists(path)
    if existed:
        base = os.path.dirname(path)
        old = [os.path.normpath(os.path.join(base, l.strip()[7:] if l.strip().startswith("file://") else l.strip()))
               for l in read_file(path).splitlines() if l.strip() and not l.strip().startswith("#")]
    new = [s["path"] for s in adding if s["path"] not in set(old)]
    if not new:
        return ok({"playlist": clean(os.path.splitext(os.path.basename(path))[0]), "songs": len(old), "added": 0},
                  say="Those songs are already in it.")
    version = keep_version(os.path.splitext(os.path.basename(path))[0], path)
    write_file(path, playlist_text(old + new))
    shown = clean(os.path.splitext(os.path.basename(path))[0])
    return ok({"playlist": shown, "songs": len(old) + len(new), "added": len(new)},
              say=(f"Added {len(new)} songs to the playlist {shown}" if existed else
                   f"Made the playlist {shown} with {len(new)} songs") + ".",
              hint=f"To play it: music.play with '{shown}'.", undo={"call": "revert", "args": {"version": version}})


def preview_delete(playlist):
    path = playlist_file(str(playlist))
    if not path:
        return fail("NOT_FOUND", f"There is no playlist '{clean(playlist, 60)}'.",
                    {"playlists": [clean(p) for p in playlist_names()]})
    name = clean(os.path.splitext(os.path.basename(path))[0])
    return ok({"will": f"delete the playlist {name} (the songs stay)", "args": {"playlist": name}},
              say=f"Delete the playlist {name}? The songs themselves stay.")


@app.capability(
    risk="delete", name="delete",
    description="delete one of the user's playlists (the songs themselves stay)",
    params={"playlist": {"type": "string", "title": "playlist", "description": "the playlist's name"}},
    required=["playlist"], preview=preview_delete,
    postcondition={"call": "state", "args": {"playlist": "$args.playlist"},
                   "expect": {"ok": True, "data": {"exists": False}}}, undo=True)
def delete(playlist):
    path = playlist_file(str(playlist))
    if not path:
        return fail("NOT_FOUND", f"There is no playlist '{clean(playlist, 60)}'.",
                    {"playlists": [clean(p) for p in playlist_names()]})
    if os.path.islink(path):
        return fail("NOT_A_FILE", "That playlist is a link: it is not changed.")
    name = os.path.splitext(os.path.basename(path))[0]
    version = keep_version(name, path)
    os.remove(path)
    return ok({"playlist": clean(name), "exists": False}, say=f"Deleted the playlist {clean(name)}.",
              undo={"call": "revert", "args": {"version": version}})


@app.capability(risk="read", idempotent=True, listed=False, name="state",
                description="whether a playlist exists and how many songs it names (for the host's checks)",
                params={"playlist": {"type": "string"}}, required=["playlist"])
def state(playlist):
    path = playlist_file(str(playlist))
    if not path:
        return ok({"exists": False, "songs": 0})
    n = len([l for l in read_file(path).splitlines() if l.strip() and not l.strip().startswith("#")])
    return ok({"exists": True, "songs": n})


@app.capability(risk="modify", listed=False, name="revert",
                description="put a playlist back as it was before a change (what undo calls)",
                params={"version": {"type": "string"}}, required=["version"], undo=True)
def revert(version):
    path = os.path.join(versions_dir(), os.path.basename(str(version)) + ".json")
    if os.path.islink(versions_dir()) or os.path.islink(path):
        return fail("NO_SUCH_VERSION", "That version is no longer kept.", {"version": version})
    try:
        kept = json.loads(read_file(path))
        name = safe_name(kept["name"])
        file = os.path.basename(kept.get("file") or (name + ".m3u8"))
    except (OSError, ValueError, KeyError, TypeError):
        return fail("NO_SUCH_VERSION", "That version is no longer kept.", {"version": version})
    real_dir(playlists_dir())
    target = os.path.join(playlists_dir(), file)
    if os.path.islink(target):
        return fail("NOT_A_FILE", "That playlist is a link: it is not changed.")
    stamp = keep_version(os.path.splitext(file)[0], target)
    if kept.get("text") is None:
        if os.path.exists(target):
            os.remove(target)
        say = f"The playlist {clean(name)} is gone again, as before."
    else:
        write_file(target, kept["text"])
        say = f"The playlist {clean(name)} is back as it was."
    return ok({"playlist": clean(name)}, say=say, undo={"call": "revert", "args": {"version": stamp}})


if __name__ == "__main__":
    app.run()
    sys.exit(0)
