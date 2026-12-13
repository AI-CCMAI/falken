"""The browser's downloads: a file of the web saved into the person's Downloads folder (browser.download).

The person asks for a file ("download the report on that page"); the application starts this program apart (python3
-I -B browser_download.py JOB), which fetches the file and writes how it went in the job's file, in the browser's
private runtime folder ($XDG_RUNTIME_DIR/falken/browser/downloads, which no page's sandbox sees). The application
waits for it a few seconds (a Falken application has 30 s to answer): a small file is told at once, a big one goes on
in the background and browser.downloads says when it is there.

What comes from the web is the web's, so:
- Only http:// and https://, at the start and after every redirect (at most REDIRECTS). The network is the
  browser's: the same proxy settings of the session (http_proxy, https_proxy, no_proxy, as WebKit reads them), and the
  same address rule in the chat (the address is the one the preview showed; a site the person did not type is asked).
- Only into Downloads (~/Downloads, or $DOWNLOADS_DIR): a real folder of this user's, never through a link. The
  name is the file's own (the server's Content-Disposition, else the address's last part) or the one asked for,
  cleaned to one plain file name: no folder, no hidden name, no character that does not show or turns text around,
  no '-' in front. A file that is there already is never replaced: the new one gets "name (2).ext".
- At most DOWNLOAD_MAX bytes, and never past leaving KEEP_FREE free on the disk; refused before a byte is written
  when the server says the size, cut and removed when it does not and goes past.
- Never executable (0644), whatever it is; a program or a script is named so, and nothing here or in the assistant
  runs it. It is written under a hidden temporary name and appears with its name only once whole.
- A trace line for every download and every refusal (browser-download.log in Falken's state folder): fixed words,
  sizes, seconds, an HTTP status, the kind of file; never an address or a name.
"""
import http.client
import ipaddress
import json
import os
import re
import secrets
import shlex
import signal
import socket
import ssl
import stat
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

DOWNLOAD_MAX = 1 << 30     # bytes of one file (1 GiB)
KEEP_FREE = 512 << 20      # bytes a download always leaves free on the disk
REDIRECTS = 5              # redirects followed
READ_WAIT = 30             # seconds a connection or one read may take
TOTAL_WAIT = 3600          # seconds a whole download may take
RUNNING_MAX = 3            # downloads at once
NAME_MAX = 120             # characters of a file name (the extension kept)
LOG_MAX = 64 * 1024        # bytes of browser-download.log (then .old)
CHUNK = 64 * 1024
SPACE_STEP = 8 << 20       # bytes written between two looks at the free space
PART_STALE = 600           # seconds after which a temporary file nobody writes is a leftover (swept)
PART_PREFIX = ".falken-download-"
JOBS_KEPT = 30             # job files kept in the runtime folder (the oldest that ended go first)
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15"

EVENTS = {"done", "refused", "failed"}
KINDS = ("pdf", "document", "image", "video", "audio", "archive", "program", "page", "text", "other")
CODE = re.compile(r"[A-Z][A-Z0-9_]{1,30}")
MIME = re.compile(r"[a-z0-9][a-z0-9.+-]{0,60}/[a-z0-9][a-z0-9.+-]{0,80}")
# Not in a file name (besides every character of categories NOT_SHOWN and the blank letters of BLANK): control
# characters, those that take no room or turn the direction of text, the separators, and the characters a shell reads
# (a name is put in hints and commands, which quote it too)
NOT_SHOWN = {"Cc", "Cf", "Co", "Cs", "Cn", "Zl", "Zp"}
BLANK = {0x115F, 0x1160, 0x3164, 0xFFA0, 0x2800, 0x180E, 0x034F}
SHELL_CHARS = set('"$`;|&<>\'')
NOT_IN_NAME = re.compile("[\x00-\x1f\x7f-\x9f­​-‏ -‮⁠-⁩﻿￹-￻/\\\\]")
DOC_EXTS = {".pdf", ".odt", ".docx", ".docm", ".doc", ".txt", ".md", ".rtf"}
OFFICE_ZIP_EXTS = {".docx", ".docm", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".epub"}
PROGRAM_EXTS = {".sh", ".bash", ".zsh", ".run", ".bin", ".exe", ".msi", ".bat", ".cmd", ".com", ".appimage", ".deb",
                ".rpm", ".apk", ".jar", ".desktop", ".ps1", ".vbs", ".py", ".pl", ".elf", ".flatpakref", ".snap"}
ARCHIVE_EXTS = {".zip", ".tar", ".gz", ".tgz", ".xz", ".txz", ".bz2", ".zst", ".7z", ".rar", ".iso"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".heic", ".avif", ".svg"}
VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v"}
AUDIO_EXTS = {".mp3", ".ogg", ".oga", ".opus", ".flac", ".wav", ".m4a", ".aac"}


class DownloadError(Exception):
    def __init__(self, code, hint=None, data=None):
        super().__init__(code)
        self.code, self.hint, self.data = code, hint, data or {}


# --- Where things go ----------------------------------------------------------------------------------------

def downloads_dir():
    return os.path.abspath(os.environ.get("DOWNLOADS_DIR") or os.path.join(os.path.expanduser("~"), "Downloads"))


def open_downloads():
    """A descriptor of the Downloads folder: made if it is not there; refused when it is a link or not a folder of
    this user's (everything after is written through this descriptor, so the folder cannot be swapped meanwhile)."""
    path = downloads_dir()
    try:
        os.mkdir(path, 0o755)
    except FileExistsError:
        pass
    except OSError as e:
        raise DownloadError("UNSAFE_DOWNLOADS", "The Downloads folder could not be made.", {"error": type(e).__name__})
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        raise DownloadError("UNSAFE_DOWNLOADS", "Downloads is not a folder of its own (a link, or a file): nothing "
                                                "is saved through it.")
    st = os.fstat(fd)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        os.close(fd)
        raise DownloadError("UNSAFE_DOWNLOADS", "Downloads is not a folder of this user's: nothing is saved there.")
    sweep(fd)
    return fd


def sweep(dfd):
    """Takes away the temporary files of downloads that ended without cleaning up (a power cut): those nobody has
    written for PART_STALE seconds. Never fails the download."""
    try:
        now = time.time()
        for f in os.listdir(dfd):
            if f.startswith(PART_PREFIX) and f.endswith(".part"):
                try:
                    st = os.lstat(f, dir_fd=dfd)
                    if stat.S_ISREG(st.st_mode) and now - st.st_mtime > PART_STALE:
                        os.unlink(f, dir_fd=dfd)
                except OSError:
                    pass
    except OSError:
        pass


def state_dir():
    return os.environ.get("FALKEN_STATE") or os.path.join(
        os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "falken")


def trace(event, code=None, seconds=None, size=None, status=None, redirects=None, kind=None):
    """One line in browser-download.log: fixed words and numbers only (never an address or a file's name). A write
    that fails is skipped: a trace never costs the download."""
    entry = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event if event in EVENTS else "?"}
    if code is not None:
        entry["code"] = code if isinstance(code, str) and CODE.fullmatch(code) else "?"
    if seconds is not None:
        entry["s"] = round(float(seconds), 2)
    if size is not None:
        entry["kb"] = int(size) // 1024
    if isinstance(status, int) and not isinstance(status, bool):
        entry["status"] = status
    if isinstance(redirects, int) and redirects:
        entry["redirects"] = redirects
    if kind is not None:
        entry["kind"] = kind if kind in KINDS else "?"
    try:
        os.makedirs(state_dir(), mode=0o700, exist_ok=True)
        path = os.path.join(state_dir(), "browser-download.log")
        try:
            if os.lstat(path).st_size > LOG_MAX:
                os.replace(path, path + ".old")
        except FileNotFoundError:
            pass
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o600)
        try:
            if stat.S_ISREG(os.fstat(fd).st_mode):
                os.write(fd, (json.dumps(entry) + "\n").encode())
        finally:
            os.close(fd)
    except OSError:
        pass


# --- Names and kinds ------------------------------------------------------------------------------------------

def clean_name(text):
    """One plain file name from what a server, an address or the model says (None when nothing is left): the last
    part of a path only, no character that does not show, no hidden name, no '-' in front, at most NAME_MAX
    characters with the extension kept."""
    t = unicodedata.normalize("NFC", str(text or ""))
    t = t.replace("\\", "/").rsplit("/", 1)[-1]
    t = NOT_IN_NAME.sub("", t)
    t = "".join(" " if unicodedata.category(c) == "Zs" else c for c in t
                if unicodedata.category(c) not in NOT_SHOWN and ord(c) not in BLANK
                and not 0xE0000 <= ord(c) <= 0xE007F and c not in SHELL_CHARS)
    t = " ".join(t.split())
    t = t.lstrip(" .-~").rstrip(" .")
    if not t or t in (".", ".."):
        return None
    base, ext = os.path.splitext(t)
    if len(ext) > 12 or not re.fullmatch(r"\.[\w+-]*", ext or "."):
        base, ext = t, ""
    if len(t) > NAME_MAX:
        base = base[:NAME_MAX - len(ext)]
    # (at most 240 bytes: the base is cut, the extension kept)
    while base and len((base + ext).encode("utf-8")) > 240:
        base = base[:-1]
    base = base.rstrip(" .")
    if not base:
        return None if not ext else "download" + ext
    return base + ext


def name_of_disposition(header):
    """The file name a Content-Disposition gives (filename* of RFC 6266 first), or None."""
    if not header:
        return None
    m = re.search(r"filename\*\s*=\s*([\w!#$%&+^`{}~.-]+)'[\w-]*'([^;\s]+)", header, re.I)
    if m:
        try:
            return urllib.parse.unquote(m.group(2), encoding=m.group(1), errors="replace")
        except LookupError:
            return urllib.parse.unquote(m.group(2), errors="replace")
    m = re.search(r'filename\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^;]+))', header, re.I)
    if m:
        return (m.group(1) if m.group(1) is not None else m.group(2)).replace('\\"', '"').strip()
    return None


def name_of_url(url):
    try:
        return urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1], errors="replace")
    except ValueError:
        return None


def chosen_name(asked, disposition, url, final_url, mime):
    """The name the file is saved with: the one asked for (its extension added from the file's own when it has
    none), else the server's, else the address's last part, else 'download' with an extension from its type."""
    own = clean_name(name_of_disposition(disposition)) or clean_name(name_of_url(final_url)) or \
        clean_name(name_of_url(url))
    if not own or "." not in own:
        ext = {"application/pdf": ".pdf", "text/html": ".html", "text/plain": ".txt", "image/png": ".png",
               "image/jpeg": ".jpg", "application/zip": ".zip"}.get(mime, "")
        own = (own or "download") + ext
    name = clean_name(asked)
    if name:
        if not os.path.splitext(name)[1]:
            name += os.path.splitext(own)[1]
        return name
    return own


def kind_of(head, name, mime):
    """What sort of file it is, from its first bytes, then its type and its extension (one of KINDS)."""
    ext = os.path.splitext(name)[1].lower()
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"\x7fELF") or head.startswith(b"MZ") or head.startswith(b"#!") or ext in PROGRAM_EXTS:
        return "program"
    if head.startswith((b"\x89PNG", b"\xff\xd8\xff", b"GIF8")) or (head[:4] == b"RIFF" and head[8:12] == b"WEBP"):
        return "image"
    if head.startswith(b"PK\x03\x04"):
        return "document" if ext in OFFICE_ZIP_EXTS else "archive"
    if head.startswith((b"\x1f\x8b", b"BZh", b"\xfd7zXZ", b"7z\xbc\xaf", b"Rar!", b"\x28\xb5\x2f\xfd")):
        return "archive"
    if head.startswith((b"ID3", b"OggS", b"fLaC")) or (head[:4] == b"RIFF" and head[8:12] == b"WAVE"):
        return "audio"
    if head.startswith(b"\x1aE\xdf\xa3") or head[4:8] == b"ftyp":
        return "audio" if ext in AUDIO_EXTS else "video"
    if ext in DOC_EXTS:
        return "pdf" if ext == ".pdf" else "document"
    for exts, kind in ((IMAGE_EXTS, "image"), (VIDEO_EXTS, "video"), (AUDIO_EXTS, "audio"), (ARCHIVE_EXTS, "archive")):
        if ext in exts:
            return kind
    if mime in ("text/html", "application/xhtml+xml") or ext in (".html", ".htm"):
        return "page"
    if mime.startswith("text/"):
        return "text"
    for prefix, kind in (("image/", "image"), ("video/", "video"), ("audio/", "audio")):
        if mime.startswith(prefix):
            return kind
    return "other"


def size_words(n):
    n = int(n or 0)
    if n < 1024:
        return f"{n} bytes"
    for unit in ("KB", "MB", "GB"):
        n /= 1024.0
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if n < 10 else f"{n:.0f} {unit}"
    return f"{n} bytes"


def how_to_open(kind, name):
    """What the assistant can do with the file next, with OSYR's own commands; never run it."""
    at = shlex.quote(f"~/Downloads/{name}")   # (quoted for a shell, as a command would take it)
    if kind in ("pdf", "document"):
        if os.path.splitext(name)[1].lower() in DOC_EXTS:
            return (f"documents.read with document {at} tells what it says; documents.show puts it on the "
                    "user's screen.")
        return f"It is in Downloads ({at}); osyr app run libreoffice opens it, if the user installed LibreOffice."
    if kind == "image":
        return "photos.show with folder Downloads puts it on the user's screen."
    if kind == "video":
        return "videos.play plays it (Videos looks in Downloads too)."
    if kind == "archive":
        return f"osyr files archive list {at} shows what is inside; osyr files archive extract unpacks it."
    if kind in ("text", "page"):
        return f"osyr files read {at} shows what it says."
    if kind == "program":
        return ("It is a program or a script: it was saved without permission to run, and the assistant never runs "
                "it. Whether to run it is the user's own decision, in a terminal.")
    return f"It is in Downloads ({at})."


# --- The fetch ------------------------------------------------------------------------------------------------

class Redirects(urllib.request.HTTPRedirectHandler):
    """Follows at most REDIRECTS redirects, only to http:// and https://."""
    max_redirections = REDIRECTS + 1   # (this class's own count refuses first, with its own code)

    def __init__(self):
        super().__init__()
        self.count = 0

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.lower().startswith(("http://", "https://")):
            raise DownloadError("BAD_REDIRECT", "The site sent the download to an address that is not http:// or "
                                                "https://: nothing was saved.")
        if req.full_url.lower().startswith("https://") and not newurl.lower().startswith("https://"):
            raise DownloadError("BAD_REDIRECT", "The site sent the download from https:// to plain http:// (it could "
                                                "be changed on the way): nothing was saved.")
        self.count += 1
        if self.count > REDIRECTS:
            raise DownloadError("TOO_MANY_REDIRECTS", "The site sent the download from address to address too many "
                                                      "times: nothing was saved.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def local_ip(ip):
    """Is this an address of this computer or of a local network (loopback, private, link-local, ULA, ...)?"""
    try:
        a = ipaddress.ip_address(str(ip).split("%", 1)[0])
    except ValueError:
        return True   # (not an address it can read: not taken for a public one)
    if getattr(a, "ipv4_mapped", None):
        a = a.ipv4_mapped
    return not a.is_global or a.is_multicast


class Guard:
    """Where the connections of one download really went (the peer's address, after any DNS answer: a name that
    turns into a local address on the second look is caught too). A download that started on the public web never
    reaches this computer or the local network, whatever a redirect or a name says: a site could otherwise make the
    assistant fetch, and then read, a page of the router or of a service on this computer. One that started on a
    local address (a page of the person's own network, which the chat's address rule let through) may stay there.
    Through a proxy the proxy is the peer, and the proxy's own rules decide."""
    def __init__(self):
        self.first_local = None

    def check(self, ip):
        here = local_ip(ip)
        if self.first_local is None:
            self.first_local = here
        elif here and not self.first_local:
            raise DownloadError("LOCAL_ADDRESS", "The site sent the download to an address of this computer or of "
                                                 "the local network: nothing was saved.")


def guarded_connection(base, guard, proxied):
    class Conn(base):
        def connect(self):
            super().connect()
            if not proxied:
                try:
                    guard.check(self.sock.getpeername()[0])
                except DownloadError:
                    self.sock.close()
                    raise
    return Conn


class GuardedHTTP(urllib.request.HTTPHandler):
    def __init__(self, guard):
        super().__init__()
        self.guard = guard

    def http_open(self, req):
        return self.do_open(guarded_connection(http.client.HTTPConnection, self.guard, req.has_proxy()), req)


class GuardedHTTPS(urllib.request.HTTPSHandler):
    def __init__(self, guard):
        super().__init__(context=ssl.create_default_context())
        self.guard = guard

    def https_open(self, req):
        proxied = req.has_proxy() or bool(getattr(req, "_tunnel_host", None))
        return self.do_open(guarded_connection(http.client.HTTPSConnection, self.guard, proxied), req,
                            context=self._context)


def free_bytes(dfd):
    st = os.fstatvfs(dfd)
    return st.f_bavail * st.f_frsize


def save_as(dfd, tmp, name):
    """Gives the whole file its name, never over a file that is there: "name (2).ext", "name (3).ext"... Returns
    the name it got."""
    base, ext = os.path.splitext(name)
    for i in range(1, 1000):
        cand = name if i == 1 else f"{base} ({i}){ext}"
        try:
            os.link(tmp, cand, src_dir_fd=dfd, dst_dir_fd=dfd, follow_symlinks=False)
            os.unlink(tmp, dir_fd=dfd)
            return cand
        except FileExistsError:
            continue
        except OSError:
            # (a file system without hard links: the name is taken first with O_EXCL, then the file moved onto that
            # empty file of its own, so nothing that was there is replaced)
            try:
                os.close(os.open(cand, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600,
                                 dir_fd=dfd))
            except FileExistsError:
                continue
            os.rename(tmp, cand, src_dir_fd=dfd, dst_dir_fd=dfd)
            return cand
    raise DownloadError("NAME_TAKEN", "Downloads has too many files of that name: nothing was saved.")


def fetch(url, asked_name=None, progress=None):
    """Downloads url into Downloads. Returns {name, path, bytes, type, kind, status, redirects, seconds}; raises
    DownloadError. progress(bytes, total) is called as it goes."""
    t0 = time.monotonic()
    if not str(url).lower().startswith(("http://", "https://")):
        raise DownloadError("BAD_ADDRESS", "Only http:// and https:// addresses are downloaded.")
    dfd = open_downloads()
    tmp, fd, redirects, guard = None, None, Redirects(), Guard()
    try:
        # The session's proxy settings, as the browser engine reads them (http_proxy, https_proxy, no_proxy)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler(), GuardedHTTP(guard), GuardedHTTPS(guard),
                                             redirects)
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
        try:
            resp = opener.open(req, timeout=READ_WAIT)
        except urllib.error.HTTPError as e:
            if 300 <= e.code < 400:
                to = urllib.parse.urljoin(e.geturl() or url, (e.headers or {}).get("Location") or "")
                if not to.lower().startswith(("http://", "https://")):
                    raise DownloadError("BAD_REDIRECT", "The site sent the download to an address that is not "
                                                        "http:// or https://: nothing was saved.", {"status": e.code})
                raise DownloadError("TOO_MANY_REDIRECTS", "The site sent the download round in a loop: nothing was "
                                                          "saved.", {"status": e.code})
            raise DownloadError("HTTP_ERROR", f"The site answered {e.code}: nothing was saved.", {"status": e.code})
        except http.client.HTTPException as e:
            raise DownloadError("BAD_RESPONSE", "The site's answer could not be read: nothing was saved.",
                                {"error": type(e).__name__})
        except (urllib.error.URLError, OSError, ValueError) as e:
            reason = getattr(e, "reason", e)
            if isinstance(reason, DownloadError):
                raise reason
            if isinstance(reason, (socket.timeout, TimeoutError)):
                raise DownloadError("TIMEOUT", "The site did not answer in time: nothing was saved.")
            raise DownloadError("NO_NETWORK", "The site could not be reached: nothing was saved.",
                                {"error": type(reason).__name__})
        with resp:
            status = getattr(resp, "status", 200)
            final = resp.geturl() or url
            if not final.lower().startswith(("http://", "https://")):
                raise DownloadError("BAD_REDIRECT", "The download ended on an address that is not http:// or "
                                                    "https://: nothing was saved.")
            mime = (resp.headers.get_content_type() or "").lower()
            mime = mime if MIME.fullmatch(mime) else "application/octet-stream"
            try:
                total = int(resp.headers.get("Content-Length") or -1)
            except ValueError:
                total = -1
            if total > DOWNLOAD_MAX:
                raise DownloadError("TOO_BIG", f"The file is {size_words(total)}: more than the browser downloads "
                                               f"({size_words(DOWNLOAD_MAX)}). Nothing was saved.", {"bytes": total})
            if total > 0 and free_bytes(dfd) - total < KEEP_FREE:
                raise DownloadError("NO_SPACE", f"The disk has no room for {size_words(total)} (some must stay "
                                                "free): nothing was saved.", {"bytes": total})
            name = chosen_name(asked_name, resp.headers.get("Content-Disposition"), url, final, mime)
            if free_bytes(dfd) < KEEP_FREE:
                raise DownloadError("NO_SPACE", "The disk is almost full: nothing was saved.")
            tmp = f"{PART_PREFIX}{secrets.token_hex(6)}.part"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=dfd)
            got, head, checked = 0, b"", 0
            while True:
                if time.monotonic() - t0 > TOTAL_WAIT:
                    raise DownloadError("TIMEOUT", "The download took too long: nothing was saved.")
                try:
                    chunk = resp.read(CHUNK)
                except (socket.timeout, TimeoutError):
                    raise DownloadError("TIMEOUT", "The site stopped sending: nothing was saved.")
                except http.client.HTTPException as e:
                    raise DownloadError("BAD_RESPONSE", "The site's answer broke off: nothing was saved.",
                                        {"error": type(e).__name__})
                except OSError as e:
                    raise DownloadError("NO_NETWORK", "The connection broke: nothing was saved.",
                                        {"error": type(e).__name__})
                if not chunk:
                    break
                got += len(chunk)
                if got > DOWNLOAD_MAX:
                    raise DownloadError("TOO_BIG", f"The file is more than the browser downloads "
                                                   f"({size_words(DOWNLOAD_MAX)}): nothing was saved.")
                if got - checked > SPACE_STEP:
                    checked = got
                    if free_bytes(dfd) < KEEP_FREE:
                        raise DownloadError("NO_SPACE", "The disk is almost full: nothing was saved.")
                if len(head) < 64:
                    head += chunk[:64 - len(head)]
                view = memoryview(chunk)
                while view:
                    view = view[os.write(fd, view):]
                if progress:
                    progress(got, total)
            if total > 0 and got < total:
                raise DownloadError("NO_NETWORK", "The download stopped before the end: nothing was saved.")
            os.fchmod(fd, 0o644)   # (never executable, whatever it is)
            os.fsync(fd)
            os.close(fd)
            fd = None
            saved = save_as(dfd, tmp, name)
            tmp = None
            return {"name": saved, "path": os.path.join(downloads_dir(), saved), "bytes": got, "type": mime,
                    "kind": kind_of(head, saved, mime), "status": status, "redirects": redirects.count,
                    "seconds": time.monotonic() - t0}
    finally:
        if fd is not None:
            os.close(fd)
        if tmp is not None:
            try:
                os.unlink(tmp, dir_fd=dfd)
            except OSError:
                pass
        os.close(dfd)


# --- Jobs: the application's request and this program's answer, in the runtime folder -------------------------

def write_job(path, job):
    tmp = f"{path}.{secrets.token_hex(4)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(job, fh)
    os.replace(tmp, path)


def read_job(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        with os.fdopen(fd, encoding="utf-8") as fh:
            job = json.load(fh)
        return job if isinstance(job, dict) else None
    except (OSError, ValueError):
        return None


REFUSALS = {"BAD_ADDRESS", "BAD_REDIRECT", "TOO_MANY_REDIRECTS", "TOO_BIG", "NO_SPACE", "UNSAFE_DOWNLOADS",
            "NAME_TAKEN", "LOCAL_ADDRESS", "CANCELLED"}


def run_job(path):
    """The program apart: does the job of this file and writes how it ended there."""
    job = read_job(path)
    if not job or job.get("state") != "starting":
        return 1
    job.update(state="downloading", pid=os.getpid(), bytes=0, total=None)
    write_job(path, job)
    last = [0.0]

    def progress(got, total):
        now = time.monotonic()
        if now - last[0] > 0.5:
            last[0] = now
            job.update(bytes=got, total=total if total > 0 else None)
            try:
                write_job(path, job)
            except OSError:
                pass

    def stop(signum, frame):
        # (the whole download's time is up, however slowly the site sends; or the person cancelled it). Raised in
        # the middle of a read: fetch's own clean-up takes the temporary file away
        if signum == signal.SIGALRM:
            raise DownloadError("TIMEOUT", "The download took too long: nothing was saved.")
        raise DownloadError("CANCELLED", "The download was cancelled: nothing was saved.")

    signal.signal(signal.SIGALRM, stop)
    signal.signal(signal.SIGTERM, stop)
    signal.alarm(int(os.environ.get("FALKEN_DOWNLOAD_TOTAL") or TOTAL_WAIT))
    t0 = time.monotonic()
    try:
        try:
            out = fetch(job.get("url"), job.get("name") or None, progress)
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGTERM, signal.SIG_IGN)   # (what it says next is written whole)
    except DownloadError as e:
        job.update(state="failed", code=e.code, hint=e.hint, data=e.data, ended=time.time())
        trace("refused" if e.code in REFUSALS else "failed", e.code, time.monotonic() - t0,
              status=e.data.get("status"))
    except Exception as e:  # a fault of this program: said, never silent (the traceback goes to its .err)
        job.update(state="failed", code="DOWNLOAD_ERROR", hint="The download failed (a fault in the browser, not the "
                                                               "site's): nothing was saved.",
                   data={"error": type(e).__name__}, ended=time.time())
        trace("failed", "DOWNLOAD_ERROR", time.monotonic() - t0)
        write_job(path, job)
        raise
    else:
        job.update(state="done", ended=time.time(), **{k: out[k] for k in ("name", "path", "bytes", "type", "kind")})
        trace("done", "OK", out["seconds"], out["bytes"], out["status"], out["redirects"], out["kind"])
    write_job(path, job)
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: browser_download.py JOB_FILE", file=sys.stderr)
        sys.exit(2)
    sys.exit(run_job(sys.argv[1]))
