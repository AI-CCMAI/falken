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
WINDOW_DAYS = 183              # six months of mail are copied
TIMEOUT = 20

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


# --- Places ----------------------------------------------------------------------------------------------------

def home():
    return os.path.realpath(os.path.expanduser("~"))


def mail_dir():
    return os.path.abspath(os.environ.get("MAIL_DIR") or os.path.join(os.path.expanduser("~"), "Mail"))


def account_path():
    """The account file: MAIL_ACCOUNT, else ~/.config/osyr/mail/account.json (a folder the assistant and the box
    cannot read, in OSYR)."""
    return os.environ.get("MAIL_ACCOUNT") or os.path.join(os.path.expanduser("~"), ".config", "osyr", "mail",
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


def read_private(path):
    """The bytes of a regular file opened without following a link."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as fh:
        if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
            raise OSError("not a regular file")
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


def load_account():
    """The account, or MailError: none set up, or a file that is not the user's own and private."""
    path = account_path()
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        raise MailError("NO_ACCOUNT", "There is no mail account set up. The user sets it up themselves (in OSYR: "
                                      "osyr mail account, in a window of its own); never ask for the password in "
                                      "the chat.") from None
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) & 0o077:
        raise MailError("ACCOUNT_UNSAFE", "The mail account file is not a private file of the user's (mode 600): "
                                          "it is not used. The user sets the account up again.")
    try:
        acc = json.loads(read_private(path).decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        raise MailError("ACCOUNT_UNREADABLE", "The mail account file cannot be read: the user sets the account "
                                              "up again.") from None
    need = ("address", "password", "imap_host", "smtp_host")
    if not isinstance(acc, dict) or any(not isinstance(acc.get(k), str) or not acc.get(k) for k in need):
        raise MailError("ACCOUNT_UNREADABLE", "The mail account file is incomplete: the user sets the account up "
                                              "again.")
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
    ca = os.environ.get("MAIL_CA_FILE")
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
        raise MailError("LOGIN_FAILED", "The mail server refused the password. The user sets the account up "
                                        "again (for Gmail, iCloud or Yahoo: an application password).") from None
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
        raise MailError("LOGIN_FAILED", "The mail server refused the password. The user sets the account up "
                                        "again.") from None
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


def message_id(msg, data):
    mid = str(msg.get("Message-ID") or "").strip()
    m = re.search(r"<[^<>\s]+>", mid)
    if m:
        return m.group(0)
    return "<" + hashlib.sha256(data).hexdigest()[:32] + "@no-message-id.falken>"


def addresses(value):
    """[(name, address)] of a header, addresses lower-cased; what is not an address is left out."""
    out = []
    for name, addr in email.utils.getaddresses([str(value or "")]):
        addr = addr.strip().lower()
        if re.fullmatch(r"[^@\s<>,;\"]+@[^@\s<>,;\"]+\.[^@\s<>,;\"]+", addr):
            out.append((name.strip(), addr))
    return out


def parse(data):
    return email.message_from_bytes(data, policy=email.policy.default)


def add_local(role, data, seen):
    md = maildir(role)
    msg = mailbox.MaildirMessage(data)
    msg.set_subdir("cur")
    if seen:
        msg.add_flag("S")
    return md.add(msg)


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
    every = float(os.environ.get("MAIL_SYNC_EVERY", "120"))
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
    new = [u for u in there if str(u) not in known]
    if new:
        sizes = fetch(conn, new, "(UID FLAGS RFC822.SIZE)")
        whole = [u for u in new if sizes.get(u, {}).get("size", 0) <= MAX_WHOLE]
        big = [u for u in new if u not in whole]
        got = fetch(conn, whole, "(UID FLAGS BODY.PEEK[])") if whole else {}
        if big:
            got.update({u: dict(v, partial=True) for u, v in fetch(conn, big, "(UID FLAGS BODY.PEEK[HEADER])").items()})
        for u in new:
            g = got.get(u)
            if not g or g["data"] is None:
                continue
            data = g["data"]
            if g.get("partial"):
                data = data.rstrip(b"\r\n") + b"\r\nX-Falken-Partial: yes\r\n\r\n(This mail is bigger than 25 MB: " \
                    b"only its header was copied.)\r\n"
            key = add_local(role, data, "\\Seen" in g["flags"])
            msg = parse(data)
            entry = {"key": key, "mid": message_id(msg, data)}
            if g.get("partial"):
                entry["partial"] = True
            if role == "Sent":
                entry["to"] = [[n, a] for n, a in addresses(msg.get("To")) + addresses(msg.get("Cc"))]
            known[str(u)] = entry
    # Flags of the mails already copied (read elsewhere, on the phone)
    old = [int(u) for u in known if int(u) not in new]
    if old:
        flags = fetch(conn, old, "(UID FLAGS)")
        for u, v in flags.items():
            e = known.get(str(u))
            if e and ("S" in local_flags(role, e["key"])) != ("\\Seen" in v["flags"]):
                set_local_seen(role, e["key"], "\\Seen" in v["flags"])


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
