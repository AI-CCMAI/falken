"""News' network and reading: one feed fetched with every limit, read safely, and the trace.

Fetching (fetch): http and https only, https first when the person gives an address with no scheme; the server's
name looked up once and every address it gives must be a public one (no loopback, private network, link-local:
a feed named by a stranger must not reach the router or a service of this computer), and the connection goes to
that address (no second look-up that could answer otherwise); at most MAX_REDIRECTS redirects, never from https to
http; MAX_FEED bytes, compressed or not (gzip is read with the same cap, so a small bomb cannot grow); a time limit
per feed and the caller's deadline; a User-Agent of its own (Cloudflare refuses urllib's).

Reading (parse_feed): RSS 2.0, RSS 1.0 (RDF) and Atom through expat, which refuses a DOCTYPE and any entity
before anything is expanded; elements deeper than MAX_DEPTH, more than MAX_PARSE items, or a field longer than
MAX_FIELD stop it or are cut. HTML in titles and summaries is made plain text by html.parser (no regular
expression runs over a whole page). A page that is not a feed may name its feed (<link rel="alternate">,
discover); failing that, its headlines (h1-h3 links of its own site) can be read, marked less reliable.

The trace (trace): one line per step in Falken's state folder, news.log, with fixed step names, counts, seconds,
an error's class and a source's short catalogue key (or "custom"): never a headline, an address or a word the
person asked about.
"""
import calendar
import email.utils
import fcntl
import gzip  # noqa: F401  (the format; zlib reads it below with a cap)
import html
import html.parser
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import stat
import threading
import time
import unicodedata
import urllib.parse
import zlib
from datetime import datetime

USER_AGENT = "osyr-news/1 (RSS reader)"
# A usual feed Accept: some news sites answer 406 to unusual lists (the earlier one named rdf and text/html). A page
# is read with the same header (the "*/*" part covers it); fetch() tries once more with "*/*" after a 406.
ACCEPT = "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.8, */*;q=0.5"
ANY = "*/*"
MAX_FEED = 2 * 1024 * 1024     # bytes of one feed (or page), after decompression
MAX_REDIRECTS = 4
FEED_TIMEOUT = 8.0             # seconds for one feed, all of it
MAX_PARSE = 200                # items read from one feed (the newest come first in every feed seen)
MAX_FIELD = 20000              # characters kept of one field while reading
MAX_DEPTH = 40
MAX_TITLE = 160
MAX_SUMMARY = 240
TRACE_MAX = 256 * 1024
STEPS = {"fetch", "parse", "brief", "add", "remove", "discover", "headlines", "open", "tick", "daily", "alert",
         "check", "section", "sources", "put_back", "prepare", "lock"}
EVENTS = {"start", "ok", "fail", "slow", "skip", "notice", "crash"}
WORD = re.compile(r"[a-z0-9_-]{1,24}")
ERROR_CLASS = re.compile(r"[A-Za-z_][\w.]{0,60}")
_trace_lock = threading.Lock()


class NewsError(Exception):
    """A failure with a code for the answer and a hint in words; never an address in either."""

    def __init__(self, code, hint=""):
        super().__init__(code)
        self.code = code
        self.hint = hint


def locale():
    """(language, region) of the system: NEWS_LOCALE (tests), LC_ALL, LC_MESSAGES, LANG (es_ES.UTF-8), and the time
    zone for the region when the language's own does not say it."""
    raw = os.environ.get("NEWS_LOCALE") or os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or \
        os.environ.get("LANG") or ""
    m = re.match(r"([a-z]{2})(?:[_-]([A-Za-z]{2}))?", raw)
    lang = m.group(1) if m and m.group(1) != "c" else None
    region = m.group(2).upper() if m and m.group(2) else None
    tz_region = TIMEZONES.get(timezone())
    if lang is None and tz_region:
        lang = REGION_LANG.get(tz_region)
    if region is None or (tz_region and REGION_LANG.get(tz_region) == lang and not os.environ.get("NEWS_LOCALE")):
        region = tz_region or region
    return lang or "en", region


def timezone():
    tz = os.environ.get("TZ") or ""
    if tz.startswith(":"):
        tz = tz[1:]
    if not tz:
        try:
            tz = os.readlink("/etc/localtime").split("zoneinfo/", 1)[-1]
        except OSError:
            try:
                with open("/etc/timezone") as fh:
                    tz = fh.read().strip()
            except OSError:
                tz = ""
    if tz.startswith("America/Argentina/"):
        return "America/Argentina/Buenos_Aires"
    return tz


TIMEZONES = {"Europe/Madrid": "ES", "Atlantic/Canary": "ES", "Africa/Ceuta": "ES", "America/Mexico_City": "MX",
             "America/Monterrey": "MX", "America/Tijuana": "MX", "America/Cancun": "MX", "America/Merida": "MX",
             "America/Argentina/Buenos_Aires": "AR", "America/Buenos_Aires": "AR", "America/Bogota": "CO",
             "America/Santiago": "CL", "America/New_York": "US", "America/Chicago": "US", "America/Denver": "US",
             "America/Los_Angeles": "US", "America/Phoenix": "US", "America/Anchorage": "US", "Pacific/Honolulu": "US",
             "Europe/London": "GB", "Europe/Paris": "FR", "Europe/Berlin": "DE", "Europe/Rome": "IT",
             "Europe/Lisbon": "PT", "Atlantic/Madeira": "PT", "Atlantic/Azores": "PT", "America/Sao_Paulo": "BR",
             "America/Fortaleza": "BR", "America/Manaus": "BR", "America/Recife": "BR"}
REGION_LANG = {"ES": "es", "MX": "es", "AR": "es", "CO": "es", "CL": "es", "US": "en", "GB": "en", "FR": "fr",
               "DE": "de", "IT": "it", "PT": "pt", "BR": "pt"}


# --- Where things are --------------------------------------------------------------------------------------

def falken_state():
    return os.environ.get("FALKEN_STATE") or os.path.join(
        os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state"), "falken")


def state_dir():
    """News' own state: the sources, sections, the daily time, the alerts, the last briefing. In the host's state
    folder (the assistant cannot read or write it in OSYR), on this computer only: it is never synced."""
    return os.path.join(falken_state(), "news")


def real_dir(path, mode=0o700):
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        os.makedirs(path, mode=mode, exist_ok=True)
        st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode):
        raise OSError("not a folder of its own")
    return path


# --- The trace -----------------------------------------------------------------------------------------------

RUN = {"name": "call"}


def trace_path():
    return os.path.join(falken_state(), "news.log")


def error_class(e):
    if isinstance(e, NewsError):
        return e.code
    name = type(e).__name__
    return name if ERROR_CLASS.fullmatch(name) else "?"


def trace(event, step=None, seconds=None, n=None, error=None, **extra):
    """One line in news.log: fixed words, numbers and an error's class; anything else is left out. A write that
    fails is skipped (a trace never costs News its work)."""
    entry = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "pid": os.getpid(),
             "run": RUN["name"] if WORD.fullmatch(str(RUN["name"])) else "?",
             "event": event if event in EVENTS else "?"}
    if step:
        entry["step"] = step if step in STEPS else "?"
    if seconds is not None:
        entry["s"] = round(float(seconds), 2)
    if n is not None:
        entry["n"] = int(n)
    if error is not None:
        entry["error"] = error if isinstance(error, str) and ERROR_CLASS.fullmatch(error) else error_class(error)
    for k, v in extra.items():
        if k not in TRACE_EXTRA:
            continue
        if k == "code":
            if isinstance(v, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{0,31}", v):
                entry[k] = v
            continue
        if isinstance(v, bool) or isinstance(v, int):
            entry[k] = v
        elif isinstance(v, float):
            entry[k] = round(v, 2)
        elif isinstance(v, str) and WORD.fullmatch(v):
            entry[k] = v
    path = trace_path()
    with _trace_lock:
        try:
            real_dir(os.path.dirname(path))
            append_rotating(path, (json.dumps(entry) + "\n").encode())
        except OSError:
            pass


# The other fields a line may have: numbers, yes/no, or one short lowercase word (a catalogue key, a kind)
TRACE_EXTRA = {"source", "kind", "bytes", "items", "sources", "failed", "slow", "sections", "status", "redirects",
               "cached", "prepared", "new", "alerts", "notices", "topic", "code"}


def append_rotating(path, data, most=TRACE_MAX):
    """Appends, moving the log to .old past `most` bytes (under a lock, only if the name is still that file)."""
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o600)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return
        if st.st_size > most:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                try:
                    now = os.lstat(path)
                except FileNotFoundError:
                    now = None
                if now and (now.st_ino, now.st_dev) == (st.st_ino, st.st_dev) and os.fstat(fd).st_size > most:
                    os.replace(path, path + ".old")
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        if data:
            os.write(fd, data)
    finally:
        os.close(fd)


# --- Addresses -------------------------------------------------------------------------------------------------

def test_server():
    """NEWS_TEST_SERVER=http://127.0.0.1:PORT (tests and the benchmark only): every request goes there instead,
    as /<host><path>, in plain http. Only a loopback address is taken; anything else is ignored."""
    v = os.environ.get("NEWS_TEST_SERVER") or ""
    m = re.fullmatch(r"http://(127\.0\.0\.1|localhost):(\d{1,5})/?", v)
    return (m.group(1), int(m.group(2))) if m else None


def split_url(url):
    """(scheme, host, port, path with query) of an http(s) address, or NewsError BAD_ADDRESS."""
    try:
        u = urllib.parse.urlsplit(str(url).strip())
        port = u.port
    except ValueError:
        raise NewsError("BAD_ADDRESS", "That is not a web address.") from None
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
        raise NewsError("BAD_ADDRESS", "Only http and https web addresses, with no name or password in them.")
    host = u.hostname.rstrip(".").lower()
    try:
        host.encode("ascii")
    except UnicodeEncodeError:
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError:
            raise NewsError("BAD_ADDRESS", "That site's name cannot be written as a web address.") from None
    if not re.fullmatch(r"[a-z0-9.-]{1,253}|\[?[0-9a-f:.]+\]?", host):
        raise NewsError("BAD_ADDRESS", "That is not a web address.")
    path = u.path or "/"
    if u.query:
        path += "?" + u.query
    if any(ord(c) < 33 or ord(c) == 127 for c in path):
        path = urllib.parse.quote(path, safe="/?&=%:;,+@!$'()*~#")
    return u.scheme, host, port or (443 if u.scheme == "https" else 80), path


def same_origin(a, b):
    """Whether two addresses are the same place: the same scheme and port and the same host, `www.` aside. An IP
    literal must match exactly; shared hosts (name.github.io, name.blogspot.com) are never taken as one site. Used
    for discovery: a page names the feeds of its own place only."""
    try:
        sa, ha, pa, _ = split_url(a)
        sb, hb, pb, _ = split_url(b)
    except NewsError:
        return False

    def bare(h):
        return h if re.fullmatch(r"[0-9.]+|\[?[0-9a-f:]+\]?", h) else (h[4:] if h.startswith("www.") else h)
    return (sa, pa, bare(ha)) == (sb, pb, bare(hb))


def site_of(host):
    """The site a host belongs to, near enough: its last two labels, or three under a country's second level
    (bbc.co.uk, clarin.com.ar). Used only to tell whether an article stays on its source's site."""
    host = (host or "").lower().rstrip(".")
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in ("co", "com", "org", "net", "gov", "ac", "edu", "gob") and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def public_addresses(host, port):
    """The addresses of a host, all of them public, or NewsError NOT_PUBLIC / NO_SUCH_SITE."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise NewsError("NO_SUCH_SITE", "That site's name does not exist, or there is no network.") from None
    out = []
    for family, _, _, _, sa in infos:
        ip = ipaddress.ip_address(sa[0].split("%")[0])
        if not public_ip(ip):
            raise NewsError("NOT_PUBLIC", "That address is inside this computer or its local network: News reads "
                                          "only public sites.")
        if (family, sa[0]) not in out:
            out.append((family, sa[0]))
    if not out:
        raise NewsError("NO_SUCH_SITE", "That site's name does not exist.")
    return out


# IPv6 ranges that carry an IPv4 address inside (NAT64, the old IPv4-compatible form) or were local once (site-local):
# the IPv4 inside is checked instead, and site-local is never public
CARRIES_V4 = [ipaddress.ip_network(n) for n in ("64:ff9b::/96", "64:ff9b:1::/48", "::/96")]
SITE_LOCAL = ipaddress.ip_network("fec0::/10")


def public_ip(ip):
    """Is this address on the public Internet (an IPv4 carried inside an IPv6 one judged as itself)?"""
    if ip.version == 6:
        if ip.ipv4_mapped:
            return public_ip(ip.ipv4_mapped)
        if ip in SITE_LOCAL:
            return False
        for net in CARRIES_V4:
            if ip in net:
                return public_ip(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    return ip.is_global and not ip.is_multicast


class _HTTP(http.client.HTTPConnection):
    def __init__(self, host, port, ip, timeout):
        super().__init__(host, port, timeout=timeout)
        self._ip = ip

    def connect(self):
        self.sock = self._raw = socket.create_connection((self._ip, self.port), self.timeout)


class _HTTPS(http.client.HTTPSConnection):
    def __init__(self, host, port, ip, timeout, context):
        super().__init__(host, port, timeout=timeout, context=context)
        self._ip = ip
        self._ctx = context

    def connect(self):
        sock = self._raw = socket.create_connection((self._ip, self.port), self.timeout)
        try:
            self.sock = self._ctx.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


def _context():
    ctx = ssl.create_default_context()
    ca = os.environ.get("NEWS_CA_FILE")
    if ca:
        ctx.load_verify_locations(ca)
    return ctx


class _Watchdog:
    """Shuts a connection's socket down when the request's time is up: a site that sends a byte now and then (each
    within the socket's timeout) cannot keep the request open past its deadline."""

    def __init__(self, conn, seconds):
        self.conn, self.fired = conn, False
        self.timer = threading.Timer(max(0.0, seconds), self.fire)
        self.timer.daemon = True
        self.timer.start()

    def fire(self):
        self.fired = True
        sock = getattr(self.conn, "_raw", None) or self.conn.sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def stop(self):
        self.timer.cancel()


def fetch(url, deadline=None, timeout=FEED_TIMEOUT, user_agent=None, accept=None, hop_ok=None):
    """GET url: {"data", "url" (the last after redirects), "type", "redirects"}. NewsError on every failure:
    TIMEOUT, TOO_BIG, NOT_PUBLIC, NO_SUCH_SITE, BAD_ADDRESS, TOO_MANY_REDIRECTS, SITE_ERROR (an HTTP status), SITE_REFUSES (406 even to */*),
    CONNECTION (refused, reset, TLS), OFF_SITE (hop_ok said no to a redirect's address: asked before connecting).
    Weather and Maps use it too, with their own user_agent and accept."""
    end = time.monotonic() + timeout
    if deadline is not None:
        end = min(end, deadline)
    fake = test_server()
    redirects = 0
    accept = accept or ACCEPT
    while True:
        scheme, host, port, path = split_url(url)
        left = end - time.monotonic()
        if left <= 0.2:
            raise NewsError("TIMEOUT", "The site took too long to answer.")
        try:
            if fake:
                conn = _HTTP(fake[0], fake[1], fake[0], left)
                target = "/" + host + (f":{port}" if port not in (80, 443) else "") + path
            else:
                family, ip = public_addresses(host, port)[0]
                conn = _HTTPS(host, port, ip, left, _context()) if scheme == "https" else _HTTP(host, port, ip, left)
                target = path
            dog = _Watchdog(conn, left)
            try:
                conn.putrequest("GET", target, skip_host=True, skip_accept_encoding=True)
                conn.putheader("Host", host if port in (80, 443) else f"{host}:{port}")
                conn.putheader("User-Agent", user_agent or USER_AGENT)
                conn.putheader("Accept", accept)
                conn.putheader("Accept-Encoding", "gzip")
                conn.putheader("Connection", "close")
                conn.endheaders()
                resp = conn.getresponse()
                status = resp.status
                if status in (301, 302, 303, 307, 308):
                    loc = resp.getheader("Location") or ""
                    resp.close()
                    redirects += 1
                    if redirects > MAX_REDIRECTS or not loc:
                        raise NewsError("TOO_MANY_REDIRECTS", "The site sends the request round in circles.")
                    nxt = urllib.parse.urljoin(url, loc)
                    if scheme == "https" and urllib.parse.urlsplit(nxt).scheme != "https":
                        raise NewsError("INSECURE_REDIRECT", "The site sends an encrypted request to an unencrypted "
                                                             "address: not followed.")
                    if hop_ok is not None and not hop_ok(nxt):
                        raise NewsError("OFF_SITE", "The address sends the request to another site: not followed.")
                    url = nxt
                    continue
                if status == 406 and accept != ANY:
                    resp.close()
                    accept = ANY  # (a site that dislikes the list may take anything)
                    continue
                if status == 406:
                    resp.close()
                    raise NewsError("SITE_REFUSES", "This site refuses feed readers (it answers 406 to any request "
                                                    "News can make). Tell the person; do not try other addresses "
                                                    "on this site, and do not change how News presents itself.")
                if status != 200:
                    resp.close()
                    e = NewsError("SITE_ERROR", f"The site answered with an error ({status}).")
                    e.status = status
                    raise e
                data = _read_capped(resp, end, (resp.getheader("Content-Encoding") or "").lower().strip())
                return {"data": data, "url": url, "type": (resp.getheader("Content-Type") or "").lower(),
                        "redirects": redirects}
            finally:
                dog.stop()
                conn.close()
                if dog.fired:
                    raise NewsError("TIMEOUT", "The site took too long to answer.")
        except NewsError:
            raise
        except (socket.timeout, TimeoutError):
            raise NewsError("TIMEOUT", "The site took too long to answer.") from None
        except ssl.SSLError:
            raise NewsError("CONNECTION", "The site's encryption could not be checked.") from None
        except (OSError, http.client.HTTPException):
            raise NewsError("CONNECTION", "The site could not be reached.") from None


def _read_capped(resp, end, encoding):
    """The body, at most MAX_FEED bytes once decompressed (gzip read with the same cap), within the deadline."""
    gz = zlib.decompressobj(16 + zlib.MAX_WBITS) if encoding in ("gzip", "x-gzip") else None
    if encoding not in ("", "identity", "gzip", "x-gzip"):
        raise NewsError("SITE_ERROR", "The site sent the feed in an encoding News does not read.")
    out, raw = [], 0
    size = 0
    while True:
        if time.monotonic() > end:
            raise NewsError("TIMEOUT", "The site took too long to send the feed.")
        chunk = resp.read(65536)
        if not chunk:
            break
        raw += len(chunk)
        if raw > MAX_FEED:
            raise NewsError("TOO_BIG", "The feed is bigger than News reads (2 MB).")
        if gz is not None:
            try:
                chunk = gz.decompress(chunk, MAX_FEED + 1 - size)
            except zlib.error:
                raise NewsError("SITE_ERROR", "The site sent a damaged feed.") from None
            if gz.unconsumed_tail:
                raise NewsError("TOO_BIG", "The feed is bigger than News reads (2 MB).")
        size += len(chunk)
        if size > MAX_FEED:
            raise NewsError("TOO_BIG", "The feed is bigger than News reads (2 MB).")
        out.append(chunk)
    return b"".join(out)


# --- Text ---------------------------------------------------------------------------------------------------------

class _Text(html.parser.HTMLParser):
    """The visible text of a piece of HTML: no script, style or comments; at most `most` characters kept."""

    SKIP = {"script", "style", "noscript", "template", "svg", "iframe", "object"}

    def __init__(self, most):
        super().__init__(convert_charrefs=True)
        self.parts, self.size, self.most, self.skip = [], 0, most, 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag in ("br", "p", "div", "li"):
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip and self.size < self.most:
            self.parts.append(data)
            self.size += len(data)


def one_line(text):
    out = "".join(c if unicodedata.category(c) not in ("Cc", "Cf", "Co", "Cs", "Zl", "Zp") else " "
                  for c in str(text))
    return " ".join(out.split())


def cut(text, most):
    t = one_line(text)
    if len(t) <= most:
        return t
    t = t[:most - 1]
    space = t.rfind(" ")
    return (t[:space] if space > most * 0.6 else t).rstrip(" ,.;:") + "…"


def plain(text, most=MAX_SUMMARY):
    """HTML (or text with entities) as one plain line of at most `most` characters."""
    text = str(text or "")[:MAX_FIELD]
    m = re.fullmatch(r"\s*<!\[CDATA\[(.*)\]\]>\s*", text, re.S)  # (a CDATA section escaped once too often)
    if m:
        text = m.group(1)
    if "<" in text or "&" in text:
        p = _Text(most * 4)
        try:
            p.feed(text)
            p.close()
            text = "".join(p.parts)
        except Exception:  # (html.parser is lenient; whatever it cannot read is dropped)
            text = html.unescape(re.sub(r"<[^<>]{0,500}>", " ", text))
    return cut(text, most)


# --- Feeds ----------------------------------------------------------------------------------------------------

EXPAT_ENCODINGS = {"utf-8", "utf8", "us-ascii", "ascii", "iso-8859-1", "latin-1", "latin1", "utf-16"}
# The encodings a feed may declare: text ones only (a codec such as punycode or a compression one can cost minutes)
TEXT_ENCODING = re.compile(r"(utf-?8|utf-?16(-?[lb]e)?|us-ascii|ascii|latin-?1|windows-125[0-8]|cp125[0-8]"
                           r"|iso-?8859-([1-9]|1[0-6])|koi8-[rut]|gb18030|gbk|gb2312|shift_jis|sjis|euc-(jp|kr|cn)"
                           r"|big5(-hkscs)?)")


def _to_utf8(data):
    """Bytes expat can read: a declared encoding it does not know (windows-1252, iso-8859-15) is decoded here and
    the declaration rewritten. UTF-16 and anything not starting with '<' are refused (NOT_A_FEED)."""
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    body = data.lstrip(b" \t\r\n")
    if not body.startswith(b"<") or b"\0" in body[:4096]:
        raise NewsError("NOT_A_FEED", "That is not a news feed.")
    m = re.match(rb"<\?xml[^>]{0,200}?encoding=[\"']([A-Za-z0-9._-]{1,40})[\"']", body)
    enc = m.group(1).decode().lower() if m else "utf-8"
    if enc in EXPAT_ENCODINGS and enc != "utf-16":
        return body
    if not TEXT_ENCODING.fullmatch(enc):
        raise NewsError("NOT_A_FEED", "The feed is written in an encoding News does not read.")
    try:
        text = body.decode(enc, "replace")
    except LookupError:
        raise NewsError("NOT_A_FEED", "The feed is written in an encoding News does not read.") from None
    text = re.sub(r"^<\?xml[^>]{0,200}\?>", '<?xml version="1.0" encoding="utf-8"?>', text, count=1)
    return text.encode("utf-8")


def _local(name):
    return name.rsplit(" ", 1)[-1].lower()


def _date(text):
    """Seconds since the epoch of an RSS (RFC 822) or Atom (ISO 8601) date, or None."""
    t = (text or "").strip()
    if not t:
        return None
    try:
        d = email.utils.parsedate_tz(t)
        if d:
            return float(email.utils.mktime_tz(d))
    except (TypeError, ValueError, OverflowError):
        pass
    try:
        d = datetime.fromisoformat(t.replace("Z", "+00:00"))
        if d.tzinfo is None:
            return float(calendar.timegm(d.timetuple()))
        return d.timestamp()
    except ValueError:
        return None


class _Stop(Exception):
    pass


def parse_feed(data):
    """{"kind": rss|atom|rdf, "title", "link", "items": [{title, link, published, summary, id}]} from a feed's
    bytes. NewsError NOT_A_FEED when it is not one (or is HTML), UNSAFE_FEED for a DOCTYPE or an entity."""
    import pyexpat
    body = _to_utf8(data)
    head = body[:2048].lower()
    if head.startswith(b"<!doctype html") or b"<html" in head[:512]:
        raise NewsError("NOT_A_FEED", "That is a web page, not a news feed.")
    out = {"kind": None, "title": "", "link": "", "items": []}
    stack, item, text = [], None, []
    size = 0  # characters in text, kept as they come (summing the pieces again each time is quadratic)

    def refuse(*_):
        raise NewsError("UNSAFE_FEED", "The feed declares a DOCTYPE or entities: News does not read it.")

    def start(name, attrs):
        tag = _local(name)
        stack.append(tag)
        if len(stack) > MAX_DEPTH:
            raise NewsError("NOT_A_FEED", "The feed is nested too deep.")
        nonlocal item
        if len(stack) == 1:
            out["kind"] = {"rss": "rss", "feed": "atom", "rdf": "rdf"}.get(tag)
            if out["kind"] is None:
                raise _Stop
        if tag in ("item", "entry"):
            item = {"title": "", "link": "", "published": None, "summary": "", "content": "", "id": ""}
        elif tag == "link" and attrs.get("href"):
            rel = (attrs.get("rel") or "alternate").lower()
            target = item if item is not None else out
            if rel == "alternate" and not target["link"]:
                target["link"] = attrs["href"]
        nonlocal size
        text.clear()
        size = 0

    def end(name):
        nonlocal item, size
        tag = _local(name)
        value = "".join(text)[:MAX_FIELD]
        text.clear()
        size = 0
        parent = stack[-2] if len(stack) > 1 else ""
        if item is not None:
            if tag in ("item", "entry"):
                if item["title"] or item["link"]:
                    out["items"].append(item)
                item = None
                if len(out["items"]) >= MAX_PARSE:
                    raise _Stop
            elif tag == "title" and parent in ("item", "entry"):
                item["title"] = value
            elif tag == "link" and value.strip() and not item["link"]:
                item["link"] = value.strip()
            elif tag in ("pubdate", "date", "published", "updated", "issued") and item["published"] is None:
                item["published"] = _date(value)
            elif tag in ("description", "summary") and not item["summary"]:
                item["summary"] = value
            elif tag in ("encoded", "content") and not item["content"]:
                item["content"] = value
            elif tag in ("guid", "id") and not item["id"]:
                item["id"] = value.strip()[:300]
        elif tag == "title" and parent in ("channel", "feed") and not out["title"]:
            out["title"] = value
        elif tag == "link" and parent == "channel" and value.strip() and not out["link"]:
            out["link"] = value.strip()
        stack.pop()

    def chars(data):
        nonlocal size
        if size < MAX_FIELD:
            text.append(data)
            size += len(data)

    p = pyexpat.ParserCreate(namespace_separator=" ")
    p.buffer_text = True  # (one call per run of text, not one per character reference)
    p.StartDoctypeDeclHandler = refuse
    p.EntityDeclHandler = refuse
    p.UnparsedEntityDeclHandler = refuse
    p.ExternalEntityRefHandler = refuse
    p.StartElementHandler = start
    p.EndElementHandler = end
    p.CharacterDataHandler = chars
    try:
        p.Parse(body, True)
    except _Stop:
        pass
    except pyexpat.ExpatError:
        if not out["items"]:
            raise NewsError("NOT_A_FEED", "The feed cannot be read (it is not well-formed XML).") from None
    if out["kind"] is None:
        raise NewsError("NOT_A_FEED", "That is not a news feed (RSS or Atom).")
    items = []
    for it in out["items"]:
        title = plain(it["title"], MAX_TITLE)
        link = one_line(it["link"])
        if not title or not link.startswith(("http://", "https://")):
            continue
        items.append({"title": title, "link": link[:1000], "published": it["published"],
                      "summary": plain(it["summary"] or it["content"], MAX_SUMMARY), "id": it["id"] or link})
    return {"kind": out["kind"], "title": plain(out["title"], 80), "link": one_line(out["link"])[:500],
            "items": items}


# --- Pages: the feed they name, or their headlines -----------------------------------------------------------

class _Page(html.parser.HTMLParser):
    """The feeds a page names in <link rel="alternate">, and the links inside its h1-h3 headings."""

    FEED_TYPES = ("application/rss+xml", "application/atom+xml", "application/rdf+xml")

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.feeds, self.heads, self.depth, self.href, self.words = [], [], 0, None, []

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag == "link" and "alternate" in a.get("rel", "").lower().split() \
                and a.get("type", "").lower() in self.FEED_TYPES and a.get("href") and len(self.feeds) < 10:
            self.feeds.append(a["href"])
        elif tag in ("h1", "h2", "h3"):
            self.depth += 1
        elif tag == "a" and self.depth and a.get("href"):
            self.href, self.words = a["href"], []

    def handle_endtag(self, tag):
        if tag in ("h1", "h2", "h3") and self.depth:
            self.depth -= 1
        elif tag == "a" and self.href is not None:
            if len(self.heads) < 200:
                self.heads.append((self.href, "".join(self.words)))
            self.href = None

    def handle_data(self, data):
        if self.href is not None and sum(map(len, self.words)) < 400:
            self.words.append(data)


def read_page(data, base):
    """(feeds named, headlines [{title, link}]) of an HTML page."""
    p = _Page()
    try:
        p.feed(data[:MAX_FEED].decode("utf-8", "replace"))
        p.close()
    except Exception:  # (lenient parser; a page it cannot read has neither)
        pass
    feeds = [urllib.parse.urljoin(base, f) for f in p.feeds]
    feeds = [f for f in feeds if f.startswith(("http://", "https://"))]
    own = site_of(urllib.parse.urlsplit(base).hostname or "")
    heads, seen = [], set()
    for href, words in p.heads:
        link = urllib.parse.urljoin(base, href)
        title = cut(words, MAX_TITLE)
        try:
            host = urllib.parse.urlsplit(link).hostname or ""
        except ValueError:
            continue
        if len(title.split()) < 4 or site_of(host) != own or link in seen or not link.startswith(("http", "https")):
            continue
        seen.add(link)
        heads.append({"title": title, "link": link, "published": None, "summary": "", "id": link})
    return feeds, heads[:40]
