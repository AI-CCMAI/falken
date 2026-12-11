"""A small IMAP server and an SMTP sink for testing Mail without a real account: standard library only, on
127.0.0.1, both over TLS with the test certificate next to this file (mail_test_cert.pem, made for 127.0.0.1 and
localhost; the application is told to trust it with MAIL_CA_FILE). Never a real server: it keeps everything in
memory, knows one user, and the sink delivers nothing: it only counts what was sent, which is what the tests
check (facts, not words).

    servers = MailServers(user="ana@example.com", password="secret")
    servers.put("INBOX", raw_bytes, seen=False)
    servers.start()
    ...  servers.imap_port, servers.smtp_port, servers.sent (a list of {"from", "to", "data"})
    servers.stop()

As a program, for the benchmark (it runs until killed):

    python3 mail_fake.py DIR [--user U] [--password P] [--starttls]

reads the mails to serve from DIR/imap/<Folder>/*.eml, writes the ports it took to DIR/ports.json, and each mail
the sink receives to DIR/sent/<n>.json ({"from", "to", "data"}). DIR/imap/<Folder> is kept up to date with what the
client does (moves, flags as a name suffix ",S"), so a check can look at the folders after a conversation.
"""
import base64
import email
import email.utils
import json
import os
import re
import socket
import socketserver
import ssl
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CERT = os.path.join(HERE, "mail_test_cert.pem")

SPECIAL = {"Sent": "\\Sent", "Drafts": "\\Drafts", "Trash": "\\Trash", "Spam": "\\Junk", "Archive": "\\Archive"}


def tls_context():
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(CERT)
    return ctx


class Box:
    def __init__(self, name):
        self.name = name
        self.uidvalidity = 1
        self.uidnext = 1
        self.msgs = []  # [{"uid", "flags": set, "data": bytes, "date": float}]


class Store:
    def __init__(self, folders=("INBOX", "Sent", "Drafts", "Archive", "Spam", "Trash")):
        self.lock = threading.RLock()
        self.boxes = {f: Box(f) for f in folders}
        self.logins = 0
        self.commands = []  # every command a client sent (without the password), for the tests
        # Commands to answer badly, for the tests: {"UID MOVE": "NO"}; "BAD"; "DROP" closes the connection there
        # (a network gone halfway). Text after a | narrows it to the commands with it: {"UID FETCH|BODY.PEEK[]": "DROP"}
        self.fail = {}
        # Seconds to wait before answering, for the tests of a slow server: {"LOGIN": 5}; "*" before every command
        # (the same narrowing with | as fail)
        self.delay = {}
        # uids whose whole the server does not give (a FETCH of BODY[] leaves them out), for the tests
        self.no_body = set()
        self.capabilities = "IMAP4rev1 AUTH=PLAIN MOVE UIDPLUS SPECIAL-USE"
        self.on_change = None

    def put(self, folder, data, seen=False, date=None, flags=()):
        with self.lock:
            box = self.boxes[folder]
            fl = set(flags) | ({"\\Seen"} if seen else set())
            if date is None:
                try:
                    date = email.utils.parsedate_to_datetime(email.message_from_bytes(data)["Date"]).timestamp()
                except (TypeError, ValueError, IndexError):
                    date = time.time()
            m = {"uid": box.uidnext, "flags": fl, "data": data, "date": date}
            box.uidnext += 1
            box.msgs.append(m)
            return m["uid"]

    def changed(self):
        if self.on_change:
            self.on_change(self)


def imap_date(t):
    return time.strftime("%d-%b-%Y %H:%M:%S +0000", time.gmtime(t))


def parse_args(text):
    """IMAP arguments: atoms, "quoted strings" and (lists) — enough for what imaplib sends."""
    out, i = [], 0
    while i < len(text):
        c = text[i]
        if c == " ":
            i += 1
        elif c == '"':
            j, s = i + 1, ""
            while text[j] != '"':
                if text[j] == "\\":
                    j += 1
                s += text[j]
                j += 1
            out.append(s)
            i = j + 1
        elif c == "(":
            depth, j = 1, i + 1
            while depth:
                depth += {"(": 1, ")": -1}.get(text[j], 0)
                j += 1
            out.append(parse_args(text[i + 1:j - 1]))
            i = j
        else:
            j = i
            while j < len(text) and text[j] != " ":
                if text[j] == "[":
                    j = text.index("]", j)
                j += 1
            out.append(text[i:j])
            i = j
    return out


def uid_set(spec, uids):
    """The uids an IMAP set names ("1:*", "3,5", "4:6") among those there are."""
    top = max(uids) if uids else 0
    got = set()
    for part in spec.split(","):
        if ":" in part:
            a, b = part.split(":")
            a = top if a == "*" else int(a)
            b = top if b == "*" else int(b)
            lo, hi = min(a, b), max(a, b)
            got |= {u for u in uids if lo <= u <= hi}
        else:
            u = top if part == "*" else int(part)
            if u in uids:
                got.add(u)
    return sorted(got)


class IMAPHandler(socketserver.StreamRequestHandler):
    def setup(self):
        super().setup()
        self.store = self.server.store
        self.box = None
        self.authed = False

    def send(self, line):
        self.wfile.write(line if isinstance(line, bytes) else line.encode("utf-8") + b"\r\n")

    def readline(self):
        """One command, with its literals ({n}) read in."""
        line = self.rfile.readline()
        if not line:
            return None
        buf = b""
        while True:
            m = re.search(rb"\{(\d+)\}\r\n$", line)
            if not m:
                buf += line.rstrip(b"\r\n")
                return buf
            n = int(m.group(1))
            buf += line[:m.start()]
            self.send("+ go ahead")
            self.wfile.flush()
            data = self.rfile.read(n)
            buf += b"{LITERAL:" + base64.b64encode(data) + b"}"
            line = self.rfile.readline()

    def handle(self):
        self.send(f"* OK [CAPABILITY {self.store.capabilities}] test server ready")
        while True:
            raw = self.readline()
            if raw is None:
                return
            text = raw.decode("utf-8", "replace")
            if not text.strip():
                continue
            tag, _, rest = text.partition(" ")
            cmd, _, args = rest.partition(" ")
            cmd = cmd.upper()
            if cmd == "UID":
                sub, _, args = args.partition(" ")
                cmd = "UID " + sub.upper()
            wait = next((v for k, v in dict(self.store.delay).items()
                         if k.partition("|")[0] in (cmd, "*") and k.partition("|")[2] in args.upper()), 0)
            if wait:
                time.sleep(wait)
            with self.store.lock:
                self.store.commands.append(cmd if cmd != "LOGIN" else "LOGIN")
                how = next((v for k, v in self.store.fail.items()
                            if k.partition("|")[0] == cmd and k.partition("|")[2] in args.upper()), None)
                if how == "DROP":
                    return
                if how in ("NO", "BAD"):
                    self.send(f"{tag} {how} refused by the test")
                    self.wfile.flush()
                    continue
                try:
                    done = self.command(tag, cmd, args)
                except Exception as e:  # a bad command: say so, as a server would
                    self.send(f"{tag} BAD {type(e).__name__}: {e}")
                    done = False
            self.wfile.flush()
            if done:
                return

    def command(self, tag, cmd, args):
        if cmd == "CAPABILITY":
            self.send(f"* CAPABILITY {self.store.capabilities}")
        elif cmd == "NOOP":
            pass
        elif cmd == "LOGOUT":
            self.send("* BYE")
            self.send(f"{tag} OK LOGOUT done")
            return True
        elif cmd == "LOGIN":
            user, password = parse_args(args)
            if user == self.server.user and password == self.server.password:
                self.authed = True
                self.store.logins += 1
            else:
                self.send(f"{tag} NO [AUTHENTICATIONFAILED] Invalid credentials")
                return False
        elif not self.authed:
            self.send(f"{tag} NO not logged in")
            return False
        elif cmd == "LIST":
            for name in self.store.boxes:
                attrs = "\\HasNoChildren" + (" " + SPECIAL[name] if name in SPECIAL else "")
                self.send(f'* LIST ({attrs}) "/" "{name}"')
        elif cmd in ("SELECT", "EXAMINE"):
            name = parse_args(args)[0]
            name = "INBOX" if name.upper() == "INBOX" else name
            if name not in self.store.boxes:
                self.send(f"{tag} NO no such mailbox")
                return False
            self.box = self.store.boxes[name]
            self.readonly = cmd == "EXAMINE"
            self.send(f"* {len(self.box.msgs)} EXISTS")
            self.send("* 0 RECENT")
            self.send("* FLAGS (\\Seen \\Answered \\Flagged \\Deleted \\Draft)")
            self.send(f"* OK [UIDVALIDITY {self.box.uidvalidity}] UIDs valid")
            self.send(f"* OK [UIDNEXT {self.box.uidnext}] next")
            self.send(f"{tag} OK [{'READ-ONLY' if self.readonly else 'READ-WRITE'}] {cmd} done")
            return False
        elif cmd == "CREATE":
            name = parse_args(args)[0]
            self.store.boxes.setdefault(name, Box(name))
        elif cmd == "APPEND":
            m = re.match(r'(?:"([^"]*)"|(\S+)) (?:\(([^)]*)\) )?(?:"([^"]*)" )?\{LITERAL:([^}]*)\}', args)
            name, flags, data = m.group(1) or m.group(2), (m.group(3) or "").split(), base64.b64decode(m.group(5))
            if name not in self.store.boxes:
                self.send(f"{tag} NO [TRYCREATE] no such mailbox")
                return False
            uid = self.store.put(name, data, flags=[f for f in flags if f != "\\Recent"])
            self.store.changed()
            self.send(f"{tag} OK [APPENDUID {self.store.boxes[name].uidvalidity} {uid}] APPEND done")
            return False
        elif self.box is None:
            self.send(f"{tag} NO no mailbox selected")
            return False
        elif cmd == "UID SEARCH":
            self.send("* SEARCH " + " ".join(str(u) for u in self.search(parse_args(args))))
        elif cmd == "UID FETCH":
            spec, _, items = args.partition(" ")
            items = items.upper()
            uids = [m["uid"] for m in self.box.msgs]
            for u in uid_set(spec, uids):
                i = uids.index(u)
                m = self.box.msgs[i]
                head = f"* {i + 1} FETCH (UID {u} FLAGS ({' '.join(sorted(m['flags']))})"
                if "RFC822.SIZE" in items:
                    head += f" RFC822.SIZE {len(m['data'])}"
                if "INTERNALDATE" in items:
                    head += f' INTERNALDATE "{imap_date(m["date"])}"'
                if "BODY.PEEK[HEADER]" in items or "BODY[HEADER]" in items:
                    hdr = m["data"].split(b"\r\n\r\n", 1)[0] + b"\r\n\r\n"
                    self.send((head + f" BODY[HEADER] {{{len(hdr)}}}\r\n").encode() + hdr + b")\r\n")
                elif "BODY.PEEK[]" in items or "BODY[]" in items or "RFC822" in items.replace("RFC822.SIZE", ""):
                    if u in self.store.no_body:
                        continue
                    self.send((head + f" BODY[] {{{len(m['data'])}}}\r\n").encode() + m["data"] + b")\r\n")
                    if "BODY[]" in items and "PEEK" not in items and not self.readonly:
                        m["flags"].add("\\Seen")
                else:
                    self.send(head + ")")
        elif cmd == "UID STORE":
            spec, how, flags = args.split(" ", 2)
            flags = set(parse_args(flags)[0]) if flags.startswith("(") else {flags}
            uids = [m["uid"] for m in self.box.msgs]
            for u in uid_set(spec, uids):
                m = self.box.msgs[uids.index(u)]
                if how.upper().startswith("+"):
                    m["flags"] |= flags
                elif how.upper().startswith("-"):
                    m["flags"] -= flags
                else:
                    m["flags"] = set(flags)
                if ".SILENT" not in how.upper():
                    self.send(f"* {uids.index(u) + 1} FETCH (UID {u} FLAGS ({' '.join(sorted(m['flags']))}))")
            self.store.changed()
        elif cmd in ("UID MOVE", "UID COPY"):
            spec, target = args.split(" ", 1)
            target = parse_args(target)[0]
            target = "INBOX" if target.upper() == "INBOX" else target
            if target not in self.store.boxes:
                self.send(f"{tag} NO [TRYCREATE] no such mailbox")
                return False
            uids = [m["uid"] for m in self.box.msgs]
            chosen = uid_set(spec, uids)
            new = []
            for u in chosen:
                m = self.box.msgs[uids.index(u)]
                new.append(self.store.put(target, m["data"], date=m["date"], flags=m["flags"] - {"\\Deleted"}))
            if cmd == "UID MOVE":
                for u in sorted(chosen, reverse=True):
                    i = [m["uid"] for m in self.box.msgs].index(u)
                    del self.box.msgs[i]
                    self.send(f"* {i + 1} EXPUNGE")
            self.store.changed()
            if chosen:
                code = (f"[COPYUID {self.store.boxes[target].uidvalidity} {','.join(map(str, chosen))} "
                        f"{','.join(map(str, new))}] ")
            else:
                code = ""
            self.send(f"{tag} OK {code}{cmd} done")
            return False
        elif cmd == "UID EXPUNGE":
            uids = [m["uid"] for m in self.box.msgs]
            chosen = set(uid_set(args.strip(), uids))
            for i in range(len(self.box.msgs) - 1, -1, -1):
                if self.box.msgs[i]["uid"] in chosen and "\\Deleted" in self.box.msgs[i]["flags"]:
                    del self.box.msgs[i]
                    self.send(f"* {i + 1} EXPUNGE")
            self.store.changed()
        elif cmd in ("EXPUNGE", "CLOSE"):
            for i in range(len(self.box.msgs) - 1, -1, -1):
                if "\\Deleted" in self.box.msgs[i]["flags"]:
                    del self.box.msgs[i]
                    if cmd == "EXPUNGE":
                        self.send(f"* {i + 1} EXPUNGE")
            self.store.changed()
            if cmd == "CLOSE":
                self.box = None
        else:
            self.send(f"{tag} BAD unknown command {cmd}")
            return False
        self.send(f"{tag} OK {cmd} done")
        return False

    def search(self, crit):
        """ALL, SINCE d-Mon-yyyy, HEADER name value, UID set, UNSEEN, DELETED and NOT DELETED."""
        out = []
        for m in self.box.msgs:
            keep, i = True, 0
            msg = None
            while i < len(crit):
                c = str(crit[i]).upper()
                neg = c == "NOT"
                if neg:
                    i += 1
                    c = str(crit[i]).upper()
                if c == "ALL":
                    hit = True
                elif c == "SINCE":
                    i += 1
                    day = time.mktime(time.strptime(crit[i], "%d-%b-%Y"))
                    hit = m["date"] >= day - 86400  # dates are days in the server's zone: a day's margin
                elif c == "HEADER":
                    msg = msg or email.message_from_bytes(m["data"])
                    name, value = crit[i + 1], crit[i + 2]
                    i += 2
                    hit = value.lower() in str(msg.get(name, "")).lower()
                elif c == "UNSEEN":
                    hit = "\\Seen" not in m["flags"]
                elif c == "DELETED":
                    hit = "\\Deleted" in m["flags"]
                elif c == "UID":
                    i += 1
                    hit = m["uid"] in uid_set(crit[i], [x["uid"] for x in self.box.msgs])
                else:
                    raise ValueError(f"search {c} not known to the test server")
                keep = keep and (hit != neg)
                i += 1
            if keep:
                out.append(m["uid"])
        return out


class SMTPHandler(socketserver.StreamRequestHandler):
    def send(self, line):
        self.wfile.write(line.encode("utf-8") + b"\r\n")
        self.wfile.flush()

    def handle(self):
        srv = self.server
        tls = not srv.starttls
        authed, mail_from, rcpt = False, None, []
        self.send("220 test sink ready")
        while True:
            line = self.rfile.readline()
            if not line:
                return
            text = line.decode("utf-8", "replace").rstrip("\r\n")
            verb = text.split(" ", 1)[0].upper()
            if verb in ("EHLO", "HELO"):
                lines = ["test sink"]
                if not tls:
                    lines.append("STARTTLS")
                else:
                    lines.append("AUTH PLAIN")
                lines.append("8BITMIME")
                for i, x in enumerate(lines):
                    self.send(("250 " if i == len(lines) - 1 else "250-") + x)
            elif verb == "STARTTLS" and not tls:
                self.send("220 go ahead")
                self.request = srv.ctx.wrap_socket(self.request, server_side=True)
                self.rfile = self.request.makefile("rb")
                self.wfile = self.request.makefile("wb")
                tls = True
            elif verb == "AUTH":
                if not tls:
                    self.send("530 TLS first")
                    continue
                parts = text.split(" ")
                blob = parts[2] if len(parts) > 2 else None
                if blob is None:
                    self.send("334 ")
                    blob = self.rfile.readline().decode().strip()
                try:
                    _, user, password = base64.b64decode(blob).decode("utf-8").split("\0")
                except ValueError:
                    user = password = None
                if user == srv.user and password == srv.password:
                    authed = True
                    self.send("235 ok")
                else:
                    self.send("535 bad credentials")
            elif verb == "MAIL":
                if not authed:
                    self.send("530 authentication required")
                    continue
                mail_from = re.search(r"<([^>]*)>", text).group(1)
                rcpt = []
                self.send("250 ok")
            elif verb == "RCPT":
                if srv.drop == "RCPT":
                    return
                rcpt.append(re.search(r"<([^>]*)>", text).group(1))
                self.send("250 ok")
            elif verb == "DATA":
                if srv.drop == "DATA":
                    self.send("554 no data today")
                    continue
                self.send("354 end with .")
                data = b""
                while True:
                    ln = self.rfile.readline()
                    if ln in (b".\r\n", b".\n", b""):
                        break
                    data += ln[1:] if ln.startswith(b"..") else ln
                srv.deliver({"from": mail_from, "to": rcpt, "data": data})
                if srv.drop == "AFTER_DATA":  # (taken, the answer lost: the mail left)
                    return
                self.send("250 ok: queued as test")
            elif verb == "RSET":
                mail_from, rcpt = None, []
                self.send("250 ok")
            elif verb == "NOOP":
                self.send("250 ok")
            elif verb == "QUIT":
                self.send("221 bye")
                return
            else:
                self.send("502 not here")


class TLSServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, handler, ctx, wrap=True):
        super().__init__(("127.0.0.1", 0), handler)
        self.ctx = ctx
        self.wrap = wrap

    def get_request(self):
        sock, addr = self.socket.accept()
        if self.wrap:
            sock = self.ctx.wrap_socket(sock, server_side=True)
        return sock, addr

    def handle_error(self, request, client_address):
        pass  # a client that went away, a failed handshake: not the test's business


class MailServers:
    def __init__(self, user="ana@example.com", password="secret", starttls=False):
        self.store = Store()
        self.sent = []
        ctx = tls_context()
        self.imap = TLSServer(IMAPHandler, ctx)
        self.imap.store, self.imap.user, self.imap.password = self.store, user, password
        self.smtp = TLSServer(SMTPHandler, ctx, wrap=not starttls)
        self.smtp.user, self.smtp.password, self.smtp.starttls = user, password, starttls
        self.smtp.deliver = self.deliver
        self.smtp.drop = None  # "RCPT" (connection closed there), "DATA" (554 instead of 354), "AFTER_DATA" (no answer)
        self.on_sent = None
        self.threads = []

    def deliver(self, mail):
        self.sent.append(mail)
        if self.on_sent:
            self.on_sent(mail)

    @property
    def imap_port(self):
        return self.imap.server_address[1]

    @property
    def smtp_port(self):
        return self.smtp.server_address[1]

    def put(self, folder, data, seen=False, date=None, flags=()):
        if isinstance(data, str):
            data = data.encode("utf-8")
        data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        return self.store.put(folder, data, seen, date, flags)

    def folder(self, name):
        """The mails of a folder now: [{"uid", "flags", "msg"}]."""
        with self.store.lock:
            return [{"uid": m["uid"], "flags": set(m["flags"]), "msg": email.message_from_bytes(m["data"])}
                    for m in self.store.boxes[name].msgs]

    def start(self):
        for s in (self.imap, self.smtp):
            t = threading.Thread(target=s.serve_forever, daemon=True)
            t.start()
            self.threads.append(t)
        return self

    def stop(self):
        for s in (self.imap, self.smtp):
            s.shutdown()
            s.server_close()


def account(servers, address="ana@example.com", password="secret", name="Ana"):
    """The account file's content for these servers."""
    return {"address": address, "name": name, "username": address, "password": password,
            "imap_host": "127.0.0.1", "imap_port": servers.imap_port,
            "smtp_host": "127.0.0.1", "smtp_port": servers.smtp_port,
            "smtp_security": "starttls" if servers.smtp.starttls else "ssl"}


def mirror(servers, folder):
    """Keeps what the servers hold as files under `folder`: each mail the sink receives as sent/<n>.json
    ({"from", "to", "data"}), and each mailbox as imap/<Folder>/<uid>[,S].eml, written again after every change
    the client makes. What a check reads after a conversation."""
    imap_dir = os.path.join(folder, "imap")
    sent_dir = os.path.join(folder, "sent")
    os.makedirs(sent_dir, exist_ok=True)

    def on_sent(mail):
        n = len(os.listdir(sent_dir)) + 1
        with open(os.path.join(sent_dir, f"{n}.json"), "w", encoding="utf-8") as fh:
            json.dump({"from": mail["from"], "to": mail["to"], "data": mail["data"].decode("utf-8", "replace")}, fh)

    def on_change(store):
        for name, box in store.boxes.items():
            d = os.path.join(imap_dir, name)
            os.makedirs(d, exist_ok=True)
            for f in os.listdir(d):
                os.remove(os.path.join(d, f))
            for m in box.msgs:
                suffix = ",S" if "\\Seen" in m["flags"] else ""
                with open(os.path.join(d, f"{m['uid']:04d}{suffix}.eml"), "wb") as fh:
                    fh.write(m["data"])

    servers.on_sent = on_sent
    servers.store.on_change = on_change
    on_change(servers.store)


def main(argv):
    import argparse
    ap = argparse.ArgumentParser(prog="mail_fake.py")
    ap.add_argument("dir")
    ap.add_argument("--user", default="ana@example.com")
    ap.add_argument("--password", default="secret")
    ap.add_argument("--starttls", action="store_true")
    a = ap.parse_args(argv)
    servers = MailServers(a.user, a.password, a.starttls)
    imap_dir = os.path.join(a.dir, "imap")
    for folder in sorted(os.listdir(imap_dir)) if os.path.isdir(imap_dir) else []:
        name = "INBOX" if folder.upper() == "INBOX" else folder
        servers.store.boxes.setdefault(name, Box(name))
        for f in sorted(os.listdir(os.path.join(imap_dir, folder))):
            with open(os.path.join(imap_dir, folder, f), "rb") as fh:
                servers.put(name, fh.read(), seen=f.endswith(",S") or ",S." in f)
    mirror(servers, a.dir)
    servers.start()
    with open(os.path.join(a.dir, "ports.json.tmp"), "w") as fh:
        json.dump({"imap": servers.imap_port, "smtp": servers.smtp_port, "pid": os.getpid()}, fh)
    os.replace(os.path.join(a.dir, "ports.json.tmp"), os.path.join(a.dir, "ports.json"))
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        servers.stop()


if __name__ == "__main__":
    main(sys.argv[1:])
