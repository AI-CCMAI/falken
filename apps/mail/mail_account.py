"""Setting up the mail account, by the person and only by them (MAIL-PLAN 2).

    python3 mail_account.py          (in OSYR: osyr mail account, in a terminal window of its own)

Asks for the address, guesses the servers for the known providers (asks for them otherwise), reads the password
without echo, tries to log in to both servers and only then saves the account file (0600, in a folder of 0700).
The password is never in a command line, the environment, a log or an answer; the model never sees what is
typed here. Outlook.com and Hotmail are refused: they accept only OAuth (decided by the owner: password and
app-password accounts only).
"""
import getpass
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import mail_net as net  # noqa: E402
import mail_text as tx  # noqa: E402


def ask(prompt, default=None, read=input):
    shown = f"{prompt} [{default}]: " if default not in (None, "") else f"{prompt}: "
    try:
        got = read(shown).strip()
    except EOFError:
        raise SystemExit(1)
    return got or (default if default is not None else "")


def number(text):
    return int(text) if text.isdigit() and 0 < int(text) < 65536 else None


def setup(read=input, secret=getpass.getpass, out=print, test=net.test_login):
    """The questions, the test login and the file. Returns 0 when the account was saved."""
    out("Mail account. The password stays on this computer, in a file only you can read.")
    address = ""
    while not net.ADDRESS_OK(address):
        address = ask("Your mail address", read=read).lower()
        if not net.ADDRESS_OK(address):
            out("That is not a mail address (name@example.com).")
    try:
        imap_host, imap_port, smtp_host, smtp_port, security, note = net.guess_servers(address)
    except net.MailError as e:
        out(e.hint)
        return 1
    name = tx.clean(ask("Your name, as others see it on your mails", read=read))[:80]
    out(f"Servers: {imap_host}:{imap_port} to read, {smtp_host}:{smtp_port} to send. Password: {note}.")
    if ask("Change the servers? (y/N)", "n", read=read).lower().startswith(("y", "s")):
        imap_host = ask("Server to read (IMAP, encrypted)", imap_host, read=read)
        imap_port = number(ask("Its port", str(imap_port), read=read))
        smtp_host = ask("Server to send (SMTP)", smtp_host, read=read)
        smtp_port = number(ask("Its port (465 encrypted, 587 with STARTTLS)", str(smtp_port), read=read))
        if not imap_port or not smtp_port:
            out("A port is a number (993, 465, 587): nothing was saved.")
            return 1
        security = ask("Encrypted from the start (ssl, usual on 465) or with STARTTLS (usual on 587)?",
                       "ssl" if smtp_port == 465 else "starttls", read=read).lower()
        if security not in ("ssl", "starttls"):
            out("Only ssl or starttls: there is no unencrypted way.")
            return 1
    username = ask("User name on the servers", address, read=read)
    try:
        password = secret("Password (not shown as you type): ")
    except (EOFError, KeyboardInterrupt):
        out("")
        return 1
    if not password:
        out("No password: nothing was saved.")
        return 1
    password = net.clean_password(imap_host, password)
    acc = {"address": address, "name": name, "username": username, "password": password,
           "imap_host": imap_host, "imap_port": imap_port, "smtp_host": smtp_host, "smtp_port": smtp_port,
           "smtp_security": security}
    out("Trying to log in…")
    try:
        test(acc)
    except net.MailError as e:
        if e.code == "LOGIN_FAILED":
            out(f"The mail server refused the password. {net.app_password_help(imap_host)}")
            out("Nothing was saved. Run osyr mail account again (or type /mail account in the chat).")
        else:
            out(f"It did not work: {e.hint}")
            out("Nothing was saved. Run osyr mail account again when it is fixed.")
        return 1
    path = net.save_account(acc)
    out(f"Done: the account is saved ({path}, only you can read it).")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(setup())
    except KeyboardInterrupt:
        print()
        sys.exit(1)
