"""Mail's network and disk: the account, IMAP and SMTP over encrypted connections, and the copy in ~/Mail.

Encrypted connections only: IMAP on TLS (993), SMTP on TLS (465) or with STARTTLS required (587); the server's
certificate is checked, and there is no plain-text fallback. The password is read from the account file (0600,
in a place the assistant cannot read), never from the command line or the environment, and never written to an
answer or a log.

The copy is a Maildir per mailbox under ~/Mail (Inbox, Sent, Drafts, Archive, Spam, Trash), the standard on
disk: mutt or aerc open it. What the copy holds of the server (which file is which mail, and to whom the user has
written) is kept in the application's state folder, where the assistant cannot write: a mail put by hand in
~/Mail/Sent does not make its address one the user "has written to".

Bounded work (8 Dec 2026: a first Gmail inbox took longer than the host's 30 s and left no trace of why). What a
call does with the network is bounded: it copies the newest mails of the folder it needs first (QUICK_N, headers
only for the big ones) and then the rest for a few seconds (budget); what is left is copied by Mail itself in the
background (`python3 mail_net.py --background`, one at a time), newest first, saving after every batch, so an
update cut short goes on where it stopped. Every step (the server's name, the connection, the encryption, the
login, the list of folders, each folder) leaves a line in Falken's state folder, mail.log: the step's name, how it
ended, seconds, counts and the class of an error; never an address, a server's name, a subject or a password.
"""
import contextlib
import email
import email.header
import email.policy
import email.utils
import fcntl
import hashlib
import imaplib
import json
import mailbox
import os
import re
import secrets
import smtplib
import socket
import ssl
import stat
import subprocess
import sys
import threading
import time
import traceback

ROLES = ("Inbox", "Sent", "Drafts", "Archive", "Spam", "Trash")
SPECIAL = {"\\sent": "Sent", "\\drafts": "Drafts", "\\trash": "Trash", "\\junk": "Spam", "\\archive": "Archive"}
NAMES = {
    "Sent": ["Sent", "Sent Items", "Sent Messages", "Sent Mail", "INBOX.Sent", "INBOX/Sent", "[Gmail]/Sent Mail",
             "Enviados", "Elementos enviados"],
    "Drafts": ["Drafts", "INBOX.Drafts", "INBOX/Drafts", "[Gmail]/Drafts", "Borradores"],
    "Trash": ["Trash", "Deleted Items", "Deleted Messages", "Bin", "INBOX.Trash", "INBOX/Trash", "[Gmail]/Trash",
              "[Gmail]/Bin", "Papelera"],
    "Spam": ["Spam", "Junk", "Junk E-mail", "Bulk Mail", "INBOX.Spam", "INBOX.Junk", "[Gmail]/Spam"],
    "Archive": ["Archive", "Archives", "INBOX.Archive", "INBOX/Archive", "[Gmail]/All Mail", "Archivo"],
}
MAX_WHOLE = 25 * 1024 * 1024   # a mail bigger than this is copied without its attachments (its header only)
MAX_BATCH = 8 * 1024 * 1024    # whole mails are fetched in batches of at most this many bytes (and BATCH_MAILS)
BATCH_MAILS = 50
WINDOW_DAYS = 183              # six months of mail are copied
TIMEOUT = 20                   # seconds a connection waits for the server's next words
CONNECT_TIMEOUT = 8            # seconds for one address of the server to accept (then the next one is tried)
QUICK_N = 20                   # the newest mails of a folder, copied first
QUICK_WHOLE = 1024 * 1024      # in that first pass a bigger mail comes with its header only; its whole later
BUDGET = 8.0                   # seconds a call goes on copying after the newest mails; the rest in the background
ANSWER_BY = 18.0               # seconds after a call began at which it answers whatever the server is doing
LOCAL_UNTIL = 24.0             # and by when its reading of the copy stops (the host waits 30 s for the whole call)
OPEN_WAIT = 3.0                # seconds opening a mail waits for the copy to mark it read at once
LOCK_WAIT = 10.0               # seconds a call waits for the copy while the background is writing it
SLICE = 6.0                    # seconds the background holds the copy at a time (a call waits for it at most this)
# What a connection can raise when it breaks halfway (imaplib.IMAP4.abort is an IMAP4.error)
NET_ERRORS = (OSError, EOFError, imaplib.IMAP4.error, smtplib.SMTPException)
TESTING = "/etc/osyr/testing"  # the test system's marker (SECURITY-PLAN F.4): no published image has it
SYSTEM_PLACES = ("/usr/", "/opt/")  # where an installed Mail runs from

# Providers whose servers are known; Outlook and Hotmail accept only OAuth (MAIL-PLAN 2, decided by the owner).
PROVIDERS = {
    ("gmail.com", "googlemail.com"): ("imap.gmail.com", 993, "smtp.gmail.com", 465, "ssl", "Gmail: an application "
                                      "password (Google account, Security, 2-Step Verification, App passwords)"),
    ("icloud.com", "me.com", "mac.com"): ("imap.mail.me.com", 993, "smtp.mail.me.com", 587, "starttls",
                                         "iCloud: an app-specific password (account.apple.com, Sign-In and "
                                         "Security)"),
    ("yahoo.com", "yahoo.es", "yahoo.co.uk", "ymail.com", "rocketmail.com"): (
        "imap.mail.yahoo.com", 993, "smtp.mail.yahoo.com", 465, "ssl", "Yahoo: an app password (Account "
        "security, Generate app password)"),
    ("gmx.com", "gmx.net", "gmx.de", "gmx.es", "gmx.at", "gmx.ch"): ("imap.gmx.net", 993, "mail.gmx.net", 465, "ssl",
                                                                   "GMX: the normal password (IMAP turned on in "
                                                                   "GMX's settings)"),
    ("fastmail.com", "fastmail.fm"): ("imap.fastmail.com", 993, "smtp.fastmail.com", 465, "ssl",
                                      "Fastmail: an app password"),
    ("aol.com",): ("imap.aol.com", 993, "smtp.aol.com", 465, "ssl", "AOL: an app password"),
    ("zoho.com", "zohomail.com"): ("imap.zoho.com", 993, "smtp.zoho.com", 465, "ssl", "Zoho: the password"),
}
OAUTH_ONLY = ("outlook.com", "hotmail.com", "hotmail.es", "hotmail.co.uk", "live.com", "msn.com", "outlook.es")


def ADDRESS_OK(address):
    return bool(re.fullmatch(r"[^@\s<>,;\"]+@[^@\s<>,;\"]+\.[^@\s<>,;\"]+", address or ""))


class MailError(Exception):
    def __init__(self, code, hint):
        super().__init__(hint)
        self.code = code
        self.hint = hint


# --- Test switches -------------------------------------------------------------------------------------------

def testing():
    """Whether the test switches are honoured (SECURITY-PLAN F.4): on a test system (the marker file, which no
    published image has), or when Mail does not run from the system's own folders (a source checkout, OSYR's
    benchmark session): there it is a test or the person's own copy. Installed in an image (/usr/lib/falken),
    without the marker, a switch planted in the environment changes nothing."""
    if os.path.exists(TESTING):
        return True
    here = os.path.realpath(os.path.dirname(os.path.abspath(__file__))) + os.sep
    return not here.startswith(SYSTEM_PLACES)


def switch(name):
    """A test switch's value (MAIL_CA_FILE, MAIL_ACCOUNT, MAIL_DIR, CONTACTS_FILE, MAIL_TODAY, MAIL_SYNC_EVERY), or
    None outside a test system."""
    value = os.environ.get(name)
    return value if value and testing() else None


# --- Places ----------------------------------------------------------------------------------------------------

def home():
    return os.path.realpath(os.path.expanduser("~"))


def mail_dir():
    return os.path.abspath(switch("MAIL_DIR") or os.path.join(os.path.expanduser("~"), "Mail"))


def account_path():
    """The account file: MAIL_ACCOUNT, else ~/.config/osyr/mail/account.json (a folder the assistant and the box
    cannot read, in OSYR)."""
    return switch("MAIL_ACCOUNT") or os.path.join(os.path.expanduser("~"), ".config", "osyr", "mail",
                                                          "account.json")


def state_dir():
    """The application's own state: the copy's index, the changes kept for undo, what was sent (for the limits).
    In the host's state folder, which the assistant cannot read or write in OSYR."""
    base = os.environ.get("FALKEN_STATE") or os.path.join(
        os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state"), "falken")
    return os.path.join(base, "mail")


def real_dir(path, mode=0o700):
    """Makes the folder (and those above it) if it is not there; refuses a link or a file in its place."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        os.makedirs(path, mode=mode, exist_ok=True)
        st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode):
        raise OSError(f"{path} is not a folder of its own")
    return path


def read_private(path, single_link=False):
    """The bytes of a regular file opened without following a link; with single_link, only a file that has no
    other name (a hard link can give a hidden file a name in a visible place)."""
    # (O_NONBLOCK: a FIFO put in a mail's place must not hang Mail; it is refused just below)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise OSError("not a regular file")
        if single_link and st.st_nlink > 1:
            raise OSError("a file with more than one name")
        return fh.read()


def write_private(path, data, mode=0o600, tmp_dir=None):
    """Writes through a new file nobody could have planted, then puts it in its place. tmp_dir: where that new file
    is made (a Maildir's tmp/: a file left half-written in cur/ by a process killed would be taken for a mail)."""
    name = f"{os.path.basename(path)}.{secrets.token_hex(6)}.tmp"
    tmp = os.path.join(tmp_dir, name) if tmp_dir else f"{path}.{secrets.token_hex(6)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, mode)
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


def load_json(path, default):
    try:
        return json.loads(read_private(path).decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return default


def save_json(path, value):
    real_dir(os.path.dirname(path))
    write_private(path, json.dumps(value, ensure_ascii=False))


def number_switch(name, default):
    """A test switch that is a number (MAIL_BUDGET, MAIL_ANSWER_BY, MAIL_QUICK_N, MAIL_SLICE), else `default`."""
    try:
        return type(default)(switch(name) or default)
    except ValueError:
        return default


# --- The trace: what Mail did with the network, never what the mail holds ---------------------------------------

TRACE_MAX = 256 * 1024
# The steps, and how each is said to the person when the server is slow in it
STEPS = {
    "account": "reading the account",
    "lock": "waiting for the copy on this computer (Mail is bringing it up to date in the background)",
    "resolve": "looking up the mail server's name",
    "connect": "connecting to the mail server",
    "tls": "setting up the encrypted connection",
    "greeting": "waiting for the mail server to answer",
    "login": "logging in",
    "folders": "reading the list of folders",
    "select": "opening a folder",
    "search": "reading the list of mails",
    "sizes": "reading the sizes of the new mails",
    "fetch": "copying mails",
    "headers": "copying the headers of big mails",
    "whole": "copying big mails whole",
    "flags": "reading which mails are read",
    "mark": "marking mails read on the server",
    "smtp_connect": "connecting to the server that sends mail",
    "smtp_login": "logging in to the server that sends mail",
    "sync": "bringing the copy up to date",
    "background": "copying the mailbox in the background",
    "check": "checking the connection",
    "sweep": "clearing what a stopped copy left",
}
EVENTS = ("start", "ok", "fail", "slow", "stop", "busy", "spawn", "already", "crash")
ERROR_CLASS = re.compile(r"[A-Za-z_][\w.]{0,60}")
RUN = {"name": "call"}   # which run writes: recent, find, move, ..., background, check
NOW = {"stack": []}      # the steps going on now: [(step, role, started)], read by the call that waits for them
_trace_lock = threading.Lock()


def trace_path():
    """mail.log in Falken's state folder (next to browser-link.log), where OSYR's report reads it."""
    return os.path.join(os.path.dirname(state_dir()), "mail.log")


def error_class(e):
    """The kind of an error, never its message (a server's message can quote an address)."""
    if isinstance(e, MailError):
        return e.code
    name = type(e).__name__
    if isinstance(e, imaplib.IMAP4.error):
        name = "IMAP4." + name
    return name if ERROR_CLASS.fullmatch(name) else "?"


def provider(host):
    """A known provider's one word (gmail, icloud, ...), or "other": never a server's own name (it can be the
    person's domain)."""
    for domains, servers in PROVIDERS.items():
        if _is(host, servers[0].split(".", 1)[1], servers[2].split(".", 1)[1], *domains):
            return domains[0].split(".")[0]
    return "other"


def trace(event, step=None, role=None, seconds=None, n=None, error=None, **extra):
    """One line in mail.log. Only fixed words, numbers and an error's class: what is not one of them is left out.
    A write that fails is skipped (a trace never costs Mail its work)."""
    entry = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "pid": os.getpid(),
             "run": RUN["name"] if re.fullmatch(r"[a-z_]{1,20}", str(RUN["name"])) else "?",
             "event": event if event in EVENTS else "?"}
    if step:
        entry["step"] = step if step in STEPS else "?"
    if role:
        entry["folder"] = role if role in ROLES else "?"
    if seconds is not None:
        entry["s"] = round(float(seconds), 2)
    if n is not None:
        entry["n"] = int(n)
    if error is not None:
        entry["error"] = error if isinstance(error, str) and ERROR_CLASS.fullmatch(error) else error_class(error)
    for k, v in extra.items():
        if k not in TRACE_EXTRA:
            continue
        if isinstance(v, (bool, int)):
            entry[k] = v
        elif isinstance(v, float):
            entry[k] = round(v, 2)
        elif isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_.:> -]{1,120}", v):
            entry[k] = v
    for copy in list(TRACE_COPY):
        copy.append(dict(entry))
    path = trace_path()
    with _trace_lock:
        try:
            real_dir(os.path.dirname(path))
            append_rotating(path, (json.dumps(entry) + "\n").encode())
        except OSError:
            pass


def append_rotating(path, data, most=TRACE_MAX):
    """Appends to a log of Mail's, moved to .old past `most` bytes. Several processes write it (calls, the
    background): the move is done holding a lock on the file, and only when the name is still that file, so two
    of them never both move it (the second would lose .old)."""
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
                except FileNotFoundError:  # (moved by another just now: this line goes to .old, as its last)
                    now = None
                if now and (now.st_ino, now.st_dev) == (st.st_ino, st.st_dev) and os.fstat(fd).st_size > most:
                    os.replace(path, path + ".old")
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        if data:
            os.write(fd, data)
    finally:
        os.close(fd)


# The other fields a line may have (each a number, a yes/no or a fixed word)
TRACE_EXTRA = {"family", "v4", "v6", "provider", "tls", "bytes", "left", "later", "complete", "where", "copied",
               "total"}


def where_it_broke(e):
    """The frames of an error, as file:line (file names only), for the trace."""
    frames = []
    for f in traceback.extract_tb(e.__traceback__)[-5:]:
        name = os.path.basename(f.filename)
        frames.append(f"{name if re.fullmatch(r'[A-Za-z0-9_.-]{1,40}[.]py', name) else '?'}:{f.lineno}")
    return " > ".join(frames)


class Unfinished(Exception):
    """The time of a call is up between two batches: what was copied is kept, the rest comes later."""


class step:
    """with step("login"): ... — the step is known while it runs (NOW, for a call that cannot wait any longer)
    and leaves its lines in the trace: start (unless quiet), then ok with its seconds and count, or fail with the
    class of the error. `s.n` and `s.extra` are set inside to say more."""

    def __init__(self, name, role=None, quiet=False):
        self.name, self.role, self.quiet = name, role, quiet
        self.n = None
        self.extra = {}

    def __enter__(self):
        self.started = time.monotonic()
        self.mark = (self.name, self.role, self.started)
        NOW["stack"].append(self.mark)
        if not self.quiet:
            trace("start", self.name, self.role)
        return self

    def __exit__(self, kind, e, tb):
        try:
            NOW["stack"].remove(self.mark)
        except ValueError:
            pass
        took = time.monotonic() - self.started
        if kind is None:
            trace("ok", self.name, self.role, took, self.n, **self.extra)
        elif not issubclass(kind, Unfinished):
            trace("fail", self.name, self.role, took, self.n, e, **self.extra)
        return False


def current_step():
    """(step, folder, seconds in it) of the innermost step going on now, or (None, None, 0)."""
    stack = list(NOW["stack"])
    if not stack:
        return None, None, 0.0
    name, role, started = stack[-1]
    return name, role, time.monotonic() - started


def step_words(name, role=None):
    words = STEPS.get(name, "working")
    if role and name in ("select", "search", "fetch", "sizes", "headers", "whole", "flags"):
        words += f" ({role})"
    return words


# --- One writer of the copy at a time --------------------------------------------------------------------------

@contextlib.contextmanager
def held(name, wait):
    """An exclusive lock on the file `name` in the state folder, waited for at most `wait` seconds: yields whether
    it was got. Held by an open file: it goes with the process, even a process that is killed."""
    real_dir(state_dir())
    fd = os.open(os.path.join(state_dir(), name), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    got = False
    end = time.monotonic() + wait
    mark = ("lock", None, time.monotonic())
    NOW["stack"].append(mark)  # (while it waits: a call that cannot wait longer says so)
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                got = True
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    break
                time.sleep(0.05)
        if mark in NOW["stack"]:
            NOW["stack"].remove(mark)
        if wait and time.monotonic() - mark[2] > 1:
            trace("ok" if got else "busy", "lock", seconds=time.monotonic() - mark[2])
        yield got
    finally:
        if mark in NOW["stack"]:
            NOW["stack"].remove(mark)
        os.close(fd)


def index_lock(wait=None):
    """The copy's index is written by one at a time: a call, or the background between two of its batches."""
    return held("index.lock", LOCK_WAIT if wait is None else wait)


def background_running():
    try:
        with held("background.lock", 0) as got:
            return not got
    except OSError:
        return False


def start_background():
    """Starts the background copy, unless one is running (or the tests turned it off with MAIL_BACKGROUND=off).
    Its stderr goes to Falken's mail.err (the report reads only the shape of a traceback there)."""
    if switch("MAIL_BACKGROUND") == "off" or background_running():
        return False
    err = os.path.join(os.path.dirname(state_dir()), "mail.err")
    fd = subprocess.DEVNULL
    try:
        real_dir(os.path.dirname(err))
        append_rotating(err, b"")  # (moved to mail.err.old past 256 KB, as mail.log)
        fd = os.open(err, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
                     0o600)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            fd = subprocess.DEVNULL
    except OSError:
        fd = subprocess.DEVNULL
    try:
        subprocess.Popen([sys.executable, "-I", os.path.abspath(__file__), "--background"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=fd, close_fds=True,
                         start_new_session=True, cwd="/")
        trace("spawn", "background")
        return True
    except OSError as e:
        trace("fail", "background", error=e)
        return False
    finally:
        if fd != subprocess.DEVNULL:
            os.close(fd)


# --- The account -------------------------------------------------------------------------------------------------

def guess_servers(address):
    """(imap_host, imap_port, smtp_host, smtp_port, smtp_security, note) for an address; MailError for the
    providers that accept only OAuth."""
    domain = address.rsplit("@", 1)[-1].lower().strip()
    if domain in OAUTH_ONLY:
        raise MailError("OAUTH_ONLY", "Outlook.com and Hotmail accept only a sign-in through Microsoft's web page "
                                      "(OAuth), which Mail cannot do yet. Use another account.")
    for domains, servers in PROVIDERS.items():
        if domain in domains:
            return servers
    return (f"imap.{domain}", 993, f"smtp.{domain}", 465, "ssl", "the normal password of the account")


NO_ACCOUNT_HINT = ("There is no mail account set up. Tell the user to type /mail account in this chat (or osyr mail "
                   "account in a terminal): a window of its own opens and they type their address and password "
                   "there. Do not open a webmail page to connect the account, and never ask for the password here.")


def _is(host, *domains):
    """True if `host` is one of `domains` or a name under one (a dot boundary: acme.com is not me.com)."""
    host = (host or "").lower().rstrip(".")
    return any(host == d or host.endswith("." + d) for d in domains)


def app_password_help(host):
    """One plain sentence for the person when the server refused the password: for the providers that need an
    application password, how to get one; else the usual advice. `host` is the mail server's name."""
    host = (host or "").lower()
    if _is(host, "gmail.com", "googlemail.com"):
        return ("Gmail needs an app password, not your normal one. Turn on 2-Step Verification, then create an app "
                "password at https://myaccount.google.com/apppasswords and paste its 16 letters here (spaces do "
                "not matter).")
    if _is(host, "me.com", "icloud.com", "mac.com"):
        return ("iCloud needs an app-specific password, not your Apple password: sign in at appleid.apple.com, "
                "open Sign-In and Security, App-Specific Passwords, create one and paste it here.")
    if _is(host, "yahoo.com"):
        return ("Yahoo needs an app password, not your normal one: in Yahoo, Account security, Generate app "
                "password, then paste it here.")
    return "Check the password (and that IMAP is turned on in your provider's settings)."


def refused_hint(acc):
    """The hint of a refused login: for the assistant (what to tell the user) with the provider's advice."""
    return ("The mail server refused the password. Tell the user to type /mail account in this chat (or osyr mail "
            "account in a terminal) to set it up again. " + app_password_help(acc.get("imap_host")))


def clean_password(host, password):
    """Gmail shows an app password in four groups of four: the spaces are not part of it."""
    if _is(host, "gmail.com", "googlemail.com"):
        return "".join(password.split())
    return password


def load_account():
    """The account, or MailError: none set up, or a file that is not the user's own and private."""
    path = account_path()
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        raise MailError("NO_ACCOUNT", NO_ACCOUNT_HINT) from None
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) & 0o077:
        raise MailError("ACCOUNT_UNSAFE", "The mail account file is not a private file of the user's (mode 600): "
                                          "it is not used. Tell the user to type /mail account in this chat (or osyr mail account "
                                          "in a terminal) to set it up again.")
    try:
        acc = json.loads(read_private(path).decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        raise MailError("ACCOUNT_UNREADABLE", "The mail account file cannot be read: tell the user to type "
                                              "/mail account in this chat (or osyr mail account in a terminal).") from None
    need = ("address", "password", "imap_host", "smtp_host")
    if not isinstance(acc, dict) or any(not isinstance(acc.get(k), str) or not acc.get(k) for k in need):
        raise MailError("ACCOUNT_UNREADABLE", "The mail account file is incomplete: tell the user to type /mail "
                                              "account in this chat (or osyr mail account in a terminal).")
    acc.setdefault("username", acc["address"])
    acc.setdefault("imap_port", 993)
    acc.setdefault("smtp_port", 465)
    acc.setdefault("smtp_security", "ssl" if int(acc["smtp_port"]) == 465 else "starttls")
    acc.setdefault("name", "")
    return acc


def save_account(acc):
    """Writes the account file, 0600, in a folder of 0700."""
    path = account_path()
    real_dir(os.path.dirname(path))
    os.chmod(os.path.dirname(path), 0o700)
    write_private(path, json.dumps(acc, ensure_ascii=False, indent=1), 0o600)
    os.chmod(path, 0o600)
    return path


def has_account():
    return os.path.lexists(account_path())


# --- Connections -------------------------------------------------------------------------------------------------

def tls():
    """Certificates checked, TLS 1.2 or newer. MAIL_CA_FILE names the only authority to trust: for the tests'
    servers on 127.0.0.1."""
    ca = switch("MAIL_CA_FILE")
    ctx = ssl.create_default_context(cafile=ca) if ca else ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def offline(e, where=None):
    """NO_NETWORK, saying in which step the connection failed and the kind of error (never its message)."""
    if where is None:
        where = LAST_STEP.get("name")
    during = f" while {step_words(where)}" if where else ""
    return MailError("NO_NETWORK", f"The mail server cannot be reached now{during} ({type(e).__name__}).")


LAST_STEP = {"name": None}  # the last network step that failed, for offline()


def open_socket(host, port, timeout):
    """A TCP connection to the server: its name looked up, then each address tried with CONNECT_TIMEOUT, the two
    families taken in turn (an IPv6 that does not get through does not cost the whole time limit). Each step in
    the trace, with how many addresses of each family there were and which one answered."""
    with step("resolve") as s:
        try:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError:
            LAST_STEP["name"] = "resolve"
            raise
        s.n = len(infos)
        s.extra = {"v4": sum(1 for i in infos if i[0] == socket.AF_INET),
                   "v6": sum(1 for i in infos if i[0] == socket.AF_INET6)}
    # The families in turn, the first one the resolver gave first (RFC 8305, one at a time)
    first = [i for i in infos if i[0] == infos[0][0]] if infos else []
    other = [i for i in infos if i[0] != infos[0][0]] if infos else []
    order = []
    for a, b in zip(first + [None] * len(other), other + [None] * len(first)):
        order += [x for x in (a, b) if x]
    last = OSError("no address")
    wait = min(CONNECT_TIMEOUT, timeout or CONNECT_TIMEOUT)
    for family, kind, proto, _, addr in order[:6]:
        fam = "ipv6" if family == socket.AF_INET6 else "ipv4"
        started = time.monotonic()
        mark = ("connect", None, started)
        NOW["stack"].append(mark)
        trace("start", "connect", family=fam)
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(wait)
            sock.connect(addr)
            sock.settimeout(timeout)
            trace("ok", "connect", seconds=time.monotonic() - started, family=fam)
            return sock
        except OSError as e:
            sock.close()
            last = e
            trace("fail", "connect", seconds=time.monotonic() - started, error=e, family=fam)
        finally:
            NOW["stack"].remove(mark)
    LAST_STEP["name"] = "connect"
    raise last


class IMAPConnection(imaplib.IMAP4_SSL):
    """IMAP over TLS whose connection goes step by step (open_socket, then the encryption, then the greeting)."""

    def _create_socket(self, timeout):
        sock = open_socket(self.host, self.port, timeout)
        with step("tls") as s:
            try:
                out = self.ssl_context.wrap_socket(sock, server_hostname=self.host)
            except BaseException:
                LAST_STEP["name"] = "tls"
                sock.close()
                raise
            s.extra = {"tls": out.version() or "?"}
        NOW["greeting"] = time.monotonic()
        NOW["stack"].append(("greeting", None, NOW["greeting"]))
        return out


def end_greeting(ok_, e=None):
    mark = ("greeting", None, NOW.get("greeting"))
    if mark in NOW["stack"]:
        NOW["stack"].remove(mark)
        took = time.monotonic() - mark[2]
        if ok_:
            trace("ok", "greeting", seconds=took)
        else:
            LAST_STEP["name"] = "greeting"
            trace("fail", "greeting", seconds=took, error=e)


def imap_login(acc):
    LAST_STEP["name"] = None
    try:
        conn = IMAPConnection(acc["imap_host"], int(acc["imap_port"]), ssl_context=tls(), timeout=TIMEOUT)
        end_greeting(True)
    except ssl.SSLCertVerificationError as e:
        end_greeting(False, e)
        raise MailError("BAD_CERTIFICATE", "The mail server's certificate could not be checked: nothing was "
                                           "sent to it. Tell the user.") from None
    except (OSError, imaplib.IMAP4.error) as e:
        end_greeting(False, e)
        raise offline(e) from None
    try:
        with step("login") as s:
            s.extra = {"provider": provider(acc["imap_host"])}
            conn.login(acc["username"], acc["password"])
    except imaplib.IMAP4.error:
        try:
            conn.logout()
        except (OSError, imaplib.IMAP4.error):
            pass
        raise MailError("LOGIN_FAILED", refused_hint(acc)) from None
    except OSError as e:
        raise offline(e, "login") from None
    return conn


def smtp_login(acc):
    host, port = acc["smtp_host"], int(acc["smtp_port"])
    try:
        with step("smtp_connect") as st:
            st.extra = {"provider": provider(host)}
            if acc.get("smtp_security") == "starttls":
                s = smtplib.SMTP(host, port, timeout=TIMEOUT)
                s.ehlo()
                if not s.has_extn("starttls"):
                    s.close()
                    raise MailError("NO_TLS", "The mail server does not offer an encrypted connection: nothing "
                                              "was sent. Tell the user.")
                s.starttls(context=tls())
                s.ehlo()
            else:
                s = smtplib.SMTP_SSL(host, port, timeout=TIMEOUT, context=tls())
    except ssl.SSLCertVerificationError:
        raise MailError("BAD_CERTIFICATE", "The mail server's certificate could not be checked: nothing was "
                                           "sent to it. Tell the user.") from None
    except (OSError, smtplib.SMTPException) as e:
        raise offline(e, "smtp_connect") from None
    try:
        with step("smtp_login"):
            s.login(acc["username"], acc["password"])
    except smtplib.SMTPAuthenticationError:
        s.close()
        raise MailError("LOGIN_FAILED", refused_hint(acc)) from None
    except (OSError, smtplib.SMTPException) as e:
        s.close()
        raise offline(e, "smtp_login") from None
    return s


def test_login(acc):
    """Logs in to both servers and out again; MailError says what failed."""
    conn = imap_login(acc)
    try:
        conn.logout()
    except (OSError, imaplib.IMAP4.error):
        pass
    s = smtp_login(acc)
    try:
        s.quit()
    except (OSError, smtplib.SMTPException):
        pass


def quote(name):
    return '"' + name.replace("\\", "\\\\").replace('"', '\\"') + '"'


LIST_RE = re.compile(rb'\((?P<flags>[^)]*)\) (?P<delim>"[^"]*"|NIL) (?P<name>.+)$')


def server_folders(conn):
    """{role: server name} of the standard mailboxes this account has."""
    typ, data = conn.list()
    found = {}
    names = []
    for line in data or []:
        if isinstance(line, tuple):
            line = line[0] + b'"' + line[1] + b'"'
        if not isinstance(line, bytes):
            continue
        m = LIST_RE.match(line)
        if not m:
            continue
        name = m.group("name").decode("utf-8", "replace").strip()
        if name.startswith('"') and name.endswith('"'):
            name = name[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        flags = m.group("flags").decode("ascii", "replace").lower().split()
        if "\\noselect" in flags:
            continue
        names.append(name)
        for f in flags:
            if f in SPECIAL and SPECIAL[f] not in found:
                found[SPECIAL[f]] = name
    found["Inbox"] = "INBOX"
    lower = {n.lower(): n for n in names}
    for role, options in NAMES.items():
        if role not in found:
            for o in options:
                if o.lower() in lower:
                    found[role] = lower[o.lower()]
                    break
    return found


def select(conn, name, readonly):
    typ, data = conn.select(quote(name), readonly=readonly)
    if typ != "OK":
        raise MailError("NO_FOLDER", f"The server has no folder {name}.")
    validity = conn.response("UIDVALIDITY")[1]
    try:
        return int(validity[0]) if validity and validity[0] else 0
    except (TypeError, ValueError):
        return 0


FETCH_RE = re.compile(rb"UID (\d+)")
FLAGS_RE = re.compile(rb"FLAGS \(([^)]*)\)")
SIZE_RE = re.compile(rb"RFC822\.SIZE (\d+)")
INTERNALDATE_RE = re.compile(rb'INTERNALDATE "[^"]+"')


def arrival_of(head):
    """The server's arrival time of a mail (its INTERNALDATE), seconds since the epoch, or None. Not the Date header,
    which whoever wrote the mail chose."""
    m = INTERNALDATE_RE.search(head)
    if not m:
        return None
    try:
        t = imaplib.Internaldate2tuple(m.group(0))
        return time.mktime(t) if t else None
    except (ValueError, OverflowError, TypeError):
        return None


def fetch(conn, uids, items):
    """{uid: {"flags": set, "size": int, "data": bytes or None, "arrived": seconds or None}} of a UID FETCH."""
    out = {}
    for i in range(0, len(uids), 200):
        chunk = ",".join(str(u) for u in uids[i:i + 200])
        typ, data = conn.uid("FETCH", chunk, items)
        if typ != "OK":
            raise MailError("SERVER_ERROR", "The mail server did not give the mails.")
        for part in data or []:
            head, body = (part[0], part[1]) if isinstance(part, tuple) else (part, None)
            if not isinstance(head, bytes):
                continue
            m = FETCH_RE.search(head)
            if not m:
                continue
            fl = FLAGS_RE.search(head)
            sz = SIZE_RE.search(head)
            out[int(m.group(1))] = {"flags": set(fl.group(1).decode().split()) if fl else set(),
                                    "size": int(sz.group(1)) if sz else 0, "data": body, "arrived": arrival_of(head)}
    return out


def search_mid(conn, mid):
    typ, data = conn.uid("SEARCH", "HEADER", "Message-ID", quote(mid))
    if typ != "OK" or not data or not data[0]:
        return []
    return [int(x) for x in data[0].split()]


# --- The copy ------------------------------------------------------------------------------------------------------

def folder_path(role):
    return os.path.join(mail_dir(), role)


def maildir(role):
    real_dir(mail_dir())
    path = folder_path(role)
    real_dir(path)
    for sub in ("cur", "new", "tmp"):
        real_dir(os.path.join(path, sub))
    return mailbox.Maildir(path, factory=None, create=False)


def index_path():
    return os.path.join(state_dir(), "index.json")


def load_index():
    idx = load_json(index_path(), {})
    if not isinstance(idx, dict) or idx.get("version") != 1:
        idx = {"version": 1}
    idx.setdefault("folders", {})
    idx.setdefault("synced", 0)
    idx.setdefault("seen_pending", [])
    return idx


def save_index(idx):
    save_json(index_path(), idx)


def header(msg, name):
    """A header's text ("" when it is not there). A header the parser cannot make sense of (a stranger can write
    anything) comes as its raw text, its encoded words decoded when they can be: never an exception, so one
    hostile mail cannot stop Mail."""
    try:
        value = msg.get(name)
        return "" if value is None else str(value)
    except Exception:  # noqa: BLE001 — the parser of headers raises many kinds on hostile input
        pass
    try:
        raw = next((v for k, v in msg.raw_items() if k.lower() == name.lower()), "")
    except Exception:  # noqa: BLE001
        return ""
    try:
        return str(email.header.make_header(email.header.decode_header(str(raw))))
    except Exception:  # noqa: BLE001
        return str(raw)


def message_id(msg, data):
    mid = header(msg, "Message-ID").strip()
    m = re.search(r"<[^<>\s]+>", mid)
    if m:
        return m.group(0)
    return "<" + hashlib.sha256(data).hexdigest()[:32] + "@no-message-id.falken>"


def addresses(value):
    """[(name, address)] of a header, addresses lower-cased; what is not an address is left out."""
    def good(pairs):
        out = []
        for name, addr in pairs:
            addr = addr.strip().lower()
            if re.fullmatch(r"[^@\s<>,;\"]+@[^@\s<>,;\"]+\.[^@\s<>,;\"]+", addr):
                out.append((name.strip(), addr))
        return out
    try:
        out = good(email.utils.getaddresses([str(value or "")]))
    except Exception:  # noqa: BLE001
        out = []
    if not out and "@" in str(value or ""):  # a header the parser gave up on: what looks like an address in it
        out = good(("", a) for a in re.findall(r"[^@\s<>,;:\"()]+@[^@\s<>,;:\"()]+", str(value or "")))
    return out


def parse(data):
    return email.message_from_bytes(data, policy=email.policy.default)


def add_local(role, data, seen, key=None, flagged=False):
    """Puts a mail in the copy; returns its key. With a key (a server's mail: "u<uidvalidity>-<uid>"), the file is
    named by it and a mail already there under that key is kept, not added twice: a copy brought up to date halfway
    (the file written, the index not) is put right by the next update."""
    md = maildir(role)
    if key is None:
        msg = mailbox.MaildirMessage(data)
        msg.set_subdir("cur")
        if seen:
            msg.add_flag("S")
        if flagged:
            msg.add_flag("F")
        return md.add(msg)
    if not re.fullmatch(r"u\d+-\d+", key):
        raise ValueError("not a key of the copy")
    if key in local_files(role):  # (the real file: a left-over .tmp is not one)
        return key
    write_private(os.path.join(folder_path(role), "cur", key + ":2," + ("F" if flagged else "") + ("S" if seen else "")),
                  data,
                  tmp_dir=os.path.join(folder_path(role), "tmp"))
    return key


STALE = 600  # seconds after which a half-written file is a left-over of a process that was stopped


def sweep(role=None):
    """Removes what a process stopped halfway left: .tmp files in a folder of the copy (in cur/ and new/ from
    before 8 Dec 2026; in tmp/ older than STALE seconds) and the index's own. Never a file being written now."""
    now = time.time()
    places = [(state_dir(), lambda n: n.startswith("index.json.") and n.endswith(".tmp"), STALE)]
    if role:  # (in cur/ and new/ a .tmp is always a left-over: none is written there any more)
        places += [(os.path.join(folder_path(role), "cur"), lambda n: n.endswith(".tmp"), 0),
                   (os.path.join(folder_path(role), "new"), lambda n: n.endswith(".tmp"), 0),
                   (os.path.join(folder_path(role), "tmp"), lambda n: True, STALE)]
    removed = 0
    for d, match, age in places:
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for n in names:
            p = os.path.join(d, n)
            try:
                st = os.lstat(p)
                if match(n) and stat.S_ISREG(st.st_mode) and now - st.st_mtime >= age:
                    os.remove(p)
                    removed += 1
            except OSError:
                pass
    if removed:
        trace("ok", "sweep", role, n=removed)
    return removed


def server_key(validity, uid):
    return f"u{int(validity)}-{int(uid)}"


def local_bytes(role, key):
    """The bytes of one mail of the copy, read without following a link; None if it is gone."""
    md = maildir(role)
    try:
        rel = md._lookup(key)
    except KeyError:
        return None
    try:
        return read_private(os.path.join(folder_path(role), rel))
    except OSError:
        return None


def local_flags(role, key):
    md = maildir(role)
    try:
        return md.get_message(key).get_flags()
    except (KeyError, OSError):
        return ""


def set_local_seen(role, key, seen):
    set_local_flag(role, key, "S", seen)


def set_local_flag(role, key, letter, on):
    """A Maildir flag of one mail of the copy: S read, F flagged (starred) on the server."""
    md = maildir(role)
    try:
        msg = md.get_message(key)
    except (KeyError, OSError):
        return
    if on:
        msg.add_flag(letter)
    else:
        msg.remove_flag(letter)
    md[key] = msg


def remove_local(role, key):
    md = maildir(role)
    try:
        md.remove(key)
    except (KeyError, OSError):
        pass


def sync_due(idx):
    """Whether the copy is to be brought up to date now: at most once every two minutes (the last pass that read
    the server, quick or whole)."""
    try:
        every = float(switch("MAIL_SYNC_EVERY") or 120)
    except ValueError:
        every = 120.0
    last = max(float(idx.get("synced") or 0), float(idx.get("checked") or 0))
    return time.time() - last >= every


def complete(idx, roles=ROLES):
    """Whether every folder of the server (of `roles`) is wholly in the copy: nothing left for the background."""
    server = idx.get("server") or {}
    if not server:
        return False
    return all((idx["folders"].get(r) or {}).get("complete") for r in roles if server.get(r))


def window_start():
    t = time.time() - WINDOW_DAYS * 86400
    return time.strftime("%d-%b-%Y", time.gmtime(t))


def sync(acc, idx, roles=ROLES, conn=None, quick=False, deadline=None, save=None, at_least_one=False,
         full_flags=None, merge=False):
    """Brings the copy up to date with the server; returns the connection's folders. With quick, only the newest
    QUICK_N mails of each folder (the big ones by their header); with a deadline (time.monotonic()), it stops
    between two batches once it has passed (Unfinished), what was copied kept (at_least_one: not before a first
    batch, so that a slow link still moves on); `save` is called with the index after every batch, so that a stop of
    any kind loses none of it. full_flags: the read marks of every mail copied, in turns that go on where the last
    one stopped (the background's; a call reads those of the newest only). Without a deadline, it is the default.
    merge: the mails opened meanwhile (seen-pending.txt) taken into the index first."""
    own = conn is None
    if own:
        conn = imap_login(acc)
    if full_flags is None:
        full_flags = deadline is None and not quick
    try:
        if merge:  # (only by those that save the index whatever happens: the merged file is gone)
            merge_seen_pending(idx)
        with step("folders") as s:
            folders = server_folders(conn)
            s.n = len(folders)
        idx["server"] = folders
        for role in roles:
            name = folders.get(role)
            if not name:
                continue
            sync_folder(conn, idx, role, name, quick=quick, deadline=deadline, save=save, at_least_one=at_least_one,
                        full_flags=full_flags)
        if not quick and set(roles) >= set(ROLES) and complete(idx):
            idx["synced"] = time.time()
        return folders
    finally:
        if own:
            logout(conn)


# --- Mails opened here, to be marked read on the server ------------------------------------------------------------

def seen_pending_path():
    return os.path.join(state_dir(), "seen-pending.txt")


def add_seen_pending(mid):
    """A mail opened here: its Message-ID appended to a file of its own (no need to wait for the copy, which the
    background may hold); the next update merges it into the index and marks it read there and on the server."""
    if not isinstance(mid, str) or "\n" in mid or len(mid) > 998:
        return
    real_dir(state_dir())
    fd = os.open(seen_pending_path(), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK |
                 os.O_CLOEXEC, 0o600)
    try:
        if stat.S_ISREG(os.fstat(fd).st_mode):
            os.write(fd, (mid + "\n").encode("utf-8", "replace"))
    finally:
        os.close(fd)


def merge_seen_pending(idx):
    """The opened mails of seen-pending.txt into the index (the caller holds the copy): the file is first moved
    aside, so an opening written meanwhile goes to a new file and is merged next time."""
    path = seen_pending_path()
    aside = f"{path}.{os.getpid()}.merging"
    try:
        os.replace(path, aside)
    except OSError:
        return
    try:
        mids = [m for m in read_private(aside).decode("utf-8", "replace").splitlines() if m.strip()]
    except OSError:
        mids = []
    finally:
        try:
            os.remove(aside)
        except OSError:
            pass
    if mids:
        idx["seen_pending"] = list(dict.fromkeys((idx.get("seen_pending") or []) + mids))


def sync_folder(conn, idx, role, name, quick=False, deadline=None, save=None, at_least_one=False, full_flags=False):
    """One folder of the copy brought up to date, newest mails first. Its index entry says whether it is whole
    ("complete"); a quick pass or a deadline leaves it unfinished, and the next pass goes on from there."""
    sweep(role)
    pending = set(idx.get("seen_pending") or [])
    quick_n = number_switch("MAIL_QUICK_N", QUICK_N)
    with step("select", role):
        validity = select(conn, name, readonly=not pending)
    f = idx["folders"].get(role)
    if not f or f.get("uidvalidity") != validity:
        for u in (f or {}).get("uids", {}).values():
            remove_local(role, u["key"])
        try:  # files of an older numbering the index never heard of (an update cut short)
            for k in list(local_files(role)):
                if re.fullmatch(r"u\d+-\d+", k) and not k.startswith(f"u{validity}-"):
                    remove_local(role, k)
        except OSError:
            pass
        f = {"uidvalidity": validity, "uids": {}}
        idx["folders"][role] = f
    with step("search", role) as s:
        typ, data = conn.uid("SEARCH", "SINCE", window_start())
        if typ != "OK":
            raise MailError("SERVER_ERROR", "The mail server did not list the mails.")
        there = sorted({int(x) for x in (data[0] or b"").split()} if data else set())
        s.n = len(there)
    there_set = set(there)
    known = f["uids"]
    # Mails opened here since the last time: marked read on the server too, and in the copy (where the call that
    # opened them may not have been able to wait for it)
    if pending:
        mark = [u for u, v in known.items() if v.get("mid") in pending and int(u) in there_set]
        if mark:
            with step("mark", role) as s:
                s.n = len(mark)
                conn.uid("STORE", ",".join(mark), "+FLAGS.SILENT", "(\\Seen)")
            for u in mark:
                set_local_seen(role, known[u]["key"], True)
        marked = {known[u]["mid"] for u in mark}
        idx["seen_pending"] = [m for m in pending if m not in marked]
    for u in list(known):
        if int(u) not in there_set:
            remove_local(role, known[u]["key"])
            del known[u]
    files = local_files(role)
    try:  # a file written by an update cut short, of a mail gone from the server since
        for k in list(files):
            m = re.fullmatch(rf"u{validity}-(\d+)", k)
            if m and int(m.group(1)) not in there_set and m.group(1) not in known:
                remove_local(role, k)
    except OSError:
        pass
    for u, e in list(known.items()):  # an index line whose file is gone (removed by hand): copied again
        if e.get("key") not in files:
            del known[u]
    new = [u for u in reversed(there) if str(u) not in known]   # newest first
    left = []
    if quick and len(new) > quick_n:
        new, left = new[:quick_n], new[quick_n:]
    moved = {"batches": 0}

    def out_of_time():
        if deadline is None or time.monotonic() <= deadline:
            return False
        return not (at_least_one and moved["batches"] == 0)

    def saved():
        if save:
            save(idx)

    def stop(what):
        f["complete"] = False
        trace("stop", what, role, left=sum(1 for x in there if str(x) not in known), copied=len(known))
        saved()
        raise Unfinished()

    if left:
        f["complete"] = False
    limit = QUICK_WHOLE if quick else MAX_WHOLE
    for c in range(0, len(new), BATCH_MAILS * 4):  # a few batches at a time, so that a deadline is kept
        chunk = new[c:c + BATCH_MAILS * 4]
        if out_of_time():
            stop("fetch")
        with step("sizes", role, quiet=c > 0) as s:
            sizes = fetch(conn, chunk, "(UID FLAGS RFC822.SIZE)")
            s.n = len(chunk)
        whole = [u for u in chunk if sizes.get(u, {}).get("size", 0) <= limit]
        ws = set(whole)
        big = [u for u in chunk if u not in ws]
        if big:  # the big ones by their header first (cheap), so that the newest are all listed at once
            with step("headers", role) as s:
                got = fetch(conn, big, "(UID FLAGS INTERNALDATE BODY.PEEK[HEADER])")
                s.n = len(big)
            for u in big:
                keep_new(idx, role, validity, known, u, got.get(u),
                         "later" if sizes.get(u, {}).get("size", 0) <= MAX_WHOLE else True)
            moved["batches"] += 1
            saved()
        for batch in batches(whole, sizes):  # never more than MAX_BATCH bytes of mail in memory at once
            if out_of_time():
                stop("fetch")
            with step("fetch", role, quiet=True) as s:
                got = fetch(conn, batch, "(UID FLAGS INTERNALDATE BODY.PEEK[])")
                s.n = len(batch)
                s.extra = {"bytes": sum(sizes.get(u, {}).get("size", 0) for u in batch)}
            for u in batch:
                keep_new(idx, role, validity, known, u, got.get(u), False)
            moved["batches"] += 1
            saved()
    # The big mails copied by their header in a quick pass: whole now (not in another quick pass). One the server
    # does not give whole after LATER_TRIES tries keeps its header only, for good (it no longer keeps the copy
    # from being whole, nor starts the background at every call)
    later = [int(u) for u, e in known.items() if e.get("partial") == "later"] if not quick else []
    if later:
        later.sort(reverse=True)
        if out_of_time():
            stop("whole")
        with step("sizes", role) as s:
            sizes = fetch(conn, later, "(UID FLAGS RFC822.SIZE)")
            s.n = len(later)
        for u in later:
            if sizes.get(u, {}).get("size", 0) > MAX_WHOLE:
                known[str(u)]["partial"] = True
        later = [u for u in later if known[str(u)].get("partial") == "later"]
        for batch in batches(later, sizes):
            if out_of_time():
                stop("whole")
            with step("whole", role, quiet=True) as s:
                got = fetch(conn, batch, "(UID FLAGS INTERNALDATE BODY.PEEK[])")
                s.n = len(batch)
            here = local_files(role)
            for u in batch:
                if not replace_whole(role, known, u, got.get(u), here):
                    e = known.get(str(u))
                    if e is not None:
                        e["tries"] = int(e.get("tries") or 0) + 1
                        if e["tries"] >= LATER_TRIES:
                            e["partial"] = True
                            trace("fail", "whole", role, n=1, error="GIVEN_UP")
            moved["batches"] += 1
            saved()
    f["complete"] = not left and not any(e.get("partial") == "later" for e in known.values())
    # Read marks of the mails already copied (read elsewhere, on the phone): a quick pass or a call reads those of
    # the newest only; the background all of them, a chunk at a time from where it stopped (f["flags_from"])
    new_set = set(new)
    old = sorted((int(u) for u in known if int(u) not in new_set), reverse=True)
    if not full_flags:
        old = old[:quick_n]
    else:
        start = f.get("flags_from")
        if start is not None:
            old = [u for u in old if u < int(start)]
    for c in range(0, len(old), 500):
        if deadline is not None and time.monotonic() > deadline and not (at_least_one and c == 0):
            break  # (f["flags_from"] already says where the next turn goes on)
        chunk = old[c:c + 500]
        with step("flags", role, quiet=True) as s:
            flags = fetch(conn, chunk, "(UID FLAGS)")
            s.n = len(chunk)
        here = local_flags_of(role)
        for u, v in flags.items():
            e = known.get(str(u))
            if e and ("S" in here.get(e["key"], "")) != ("\\Seen" in v["flags"]):
                set_local_seen(role, e["key"], "\\Seen" in v["flags"])
            if e and ("F" in here.get(e["key"], "")) != ("\\Flagged" in v["flags"]):
                set_local_flag(role, e["key"], "F", "\\Flagged" in v["flags"])
        if full_flags:
            f["flags_from"] = chunk[-1]
    else:
        if full_flags:
            f["flags_from"] = None  # (a whole turn done: the next one starts from the newest)
            f["flags_done_at"] = time.time()
    saved()
    return f["complete"]


LATER_TRIES = 3


def flags_done(idx, role, since):
    """Whether a whole turn of read marks of a folder was done since `since` (time.time())."""
    return float((idx["folders"].get(role) or {}).get("flags_done_at") or 0) >= since


def logout(conn):
    try:
        conn.logout()
    except (OSError, imaplib.IMAP4.error):
        pass


def local_files(role):
    """{key: (path, flags)} of every mail of a folder of the copy, from one listing of the folder (the flags are in
    the file names): never a listing for each mail."""
    out = {}
    for sub in ("new", "cur"):
        try:
            names = os.listdir(os.path.join(folder_path(role), sub))
        except OSError:
            continue
        for name in names:
            if name.startswith(".") or name.endswith(".tmp"):
                continue
            key, _, info = name.partition(":")
            out[key] = (os.path.join(folder_path(role), sub, name), info[2:] if info.startswith("2,") else "")
    return out


def local_flags_of(role):
    """{key: flags} of every mail of a folder of the copy."""
    return {k: v[1] for k, v in local_files(role).items()}


def head_of(path, most=65536):
    """The header of a mail of the copy (its first bytes up to the empty line), for sorting by date without
    reading every mail whole."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise OSError("not a regular file")
        data = fh.read(most)
    for sep in (b"\r\n\r\n", b"\n\n"):
        i = data.find(sep)
        if i >= 0:
            return data[:i + len(sep)]
    return data


def batches(uids, sizes):
    """The uids in groups of at most BATCH_MAILS mails and MAX_BATCH bytes (a mail bigger than that goes alone)."""
    out, cur, total = [], [], 0
    for u in uids:
        n = sizes.get(u, {}).get("size", 0)
        if cur and (total + n > MAX_BATCH or len(cur) >= BATCH_MAILS):
            out.append(cur)
            cur, total = [], 0
        cur.append(u)
        total += n
    if cur:
        out.append(cur)
    return out


LATER_TEXT = b"(This mail is big: Mail is still copying it. Open it again in a minute.)"


def keep_new(idx, role, validity, known, u, g, partial):
    """One mail fetched: into the copy (its file named by its uid), then into the index. partial: True for a mail
    bigger than 25 MB (its header only, for good), "later" for one whose whole comes in the next pass."""
    if not g or g["data"] is None:
        return
    data = g["data"]
    if partial == "later":
        data = data.rstrip(b"\r\n") + b"\r\nX-Falken-Partial: later\r\n\r\n" + LATER_TEXT + b"\r\n"
    elif partial:
        data = data.rstrip(b"\r\n") + b"\r\nX-Falken-Partial: yes\r\n\r\n(This mail is bigger than 25 MB: " \
            b"only its header was copied.)\r\n"
    key = add_local(role, data, "\\Seen" in g["flags"], server_key(validity, u), flagged="\\Flagged" in g["flags"])
    entry = entry_of(role, key, data)
    if partial:
        entry["partial"] = partial
    if g.get("arrived"):
        entry["arrived"] = int(g["arrived"])  # (the server's arrival time: mail.unread's window and order)
    known[str(u)] = entry


def entry_of(role, key, data):
    """A mail's line in the index: its key and Message-ID (and, in Sent, to whom)."""
    try:
        msg = parse(data)
        entry = {"key": key, "mid": message_id(msg, data)}
        to = addresses(header(msg, "To")) + addresses(header(msg, "Cc")) if role == "Sent" else []
    except Exception:  # noqa: BLE001 — a mail the parser cannot read is kept, and named by its bytes
        entry = {"key": key, "mid": "<" + hashlib.sha256(data).hexdigest()[:32] + "@no-message-id.falken>"}
        to = []
    if role == "Sent":
        entry["to"] = [[n, a] for n, a in to]
    return entry


def replace_whole(role, known, u, g, here):
    """The whole of a mail first copied by its header (a quick pass): in place of that file, its flags kept
    (`here`: the folder's files, local_files). False when the server did not give it, or its file is gone."""
    e = known.get(str(u))
    if not e or not g or g["data"] is None or e.get("key") not in here:
        return False
    path = here[e["key"]][0]
    write_private(path, g["data"], tmp_dir=os.path.join(folder_path(role), "tmp"))
    mid = e["mid"]
    e.clear()
    e.update(entry_of(role, os.path.basename(path).split(":")[0], g["data"]))
    e["mid"] = mid  # (the name the rest of Mail knows it by)
    return True


def broken(e):
    """The MailError for an error of a connection halfway: the server's BAD, or the connection gone."""
    if isinstance(e, MailError):
        return e
    if isinstance(e, imaplib.IMAP4.error) and not isinstance(e, imaplib.IMAP4.abort):
        return MailError("SERVER_ERROR", "The mail server did not understand a command of Mail's: nothing more was "
                                         "changed.")
    return offline(e)


def one_uid(conn, idx, role, mid, stored=None):
    """The UID of one mail in the selected folder: the one kept when it was moved (stored), else the one of the
    copy's index, else the only one the server has with that Message-ID. None when none of them is there or several
    share the id and nothing says which: never every mail that shares a Message-ID."""
    there = search_mid(conn, mid)
    for u in (stored, uid_of(idx, role, mid)):
        if u and int(u) in there:
            return int(u)
    return there[0] if len(there) == 1 else None


def store_seen(conn, uid, seen):
    typ, _ = conn.uid("STORE", str(uid), "+FLAGS.SILENT" if seen else "-FLAGS.SILENT", "(\\Seen)")
    if typ != "OK":
        raise MailError("SERVER_ERROR", "The mail server did not mark the mail.")


def move_uid(conn, uid, dst):
    """Moves one mail (its UID in the selected folder) to the folder dst: with MOVE, else COPY then delete. Returns
    its UID in dst when the server says it (UIDPLUS), else None; MailError when the server refuses."""
    conn.response("COPYUID")  # (an older answer is forgotten)
    if "MOVE" in conn.capabilities:
        typ, _ = conn.uid("MOVE", str(uid), quote(dst))
    else:
        typ, _ = conn.uid("COPY", str(uid), quote(dst))
        if typ == "OK":
            typ, _ = conn.uid("STORE", str(uid), "+FLAGS.SILENT", "(\\Deleted)")
            if typ == "OK":
                if "UIDPLUS" in conn.capabilities:
                    typ, _ = conn.uid("EXPUNGE", str(uid))
                else:
                    typ, _ = conn.expunge()
    if typ != "OK":
        raise MailError("SERVER_ERROR", "The mail server did not move the mail.")
    _, said = conn.response("COPYUID")
    try:
        new = said[-1].split()[2] if said and said[-1] else b""
        return int(new) if new.isdigit() else None
    except (IndexError, AttributeError, ValueError):
        return None


def uid_of(idx, role, mid):
    for u, e in (idx["folders"].get(role) or {}).get("uids", {}).items():
        if e.get("mid") == mid:
            return int(u)
    return None


def key_of(idx, role, mid):
    for e in (idx["folders"].get(role) or {}).get("uids", {}).values():
        if e.get("mid") == mid:
            return e["key"]
    return None


# --- Sending ------------------------------------------------------------------------------------------------------

def send(acc, msg, recipients):
    """Sends one mail; returns the server's answer ("250 ok: queued as …"). Nothing is retried later."""
    s = smtp_login(acc)
    given = False  # the mail's bytes were being given to the server (after its 354): from here it may have left
    try:
        data = msg.as_bytes(policy=email.policy.SMTP)
        code, resp = s.mail(acc["address"])
        if code != 250:
            raise MailError("SEND_REFUSED", f"The mail server refused the sender: {code}.")
        refused = []
        for r in recipients:
            code, resp = s.rcpt(r)
            if code not in (250, 251):
                refused.append(r)
        if refused:
            s.rset()
            raise MailError("SEND_REFUSED", "The mail server refused " + ", ".join(refused) + ": nothing was sent.")
        given = True
        code, resp = s.data(data)
        if code != 250:
            raise MailError("SEND_REFUSED", f"The mail server did not take the mail ({code}): it was not sent.")
        return f"{code} {resp.decode('utf-8', 'replace')[:120]}"
    except smtplib.SMTPDataError as e:  # (raised only when the server does not answer DATA with 354: nothing given)
        raise MailError("SEND_REFUSED", f"The mail server did not take the mail ({e.smtp_code}): it was not "
                                        "sent.") from None
    except (OSError, smtplib.SMTPException) as e:
        if not given:  # (broken before the mail was given: surely not sent)
            raise MailError("NOT_SENT", f"The connection to the mail server broke before the mail was given to it "
                                        f"({type(e).__name__}): it was not sent. Tell the user.") from None
        raise MailError("SEND_FAILED", f"The mail could not be sent ({type(e).__name__}); it may not have left. "
                                       "Tell the user; do not send it again without asking.") from None
    finally:
        try:
            s.quit()
        except (OSError, smtplib.SMTPException):
            pass


def saves_sent_itself(acc):
    """Gmail keeps a copy of what it sends in Sent by itself: no second copy is put there."""
    return acc["smtp_host"].lower().endswith("gmail.com")


def append(conn, name, data, flags):
    typ, resp = conn.append(quote(name), flags, imaplib.Time2Internaldate(time.time()), data)
    return typ == "OK"


def resolve_host(host):
    """Whether a host name resolves (for the account window's message)."""
    try:
        socket.getaddrinfo(host, None)
        return True
    except OSError:
        return False


# --- The background copy -------------------------------------------------------------------------------------------

BACKGROUND_ORDER = ("Inbox", "Sent", "Archive", "Drafts", "Spam", "Trash")
NO_PROGRESS = 5


def account_mark(acc):
    """What makes an account the same one (never written anywhere): the background stops when it changes."""
    return hashlib.sha256(json.dumps([acc.get(k) for k in ("address", "username", "password", "imap_host",
                                                           "imap_port")]).encode()).hexdigest()


def progress_of(idx, role):
    """How far a folder of the copy is: mails copied, whole or not, where the read marks are."""
    f = idx["folders"].get(role) or {}
    uids = f.get("uids") or {}
    return (len(uids), sum(1 for e in uids.values() if e.get("partial") == "later"),
            sum(int(e.get("tries") or 0) for e in uids.values()), f.get("flags_from"),
            f.get("flags_done_at"), f.get("complete"))


def background():
    """What `mail_net.py --background` does: the whole copy, folder by folder (Inbox first, newest mails first),
    holding the copy only SLICE seconds at a time so that a call can come in between; one at a time. Every step is
    in the trace; a crash leaves its frames there too (and its traceback in mail.err)."""
    RUN["name"] = "background"
    # (a second's wait: a call that only looked whether one runs may hold the lock for that instant)
    with held("background.lock", 1.0) as got:
        if not got:
            trace("already", "background")
            return 0
        started = time.monotonic()
        began = time.time()
        trace("start", "background")
        conn = None
        try:
            acc = load_account()
            same = account_mark(acc)
            conn = imap_login(acc)
            slice_ = number_switch("MAIL_SLICE", SLICE)
            for role in BACKGROUND_ORDER:
                waits = idle = 0
                while True:
                    try:  # the account changed or was removed since: this copy is not to go on
                        now_acc = load_account()
                    except MailError:
                        now_acc = None
                    if now_acc is None or account_mark(now_acc) != same:
                        trace("stop", "background", error="ACCOUNT_CHANGED")
                        return 0
                    with index_lock(LOCK_WAIT * 6) as got:
                        if not got:
                            waits += 1
                            trace("busy", "lock", role)
                            if waits >= 5:
                                raise MailError("BUSY", "The copy stayed busy.")
                            continue
                        idx = load_index()
                        before = progress_of(idx, role)
                        try:
                            sync(acc, idx, (role,), conn=conn, deadline=time.monotonic() + slice_, save=save_index,
                                 at_least_one=True, full_flags=True, merge=True)
                            done = not (idx.get("server") or {}).get(role) or (
                                (idx["folders"].get(role) or {}).get("complete") and flags_done(idx, role, began))
                        except Unfinished:
                            done = False
                        finally:
                            save_index(idx)
                        after = progress_of(idx, role)
                    if done:
                        break
                    idle = idle + 1 if after == before else 0
                    if idle >= NO_PROGRESS:  # slices in a row that moved nothing: not a loop for ever
                        raise MailError("NO_PROGRESS", "The copy did not move on.")
                    time.sleep(0.3)  # a call waiting for the copy comes in here
            with index_lock(LOCK_WAIT * 6) as got:
                if got:
                    idx = load_index()
                    if complete(idx):
                        idx["synced"] = time.time()
                    save_index(idx)
                    whole = complete(idx)
                else:
                    whole = False
            trace("ok", "background", seconds=time.monotonic() - started, complete=whole)
            return 0
        except MailError as e:
            trace("fail", "background", seconds=time.monotonic() - started, error=e.code)
            return 1
        except NET_ERRORS as e:
            trace("fail", "background", seconds=time.monotonic() - started, error=e)
            return 1
        except Exception as e:  # noqa: BLE001 — written in the trace, then on stderr (mail.err) whole
            trace("crash", "background", seconds=time.monotonic() - started, error=e, where=where_it_broke(e))
            raise
        finally:
            if conn is not None:
                logout(conn)


# --- The check: `osyr mail check` ----------------------------------------------------------------------------------

def check_connection(acc, collect):
    """Every step of reaching the mail servers, as the trace has them, into `collect` (a list): the account's kind,
    the server's name, the connection and its family, the encryption, the login, the folders, how many mails the
    Inbox has, the headers of the newest five read (and thrown away), the server that sends. Never a mail, an
    address, a subject or a server's name."""
    RUN["name"] = "check"
    TRACE_COPY.append(collect)
    conn = None
    try:
        trace("ok", "account", provider=provider(acc["imap_host"]), where=f"imap {acc['imap_port']} smtp "
              f"{acc['smtp_port']} {acc.get('smtp_security')}")
        conn = imap_login(acc)
        with step("folders") as s:
            folders = server_folders(conn)
            s.n = len(folders)
            s.extra = {"where": " ".join(r for r in ROLES if r in folders)}
        with step("select", "Inbox") as s:
            typ, data = conn.select("INBOX", readonly=True)
            if typ != "OK":
                raise MailError("NO_FOLDER", "The server has no Inbox.")
            s.n = int(data[0]) if data and data[0] and data[0].isdigit() else None
        with step("search", "Inbox") as s:
            typ, data = conn.uid("SEARCH", "SINCE", window_start())
            if typ != "OK":
                raise MailError("SERVER_ERROR", "The mail server did not list the mails.")
            there = sorted(int(x) for x in (data[0] or b"").split()) if data else []
            s.n = len(there)
        newest = there[-5:]
        if newest:
            with step("headers", "Inbox") as s:
                got = fetch(conn, newest, "(UID BODY.PEEK[HEADER])")
                s.n = len(got)
                s.extra = {"bytes": sum(len(g["data"] or b"") for g in got.values())}
                got = None  # (read to time it, never kept)
        logout(conn)
        conn = None
        smtp = smtp_login(acc)
        try:
            smtp.quit()
        except (OSError, smtplib.SMTPException):
            pass
        return True
    finally:
        if conn is not None:
            logout(conn)
        if collect in TRACE_COPY:
            TRACE_COPY.remove(collect)


TRACE_COPY = []  # lists that get a copy of each line written (the check shows its own steps)


if __name__ == "__main__":
    if sys.argv[1:] == ["--background"]:
        sys.exit(background())
    print("usage: mail_net.py --background", file=sys.stderr)
    sys.exit(2)
