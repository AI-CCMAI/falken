"""Photos — the user's photos and albums, for Falken.

The photos are the files in ~/Pictures (or $PHOTOS_DIR), in whatever folders the user keeps them, and in a folder
the user names (Downloads, a USB stick). They are never changed, moved or renamed: this application only reads
them (principle 2). An edit ("crop it square", "more light", "smaller for WhatsApp") is a copy beside the photo,
"<name>-edited.<ext>", made again from the photo with every edit asked so far; undo takes back one edit at a time
(photos_edit.py, with Pillow, does the pixels).

The agent finds and shows, the user dictates: "show me the photos from the beach", "the ones from August", "make
an album with these". When a photo was taken is read from its own data (the Exif block a camera or a phone
writes), else from a date in its name (IMG_20250812_...), else from the file's time. Where: there is no map
offline, so a place is the words of the folders and the name ("Playa 2025/IMG_0001.jpg"); a photo's GPS
position is given as coordinates only.

An album is a list, one file per album in ~/Pictures/Albums/<name>.m3u8: a line per photo, its path (relative to
the album when it is inside Pictures). Any program that reads playlists, and any person, can read it; a photo can
be in several albums at once and nothing is copied.

Nothing is lost: every change to an album keeps the album as it was in ~/Pictures/Albums/.versions, and each
answer says how to undo it. Deleting an album is asked to the user first (the host does that); its photos stay.

What was read of each photo is kept in ~/.cache/falken/photos-index.json (keyed by path, size and time of the
file), so that thousands are listed fast. The photos found or shown last are remembered there too: "these" and
"the third one" are their numbers.
"""
import hashlib
import json
import os
import re
import secrets
import stat
import struct
import sys
import time
import traceback
import unicodedata
from datetime import date, datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from falken.app import App  # noqa: E402
from falken.result import fail, ok  # noqa: E402

import photos_edit as pe  # noqa: E402

app = App("photos", "0.1.0", title="Photos",
          instructions="Photos are found by words of their folders and names (beach, Ana's birthday) and by when they "
                       "were taken (August, last summer, 2025). Every answer numbers them: 'these' are all of the "
                       "last ones found or shown, 'the third one' is number 3. The photos themselves are never "
                       "changed; an album is only a list of them. photos.edit edits a copy beside the photo (crop, "
                       "turn, light, black and white, smaller for mail...); photos.compare shows before and after.")

EXTS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".gif", ".tif", ".tiff", ".bmp"}
MAX_FILES = 50000        # photos looked at in one search
MAX_INDEX = 200000       # photos remembered in the index
MAX_LIST = 30            # photos written out in one answer
MAX_VIEW = 200           # photos in the window
MAX_ALBUM = 5000         # photos in one album
NAME_SHOWN = 80          # characters of a name the agent is given
HEAD = 256 * 1024        # bytes of a photo read to find its Exif block
MAX_VERSIONS = 300       # album changes kept (the ones of the last week are never cut for this)
RECENT = 7 * 86400
CEILING = 3000
YEARS_BACK = 40          # a month said without its year is looked for this far back
WEEKDAY_EN = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MONTH_EN = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
            "November", "December"]
INDEX_VERSION = 1


# --- Files -------------------------------------------------------------------------
# The folders are the user's, and something else may have put a link in them (to a file the user did not mean to
# show, or to one that would be overwritten): a photo is a regular file, links are not followed, and what this
# application writes goes in real folders.

def photos_dir():
    return os.path.abspath(os.environ.get("PHOTOS_DIR") or os.path.expanduser("~/Pictures"))


def albums_dir():
    return os.path.join(photos_dir(), "Albums")


def versions_dir():
    return os.path.join(albums_dir(), ".versions")


def cache_dir():
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return os.path.join(base, "falken")


def index_path():
    return os.path.join(cache_dir(), "photos-index.json")


def last_path():
    return os.path.join(cache_dir(), "photos-last.json")


def real_dir(path):
    """Makes the folder if it is not there; refuses a link or a file in its place."""
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        os.makedirs(path, exist_ok=True)
        mode = os.lstat(path).st_mode
    if not stat.S_ISDIR(mode):
        raise OSError(f"{os.path.basename(path)} is not a folder of its own")
    return path


def read_bytes(path, limit=None):
    """The bytes of a regular file (the first `limit` of them), opened without following a link."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise OSError("not a regular file")
        return fh.read(limit) if limit else fh.read()


def read_file(path):
    return read_bytes(path).decode("utf-8")


def write_file(path, data):
    """Writes through a new file that nothing could have planted (a name nobody can guess, created only if it
    is not there, never through a link), then puts it in its place."""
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


def today():
    """Today (PHOTOS_TODAY, 'YYYY-MM-DD', fixes it: for tests)."""
    fixed = os.environ.get("PHOTOS_TODAY")
    if fixed:
        return datetime.strptime(fixed, "%Y-%m-%d").date()
    return date.today()


def from_window():
    """The host's window calls `show` again and again to keep the screen up to date: those calls are not the
    agent's, and do not change which photos 'these' are."""
    return os.environ.get("FALKEN_CALLER") == "view"


# --- Text for the agent ---------------------------------------------------------------

def fold(text):
    """Without capitals or accents: 'Montaña' is read as 'montana'."""
    return "".join(c for c in unicodedata.normalize("NFKD", str(text).casefold())
                   if not unicodedata.combining(c))


def clean(text):
    """One line, without control or invisible characters."""
    text = "".join(" " if c in "\t\r\n" else c for c in str(text)
                   if c in "\t\r\n" or unicodedata.category(c) not in ("Cc", "Cf"))
    return " ".join(text.split())


def shown(name, limit=NAME_SHOWN):
    """A file, folder or album name as the agent gets it: cleaned and at most 80 long (the file keeps its name).
    A name is text anyone could have written: a photo sent by someone else, a folder from a USB stick."""
    name = clean(name)
    return name if len(name) <= limit else name[:limit - 1].rstrip() + "…"


def shown_path(rel):
    """A photo's place under its folder, cut from the left so that its name stays."""
    rel = clean(rel)
    return rel if len(rel) <= NAME_SHOWN else "…" + rel[-(NAME_SHOWN - 1):]


# --- What a photo says about itself ----------------------------------------------------------
# A camera or a phone writes an Exif block: a small TIFF structure with the time the photo was taken
# (DateTimeOriginal) and, if it knew it, its GPS position. It is read here by hand: the standard library has no
# image module, and only these few fields are wanted.

TIFF_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8}


def tiff_info(buf):
    """{"taken": datetime, "gps": (lat, lon)} of what an Exif (TIFF) block holds; {} if it holds none."""
    try:
        return _tiff_info(bytes(buf))
    except (struct.error, ValueError, ZeroDivisionError, OverflowError, IndexError):
        return {}


def _tiff_info(buf):
    if buf[:2] == b"II":
        e = "<"
    elif buf[:2] == b"MM":
        e = ">"
    else:
        return {}
    if struct.unpack(e + "H", buf[2:4])[0] != 42:
        return {}

    def ifd(off):
        entries = {}
        if not 8 <= off <= len(buf) - 2:
            return entries
        n = min(struct.unpack(e + "H", buf[off:off + 2])[0], 512)
        for i in range(n):
            p = off + 2 + 12 * i
            if p + 12 > len(buf):
                break
            tag, typ, cnt = struct.unpack(e + "HHI", buf[p:p + 8])
            entries[tag] = (typ, cnt, buf[p + 8:p + 12])
        return entries

    def data(entry):
        typ, cnt, raw = entry
        size = TIFF_SIZES.get(typ, 1) * min(cnt, 4096)
        if size <= 4:
            return raw[:size]
        off = struct.unpack(e + "I", raw)[0]
        return buf[off:off + size] if off + size <= len(buf) else b""

    def text(entry):
        return data(entry).split(b"\0")[0].decode("ascii", "replace").strip() if entry else ""

    def number(entry):
        if not entry:
            return None
        typ, _, raw = entry
        return struct.unpack(e + ("H" if typ == 3 else "I"), raw[:2] if typ == 3 else raw)[0]

    def rationals(entry):
        d = data(entry)
        return [struct.unpack(e + "II", d[i:i + 8]) for i in range(0, len(d) - 7, 8)]

    ifd0 = ifd(struct.unpack(e + "I", buf[4:8])[0])
    out = {}
    exif = ifd(number(ifd0.get(0x8769)) or 0)
    for entry in (exif.get(0x9003), exif.get(0x9004), ifd0.get(0x0132)):
        taken = exif_time(text(entry))
        if taken:
            out["taken"] = taken
            break
    gps = ifd(number(ifd0.get(0x8825)) or 0)
    if 2 in gps and 4 in gps:
        def degrees(entry, ref, neg):
            parts = [n / d for n, d in rationals(entry) if d]
            if len(parts) != 3:
                return None
            v = parts[0] + parts[1] / 60 + parts[2] / 3600
            return -v if text(ref).upper().startswith(neg) else v
        lat, lon = degrees(gps[2], gps.get(1), "S"), degrees(gps[4], gps.get(3), "W")
        if lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180 and (lat or lon):
            out["gps"] = (round(lat, 5), round(lon, 5))
    return out


def exif_time(text):
    m = re.match(r"(\d{4})[:-](\d{2})[:-](\d{2})[ T](\d{2}):(\d{2})(?::(\d{2}))?", text or "")
    if not m:
        return None
    try:
        t = datetime(*(int(x or 0) for x in m.groups()))
    except ValueError:
        return None
    return t if t.year >= 1900 else None


def jpeg_exif(head):
    """The Exif block of a JPEG (its APP1 segment), or None."""
    if head[:2] != b"\xff\xd8":
        return None
    i = 2
    while i + 4 <= len(head):
        if head[i] != 0xFF:
            return None
        marker = head[i + 1]
        if marker == 0xFF:
            i += 1
            continue
        if marker in (0xD9, 0xDA):  # the end, or the picture itself: no Exif before it
            return None
        if 0xD0 <= marker <= 0xD7 or marker == 0x01:
            i += 2
            continue
        size = struct.unpack(">H", head[i + 2:i + 4])[0]
        if marker == 0xE1 and head[i + 4:i + 10] == b"Exif\0\0":
            return head[i + 10:i + 2 + size]
        i += 2 + size
    return None


def png_exif(head):
    """The eXIf chunk of a PNG, or None."""
    if head[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    i = 8
    while i + 8 <= len(head):
        size, kind = struct.unpack(">I4s", head[i:i + 8])
        if kind == b"eXIf":
            return head[i + 8:i + 8 + size]
        if kind == b"IDAT":
            return None
        i += 12 + size
    return None


def webp_exif(head):
    if head[:4] != b"RIFF" or head[8:12] != b"WEBP":
        return None
    i = 12
    while i + 8 <= len(head):
        kind, size = struct.unpack("<4sI", head[i:i + 8])
        if kind == b"EXIF":
            block = head[i + 8:i + 8 + size]
            return block[6:] if block[:6] == b"Exif\0\0" else block
        i += 8 + size + (size & 1)
    return None


NAME_DATE = re.compile(r"(?<!\d)(19[89]\d|20\d\d)[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])"
                       r"(?:[-_ T.]?([01]\d|2[0-3])[-_.:]?([0-5]\d)[-_.:]?([0-5]\d))?(?!\d)")


def name_time(name):
    """A date in a file's name, as phones and messengers write it (IMG_20250812_180300, IMG-20250812-WA0001)."""
    m = NAME_DATE.search(name)
    if not m:
        return None
    try:
        return datetime(*(int(x or 0) for x in m.groups()))
    except ValueError:
        return None


def read_info(path, st):
    """What a photo says about itself: {"t": when taken, "f": where that came from (exif, name or file),
    "g": [lat, lon]}."""
    info = {}
    try:
        head = read_bytes(path, HEAD)
    except OSError:
        head = b""
    block = jpeg_exif(head) or png_exif(head) or webp_exif(head)
    if block is None and head[:4] in (b"II*\0", b"MM\0*"):
        block = head
    got = tiff_info(block) if block else {}
    taken, source = got.get("taken"), "exif"
    if taken is None:
        taken, source = name_time(os.path.basename(path)), "name"
    if taken is None:
        taken, source = datetime.fromtimestamp(st.st_mtime).replace(microsecond=0), "file"
    info["t"] = taken.strftime("%Y-%m-%d %H:%M:%S")
    info["f"] = source
    if got.get("gps"):
        info["g"] = list(got["gps"])
    return info


# --- The index -------------------------------------------------------------------------------

def load_index():
    try:
        got = json.loads(read_file(index_path()))
        if isinstance(got, dict) and got.get("v") == INDEX_VERSION and isinstance(got.get("photos"), dict):
            return got["photos"]
    except (OSError, ValueError, UnicodeDecodeError):
        pass
    return {}


def save_index(photos):
    try:
        real_dir(os.path.dirname(cache_dir()))
        real_dir(cache_dir())
        if len(photos) > MAX_INDEX:
            photos = dict(list(photos.items())[-MAX_INDEX:])
        write_file(index_path(), json.dumps({"v": INDEX_VERSION, "photos": photos}, ensure_ascii=False,
                                            separators=(",", ":")))
    except OSError:
        pass  # an index is only to go faster


def known(path, st, index):
    """The index's entry for a photo, read again if the file is not the same any more. (entry, new?)"""
    entry = index.get(path)
    if isinstance(entry, dict) and entry.get("s") == st.st_size and entry.get("m") == st.st_mtime_ns:
        return entry, False
    entry = {"s": st.st_size, "m": st.st_mtime_ns, **read_info(path, st)}
    index[path] = entry
    return entry, True


def photo_of(path, entry, root):
    try:
        taken = datetime.strptime(entry["t"], "%Y-%m-%d %H:%M:%S")
    except (KeyError, TypeError, ValueError):
        taken = datetime(1970, 1, 1)
    rel = os.path.relpath(path, root) if root and path.startswith(root.rstrip("/") + "/") else path
    p = {"path": path, "rel": rel, "taken": taken, "from": entry.get("f", "file")}
    g = entry.get("g")
    if isinstance(g, list) and len(g) == 2 and all(isinstance(x, (int, float)) for x in g):
        p["gps"] = (g[0], g[1])
    return p


def scan(roots):
    """Every photo under these folders: [{path, rel, taken, from, gps?}], in the order they were taken. Hidden
    folders and links are left out; what was read before is taken from the index."""
    index = load_index()
    changed, seen, out = False, set(), []
    for root in roots:
        if not os.path.isdir(root) or os.path.islink(root):
            continue
        for folder, dirs, files in os.walk(root):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for f in sorted(files):
                if f.startswith(".") or os.path.splitext(f)[1].lower() not in EXTS:
                    continue
                path = os.path.join(folder, f)
                try:
                    st = os.lstat(path)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                entry, new = known(path, st, index)
                changed |= new
                seen.add(path)
                out.append(photo_of(path, entry, root))
                if len(out) >= MAX_FILES:
                    break
            if len(out) >= MAX_FILES:
                break
    for path in list(index):  # forget the photos that are not there any more
        if path not in seen and any(path.startswith(r.rstrip("/") + "/") for r in roots) and not os.path.lexists(path):
            del index[path]
            changed = True
    if changed:
        save_index(index)
    out.sort(key=lambda p: (p["taken"], p["path"]))
    return out


def photos_at(paths):
    """The photos these paths name, as they are now (one that is not there, or not a regular file, is left out)."""
    index, changed, out = load_index(), False, []
    root = photos_dir()
    for path in paths:
        try:
            st = os.lstat(path)
        except (OSError, ValueError):
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        entry, new = known(path, st, index)
        changed |= new
        out.append(photo_of(path, entry, root))
    if changed:
        save_index(index)
    return out


# --- When, in words --------------------------------------------------------------------------

MONTH_WORDS = {
    "january": 1, "jan": 1, "enero": 1, "janvier": 1, "januar": 1,
    "february": 2, "feb": 2, "febrero": 2, "fevrier": 2, "februar": 2,
    "march": 3, "marzo": 3, "mars": 3, "marz": 3, "maerz": 3,
    "april": 4, "apr": 4, "abril": 4, "avril": 4,
    "may": 5, "mayo": 5, "mai": 5,
    "june": 6, "jun": 6, "junio": 6, "juin": 6, "juni": 6,
    "july": 7, "jul": 7, "julio": 7, "juillet": 7, "juli": 7,
    "august": 8, "aug": 8, "agosto": 8, "aout": 8,
    "september": 9, "sep": 9, "sept": 9, "septiembre": 9, "setiembre": 9, "septembre": 9,
    "october": 10, "oct": 10, "octubre": 10, "octobre": 10, "oktober": 10,
    "november": 11, "nov": 11, "noviembre": 11, "novembre": 11,
    "december": 12, "dec": 12, "diciembre": 12, "decembre": 12, "dezember": 12}
MONTH_ALT = "|".join(sorted(MONTH_WORDS, key=len, reverse=True))
# Seasons as they fall in the north: (first month, last month); winter is December to February
SEASONS = {"summer": (6, 8), "verano": (6, 8), "ete": (6, 8), "sommer": (6, 8),
           "autumn": (9, 11), "fall": (9, 11), "otono": (9, 11), "automne": (9, 11), "herbst": (9, 11),
           "winter": (12, 2), "invierno": (12, 2), "hiver": (12, 2),
           "spring": (3, 5), "primavera": (3, 5), "printemps": (3, 5), "fruhling": (3, 5), "fruehling": (3, 5)}
SEASON_EN = {(6, 8): "summer", (9, 11): "autumn", (12, 2): "winter", (3, 5): "spring"}
SEASON_ALT = "|".join(sorted(SEASONS, key=len, reverse=True))
LAST = r"last|past|pasado|pasada|dernier|derniere|letzten|letzter|letztes|letzte|vergangenen"
THIS = r"this|este|esta|ce|cet|cette|diesen|dieser|dieses|diese"
YEAR_W = r"year|ano|annee|an|jahr"
MONTH_W = r"month|mes|mois|monat"
WEEK_W = r"week|semana|semaine|woche"


def month_range(y, m):
    first = date(y, m, 1)
    return first, date(y + (m == 12), m % 12 + 1, 1)


def season_range(y, months):
    """A season of year y: winter y is December of y-1 to February of y (the winter that begins a year)."""
    a, b = months
    if a > b:
        return date(y - 1, a, 1), month_range(y, b)[1]
    return date(y, a, 1), month_range(y, b)[1]


def season_label(y, months):
    name = SEASON_EN[months]
    return f"winter {y - 1}-{y}" if months == (12, 2) else f"{name} {y}"


def back_from(t0, make):
    """The ranges `make(year)` gives, newest first, leaving out those that have not begun yet."""
    out = []
    for y in range(t0.year + 1, t0.year - YEARS_BACK, -1):
        lo, hi, label = make(y)
        if lo <= t0:
            out.append((lo, hi, label))
    return out


def read_period(text, t0):
    """When, said in words: (ranges, the words left). `ranges` is a list of (first day, day after the last,
    label), newest first: a month or a season said without its year can be any year's, and the search takes the
    newest one that has photos. ValueError, with a sentence for the agent, for a date that does not exist."""
    t = " " + re.sub(r"[^\w]+", " ", fold(text or "")) + " "
    ranges = []

    def take(m):
        nonlocal t
        t = t[:m.start()] + " " + t[m.end():]

    def day_ranges(d, mo, y):
        if y:
            try:
                one = date(y, mo, d)
            except ValueError:
                raise ValueError(f"there is no day {d} in month {mo} of {y}") from None
            return [(one, one + timedelta(days=1), f"{d} {MONTH_EN[mo - 1]} {y}")]
        out = []
        for yy in range(t0.year, t0.year - YEARS_BACK, -1):
            try:
                one = date(yy, mo, d)
            except ValueError:
                continue
            if one <= t0:
                out.append((one, one + timedelta(days=1), f"{d} {MONTH_EN[mo - 1]} {yy}"))
        if not out:
            raise ValueError(f"there is no day {d} in {MONTH_EN[mo - 1]}")
        return out

    # 2025-08-12, 12/8/2025
    m = re.search(r"(?<!\d)(\d{4}) (\d{1,2}) (\d{1,2})(?!\d)", t)
    if m:
        ranges = day_ranges(int(m.group(3)), int(m.group(2)), int(m.group(1)))
        take(m)
    if not ranges:
        m = re.search(r"(?<!\d)(\d{1,2}) (\d{1,2}) (\d{4})(?!\d)", t)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            d, mo = (b, a) if b > 12 >= a else (a, b)
            if 1 <= mo <= 12:
                ranges = day_ranges(d, mo, int(m.group(3)))
                take(m)
    # 12 August 2025, 12 de agosto, August 12 2025
    if not ranges:
        m = re.search(r"(?<!\d)(\d{1,2})(?:st|nd|rd|th|er|o)? (?:de |of )?(" + MONTH_ALT + r")(?: (?:de |of )?(\d{4}))?"
                      r"(?![a-z])", t)
        if m:
            ranges = day_ranges(int(m.group(1)), MONTH_WORDS[m.group(2)], int(m.group(3)) if m.group(3) else None)
            take(m)
    if not ranges:
        m = re.search(r"(?<![a-z])(" + MONTH_ALT + r") (\d{1,2})(?:st|nd|rd|th)?(?!\d)(?: (\d{4}))?", t)
        if m:
            ranges = day_ranges(int(m.group(2)), MONTH_WORDS[m.group(1)], int(m.group(3)) if m.group(3) else None)
            take(m)
    # Said from today: yesterday, last week, this month, last year, last summer
    if not ranges:
        rel = [
            (r"today|hoy|aujourd hui|heute", lambda: (t0, t0 + timedelta(days=1), "today")),
            (r"yesterday|ayer|hier|gestern", lambda: (t0 - timedelta(days=1), t0, "yesterday")),
            (r"(?:" + THIS + r") (?:" + WEEK_W + r")",
             lambda: (t0 - timedelta(days=t0.weekday()), t0 + timedelta(days=1), "this week")),
            (r"(?:" + LAST + r") (?:" + WEEK_W + r")|(?:la )?(?:" + WEEK_W + r") (?:" + LAST + r")",
             lambda: (t0 - timedelta(days=t0.weekday() + 7), t0 - timedelta(days=t0.weekday()), "last week")),
            (r"(?:" + THIS + r") (?:" + MONTH_W + r")",
             lambda: (*month_range(t0.year, t0.month)[:1], t0 + timedelta(days=1), "this month")),
            (r"(?:" + LAST + r") (?:" + MONTH_W + r")|(?:el |le )?(?:" + MONTH_W + r") (?:" + LAST + r")",
             lambda: (*month_range(t0.year - (t0.month == 1), (t0.month - 2) % 12 + 1), "last month")),
            (r"(?:" + THIS + r") (?:" + YEAR_W + r")",
             lambda: (date(t0.year, 1, 1), t0 + timedelta(days=1), f"this year ({t0.year})")),
            (r"(?:" + LAST + r") (?:" + YEAR_W + r")|(?:el |l )?(?:" + YEAR_W + r") (?:" + LAST + r")",
             lambda: (date(t0.year - 1, 1, 1), date(t0.year, 1, 1), f"last year ({t0.year - 1})")),
        ]
        for words, make in rel:
            m = re.search(r"(?<![a-z])(?:" + words + r")(?![a-z])", t)
            if m:
                ranges = [make()]
                take(m)
                break
    # Seasons: last summer, este verano, summer 2024, el verano pasado, summer
    if not ranges:
        m = (re.search(r"(?<![a-z])(?:(" + LAST + r"|" + THIS + r") )?(?:el |l |le )?(" + SEASON_ALT + r")"
                       r"(?: (" + LAST + r"))?(?: (?:de |of |del )?(\d{4}))?(?![a-z\d])", t))
        if m:
            months = SEASONS[m.group(2)]
            mod = m.group(1) or m.group(3) or ""
            if m.group(4):
                y = int(m.group(4)) + (1 if months == (12, 2) else 0)
                lo, hi = season_range(y, months)
                ranges = [(lo, hi, season_label(y, months))]
            else:
                every = back_from(t0, lambda y: (*season_range(y, months), season_label(y, months)))
                if re.fullmatch(LAST, mod):  # the last one that has ended
                    every = [r for r in every if r[1] <= t0] or every
                    ranges = every[:1]
                elif mod:  # this summer: the one of this year (the one going on, or the last one)
                    ranges = every[:1]
                else:
                    ranges = every
            take(m)
    # A month: August, agosto de 2024, August 2025
    if not ranges:
        m = re.search(r"(?<![a-z])(" + MONTH_ALT + r")(?: (?:de |of |del )?(\d{4}))?(?![a-z\d])", t)
        if m:
            mo = MONTH_WORDS[m.group(1)]
            if m.group(2):
                y = int(m.group(2))
                ranges = [(*month_range(y, mo), f"{MONTH_EN[mo - 1]} {y}")]
            else:
                ranges = back_from(t0, lambda y: (*month_range(y, mo), f"{MONTH_EN[mo - 1]} {y}"))
            take(m)
    # A year: 2025
    if not ranges:
        m = re.search(r"(?<!\d)(19[5-9]\d|20\d\d)(?!\d)", t)
        if m:
            y = int(m.group(1))
            ranges = [(date(y, 1, 1), date(y + 1, 1, 1), str(y))]
            take(m)
    return ranges, " ".join(t.split())


# --- Words, places and searching ------------------------------------------------------------

# Words that say nothing about which photos ("the photos of the beach")
STOP = {"the", "a", "an", "my", "of", "from", "for", "with", "in", "on", "at", "and", "or", "to", "by", "that",
        "these", "those", "this", "ones", "one", "all", "some", "me", "i", "we", "our", "taken", "took", "show",
        "see", "photo", "photos", "picture", "pictures", "pics", "pic", "image", "images", "shot", "shots",
        "la", "el", "los", "las", "lo", "de", "del", "en", "con", "y", "o", "mi", "mis", "un", "una", "unos",
        "unas", "que", "estas", "esas", "aquellas", "todas", "foto", "fotos", "fotografias", "imagenes", "hechas",
        "sacadas", "tomadas", "les", "des", "du", "le", "et", "avec", "mes", "die", "der", "das", "den", "dem",
        "und", "mit", "von", "vom", "im", "am", "bilder", "fotografie", "s"}
# A few words a place or an event is often named by, in several languages: a folder called "Playa 2025" is
# found when the user says "the beach". Only whole words of these are matched.
SAME = [
    {"beach", "beaches", "playa", "playas", "plage", "plages", "strand", "praia", "spiaggia"},
    {"sea", "mar", "mer", "meer", "ocean", "oceano", "seaside"},
    {"mountain", "mountains", "montana", "montanas", "sierra", "montagne", "berg", "berge", "monte"},
    {"snow", "nieve", "neige", "schnee", "ski", "esqui"},
    {"christmas", "xmas", "navidad", "navidades", "noel", "weihnachten"},
    {"birthday", "cumpleanos", "cumple", "anniversaire", "geburtstag"},
    {"wedding", "boda", "mariage", "hochzeit"},
    {"holiday", "holidays", "vacation", "vacations", "vacaciones", "vacances", "urlaub"},
    {"trip", "travel", "viaje", "viajes", "voyage", "reise"},
    {"party", "fiesta", "fiestas", "fete", "feier"},
    {"dog", "dogs", "perro", "perros", "chien", "hund"},
    {"cat", "cats", "gato", "gatos", "chat", "katze"},
    {"river", "rio", "riviere", "fluss"},
    {"lighthouse", "lighthouses", "faro", "faros", "phare", "leuchtturm"},
    {"lake", "lago", "lac"},
    {"garden", "jardin", "garten"},
    {"park", "parque", "parc"},
    {"school", "colegio", "escuela", "cole", "ecole", "schule"},
    {"home", "house", "casa", "maison"},
    {"family", "familia", "famille", "familie"},
    {"friends", "amigos", "amigas", "amis", "freunde"},
    {"kids", "children", "ninos", "hijos", "enfants", "kinder"},
    {"wallpaper", "wallpapers", "fondos", "fondo"},
    {"screenshot", "screenshots", "captura", "capturas", "pantallazo"},
]


def words_of(text):
    return [w for w in re.findall(r"[a-z0-9]+", fold(text or "")) if w not in STOP]


def path_words(rel):
    """The words of a photo's folders and name ('Playa 2025/IMG_0001.jpg': playa, 2025, img, 0001)."""
    return re.findall(r"[a-z0-9]+", fold(os.path.splitext(rel)[0]))


def matches(w, found):
    """Whether a word the user said is among a photo's words: the start of one of them, or one of the words
    that name the same thing (whole)."""
    if any(f.startswith(w) if len(w) >= 3 else f == w for f in found):
        return True
    if any(len(f) > 3 and w.startswith(f) for f in found):
        return True
    same = next((g for g in SAME if w in g), None)
    return bool(same) and any(f in same for f in found)


def search(words=None, when=None, folder_roots=None):
    """(photos found, what was looked for as words, the period taken or None, some?: not all the words were
    found). ValueError with a sentence for the agent if a date cannot be read."""
    t0 = today()
    ranges, left = read_period(when, t0) if when and str(when).strip() else ([], "")
    if left:
        raise ValueError(f"'{when}': could not read '{left}'. Give it as August, last summer, 2025, "
                         "agosto de 2024 or 2025-08-12")
    ws_text = words or ""
    if not ranges and ws_text:  # a date said among the words ("beach in August")
        ranges, ws_text = read_period(ws_text, t0)
    ws = words_of(ws_text)
    photos = scan(folder_roots or [photos_dir()])
    if ws:
        scored = [(sum(matches(w, path_words(p["rel"])) for w in ws), p) for p in photos]
        best = max((s for s, _ in scored), default=0)
        photos = [p for s, p in scored if best and s == best]
        some = 0 < best < len(ws)
    else:
        some = False
    period = None
    if ranges:
        def inside(p, lo, hi):
            return lo <= p["taken"].date() < hi
        period = next(((lo, hi, label) for lo, hi, label in ranges if any(inside(p, lo, hi) for p in photos)),
                      ranges[0]) + (len(ranges) > 1,)
        photos = [p for p in photos if inside(p, period[0], period[1])]
    return photos, ws, period, some


def folder_roots(folder):
    """The folder the user named, as a real path; ValueError if it is not one this application may look in
    (the user's home, and removable disks under /media, /run/media and /mnt)."""
    name = clean(folder)
    if not name:
        return None
    home = os.path.realpath(os.path.expanduser("~"))
    allowed = [home, "/media", "/run/media", "/mnt", photos_dir()]
    tries = []
    if name.startswith("~"):
        tries.append(os.path.expanduser(name))
    elif os.path.isabs(name):
        tries.append(name)
    else:
        tries.append(os.path.join(home, name))
        tries.append(os.path.join(photos_dir(), name))
        for base in (home, f"/media/{os.environ.get('USER', '')}", f"/run/media/{os.environ.get('USER', '')}",
                     "/media", "/mnt"):
            try:
                for d in sorted(os.listdir(base)):
                    if fold(d) == fold(name) and not d.startswith("."):
                        tries.append(os.path.join(base, d))
            except OSError:
                continue
    for path in tries:
        real = os.path.realpath(path)
        if os.path.isdir(real) and any(real == a or real.startswith(a.rstrip("/") + "/") for a in allowed):
            return [real]
    raise ValueError(f"There is no folder '{shown(name, 60)}' in the user's home or on a removable disk.")


# --- What the agent is told ---------------------------------------------------------------------

def taken_text(p):
    t = p["taken"]
    return f"{WEEKDAY_EN[t.weekday()]} {t:%Y-%m-%d %H:%M}"


def entry(p, n):
    e = {"n": n, "photo": shown_path(p["rel"]), "taken": taken_text(p)}
    if p["from"] != "exif":
        e["date_from"] = "file name" if p["from"] == "name" else "file time"
    if p.get("gps"):
        e["gps"] = f"{p['gps'][0]:.5f}, {p['gps'][1]:.5f}"
    return e


def caption(p):
    t = p["taken"]
    text = f"{WEEKDAY_EN[t.weekday()]} {t.day} {MONTH_EN[t.month - 1][:3]} {t.year} {t:%H:%M} · {shown_path(p['rel'])}"
    if p.get("gps"):
        text += f" · GPS {p['gps'][0]:.4f}, {p['gps'][1]:.4f}"
    return text


def span_text(photos):
    if not photos:
        return ""
    a, b = photos[0]["taken"].date(), photos[-1]["taken"].date()
    return f"{a:%Y-%m-%d}" if a == b else f"{a:%Y-%m-%d} to {b:%Y-%m-%d}"


def what_text(ws, period, album=None):
    parts = []
    if album:
        parts.append(f"album '{shown(album, 60)}'")
    if ws:
        parts.append("'" + " ".join(ws) + "'")
    if period:
        parts.append(period[2])
    return ", ".join(parts)


def dates_hint(photos):
    out = []
    if any(p["from"] == "file" for p in photos):
        out.append("Some dates are the file's time (the photo has no date of its own): it may be when it was "
                   "copied, not when it was taken.")
    if any(p.get("gps") for p in photos):
        out.append("A GPS position is coordinates only: there is no map here to name the place.")
    return " ".join(out)


# --- The photos found last ---------------------------------------------------------------------

def remember(photos, what):
    if from_window():
        return
    data = {"what": what, "paths": [p["path"] for p in photos]}
    try:
        old = json.loads(read_file(last_path()))
    except (OSError, ValueError, UnicodeDecodeError):
        old = None
    if old == data:
        try:  # the same ones again: they are still the last found, newer than the photo edited before
            os.utime(last_path())
        except OSError:
            pass
        return
    try:
        real_dir(os.path.dirname(cache_dir()))
        real_dir(cache_dir())
        write_file(last_path(), json.dumps(data, ensure_ascii=False))
    except OSError:
        pass


RECALL_S = 30 * 60   # the photos found last are "these" for half an hour, not for the next day


def newest_files(photos, n):
    """The n photos with the newest files (by the file's own time, not by when the picture says it was taken: a
    screenshot made now is the newest photo), oldest of them first."""
    def mtime(p):
        try:
            return os.lstat(p["path"]).st_mtime
        except OSError:
            return 0
    return sorted(photos, key=lambda p: (mtime(p), p["path"]))[-n:]


def recall():
    """(the photos found or shown last, what they were) or (None, None). Not after RECALL_S without finding,
    showing or using any (a number, an album): the list of a previous day is not what "these" means (9 Dec 2026:
    a show with no words put up a search of the day before). The window slides with each use (keep_recall)."""
    try:
        got = json.loads(read_file(last_path()))
        if time.time() - max(os.lstat(last_path()).st_mtime, float(got.get("used") or 0)) > RECALL_S:
            return None, None
        paths = [p for p in got.get("paths", []) if isinstance(p, str) and os.path.isabs(p)]
        return photos_at(paths), str(got.get("what") or "")
    except (OSError, ValueError, UnicodeDecodeError, AttributeError):
        return None, None


def keep_recall():
    """The list found last was used: its half hour starts again. Kept inside the file ("used"), not in its
    modification time, which says when the list was made (which_photo compares it with the photo being edited)."""
    if from_window():
        return
    try:
        path = last_path()
        st = os.lstat(path)
        got = json.loads(read_file(path))
        got["used"] = time.time()
        write_file(path, json.dumps(got, ensure_ascii=False))
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    except (OSError, ValueError, UnicodeDecodeError, AttributeError):
        pass


def pick(photos, numbers):
    """The photos these numbers name ("2", "1-5", "1 3 7", "all"); ValueError with a sentence otherwise."""
    text = fold(numbers or "").strip()
    if not text or text in ("all", "todas", "todos", "toutes", "tous", "alle", "these", "estas", "everything"):
        return list(photos)
    picked = []
    for a, b in re.findall(r"(\d+)(?:\s*(?:-|to|a|al|hasta|bis)\s*(\d+))?", text):
        lo, hi = int(a), int(b or a)
        if lo > hi:
            lo, hi = hi, lo
        if lo < 1 or hi > len(photos):
            raise ValueError(f"There are {len(photos)} photos: numbers go from 1 to {len(photos)}.")
        for k in range(lo, hi + 1):
            if photos[k - 1] not in picked:
                picked.append(photos[k - 1])
    if not picked:
        raise ValueError("Give the photos' numbers (2, 1-5, 1 3 7) or all.")
    return picked


# --- Albums ------------------------------------------------------------------------------------

def album_file(name):
    """The file of an album called so: what a file name cannot hold is left out."""
    base = re.sub(r"[/\\:*?\"<>|]", " ", clean(name))
    base = " ".join(base.split()).strip(" .")[:80].strip(" .")
    return base + ".m3u8" if base else None


def read_album(path):
    """(its name, the paths of its photos) of an album file."""
    name, paths = os.path.splitext(os.path.basename(path))[0], []
    for line in read_file(path).splitlines():
        line = line.strip().lstrip("﻿")
        if line.startswith("#PLAYLIST:"):
            name = clean(line[10:]) or name
        elif line and not line.startswith("#"):
            if line.startswith("file://"):
                line = re.sub(r"%([0-9A-Fa-f]{2})", lambda m: chr(int(m.group(1), 16)), line[7:])
            paths.append(os.path.normpath(line if os.path.isabs(line) else os.path.join(os.path.dirname(path), line)))
    return name, paths


def album_text(name, paths):
    folder = albums_dir()
    root = photos_dir().rstrip("/") + "/"
    lines = ["#EXTM3U", f"#PLAYLIST:{clean(name)}"]
    for p in paths:
        lines.append(os.path.relpath(p, folder) if p.startswith(root) else p)
    return "\n".join(lines) + "\n"


def all_albums():
    """[{"name", "file", "path", "paths"}] of the albums there are, by name; a link or a file that cannot be read
    is left out."""
    folder = albums_dir()
    out = []
    try:
        names = sorted(os.listdir(folder)) if stat.S_ISDIR(os.lstat(folder).st_mode) else []
    except OSError:
        names = []
    for f in names:
        if f.startswith(".") or os.path.splitext(f)[1].lower() not in (".m3u8", ".m3u"):
            continue
        path = os.path.join(folder, f)
        try:
            if not stat.S_ISREG(os.lstat(path).st_mode):
                continue
            name, paths = read_album(path)
        except (OSError, UnicodeDecodeError):
            continue
        out.append({"name": name, "file": f, "path": path, "paths": paths})
    out.sort(key=lambda a: fold(a["name"]))
    return out


def find_album(albums, album):
    """(the album meant, error). It is named as the user said it: its name, or a few words of it."""
    key = fold(clean(album))
    hit = [a for a in albums if fold(a["name"]) == key or fold(os.path.splitext(a["file"])[0]) == key]
    if not hit:
        ws = words_of(album) or re.findall(r"[a-z0-9]+", key)
        if ws:
            scored = [(sum(matches(w, re.findall(r"[a-z0-9]+", fold(a["name"]))) for w in ws), a) for a in albums]
            best = max((s for s, _ in scored), default=0)
            hit = [a for s, a in scored if best and s == best]
    if len(hit) == 1:
        return hit[0], None
    names = [shown(a["name"], 60) for a in (hit or albums)][:20]
    if hit:
        return None, fail("AMBIGUOUS", "Several albums have those words: ask the user which one.",
                          {"albums": names})
    return None, fail("NOT_FOUND", "There is no album called so." + (" The albums are listed here." if names else
                                                                     " There are no albums yet."),
                      {"albums": names})


def rev_of(path):
    try:
        return hashlib.sha1(read_bytes(path)).hexdigest()[:12]
    except OSError:
        return ""


def keep_version(files):
    """Keeps, as one version, these album files as they are now (None: not there yet); returns its name.
    Undo puts them back."""
    folder = real_dir(versions_dir())
    kept = {}
    for f in files:
        try:
            kept[f] = read_file(os.path.join(albums_dir(), f))
        except FileNotFoundError:
            kept[f] = None
    base, n = time.strftime("%Y%m%d-%H%M%S"), 0
    while os.path.lexists(os.path.join(folder, f"{base}-{n:02d}.json")):
        n += 1
    stamp = f"{base}-{n:02d}"
    write_file(os.path.join(folder, stamp + ".json"), json.dumps({"albums": kept}, ensure_ascii=False))
    files_now = sorted(f for f in os.listdir(folder) if f.endswith(".json"))
    young = time.time() - RECENT
    for old in files_now[:-MAX_VERSIONS]:
        if made_at(old) < young:
            os.remove(os.path.join(folder, old))
    files_now = sorted(f for f in os.listdir(folder) if f.endswith(".json"))
    for old in files_now[:-CEILING]:
        os.remove(os.path.join(folder, old))
    return stamp


def made_at(name):
    try:
        return time.mktime(time.strptime(name[:15], "%Y%m%d-%H%M%S"))
    except ValueError:
        return 0


def albums_ready():
    """None, or the answer to give when the albums' folder is not a real folder."""
    for folder in (photos_dir(), albums_dir()):
        if os.path.lexists(folder) and not stat.S_ISDIR(os.lstat(folder).st_mode):
            return fail("NOT_A_FOLDER", f"{folder} is not a folder of its own (a link?): albums are not written "
                                        "through it.")
    return None


def save_album(file, name, paths):
    real_dir(photos_dir())
    real_dir(albums_dir())
    path = os.path.join(albums_dir(), file)
    if os.path.lexists(path) and not stat.S_ISREG(os.lstat(path).st_mode):
        raise OSError(f"{file} is not a file of its own")
    write_file(path, album_text(name, paths))
    return path


# --- Capabilities ------------------------------------------------------------------------------

WORDS = {"type": "string", "title": "words",
         "description": "what the photos are of, or where, as the user said it: beach, Ana's birthday, Paris (a "
                        "date among the words, like August, is read too)"}
WHEN = {"type": "string", "title": "when",
        "description": "when they were taken, as the user said it: August, last summer, 2025, agosto de 2024, "
                       "12 August 2025"}
FOLDER = {"type": "string", "title": "folder",
          "description": "only if the user named a folder to look in instead of Pictures: Downloads, /media/usb"}
ALBUM = {"type": "string", "title": "album", "description": "the album's name, as the user said it"}
NUMBERS = {"type": "string", "title": "numbers",
           "description": "which of the photos found or shown last: their numbers (2, 1-5, 1 3 7) or all; "
                          "without it, all of them"}
WHAT_NEXT = ("To put them on the screen: photos.show. To make an album with them: photos.album_add with its name "
             "(numbers to take only some).")
ALBUM_STATE = {"call": "state", "args": {"album": "$result.data.file"},
               "expect": {"ok": True, "data": {"exists": "$result.data.exists", "rev": "$result.data.rev"}}}


def looked_for(words, when, folder):
    """(photos, words, period, some, error) of a search said in words."""
    try:
        roots = folder_roots(folder) if folder and str(folder).strip() else None
        photos, ws, period, some = search(words, when, roots)
    except ValueError as e:
        return None, None, None, None, fail("BAD_ARGS", str(e))
    return photos, ws, period, some, None


@app.capability(
    risk="read", idempotent=True, name="find",
    description="find the user's photos by what or where they are of and by when they were taken (the beach, Ana's "
                "birthday, August, last summer, 2025): they come back numbered",
    params={"words": WORDS, "when": WHEN, "folder": FOLDER})
def find(words=None, when=None, folder=None):
    photos, ws, period, some, err = looked_for(words, when, folder)
    if err:
        return err
    if not ws and not period:  # nothing said: the newest ones
        photos = newest_files(photos, MAX_LIST)
    what = what_text(ws, period) or "the newest photos"
    remember(photos, what)
    data = {"looked_for": what, "photos": [entry(p, n) for n, p in enumerate(photos[:MAX_LIST], 1)],
            "total": len(photos)}
    if not photos:
        hint = ("No photo has those words in its folder or name" + (" on those dates" if period else "") +
                ". Try other words, or only a date. Places are found by the names of folders and files.")
        if period and ws:
            hint += " There may be photos with those words on other dates: photos.find with the words alone."
        return ok(data, say=f"No photos found ({what}).", hint=hint)
    hints = []
    if len(photos) > MAX_LIST:
        hints.append(f"There are {len(photos)}: the first {MAX_LIST} are written here; all of them are numbered "
                     "and can be shown or put in an album.")
    hints.append(WHAT_NEXT)
    if period and period[3]:
        hints.append(f"No year was said: these are of {period[2]}, the newest with photos. For another year, say it.")
    if some:
        hints.append("No photo has all those words: these have the most of them.")
    hints.append(dates_hint(photos))
    say = f"Found {len(photos)} photo{'s' if len(photos) != 1 else ''} ({what}), taken {span_text(photos)}."
    return ok(data, say=say, hint=" ".join(h for h in hints if h))


@app.capability(
    risk="read", idempotent=True, view=True, name="show",
    description="put photos on the user's screen when they ask to see them: the ones found last, some of them by "
                "number, an album, or photos by words and date",
    params={"words": WORDS, "when": WHEN, "folder": FOLDER,
            "album": {**ALBUM, "description": "an album to show, as the user said its name"},
            "numbers": {**NUMBERS, "description": "which ones: their numbers (3, 1-5) in the photos found or shown "
                                                  "last, or in the album; without it, all"}})
def show(words=None, when=None, folder=None, album=None, numbers=None):
    swapped = 0
    if album and str(album).strip():
        a, err = find_album(all_albums(), album)
        if err:
            return err
        photos, what = photos_at(a["paths"]), f"album '{shown(a['name'], 60)}'"
        title = shown(a["name"])
        missing = len(a["paths"]) - len(photos)
    elif any(v and str(v).strip() for v in (words, when, folder)):
        photos, ws, period, _, err = looked_for(words, when, folder)
        if err:
            return err
        what = what_text(ws, period)
        title, missing = what, 0
    else:
        photos, what = recall()
        if photos is None:
            if numbers and str(numbers).strip():
                # A number means one of a list the user has seen: with none, "number 1" would be the oldest of
                # the newest photos, not the one meant (run of 8 Dec 2026: the edited copy was asked for and an
                # older screenshot was shown)
                return fail("NOTHING_FOUND_YET", "There are no photos found or shown to take a number from: "
                                                 "nothing was put on the screen. Say which photo in words (words "
                                                 "of its name), or photos.find first; the copy being edited is "
                                                 "shown beside its original by photos.compare.")
            photos = newest_files(scan([photos_dir()]), MAX_LIST)
            what = "the newest photos"
        title, missing = what or "Photos", 0
    if numbers and str(numbers).strip():
        try:
            photos = pick(photos, numbers)
        except ValueError as e:
            return fail("BAD_ARGS", str(e))
        if not album and not any(v and str(v).strip() for v in (words, when, folder)):
            keep_recall()
            photos, swapped = edited_for_show(photos)
        what = f"{what}, number {numbers}" if what else f"number {numbers}"
        if swapped:
            what += " (the edited copy)"
    else:  # the whole set on show is what 'these' are now (one of them alone is not)
        if not album and not any(v and str(v).strip() for v in (words, when, folder)):
            # the photo edited last is shown as its edited copy here too, and the list remembered holds the copy:
            # remember() makes the list newer than the edit, so a later "show 1" would no longer swap it
            photos, swapped = edited_for_show(photos)
            if swapped:
                what = f"{what} (the edited copy)" if what else "the edited copy"
        remember(photos, what)
    if not photos:
        return ok({"looked_for": what, "photos": [], "total": 0}, say=f"No photos to show ({what}).",
                  hint="Nothing was put on the screen. Places are found by the names of folders and files.")
    parts = [{"ref": str(n), "text": caption(p), "image": p["path"]} for n, p in enumerate(photos[:MAX_VIEW], 1)]
    status = f"{len(photos)} photo{'s' if len(photos) != 1 else ''}, {span_text(photos)}"
    if len(photos) > MAX_VIEW:
        status += f" (the first {MAX_VIEW})"
    data = {"looked_for": what, "photos": [entry(p, n) for n, p in enumerate(photos[:MAX_LIST], 1)],
            "total": len(photos)}
    hints = ["They are on the user's screen now, with these numbers: no need to read them out."]
    if swapped:
        hints.insert(0, "It is the EDITED copy, not the original: photos.compare puts the original beside it.")
    if missing:
        hints.append(f"{missing} photo(s) of the album are no longer where the album says (moved or deleted); "
                     "photos.album_remove can take them out.")
    hints.append("To make an album with them: photos.album_add with its name." if not album else
                 "To take some out of the album: photos.album_remove with their numbers.")
    return ok(data, say=f"{len(photos)} photo{'s' if len(photos) != 1 else ''} on the screen: {what}.",
              hint=" ".join(hints),
              view={"kind": "document", "title": title or "Photos", "status": status, "parts": parts})


@app.capability(
    risk="read", idempotent=True, name="albums",
    description="the user's photo albums: their names and how many photos each has")
def albums():
    got = all_albums()
    data = {"albums": [{"name": shown(a["name"]), "photos": len(a["paths"])} for a in got]}
    if not got:
        return ok(data, say="There are no albums yet.",
                  hint="photos.album_add makes one with the photos found or shown last.")
    return ok(data, say=f"{len(got)} album{'s' if len(got) != 1 else ''}: " +
              ", ".join(f"{shown(a['name'], 40)} ({len(a['paths'])})" for a in got[:10]) +
              (f", and {len(got) - 10} more" if len(got) > 10 else "") + ".",
              hint="To see one: photos.show with album. To add photos to one: photos.album_add.")


@app.capability(
    risk="read", idempotent=True, listed=False, name="state",
    description="whether an album file is there and the mark of its content (for checks)",
    params={"album": {"type": "string"}}, required=["album"])
def state(album):
    file = os.path.basename(str(album))
    path = os.path.join(albums_dir(), file)
    try:
        exists = stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        exists = False
    if not exists:
        return ok({"file": file, "exists": False, "rev": ""})
    try:
        name, paths = read_album(path)
    except (OSError, UnicodeDecodeError):
        return fail("CANNOT_READ", "The album could not be read.")
    return ok({"file": file, "exists": True, "name": shown(name), "photos": len(paths), "rev": rev_of(path)})


@app.capability(
    risk="modify", name="album_add",
    description="put photos in an album, making the album if it is new: the photos found or shown last, all or "
                "some by their numbers (the photos are not moved or copied)",
    params={"album": ALBUM, "numbers": NUMBERS},
    required=["album"], postcondition=ALBUM_STATE, undo=True)
def album_add(album, numbers=None):
    err = albums_ready()
    if err:
        return err
    last, what = recall()
    if not last:
        return fail("NOTHING_FOUND_YET", "There are no photos found or shown to put in it: photos.find first, then "
                                         "photos.album_add.")
    try:
        chosen = pick(last, numbers)
    except ValueError as e:
        return fail("BAD_ARGS", str(e))
    keep_recall()
    got = all_albums()
    key = fold(clean(album))
    a = next((x for x in got if fold(x["name"]) == key or fold(os.path.splitext(x["file"])[0]) == key), None)
    new = a is None
    if new:
        file, name, paths = album_file(album), clean(album), []
        if not file:
            return fail("BAD_ARGS", "Give the album a name.")
        if any(x["file"] == file for x in got):
            return fail("AMBIGUOUS", "There is an album with that file name already: ask the user for another name.")
    else:
        file, name, paths = a["file"], a["name"], list(a["paths"])
    added = [p["path"] for p in chosen if p["path"] not in paths]
    if len(paths) + len(added) > MAX_ALBUM:
        return fail("TOO_MANY", f"An album holds at most {MAX_ALBUM} photos.")
    try:
        version = keep_version([file])
        path = save_album(file, name, paths + added)
    except OSError as e:
        return fail("CANNOT_WRITE", f"The album could not be written: {e}")
    hints = []
    already = len(chosen) - len(added)
    if already:
        hints.append(f"{already} of them were in it already.")
    if new and got:
        hints.append("It is a new album. If the user meant one there already (" +
                     ", ".join(shown(x["name"], 40) for x in got[:8]) + "), undo and use its name.")
    total = len(paths) + len(added)
    say = (f"New album '{shown(name, 60)}' with {len(added)} photo{'s' if len(added) != 1 else ''}." if new else
           f"Added {len(added)} photo{'s' if len(added) != 1 else ''} to '{shown(name, 60)}': {total} now.")
    return ok({"album": shown(name), "file": file, "exists": True, "added": len(added), "photos": total,
               "rev": rev_of(path), "from": what}, say=say, hint=" ".join(hints) or None,
              undo={"call": "revert", "args": {"version": version}})


@app.capability(
    risk="modify", name="album_remove",
    description="take photos out of an album by their numbers in it (the photos themselves stay where they are)",
    params={"album": ALBUM,
            "numbers": {"type": "string", "title": "numbers",
                        "description": "their numbers in the album, as photos.show with the album gives them: 2, "
                                       "1-5, 1 3 7"}},
    required=["album", "numbers"], postcondition=ALBUM_STATE, undo=True)
def album_remove(album, numbers):
    err = albums_ready()
    if err:
        return err
    a, err = find_album(all_albums(), album)
    if err:
        return err
    # The numbers are the album's own order, missing photos included (they are the ones to take out, often)
    items = [{"path": p} for p in a["paths"]]
    try:
        chosen = {it["path"] for it in pick(items, numbers)}
    except ValueError as e:
        return fail("BAD_ARGS", str(e).replace("photos:", "photos in the album:"))
    left = [p for p in a["paths"] if p not in chosen]
    if not left:
        return fail("WOULD_EMPTY", "That would take every photo out of the album, so nothing was changed. To get rid "
                                   "of the album: photos.album_delete (the photos stay).")
    try:
        version = keep_version([a["file"]])
        path = save_album(a["file"], a["name"], left)
    except OSError as e:
        return fail("CANNOT_WRITE", f"The album could not be written: {e}")
    gone = len(a["paths"]) - len(left)
    return ok({"album": shown(a["name"]), "file": a["file"], "exists": True, "removed": gone, "photos": len(left),
               "rev": rev_of(path)},
              say=f"Took {gone} photo{'s' if gone != 1 else ''} out of '{shown(a['name'], 60)}': {len(left)} left.",
              hint="The photos themselves are where they were. The numbers of the others have moved up: "
                   "photos.show with the album gives them again.",
              undo={"call": "revert", "args": {"version": version}})


def preview_album_delete(album):
    a, err = find_album(all_albums(), album)
    if err:
        return err
    n = len(a["paths"])
    return ok({"will": f"Delete the album '{shown(a['name'], 60)}' ({n} photo{'s' if n != 1 else ''}; the photos "
                       "themselves stay where they are)", "args": {"album": a["name"]}})


@app.capability(
    risk="delete", name="album_delete",
    description="delete an album: the list goes, its photos stay where they are",
    params={"album": ALBUM}, required=["album"], preview=preview_album_delete, postcondition=ALBUM_STATE, undo=True)
def album_delete(album):
    err = albums_ready()
    if err:
        return err
    a, err = find_album(all_albums(), album)
    if err:
        return err
    try:
        version = keep_version([a["file"]])
        os.remove(a["path"])
    except OSError as e:
        return fail("CANNOT_WRITE", f"The album could not be deleted: {e}")
    return ok({"album": shown(a["name"]), "file": a["file"], "exists": False, "rev": ""},
              say=f"Deleted the album '{shown(a['name'], 60)}'; its photos are where they were.",
              undo={"call": "revert", "args": {"version": version}})


@app.capability(
    risk="modify", listed=False, name="revert",
    description="put the albums a change touched back as they were (what undo calls)",
    params={"version": {"type": "string"}}, required=["version"], undo=True)
def revert(version):
    path = os.path.join(versions_dir(), os.path.basename(str(version)) + ".json")
    if os.path.islink(versions_dir()) or os.path.islink(path):
        return fail("NO_SUCH_VERSION", "That version is no longer kept.", {"version": version})
    try:
        kept = json.loads(read_file(path))["albums"]
        if not isinstance(kept, dict):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        return fail("NO_SUCH_VERSION", "That version is no longer kept.", {"version": version})
    err = albums_ready()
    if err:
        return err
    kept = {f: t for f, t in kept.items() if isinstance(f, str) and f == os.path.basename(f) and not f.startswith(".")
            and os.path.splitext(f)[1].lower() in (".m3u8", ".m3u") and (t is None or isinstance(t, str))}
    try:
        stamp = keep_version(list(kept))
        names = []
        for f, text in kept.items():
            target = os.path.join(albums_dir(), f)
            if text is None:
                if os.path.lexists(target) and stat.S_ISREG(os.lstat(target).st_mode):
                    os.remove(target)
                names.append(f"'{shown(os.path.splitext(f)[0], 60)}' (gone again)")
            else:
                real_dir(photos_dir())
                real_dir(albums_dir())
                if os.path.lexists(target) and not stat.S_ISREG(os.lstat(target).st_mode):
                    raise OSError(f"{f} is not a file of its own")
                write_file(target, text)
                names.append(f"'{shown(read_album(target)[0], 60)}'")
    except OSError as e:
        return fail("CANNOT_WRITE", f"The album could not be put back: {e}")
    return ok({"version": version, "albums": sorted(kept)},
              say=f"Back as it was before: {', '.join(names) or 'nothing to change'}.",
              undo={"call": "revert", "args": {"version": stamp}})


# --- Editing -----------------------------------------------------------------------------------
# An edit is a copy: the photo itself is never written. The steps asked for a photo are kept in Falken's state
# folder (photos/edits/<id>.json, id: a mark of the photo's path), and the copy, "<name>-edited.<ext>" beside the
# photo (or in Pictures/Edited when its folder cannot be written, a USB stick), is made again from the photo with
# all of them each time. Every edit keeps the steps as they were before it, and undo puts them back: one edit at a
# time, back to no copy at all. Each call leaves a line in Falken's photos.log: what kind of edit, how it ended, the
# seconds and the sizes; never a name, a caption or a place (docs/TRACES.md of OSYR).

MAX_STEPS = 40           # edits of one photo
MAX_STATES = 60          # earlier states of one photo kept for undo
MAX_PHOTO = 64 << 20     # bytes of a photo to edit
TRACE_MAX = 256 * 1024
EDITED = "-edited"
TRACE_EVENTS = {"edit", "revert", "compare"}
TRACE_CODE = re.compile(r"[A-Z_]{2,30}")


def falken_state():
    return os.environ.get("FALKEN_STATE") or os.path.join(
        os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state"), "falken")


def edits_dir():
    return os.path.join(falken_state(), "photos", "edits")


def editing_path():
    return os.path.join(falken_state(), "photos", "editing.json")


def private_dir(path):
    """Falken's state folders, made private (0700) if they are not there; a link or a file in their place is
    refused."""
    parts = []
    while path and not os.path.lexists(path):
        parts.append(path)
        path = os.path.dirname(path)
    for p in reversed(parts):
        os.mkdir(p, 0o700)
    real_dir(parts[0] if parts else path)
    return parts[0] if parts else path


def trace(event, code, seconds, **extra):
    """One line in photos.log (Falken's state folder): fixed words and numbers only. A write that fails is
    skipped: a trace never costs the edit its work."""
    entry = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event if event in TRACE_EVENTS else "?",
             "code": code if isinstance(code, str) and TRACE_CODE.fullmatch(code) else "?",
             "s": round(float(seconds), 2)}
    for k, v in extra.items():
        if k in ("w", "h", "kb", "steps") and isinstance(v, int) and not isinstance(v, bool):
            entry[k] = v
        elif k in ("format", "from_format") and v in ("jpeg", "png", "webp", "gif", "bmp", "tiff", "mpo", "?"):
            entry[k] = v
        elif k == "ops" and isinstance(v, list):
            entry[k] = ",".join(o for o in v if o in OPS)[:200]
        elif k == "gps" and v in ("kept", "removed", "none"):
            entry[k] = v
        elif k == "error" and isinstance(v, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]{0,60}", v):
            entry[k] = v
        elif k == "where" and isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_.:> -]{1,160}", v):
            entry[k] = v
        elif k == "engine" and isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_. -]{1,30}", v):
            entry[k] = v
    path = os.path.join(falken_state(), "photos.log")
    try:
        private_dir(falken_state())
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


OPS = {"crop", "rotate", "straighten", "flip", "light", "contrast", "saturation", "auto", "look", "blur", "text",
       "size", "format", "remove_location", "start_over", "undo"}


def where_it_broke(e):
    return " > ".join(f"{os.path.basename(f.filename)}:{f.lineno}" for f in traceback.extract_tb(e.__traceback__)[-4:])


def traced(event):
    """Every call of an editing capability leaves its line, a crash too (its kind and where, then it goes on up)."""
    def wrap(fn):
        def run(*args, **kw):
            if from_window():  # the window's own calls, again and again: not the user's, not traced
                return fn(*args, **kw)
            t0 = time.monotonic()
            got = {"ops": [k for k, v in kw.items() if v not in (None, False, "")]}
            try:
                r = fn(*args, **kw)
            except Exception as e:
                trace(event, "CRASH", time.monotonic() - t0, error=type(e).__name__, where=where_it_broke(e), **got)
                raise
            info = (r.data or {}).get("_trace", {}) if isinstance(r.data, dict) else {}
            if isinstance(r.data, dict):
                r.data.pop("_trace", None)
            trace(event, r.code, time.monotonic() - t0, **{**got, **info})
            return r
        run.__name__ = fn.__name__
        run.__doc__ = fn.__doc__
        return run
    return wrap


def why(e):
    """An error said without the paths it may carry (a folder of the user's): its system reason, or a fixed word."""
    return e.strerror if isinstance(e, OSError) and e.strerror else "the folder could not be written"


def edit_id(original):
    return hashlib.sha1(os.path.abspath(original).encode("utf-8", "surrogateescape")).hexdigest()[:16]


def history_path(hid):
    return os.path.join(edits_dir(), os.path.basename(str(hid)) + ".json")


def load_history(hid, original=None):
    try:
        h = json.loads(read_file(history_path(hid)))
        if isinstance(h, dict) and h.get("v") == 1 and isinstance(h.get("steps"), list) and \
                isinstance(h.get("original"), str):
            h.setdefault("out", {})
            h.setdefault("states", [])
            return h
    except (OSError, ValueError, UnicodeDecodeError):
        pass
    if original is None:
        return None
    return {"v": 1, "original": original, "steps": [], "out": {}, "output": None, "sha": None, "states": []}


def save_history(hid, h):
    private_dir(edits_dir())
    h["states"] = h["states"][-MAX_STATES:]
    write_file(history_path(hid), json.dumps(h, ensure_ascii=False))


def all_histories():
    try:
        names = os.listdir(edits_dir())
    except OSError:
        return []
    out = []
    for n in sorted(names):
        if n.endswith(".json"):
            h = load_history(n[:-5])
            if h:
                out.append((n[:-5], h))
    return out


def sha_of(path):
    try:
        return hashlib.sha256(read_bytes(path)).hexdigest()
    except OSError:
        return None


def ours(h):
    """Whether the edited copy is still the one this application wrote (nobody changed or replaced it)."""
    return bool(h.get("output")) and h.get("sha") is not None and sha_of(h["output"]) == h["sha"]


def original_of(path):
    """(the photo an edited copy was made from, its id) or (the path itself, its id)."""
    for hid, h in all_histories():
        if h.get("output") == path and ours(h):
            return h["original"], hid
    return path, edit_id(path)


def editing_now():
    """(the photo edited last, when) or (None, 0)."""
    try:
        got = json.loads(read_file(editing_path()))
        if isinstance(got.get("photo"), str) and os.path.isabs(got["photo"]):
            return got["photo"], float(got.get("t", 0))
    except (OSError, ValueError, UnicodeDecodeError, AttributeError, TypeError):
        pass
    return None, 0


def last_time():
    try:
        return os.lstat(last_path()).st_mtime
    except OSError:
        return 0


def edited_for_show(picked):
    """(the photos to put on the screen, how many of them are an edited copy). 12 Dec 2026 (pilot 5): after
    photos.edit, "photos.show 1" showed the original from the list found before the edit while the assistant said
    it showed the edit. The photo edited last, picked from a list found before that edit, is shown as its edited
    copy (when this application still owns it); a photo edited earlier is shown as it is."""
    editing, at = editing_now()
    if not editing or at < last_time():
        return picked, 0
    out, n = [], 0
    for p in picked:
        if p["path"] == editing:
            h = load_history(edit_id(editing))
            if h and h.get("output") and os.path.lexists(h["output"]) and ours(h):
                copy = photos_at([h["output"]])
                if copy:
                    out.append(copy[0])
                    n += 1
                    continue
        out.append(p)
    return out, n


def which_photo(photo):
    """(the path of the photo meant, error). It is a number of the photos found or shown last, words that name
    one photo, or nothing: the photo being edited, or the only one found or shown last."""
    said = clean(photo or "")
    if said and re.fullmatch(r"\d+", said.strip()):
        last, _ = recall()
        if not last:
            return None, fail("NOTHING_FOUND_YET", "There are no photos found or shown to take a number from: "
                                                   "photos.find first, or say which photo in words.")
        try:
            path = pick(last, said)[0]["path"]
            keep_recall()
            return path, None
        except ValueError as e:
            return None, fail("BAD_ARGS", str(e))
    if said:
        try:
            found, ws, period, some = search(said, None, None)
        except ValueError as e:
            return None, fail("BAD_ARGS", str(e))
        found = [p for p in found if not os.path.splitext(p["path"])[0].endswith(EDITED)] or found
        if len(found) == 1:
            return found[0]["path"], None
        if not found:
            return None, fail("NOT_FOUND", f"No photo has the words '{shown(said, 60)}' in its folder or name. "
                                           "photos.find with other words, then the photo's number.")
        remember(found, what_text(ws, period))
        return None, fail("WHICH_PHOTO", f"{len(found)} photos have those words: ask the user which one (or show them "
                                         "with photos.show), then give its number.",
                          {"photos": [entry(p, n) for n, p in enumerate(found[:MAX_LIST], 1)]})
    editing, at = editing_now()
    last, _ = recall()
    if editing and os.path.lexists(editing) and (at >= last_time() or not last):
        return editing, None
    if last and len(last) == 1:
        return last[0]["path"], None
    if last:
        return None, fail("WHICH_PHOTO", f"Which of the {len(last)} photos found or shown last? Give its number.",
                          {"photos": [entry(p, n) for n, p in enumerate(last[:MAX_LIST], 1)]})
    return None, fail("WHICH_PHOTO", "Say which photo: its words (the beach, Ana's birthday) or, after photos.find, "
                                     "its number.")


def steps_asked(crop=None, rotate=None, straighten=None, flip=None, light=None, contrast=None, saturation=None,
                auto=None, look=None, blur=None, text=None, text_at=None, text_color=None):
    """The steps these arguments ask for, in the order they are made. EditError for one that cannot be read."""
    steps = []
    if rotate not in (None, ""):
        kind, deg = pe.turn(str(rotate))
        if deg:
            steps.append({"op": kind, "deg": deg})
    if straighten not in (None, ""):
        try:
            deg = float(straighten)
        except (TypeError, ValueError):
            raise pe.EditError("BAD_ARGS", "straighten is a number of degrees, from -20 to 20.") from None
        if not -20 <= deg <= 20:
            raise pe.EditError("BAD_ARGS", "straighten is for a small tilt: from -20 to 20 degrees. To turn a "
                                           "photo on its side: rotate.")
        if deg:
            steps.append({"op": "straighten", "deg": round(deg, 2)})
    if flip:
        steps.append({"op": "flip", "dir": "v" if str(flip).startswith("v") else "h"})
    if crop not in (None, ""):
        part = pe.region(str(crop))
        if part.get("box") == [0.0, 0.0, 1.0, 1.0]:  # (run of 8 Dec 2026: "cropped to 100% x 100%", said as done)
            raise pe.EditError("BAD_ARGS", "That part is the whole photo: nothing would be cropped. Say which part "
                                           "to keep by its place (the right half, the top third, the middle 60%).")
        steps.append({"op": "crop", **part})
    if auto:
        steps.append({"op": "auto"})
    for op, value in (("light", light), ("contrast", contrast), ("saturation", saturation)):
        if value not in (None, ""):
            steps.append({"op": op, "f": pe.amount(str(value))})
    if look:
        steps.append({"op": "look", "as": "sepia" if str(look).startswith("sepia") else "bw"})
    if blur not in (None, ""):
        got = pe.region(str(blur), ratios=False)
        steps.append({"op": "blur", **got})
    if text not in (None, ""):
        words_ = clean(text)
        if not words_:
            raise pe.EditError("BAD_ARGS", "The text to write is empty.")
        if len(words_) > pe.MAX_TEXT:
            raise pe.EditError("BAD_ARGS", f"At most {pe.MAX_TEXT} characters of text fit on a photo.")
        step = {"op": "text", "text": words_, "at": clean(text_at or "")[:40]}
        if text_color not in (None, ""):
            colour = pe.colour_of(str(text_color))
            if colour is None:
                raise pe.EditError("BAD_ARGS", f"The text can be {', '.join(pe.COLOURS)}.")
            if colour != "white":
                step["color"] = colour
        steps.append(step)
    elif text_color not in (None, ""):
        raise pe.EditError("BAD_ARGS", "text_color is the colour of a text written with text: give the text too, or "
                                       "start_over and write it again in that colour.")
    return [s for s in steps if s]


def place_for(original, fmt, h):
    """Where the edited copy goes: the one written before if it is still ours and of this format, else
    '<name>-edited.<ext>' beside the photo (Pictures/Edited if that folder cannot be written), a free name."""
    ext = pe.EXT[fmt]
    if h.get("output") and os.path.splitext(h["output"])[1].lower() == ext and \
            (not os.path.lexists(h["output"]) or ours(h)):
        return h["output"]
    folder = os.path.dirname(original)
    if not (os.path.isdir(folder) and not os.path.islink(folder) and os.access(folder, os.W_OK)):
        folder = os.path.join(real_dir(photos_dir()), "Edited")
        real_dir(folder)
    stem = os.path.splitext(os.path.basename(original))[0]
    for n in range(1, 1000):
        path = os.path.join(folder, f"{stem}{EDITED}{'' if n == 1 else f'-{n}'}{ext}")
        if not os.path.lexists(path):
            return path
    raise OSError("no free name for the edited copy")


def write_new(path, data):
    """Writes a file that must not be there: through a name nobody can guess, then linked to its own name, which
    fails if anything is there by then (a file put there meanwhile is never replaced). OSError if it is."""
    tmp = f"{path}.{secrets.token_hex(6)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o666)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.link(tmp, path)
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass


def remove_ours(h):
    """Takes away the edited copy, if it is still the one written here (a copy someone changed stays)."""
    if h.get("output") and ours(h):
        os.remove(h["output"])
        return True
    return False


def make_copy(h):
    """Writes the edited copy of a history's steps: (path, info). EditError, OSError."""
    original = h["original"]
    try:
        st = os.lstat(original)
    except OSError:
        raise pe.EditError("NOT_FOUND", "The photo is not where it was (moved or deleted).") from None
    if not stat.S_ISREG(st.st_mode):
        raise pe.EditError("NOT_FOUND", "That is not a photo file of its own (a link?).")
    if st.st_size > MAX_PHOTO:
        raise pe.EditError("TOO_BIG", f"The photo is more than {MAX_PHOTO >> 20} MB: it is not edited here.")
    data = read_bytes(original, MAX_PHOTO + 1)
    if len(data) > MAX_PHOTO:  # (it grew after it was looked at)
        raise pe.EditError("TOO_BIG", f"The photo is more than {MAX_PHOTO >> 20} MB: it is not edited here.")
    body, info = pe.render(data, h["steps"], h["out"])
    path = place_for(original, info["format"], h)
    old = h.get("output") if h.get("output") != path else None
    if path == h.get("output") and ours(h):
        write_file(path, body)  # our own copy, checked: replaced in place
    else:
        write_new(path, body)
    if old and ours(h):
        os.remove(old)
    h["output"], h["sha"] = path, hashlib.sha256(body).hexdigest()
    return path, info


def snapshot(h):
    return {"steps": list(h["steps"]), "out": dict(h["out"]), "output": h.get("output"), "sha": h.get("sha")}


def keep_state(h):
    stamp = f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    h["states"].append({"id": stamp, **snapshot(h)})
    return stamp


def edit_rel(path):
    root = photos_dir()
    return shown_path(os.path.relpath(path, root) if path.startswith(root.rstrip("/") + "/") else os.path.basename(path))


def note_editing(original):
    try:
        private_dir(os.path.dirname(editing_path()))
        write_file(editing_path(), json.dumps({"photo": original, "t": time.time()}))
    except OSError:
        pass


def all_edits(h):
    """Every edit a photo's copy has now, in words."""
    edits = [pe.described(st) for st in h["steps"]]
    out = h.get("out") or {}
    if out.get("side") or out.get("kb") or out.get("factor"):
        edits.append("made smaller")
    if out.get("format"):
        edits.append(out["format"].upper())
    if out.get("no_gps"):
        edits.append("no location")
    return edits


EDITED_STATE = {"call": "edited", "args": {"id": "$result.data.id"},
                "expect": {"ok": True, "data": {"sha": "$result.data.sha"}}}
SIDE_WORDS = "the left half, the top, the centre, the top right corner, a bit tighter, without the bottom"


@app.capability(
    risk="modify", name="edit",
    description="edit a photo: crop, turn, straighten, mirror, light, contrast, colour, auto-improve, black and white "
                "or sepia, blur a part, write a caption, make it smaller to send (mail, WhatsApp, KB), another format, "
                "remove the location. Several at once. The photo stays as it is: the edit is a copy beside it, and "
                "each later edit changes that copy",
    params={
        "photo": {"type": "string", "title": "photo",
                  "description": "which photo: its number in the photos found or shown last, or words of its folder "
                                 "or name (the lighthouse); without it, the one being edited or the only one shown"},
        "crop": {"type": "string", "description": f"the part to keep, in words: {SIDE_WORDS}; or a shape: square, "
                                                  "16:9, 4:3, 9:16 (with left, right, top or bottom to say where)"},
        "rotate": {"type": "string", "description": "right, left, upside down, or degrees (90, 180; a small angle "
                                                    "like 3 straightens)"},
        "straighten": {"type": "number", "description": "degrees to straighten a tilted horizon, -20 to 20 "
                                                        "(positive turns it clockwise); the edges are trimmed"},
        "flip": {"type": "string", "enum": ["horizontal", "vertical"],
                 "description": "mirror it (horizontal) or flip it upside down (vertical)"},
        "light": {"type": "string", "description": "brightness: more, a bit more, much less, less dark, +20%, -10%"},
        "contrast": {"type": "string", "description": "contrast, said the same way"},
        "saturation": {"type": "string", "description": "how strong the colours are, said the same way"},
        "auto": {"type": "boolean", "description": "auto-improve: levels and colour balance"},
        "look": {"type": "string", "enum": ["black_and_white", "sepia"]},
        "blur": {"type": "string", "description": f"a part to blur, in words: {SIDE_WORDS}, all"},
        "text": {"type": "string", "description": "a caption to write on the photo"},
        "text_at": {"type": "string", "description": "where the caption goes: bottom (without it), top, centre, "
                                                    "bottom left... (a place of the photo: things in it are not "
                                                    "seen here)"},
        "text_color": {"type": "string", "enum": list(pe.COLOURS),
                       "description": "the caption's colour; without it, white with a dark outline"},
        "size": {"type": "string", "description": "smaller, to send or keep: for mail, for WhatsApp, the longest "
                                                  "side in pixels (1600), at most so many KB (500 KB), half"},
        "format": {"type": "string", "enum": ["jpeg", "png", "webp"],
                   "description": "the copy's format (convert); without it, the photo's own"},
        "remove_location": {"type": "boolean",
                            "description": "take the GPS position out of the copy (only when the user asks)"},
        "start_over": {"type": "boolean", "description": "drop the earlier edits of this photo first, start again "
                                                         "from the photo as it is"},
    },
    postcondition=EDITED_STATE, undo=True)
@traced("edit")
def edit(photo=None, crop=None, rotate=None, straighten=None, flip=None, light=None, contrast=None, saturation=None,
         auto=None, look=None, blur=None, text=None, text_at=None, size=None, format=None, remove_location=None,
         start_over=None, text_color=None):
    if not pe.available():
        return fail("NO_ENGINE", "Photo editing needs Pillow (python-pillow), which is not on this system. Tell the "
                                 "user it cannot be done here; finding and showing photos still work.")
    try:
        steps = steps_asked(crop, rotate, straighten, flip, light, contrast, saturation, auto, look, blur, text,
                            text_at, text_color)
        out = {}
        if size not in (None, ""):
            side, kb, factor = pe.size_wanted(str(size))
            out.update(side=side, kb=kb, factor=factor)
        if format:
            if format not in pe.FORMATS:
                raise pe.EditError("BAD_ARGS", "The formats are jpeg, png and webp.")
            out["format"] = format
        if remove_location:
            out["no_gps"] = True
    except pe.EditError as e:
        return fail(e.code, str(e))
    if not steps and not out and not start_over:
        return fail("BAD_ARGS", "Say what to change: crop, rotate, light, look, size, format, remove_location...")
    path, err = which_photo(photo)
    if err:
        return err
    original, hid = original_of(path)
    h = load_history(hid, original)
    if len(h["steps"]) + len(steps) > MAX_STEPS and not start_over:
        return fail("TOO_MANY", f"A photo keeps at most {MAX_STEPS} edits: start_over, then the edits wanted.")
    stamp = keep_state(h)
    before_out = dict(h["out"])
    if start_over:
        h["steps"], h["out"] = [], {}
        if not steps and not out:
            try:
                remove_ours(h)
                h["output"], h["sha"] = None, None
                save_history(hid, h)
            except OSError as e:
                return fail("CANNOT_WRITE", f"The edited copy could not be taken away: {why(e)}.")
            note_editing(original)
            return ok({"id": hid, "photo": edit_rel(original), "edits": [], "sha": "", "exists": False},
                      say=f"Back to {shown(os.path.basename(original), 60)} as it is: the edited copy is gone.",
                      hint="Undo brings the edits back.",
                      undo={"call": "edit_revert", "args": {"id": hid, "state": stamp}})
    h["steps"] = h["steps"] + steps
    if "side" in out or "kb" in out or "factor" in out:
        for k in ("side", "kb", "factor"):
            h["out"].pop(k, None)
    h["out"].update({k: v for k, v in out.items() if v is not None})
    try:
        written, info = make_copy(h)
        save_history(hid, h)
    except pe.EditError as e:
        return fail(e.code, str(e))
    except OSError as e:
        return fail("CANNOT_WRITE", f"The edited copy could not be written: {why(e)}.")
    note_editing(original)
    done = [pe.described(st) for st in steps]
    if out.get("factor") or out.get("side") or out.get("kb"):
        done.append(f"made smaller ({info['w']}x{info['h']}, {info['kb']} KB)")
    if out.get("format") and out["format"] != before_out.get("format"):
        done.append(f"saved as {out['format'].upper()}")
    if out.get("no_gps"):
        done.append("location removed" if info["gps"] == "removed" else "it had no location to remove")
    if start_over:
        done.insert(0, "earlier edits dropped")
    name = shown(os.path.basename(original), 60)
    say = (f"Edited a copy of {name}: {', '.join(done)}. Saved as {shown(os.path.basename(written), 60)}; the "
           "original is unchanged.")
    hints = ["photos.compare puts the before and after on the user's screen. Undo takes back this edit only."]
    if out.get("kb") and not info["met"]:
        hints.append(f"It could not be made as small as {out['kb']} KB without spoiling it: it is {info['kb']} KB.")
    if info["gps"] == "kept" and (out.get("kb") or out.get("side") or out.get("factor") or out.get("format")):
        hints.append("The copy still carries where it was taken (GPS): if it is going to be sent, offer to remove the "
                     "location (remove_location).")
    if info["gps"] == "removed":
        hints.append("The original photo keeps its location; send the copy.")
    data = {"id": hid, "photo": edit_rel(original), "edited": edit_rel(written),
            "edits": all_edits(h), "size": f"{info['w']}x{info['h']}", "kb": info["kb"],
            "format": info["format"], "location": info["gps"], "sha": h["sha"], "exists": True,
            "_trace": {"w": info["w"], "h": info["h"], "kb": info["kb"], "format": info["format"],
                       "from_format": info["from_format"], "gps": info["gps"], "steps": len(h["steps"]),
                       "engine": "pillow " + (pe.version() or "?")}}
    return ok(data, say=say, hint=" ".join(hints), undo={"call": "edit_revert", "args": {"id": hid, "state": stamp}})


@app.capability(
    risk="read", idempotent=True, listed=False, name="edited",
    description="whether a photo's edited copy is there and the mark of its content (for checks)",
    params={"id": {"type": "string"}}, required=["id"])
def edited(id):
    h = load_history(id)
    if h is None:
        return ok({"id": id, "exists": False, "sha": "", "edits": 0})
    exists = bool(h.get("output")) and os.path.lexists(h["output"])
    return ok({"id": id, "exists": exists, "sha": (sha_of(h["output"]) or "") if exists else "",
               "edits": len(h["steps"])})


@app.capability(
    risk="modify", listed=False, name="edit_revert",
    description="put a photo's edits back as they were before an edit (what undo calls)",
    params={"id": {"type": "string"}, "state": {"type": "string"}}, required=["id", "state"],
    postcondition=EDITED_STATE, undo=True)
@traced("revert")
def edit_revert(id, state):
    h = load_history(id)
    want = next((x for x in (h or {}).get("states", []) if isinstance(x, dict) and x.get("id") == state), None)
    if h is None or want is None:
        return fail("NO_SUCH_VERSION", "Those edits are no longer kept.", {"id": id})
    stamp = keep_state(h)
    h["steps"] = [s for s in want.get("steps", []) if isinstance(s, dict) and s.get("op") in OPS]
    h["out"] = want.get("out") if isinstance(want.get("out"), dict) else {}
    name = shown(os.path.basename(h["original"]), 60)
    try:
        if not h["steps"] and not h["out"]:
            gone = remove_ours(h)
            kept = h.get("output") if not gone and h.get("output") and os.path.lexists(h["output"]) else None
            h["output"], h["sha"] = None, None
            save_history(id, h)
            say = f"Back as it was: no edited copy of {name}."
            if kept:
                say += " (The copy had been changed by something else, so it was left where it is.)"
            note_editing(h["original"])
            return ok({"id": id, "photo": edit_rel(h["original"]), "edits": [], "sha": "", "exists": False},
                      say=say, undo={"call": "edit_revert", "args": {"id": id, "state": stamp}})
        written, info = make_copy(h)
        save_history(id, h)
    except pe.EditError as e:
        return fail(e.code, str(e))
    except OSError as e:
        return fail("CANNOT_WRITE", f"The edited copy could not be put back: {why(e)}.")
    note_editing(h["original"])
    edits = all_edits(h)
    return ok({"id": id, "photo": edit_rel(h["original"]), "edited": edit_rel(written), "edits": edits,
               "sha": h["sha"], "exists": True,
               "_trace": {"w": info["w"], "h": info["h"], "kb": info["kb"], "format": info["format"],
                          "steps": len(h["steps"])}},
              say=f"Took back the last edit of {name}. Its copy now has: {', '.join(edits)}.",
              undo={"call": "edit_revert", "args": {"id": id, "state": stamp}})


@app.capability(
    risk="read", idempotent=True, view=True, name="compare",
    description="put a photo and its edited copy side by side on the user's screen (before and after)",
    params={"photo": {"type": "string", "title": "photo",
                      "description": "which photo, as for photos.edit; without it, the one being edited"}})
@traced("compare")
def compare(photo=None):
    path, err = which_photo(photo)
    if err:
        return err
    original, hid = original_of(path)
    h = load_history(hid)
    if not h or not h.get("output") or not os.path.lexists(h["output"]):
        return fail("NOT_EDITED", "That photo has no edited copy yet: photos.edit makes one.")
    if not os.path.lexists(original):
        return fail("NOT_FOUND", "The photo is not where it was (moved or deleted); its edited copy is "
                                 f"{edit_rel(h['output'])}.")
    edits = all_edits(h)
    # (numbered: the view's margin holds four characters, and 'before' came out as 'fore'; demo of 8 Dec 2026. The
    # captions say which is which)
    parts = [{"ref": "1", "text": f"Before · {edit_rel(original)}", "image": original},
             {"ref": "2", "text": f"After · {edit_rel(h['output'])} · {', '.join(edits) or 'as it is'}",
              "image": h["output"]}]
    name = shown(os.path.basename(original), 60)
    return ok({"photo": edit_rel(original), "edited": edit_rel(h["output"]), "edits": edits},
              say=f"{name}: before and after on the screen.",
              hint="They are on the user's screen now. Undo (photos) takes back the last edit.",
              view={"kind": "document", "title": f"Before and after: {name}", "status": ", ".join(edits)[:120],
                    "parts": parts})


if __name__ == "__main__":
    app.run()
    sys.exit(0)
