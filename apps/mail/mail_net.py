"""Mail's network and disk: the account, IMAP and SMTP over encrypted connections, and the copy in ~/Mail.

Encrypted connections only: IMAP on TLS (993), SMTP on TLS (465) or with STARTTLS required (587); the server's
certificate is checked, and there is no plain-text fallback. The password is read from the account file (0600,
in a place the assistant cannot read), never from the command line or the environment, and never written to an
answer or a log.

The copy is a Maildir per mailbox under ~/Mail (Inbox, Sent, Drafts, Archive, Spam, Trash), the standard on
disk: mutt or aerc open it. What the copy holds of the server (which file is which mail, and to whom the user has
written) is kept in the application's state folder, where the assistant cannot write: a mail put by hand in
~/Mail/Sent does not make its address one the user "has written to".
"""
import email
import email.header
import email.policy
import email.utils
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
import time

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
MAX_BATCH = 64 * 1024 * 1024   # whole mails are fetched in batches of at most this many bytes (and 200 mails)
WINDOW_DAYS = 183              # six months of mail are copied
TIMEOUT = 20
# What a connection can raise when it breaks halfway (imaplib.IMAP4.abort is an IMAP4.error)
NET_ERRORS = (OSError, EOFError, imaplib.IMAP4.error, smtplib.SMTPException)
TESTING = "/etc/osyr/testing"  # the test system's marker (SECURITY-PLAN F.4): no published image has it
SYSTEM_PLACES = ("/usr/", "/opt/")  # where an installed Mail runs from

# Providers whose servers are known; Outlook and Hotmail accept only OAuth (MAIL-PLAN 2, decided by Carlos).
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
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise OSError("not a regular file")
        if single_link and st.st_nlink > 1:
            raise OSError("a file with more than one name")
        return fh.read()


def write_private(path, data, mode=0o600):
    """Writes through a new file nobody could have planted, then puts it in its place."""
    tmp = f"{path}.{secrets.token_hex(6)}.tmp"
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


def offline(e):
    return MailError("NO_NETWORK", f"The mail server cannot be reached now ({type(e).__name__}).")


def imap_login(acc):
    try:
        conn = imaplib.IMAP4_SSL(acc["imap_host"], int(acc["imap_port"]), ssl_context=tls(), timeout=TIMEOUT)
    except ssl.SSLCertVerificationError:
        raise MailError("BAD_CERTIFICATE", "The mail server's certificate could not be checked: nothing was "
                                           "sent to it. Tell the user.") from None
    except (OSError, imaplib.IMAP4.error) as e:
        raise offline(e) from None
    try:
        conn.login(acc["username"], acc["password"])
    except imaplib.IMAP4.error:
        try:
            conn.logout()
        except (OSError, imaplib.IMAP4.error):
            pass
        raise MailError("LOGIN_FAILED", refused_hint(acc)) from None
    except OSError as e:
        raise offline(e) from None
    return conn


def smtp_login(acc):
    host, port = acc["smtp_host"], int(acc["smtp_port"])
    try:
        if acc.get("smtp_security") == "starttls":
            s = smtplib.SMTP(host, port, timeout=TIMEOUT)
            s.ehlo()
            if not s.has_extn("starttls"):
                s.close()
                raise MailError("NO_TLS", "The mail server does not offer an encrypted connection: nothing was "
                                          "sent. Tell the user.")
            s.starttls(context=tls())
            s.ehlo()
        else:
            s = smtplib.SMTP_SSL(host, port, timeout=TIMEOUT, context=tls())
    except ssl.SSLCertVerificationError:
        raise MailError("BAD_CERTIFICATE", "The mail server's certificate could not be checked: nothing was "
                                           "sent to it. Tell the user.") from None
    except (OSError, smtplib.SMTPException) as e:
        raise offline(e) from None
    try:
        s.login(acc["username"], acc["password"])
    except smtplib.SMTPAuthenticationError:
        s.close()
        raise MailError("LOGIN_FAILED", refused_hint(acc)) from None
    except (OSError, smtplib.SMTPException) as e:
        s.close()
        raise offline(e) from None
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


def fetch(conn, uids, items):
    """{uid: {"flags": set, "size": int, "data": bytes or None}} of a UID FETCH."""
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
                                    "size": int(sz.group(1)) if sz else 0, "data": body}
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


def add_local(role, data, seen, key=None):
    """Puts a mail in the copy; returns its key. With a key (a server's mail: "u<uidvalidity>-<uid>"), the file is
    named by it and a mail already there under that key is kept, not added twice: a copy brought up to date halfway
    (the file written, the index not) is put right by the next update."""
    md = maildir(role)
    if key is None:
        msg = mailbox.MaildirMessage(data)
        msg.set_subdir("cur")
        if seen:
            msg.add_flag("S")
        return md.add(msg)
    if not re.fullmatch(r"u\d+-\d+", key):
        raise ValueError("not a key of the copy")
    try:
        md._lookup(key)
        return key
    except KeyError:
        pass
    write_private(os.path.join(folder_path(role), "cur", key + ":2," + ("S" if seen else "")), data)
    return key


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
    md = maildir(role)
    try:
        msg = md.get_message(key)
    except (KeyError, OSError):
        return
    if seen:
        msg.add_flag("S")
    else:
        msg.remove_flag("S")
    md[key] = msg


def remove_local(role, key):
    md = maildir(role)
    try:
        md.remove(key)
    except (KeyError, OSError):
        pass


def sync_due(idx):
    try:
        every = float(switch("MAIL_SYNC_EVERY") or 120)
    except ValueError:
        every = 120.0
    return time.time() - float(idx.get("synced") or 0) >= every


def window_start():
    t = time.time() - WINDOW_DAYS * 86400
    return time.strftime("%d-%b-%Y", time.gmtime(t))


def sync(acc, idx, roles=ROLES, conn=None):
    """Brings the copy up to date with the server; returns the connection's folders."""
    own = conn is None
    if own:
        conn = imap_login(acc)
    try:
        folders = server_folders(conn)
        idx["server"] = folders
        for role in roles:
            name = folders.get(role)
            if not name:
                continue
            sync_folder(conn, idx, role, name)
        idx["synced"] = time.time()
        return folders
    finally:
        if own:
            logout(conn)


def logout(conn):
    try:
        conn.logout()
    except (OSError, imaplib.IMAP4.error):
        pass


def sync_folder(conn, idx, role, name):
    pending = set(idx.get("seen_pending") or [])
    validity = select(conn, name, readonly=not pending)
    f = idx["folders"].get(role)
    if not f or f.get("uidvalidity") != validity:
        for u in (f or {}).get("uids", {}).values():
            remove_local(role, u["key"])
        try:  # files of an older numbering the index never heard of (an update cut short)
            for k in list(maildir(role).iterkeys()):
                if re.fullmatch(r"u\d+-\d+", k) and not k.startswith(f"u{validity}-"):
                    remove_local(role, k)
        except OSError:
            pass
        f = {"uidvalidity": validity, "uids": {}}
        idx["folders"][role] = f
    typ, data = conn.uid("SEARCH", "SINCE", window_start())
    if typ != "OK":
        raise MailError("SERVER_ERROR", "The mail server did not list the mails.")
    there = [int(x) for x in (data[0] or b"").split()] if data else []
    known = f["uids"]
    # Mails opened here since the last time: marked read on the server too
    if pending:
        mark = [u for u, v in known.items() if v.get("mid") in pending and int(u) in there]
        if mark:
            conn.uid("STORE", ",".join(mark), "+FLAGS.SILENT", "(\\Seen)")
        idx["seen_pending"] = [m for m in pending if m not in {known[u]["mid"] for u in mark}]
    for u in list(known):
        if int(u) not in there:
            remove_local(role, known[u]["key"])
            del known[u]
    try:  # a file written by an update cut short, of a mail gone from the server since
        for k in list(maildir(role).iterkeys()):
            m = re.fullmatch(rf"u{validity}-(\d+)", k)
            if m and int(m.group(1)) not in there and m.group(1) not in known:
                remove_local(role, k)
    except OSError:
        pass
    new = [u for u in there if str(u) not in known]
    if new:
        sizes = fetch(conn, new, "(UID FLAGS RFC822.SIZE)")
        whole = [u for u in new if sizes.get(u, {}).get("size", 0) <= MAX_WHOLE]
        big = [u for u in new if u not in whole]
        for batch in batches(whole, sizes):  # never more than MAX_BATCH bytes of mail in memory at once
            got = fetch(conn, batch, "(UID FLAGS BODY.PEEK[])")
            for u in batch:
                keep_new(idx, role, validity, known, u, got.get(u), False)
        if big:
            got = fetch(conn, big, "(UID FLAGS BODY.PEEK[HEADER])")
            for u in big:
                keep_new(idx, role, validity, known, u, got.get(u), True)
    # Flags of the mails already copied (read elsewhere, on the phone)
    old = [int(u) for u in known if int(u) not in new]
    if old:
        flags = fetch(conn, old, "(UID FLAGS)")
        for u, v in flags.items():
            e = known.get(str(u))
            if e and ("S" in local_flags(role, e["key"])) != ("\\Seen" in v["flags"]):
                set_local_seen(role, e["key"], "\\Seen" in v["flags"])


def batches(uids, sizes):
    """The uids in groups of at most 200 mails and MAX_BATCH bytes (a mail bigger than that goes alone)."""
    out, cur, total = [], [], 0
    for u in uids:
        n = sizes.get(u, {}).get("size", 0)
        if cur and (total + n > MAX_BATCH or len(cur) >= 200):
            out.append(cur)
            cur, total = [], 0
        cur.append(u)
        total += n
    if cur:
        out.append(cur)
    return out


def keep_new(idx, role, validity, known, u, g, partial):
    """One mail fetched: into the copy (its file named by its uid), then into the index."""
    if not g or g["data"] is None:
        return
    data = g["data"]
    if partial:
        data = data.rstrip(b"\r\n") + b"\r\nX-Falken-Partial: yes\r\n\r\n(This mail is bigger than 25 MB: " \
            b"only its header was copied.)\r\n"
    key = add_local(role, data, "\\Seen" in g["flags"], server_key(validity, u))
    try:
        msg = parse(data)
        entry = {"key": key, "mid": message_id(msg, data)}
        to = addresses(header(msg, "To")) + addresses(header(msg, "Cc")) if role == "Sent" else []
    except Exception:  # noqa: BLE001 — a mail the parser cannot read is kept, and named by its bytes
        entry = {"key": key, "mid": "<" + hashlib.sha256(data).hexdigest()[:32] + "@no-message-id.falken>"}
        to = []
    if partial:
        entry["partial"] = True
    if role == "Sent":
        entry["to"] = [[n, a] for n, a in to]
    known[str(u)] = entry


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
        code, resp = s.data(data)
        if code != 250:
            raise MailError("SEND_REFUSED", f"The mail server did not take the mail ({code}): it was not sent.")
        return f"{code} {resp.decode('utf-8', 'replace')[:120]}"
    except (OSError, smtplib.SMTPException) as e:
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
