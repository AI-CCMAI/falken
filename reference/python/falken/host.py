"""The Falken host: the operating system's part between the agent and the applications.

    falken-host apps
    falken-host caps [APP]
    falken-host call APP.CAPABILITY [--args JSON] [--confirm TOKEN] [--request TEXT] [--session ID]
    falken-host undo [APP] [--confirm TOKEN] [--session ID]
    falken-host hide APP
    falken-host log [--last N] [--json]

What it does for every call:
1. Starts the application (an MCP server over stdio) and reads its capabilities.
2. Looks at the declared risk. If the action needs confirmation (delete, send, spend,
   or no declared risk), it does not run it: it asks the application for a preview and
   answers CONFIRM_REQUIRED with a single-use token. The action only runs when the call
   is repeated with that token, which the agent may pass only after the user's yes
   (principles 3 and 4).
3. Runs it and, if the capability has a postcondition, checks it by calling a read
   capability (principle 5).
4. Writes a line in the user's audit log (principle 6).
5. If the answer carries a view, shows it in a window and leaves it out of what the
   agent reads (principle 8).

Undo is the host's too: an application says how each action is taken back (`undo` in
its answer) and the host keeps it in the log, so "undo that" works the same everywhere.

It always answers with the contract of `osyr --json`: {ok, code, data, hint, confirm},
plus `say` (a summary to be spoken), `verified` and `undo` when there are any.
"""
import argparse
import fcntl
import hashlib
import json
import os
import secrets
import shlex
import shutil
import stat
import sys
import tempfile
import time

from . import (META_CONFIRM, META_DRY_RUN, META_LISTED, META_POSTCONDITION, META_PREVIEW, META_RISK,
               META_RISK_BY_PREVIEW, META_SECRETS, META_VIEW, RISKS, mcp)
from .result import Result, fail

CONFIRM_RISKS = {"delete", "send", "spend"}
# How far each risk goes, for a risk given by a preview (falken/risk_by_preview): it may raise the declared one, never
# lower it
RISK_RANK = {r: i for i, r in enumerate(("read", "create", "modify", "delete", "send", "spend"))}
TOKEN_TTL = 300  # seconds
VIEW_WAIT = 10   # seconds a view's window has to come up (it is waited for only as long as it takes)
LIB_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _xdg(var, default):
    return os.environ.get(var) or os.path.expanduser(default)


def app_dirs():
    if os.environ.get("FALKEN_APPS"):
        return os.environ["FALKEN_APPS"].split(os.pathsep)
    return [os.path.join(LIB_DIR, "apps"), "/usr/lib/falken/apps",
            os.path.join(_xdg("XDG_DATA_HOME", "~/.local/share"), "falken", "apps")]


def audit_path():
    return os.environ.get("FALKEN_AUDIT") or os.path.join(
        _xdg("XDG_DATA_HOME", "~/.local/share"), "falken", "audit.jsonl")


def state_dir():
    return os.environ.get("FALKEN_STATE") or os.path.join(
        _xdg("XDG_STATE_HOME", "~/.local/state"), "falken")


def runtime_dir():
    """What lasts as long as the session: which view is on the screen."""
    base = os.environ.get("FALKEN_RUNTIME")
    if not base:
        xdg = os.environ.get("XDG_RUNTIME_DIR")
        if xdg:
            base = os.path.join(xdg, "falken")
        else:
            return own_private_dir(os.path.join(tempfile.gettempdir(), f"falken-{os.getuid()}"))
    os.makedirs(base, mode=0o700, exist_ok=True)
    return base


# --- Calls that reached the browser ------------------------------------------------------
# Every call to the browser, also one an application makes inside its own call (news.open opens the story with
# browser.open and puts the page in its result), adds a byte to a file of the session. The agent's side reads its
# size before and after a call: when it grew, what comes back may carry a page's text, whatever the outer
# application (OSYR marks such a result after a fill of its password vault). Written before the browser runs.

BROWSER_APPS = ("browser",)


def browser_reached_path():
    return os.path.join(runtime_dir(), "browser-reached")


def note_browser_reached():
    fd = os.open(browser_reached_path(), os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, b".")
    finally:
        os.close(fd)


def browser_reached():
    """How many calls reached the browser in this session (0 before the first), or None when it cannot be told."""
    try:
        st = os.lstat(browser_reached_path())
    except FileNotFoundError:
        return 0
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
        return None
    return st.st_size


def own_private_dir(path):
    """A folder in a place anyone can write to (/tmp) is used only if it is a real folder (not a
    link), is the user's and nobody else's can enter it. One that is there in another shape
    may have been put by someone else: it is not used, and the error says why."""
    try:
        os.mkdir(path, 0o700)
        os.chmod(path, 0o700)  # (a umask must not narrow it)
    except FileExistsError:
        pass
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
        raise OSError(f"{path} is not a private folder of this user (a real folder, owned by them, "
                      "mode 700): it is not used. Remove it, or set FALKEN_RUNTIME or XDG_RUNTIME_DIR.")
    return path


# --- The installed applications -------------------------------------------------

def load_manifests():
    """Each installed application is a file <name>.json with {name, command}.
    In `command`, {dir} stands for the manifest's folder."""
    apps = {}
    for d in app_dirs():
        if not os.path.isdir(d):
            continue
        for f in sorted(os.listdir(d)):
            if not f.endswith(".json"):
                continue
            path = os.path.join(d, f)
            try:
                with open(path, encoding="utf-8") as fh:
                    m = json.load(fh)
                m["command"] = [c.replace("{dir}", d) for c in m["command"]]
                apps.setdefault(m["name"], m)  # the first one wins: the system's before the user's
            except (OSError, ValueError, KeyError, TypeError):
                continue
    return apps


def connect(manifest, extra_env=None):
    env = dict(os.environ)
    env.update(extra_env or {})
    env["PYTHONPATH"] = os.pathsep.join(p for p in (LIB_DIR, env.get("PYTHONPATH")) if p)
    return mcp.Client(manifest["command"], env=env)


def describe_app(app_name):
    """What an agent needs to use an application: its title, its instructions and its
    capabilities (the MCP tools as the application gives them). None if it is not installed."""
    manifest = load_manifests().get(app_name)
    if manifest is None:
        return None
    client = connect(manifest)
    try:
        return {"name": app_name, "title": client.server_info.get("title") or app_name,
                "description": manifest.get("description", ""),
                "instructions": client.instructions, "tools": client.list_tools()}
    finally:
        client.close()


# --- Confirmations waiting for the user ------------------------------------------

def _pending_file():
    return os.path.join(state_dir(), "pending.json")


def _key(token):
    """What is kept of a token: its hash. A pending confirmation is a file of the user's
    folder, which a program of the assistant may manage to read; the token itself only
    travels to the one who asks the user (osyr-chat), so what is on disk is no use to repeat it."""
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def _load_pending():
    try:
        with open(_pending_file(), encoding="utf-8") as fh:
            pending = json.load(fh)
    except (OSError, ValueError):
        return {}
    return _alive(pending)


def _alive(pending):
    """Without the confirmations that have expired (or are not what they should be)."""
    now = time.time()
    return {t: p for t, p in pending.items()
            if isinstance(p, dict) and isinstance(p.get("expires"), (int, float)) and p["expires"] > now}


def _save_pending(pending):
    os.makedirs(state_dir(), mode=0o700, exist_ok=True)
    tmp = _pending_file() + ".tmp"
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as fh:
        json.dump(_alive(pending), fh)
    os.replace(tmp, _pending_file())


# --- Audit log ---------------------------------------------------------------------

LOG_TEXT = 60  # characters of a long text the log keeps


def redact(args, secret_names, props=None):
    """What the log keeps of the arguments: no secrets, and of a capability's long text (the
    parameter marked with contentMediaType) only its start and its length. What the user
    said is in `request`; a note's whole text is in the note, not in the log."""
    out = {}
    for k, v in args.items():
        if k in secret_names:
            out[k] = "[secret]"
        elif isinstance(v, str) and "contentMediaType" in ((props or {}).get(k) or {}):
            out[k] = {"cut": v[:LOG_TEXT] + ("…" if len(v) > LOG_TEXT else ""), "chars": len(v)}
        else:
            out[k] = v
    return out


def audit(entry):
    """Writes one event. Its id is what a later undo points at."""
    entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "id": secrets.token_hex(4), **entry}
    path = audit_path()
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def describe(e):
    """One line of the log in plain words."""
    args = ", ".join(f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in e.get("args", {}).items())
    s = f"{e['ts'][:16].replace('T', ' ')}  {e['app']}.{e['capability']}({args}) [{e['risk']}]"
    if e.get("undoes"):
        s += " — undo"
    if e["event"] == "confirmation_requested":
        return s + " — asked the user for confirmation"
    if e["event"] == "confirmation_rejected":
        return s + f" — not run: {e['result']['code']}"
    if e.get("confirmed"):
        s += " — confirmed by the user"
    s += " — " + ("done" if e["result"]["ok"] else f"failed: {e['result']['code']}")
    if e.get("verified") is True:
        s += ", verified"
    elif e.get("verified") is False:
        s += ", VERIFICATION FAILED"
    elif e.get("unconfirmed"):
        s += ", not confirmed (the check could not be completed)"
    if e.get("undo"):
        s += f" (undo: {e['app']}.{e['undo']['call']})"
    if e.get("request"):
        s += f"\n    request: {e['request']}"
    return s


def read_log(last=20):
    try:
        with open(audit_path(), encoding="utf-8") as fh:
            lines = fh.readlines()[-last:]
    except OSError:
        return []
    entries = []
    for line in lines:
        try:
            entries.append(json.loads(line))
        except ValueError:
            continue
    return entries


# --- Postconditions ------------------------------------------------------------------

def _resolve(value, ctx):
    """Puts the value in place of "$args.x" and "$result.data.x"."""
    if isinstance(value, str) and value.startswith("$"):
        cur = ctx
        for part in value[1:].split("."):
            if not isinstance(cur, dict) or part not in cur:
                return None
            cur = cur[part]
        return cur
    if isinstance(value, dict):
        return {k: _resolve(v, ctx) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve(v, ctx) for v in value]
    return value


def matches(actual, expect):
    """Partial match: every key of `expect` must be in `actual` with that value.
    {"$contains": x} checks that x is inside a text or a list."""
    if isinstance(expect, dict) and set(expect) == {"$contains"}:
        try:
            return expect["$contains"] in actual
        except TypeError:
            return False
    if isinstance(expect, dict):
        return isinstance(actual, dict) and all(
            k in actual and matches(actual[k], v) for k, v in expect.items())
    return actual == expect


def _structured(res):
    body = res.get("structuredContent")
    if body is None:
        try:
            body = json.loads(res["content"][0]["text"])
        except (KeyError, IndexError, ValueError, TypeError):
            body = {"ok": not res.get("isError"), "code": "OK" if not res.get("isError")
                    else "ERROR", "data": {"content": res.get("content")}}
    return body


def verify(client, tools, post, args, body):
    """Runs the postcondition's check. Returns True, False, or None when the check could not run (it did not answer
    in time, or the application broke): an action the application reported done is then done but not confirmed,
    never a failure (a mail the server took would be sent again). What a check answers is never None."""
    check = tools.get(post.get("call"))
    if check is None or (check.get("_meta") or {}).get(META_RISK) != "read":
        return False  # only read capabilities may verify
    ctx = {"args": args, "result": body}
    check_args = _resolve(post.get("args", {}), ctx)
    expect = _resolve(post.get("expect", {"ok": True}), ctx)
    try:
        out = _structured(client.call_tool(post["call"], check_args))
    except mcp.RPCError:
        return None
    return matches(out, expect)


def unconfirmed_hint(risk):
    if risk == "send":
        return ("It was sent (the application reported success), but it could not be confirmed: tell the user it "
                "was sent, not confirmed. Do NOT send it again.")
    return ("The application reported it done, but it could not be confirmed: tell the user, and check before "
            "repeating it.")


def not_verified_hint(risk):
    if risk == "send":
        return ("The application reported it sent but the check failed: it may have gone out. Tell the user; do NOT "
                "send it again without asking them.")
    return "The application reported success but the check failed; tell the user."


# --- Views -------------------------------------------------------------------------
#
# A view is the answer of a read capability, drawn by the host (falken.view) in a window.
# The application draws nothing. What is on the screen is written in a small file, the
# request: {"call": capability, "args": {...}}; the window calls that capability itself,
# again and again, so it always shows the work as it is now. {"close": true} closes it.

def view_request_path(app_name):
    return os.path.join(runtime_dir(), f"view-{app_name}.json")


def view_lock_path(app_name):
    return os.path.join(runtime_dir(), f"view-{app_name}.lock")


def read_view_request(app_name):
    """The request, or None when there is none (nothing to show: a view closes)."""
    try:
        with open(view_request_path(app_name), encoding="utf-8") as fh:
            req = json.load(fh)
    except (OSError, ValueError):
        return None
    return req if isinstance(req, dict) else None


def write_view_request(app_name, request):
    path = view_request_path(app_name)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(request, fh, ensure_ascii=False)
    os.replace(tmp, path)


def view_alive(app_name):
    """A view holds a lock on its file for as long as it lives; no stale pid to be wrong about."""
    try:
        fd = os.open(view_lock_path(app_name), os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def view_command(app_name, title):
    """The command that opens the view's window, or None when there is no screen.
    FALKEN_VIEW_CMD (a JSON list, or words as in a shell) replaces it; {app} and {title}
    stand for the application's name and title. 'none' turns views off."""
    custom = os.environ.get("FALKEN_VIEW_CMD")
    if custom is not None:
        if custom.strip().lower() in ("", "none", "off"):
            return None
        try:
            words = json.loads(custom)
        except ValueError:
            words = shlex.split(custom)
        if not isinstance(words, list) or not words:
            return None
    elif os.environ.get("WAYLAND_DISPLAY") and shutil.which("foot"):
        # (--log-level=error: foot's warnings about what the compositor lacks are no error of the window's,
        # and would fill views.err, which a problem report counts as error output)
        words = ["foot", "--log-level=error", "--app-id=falken-view", "--title", "{title}",
                 sys.executable, "-s", "-m", "falken.view", "{app}"]
    else:
        return None
    return [str(w).replace("{app}", app_name).replace("{title}", title) for w in words]


ERR_MAX = 64 * 1024  # bytes of a program's error output kept (then .old; the two together, twice that)


def error_file(name):
    """A file in the state folder for what a program started apart writes on stderr (NAME.err):
    a window's crash leaves its traceback there, not nowhere. The previous run's is kept as
    NAME.err.old when it grew past ERR_MAX. Never a link; None when it cannot be opened (then
    the output goes nowhere, as before). It is the user's alone: a message can name their files,
    so a problem report reads only the shape of a traceback in it (file, line, kind of error)."""
    try:
        os.makedirs(state_dir(), mode=0o700, exist_ok=True)
        path = os.path.join(state_dir(), name + ".err")
        try:
            if os.lstat(path).st_size > ERR_MAX:
                os.replace(path, path + ".old")
        except FileNotFoundError:
            pass
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o600)
        if not stat.S_ISREG(os.fstat(fd).st_mode):  # a FIFO or a device in its place: not ours to write
            os.close(fd)
            return None
        return fd
    except OSError:
        return None


def error_pipe(name):
    """Like error_file, but the cap holds while the program runs: it gets the write end of a pipe and a small
    relay (a process of its own, gone when the program closes its stderr) copies it into NAME.err, stepping the
    file aside past ERR_MAX as it goes. Returns the write end (the caller closes it), or what error_file gives
    when the relay cannot be started; None when the file cannot be opened."""
    fd = error_file(name)
    if fd is None:
        return None
    try:
        r, w = os.pipe()
    except OSError:
        return fd
    try:
        pid = os.fork()
    except OSError:
        os.close(r)
        os.close(w)
        return fd
    if pid:
        os.waitpid(pid, 0)
        os.close(r)
        os.close(fd)
        return w
    status = 0
    try:
        os.setsid()
        if os.fork() == 0:
            status = 1
            os.close(w)
            null = os.open(os.devnull, os.O_RDWR)
            for i in (0, 1, 2):
                os.dup2(null, i)
            keep = {r, fd}
            for i in range(3, 256):
                if i not in keep:
                    try:
                        os.close(i)
                    except OSError:
                        pass
            written = os.fstat(fd).st_size
            while True:
                chunk = os.read(r, 8192)
                if not chunk:
                    break
                if written + len(chunk) > ERR_MAX:
                    os.close(fd)
                    try:
                        path = os.path.join(state_dir(), name + ".err")
                        os.replace(path, path + ".old")
                    except OSError:
                        pass
                    nfd = error_file(name)
                    if nfd is None:
                        fd = None
                        break
                    fd, written = nfd, 0
                try:
                    os.write(fd, chunk)
                except OSError:
                    break
                written += len(chunk)
            status = 0
    except BaseException:
        pass
    finally:
        os._exit(status)


def start_apart(cmd, env, err_name=None):
    """Starts a program that outlives this one and is nobody's child: nothing is left to
    wait for, whether the host is a command that ends at once or a program that stays.
    err_name: what it writes on stderr goes to that file of the state folder (error_file)."""
    pid = os.fork()
    if pid:
        os.waitpid(pid, 0)
        return
    status = 0
    try:
        os.setsid()
        if os.fork() == 0:
            status = 127  # only reached if the program cannot be started
            null = os.open(os.devnull, os.O_RDWR)
            err = error_pipe(err_name) if err_name else None
            for fd in (0, 1, 2):
                os.dup2(err if fd == 2 and err is not None else null, fd)
            os.execvpe(cmd[0], cmd, env)
    finally:
        os._exit(status)


def open_view(app_name, title, cap_name, args):
    """Puts a view on the screen. None when it is there, or the reason it is not."""
    try:
        write_view_request(app_name, {"call": cap_name, "args": args})
    except OSError as e:
        return f"there is no safe place for the window's files: {e}"
    if view_alive(app_name):
        return None  # the open window reads the new request by itself
    cmd = view_command(app_name, title)
    if not cmd:
        return "no screen to show it on"
    if not shutil.which(cmd[0]):
        return f"the window could not be opened: no program {cmd[0]}"
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (LIB_DIR, env.get("PYTHONPATH")) if p)
    try:
        start_apart(cmd, env, err_name="views")
    except OSError as e:
        return f"the window could not be opened: {e}"
    deadline = time.monotonic() + VIEW_WAIT
    while time.monotonic() < deadline:
        if view_alive(app_name):
            return None
        time.sleep(0.05)
    return "the window did not open"


def hide(app_name):
    """Closes the application's view, if one is open."""
    if app_name not in load_manifests():
        return fail("UNKNOWN_APP", "Run: falken-host apps")
    was_open = view_alive(app_name)
    try:
        write_view_request(app_name, {"close": True})
    except OSError as e:
        return fail("NO_RUNTIME", f"There is no safe place for the window's files: {e}")
    return Result(data={"closed": was_open},
                  say="Closed." if was_open else "Nothing was on the screen.")


# --- Calling a capability -------------------------------------------------------------

def call(target, args=None, token=None, request=None, views=True, session=None):
    """Runs APP.CAPABILITY. With views=False a view is returned instead of shown.
    `session` is the conversation the call belongs to (undo is kept apart by it)."""
    args = args or {}
    if "." not in target:
        return fail("BAD_TARGET", "Use APP.CAPABILITY, e.g. notes.list")
    app_name, cap_name = target.split(".", 1)
    manifest = load_manifests().get(app_name)
    if manifest is None:
        return fail("UNKNOWN_APP", "Run: falken-host apps")
    if app_name in BROWSER_APPS:
        try:
            note_browser_reached()
        except OSError as e:
            return fail("APP_BROKEN", "The browser's calls cannot be counted: it is not used.", {"error": str(e)})
    try:
        client = connect(manifest)
    except (OSError, mcp.RPCError) as e:
        return fail("APP_BROKEN", "The application does not start.", {"error": str(e)})
    try:
        return _call(client, app_name, cap_name, args, token, request, views=views, session=session)
    except mcp.RPCError as e:
        return fail("APP_ERROR", e.message)
    finally:
        client.close()


def _call(client, app_name, cap_name, args, token, request, views=True, undoes=None, session=None):
    tools = {t["name"]: t for t in client.list_tools()}
    tool = tools.get(cap_name)
    if tool is None:
        return fail("UNKNOWN_CAPABILITY", f"Run: falken-host caps {app_name}",
                    {"capabilities": sorted(tools)})
    meta = tool.get("_meta") or {}
    risk = meta.get(META_RISK, "unknown")
    secret_names = meta.get(META_SECRETS, [])
    props = (tool.get("inputSchema") or {}).get("properties") or {}
    needs_confirm = risk in CONFIRM_RISKS or risk == "unknown" or meta.get(META_CONFIRM) is True
    entry = {"app": app_name, "capability": cap_name, "risk": risk,
             "args": redact(args, secret_names, props), "request": request, "session": session}
    if undoes:
        entry["undoes"] = undoes

    confirmed = False
    preview = None
    by_preview = meta.get(META_RISK_BY_PREVIEW) is True and bool(meta.get(META_PREVIEW))
    if by_preview and token is None:
        # The risk of this call is the one its preview gives (a plain button modifies, a form sends): the preview
        # is asked first, every time, and what it fixes is what runs, asked about or not
        preview = _structured(client.call_tool(cap_name, args, {META_DRY_RUN: True}))
        if not preview.get("ok"):
            return Result(False, preview.get("code", "ERROR"), preview.get("data"), preview.get("hint"))
        said = (preview.get("data") or {}).get("risk") if isinstance(preview.get("data"), dict) else None
        if said not in RISKS:
            risk = "unknown"  # a preview that does not say: asked, as an undeclared risk is
        elif RISK_RANK[said] > RISK_RANK.get(risk, -1):
            risk = said
        entry["risk"] = risk
        needs_confirm = risk in CONFIRM_RISKS or risk == "unknown" or meta.get(META_CONFIRM) is True
        will = preview.get("data")
        if not needs_confirm and isinstance(will, dict) and isinstance(will.get("args"), dict):
            args = will["args"]
            entry["args"] = redact(args, secret_names, props)
    if needs_confirm or (by_preview and token is not None):
        pending = _load_pending()
        run_args = None
        if token is None:
            # A preview: what is going to happen, without doing it
            if preview is None and meta.get(META_PREVIEW):
                preview = _structured(client.call_tool(cap_name, args, {META_DRY_RUN: True}))
                if not preview.get("ok"):
                    return Result(False, preview.get("code", "ERROR"), preview.get("data"),
                                  preview.get("hint"))
            if preview is not None:
                will = preview.get("data")
                if isinstance(will, dict) and isinstance(will.get("args"), dict):
                    # The preview fixes what will run: the user is shown that, and that is what the yes is for
                    run_args = will["args"]
                    will = {k: v for k, v in will.items() if k != "args"}
            else:
                will = {"will": f"run {app_name}.{cap_name}", "args": entry["args"]}
            token = secrets.token_hex(4)
            pending[_key(token)] = {"target": f"{app_name}.{cap_name}", "args": args, "run": run_args,
                                    "risk": risk, "expires": time.time() + TOKEN_TTL}
            _save_pending(pending)
            audit({"event": "confirmation_requested", **entry})
            r = Result(False, "CONFIRM_REQUIRED", will,
                       f"Ask the user. Only if they say yes, run again with --confirm {token}")
            r.confirm = token
            return r
        p = pending.pop(_key(token), None)
        _save_pending(pending)
        if p is None or p["target"] != f"{app_name}.{cap_name}" or p["args"] != args:
            audit({"event": "confirmation_rejected", **entry,
                   "result": {"ok": False, "code": "CONFIRM_INVALID"}})
            return fail("CONFIRM_INVALID",
                        "The token is wrong, expired or for other arguments. Run without --confirm.")
        confirmed = True
        if p.get("risk") in RISKS:
            entry["risk"] = p["risk"]
        if isinstance(p.get("run"), dict):
            # What the preview fixed is what runs (the words of this call only had to match the ask)
            args = p["run"]
            entry["args"] = redact(args, secret_names, props)

    try:
        body = _structured(client.call_tool(cap_name, args))
    except mcp.RPCError as e:
        body = {"ok": False, "code": "APP_ERROR", "data": {}, "hint": e.message}

    verified, unconfirmed = None, False
    post = meta.get(META_POSTCONDITION)
    if body.get("ok") and post:
        verified = verify(client, tools, post, args, body)
        unconfirmed = verified is None

    audit({"event": "call", **entry, "confirmed": confirmed,
           "result": {"ok": bool(body.get("ok")), "code": body.get("code")},
           "verified": verified, "undo": body.get("undo"), **({"unconfirmed": True} if unconfirmed else {})})

    # A view is for the user's eyes: the window shows it, the agent gets the short answer
    view = body.get("view")
    if view is not None and not (meta.get(META_VIEW) and risk == "read"):
        view = None  # only a read capability that declared it may put something on the screen
    if view is not None and body.get("ok") and views:
        title = client.server_info.get("title") or app_name
        why = open_view(app_name, title, cap_name, args)
        if why:
            body = {"ok": False, "code": "NO_VIEW", "data": {"reason": why},
                    "hint": "It could not be put on the screen. Tell the user, and give them "
                            "the content in words instead."}
        view = None

    r = Result(bool(body.get("ok")), body.get("code", "OK"), body.get("data"), body.get("hint"),
               body.get("say"), body.get("undo"), view)
    r.verified = verified
    if verified is False:
        r.ok, r.code = False, "NOT_VERIFIED"
        r.hint = not_verified_hint(risk)
    elif unconfirmed and r.ok:
        r.unconfirmed = True
        r.hint = unconfirmed_hint(risk) + (" " + r.hint if r.hint else "")
    return r


# --- Undo ----------------------------------------------------------------------------

def last_undoable(app_name=None, session=None):
    """The latest action that can still be taken back: it went well, the application said
    how to undo it, and no undo has taken it back yet. An undo is not undone in turn.
    With a session, only what that conversation did can be taken back."""
    entries = read_log(500)
    undone = {e["undoes"] for e in entries
              if e.get("undoes") and e.get("event") == "call" and e["result"]["ok"]}
    for e in reversed(entries):
        if (e.get("event") == "call" and e.get("undo") and e.get("id") and not e.get("undoes")
                and e["result"]["ok"] and e["id"] not in undone
                and (app_name is None or e.get("app") == app_name)
                and (session is None or e.get("session") == session)):
            return e
    return None


def undo(app_name=None, token=None, request=None, session=None):
    """Takes back the latest action (of one application, or of any). Asked again, it takes
    back the one before. The undo goes through the same door as any call: if what it does
    is a delete, the user confirms it. With a session, only changes of that conversation
    are taken back: what another one did stays."""
    apps = load_manifests()
    if app_name and app_name not in apps:
        return fail("UNKNOWN_APP", "Run: falken-host apps")
    target = last_undoable(app_name, session)
    if target is None or target["app"] not in apps:
        if session is not None and target is None and last_undoable(app_name) is not None:
            return fail("NOTHING_TO_UNDO",
                        "There is no change of this conversation left to take back. Tell the user.")
        return fail("NOTHING_TO_UNDO", "There is no change left to take back. Tell the user.")
    how = target["undo"]
    try:
        client = connect(apps[target["app"]])
    except (OSError, mcp.RPCError) as e:
        return fail("APP_BROKEN", "The application does not start.", {"error": str(e)})
    try:
        r = _call(client, target["app"], how["call"], how.get("args") or {}, token, request,
                  undoes=target["id"], session=session)
    except mcp.RPCError as e:
        return fail("APP_ERROR", e.message)
    finally:
        client.close()
    if r.ok:
        r.data = dict(r.data or {})
        r.data["undid"] = {"action": f"{target['app']}.{target['capability']}",
                           "done_at": target["ts"][:16].replace("T", " ")}
    return r


# --- Discovery -----------------------------------------------------------------------

def compact_tool(t):
    """A capability in short form, for a small model."""
    props = t.get("inputSchema", {}).get("properties", {})
    req = set(t.get("inputSchema", {}).get("required", []))
    params = [p if p in req else p + "?" for p in props]
    meta = t.get("_meta") or {}
    return {"name": t["name"], "risk": meta.get(META_RISK, "unknown"),
            "params": params, "description": t.get("description", "")}


def list_apps():
    apps = load_manifests()
    return Result(data={"apps": [{"name": n, "description": m.get("description", "")}
                                 for n, m in sorted(apps.items())]})


def list_caps(app_name=None):
    """The capabilities an agent is offered (those an application keeps unlisted are left out)."""
    apps = load_manifests()
    names = [app_name] if app_name else sorted(apps)
    out = {}
    for n in names:
        if n not in apps:
            return fail("UNKNOWN_APP", "Run: falken-host apps")
        client = connect(apps[n])
        try:
            out[n] = [compact_tool(t) for t in client.list_tools()
                      if (t.get("_meta") or {}).get(META_LISTED, True)]
        finally:
            client.close()
    return Result(data=out)


# --- Command line ----------------------------------------------------------------------

def as_dict(r):
    d = {"ok": r.ok, "code": r.code, "data": r.data, "hint": r.hint, "confirm": r.confirm}
    for k in ("say", "undo", "view"):
        if getattr(r, k, None):
            d[k] = getattr(r, k)
    if r.verified is not None:
        d["verified"] = r.verified
    if getattr(r, "unconfirmed", False):
        d["unconfirmed"] = True
    return d


def emit(r):
    print(json.dumps(as_dict(r), ensure_ascii=False))
    return 0 if r.ok else 1


def main(argv=None):
    ap = argparse.ArgumentParser(prog="falken-host")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("apps")
    c = sub.add_parser("caps")
    c.add_argument("app", nargs="?")
    c = sub.add_parser("call")
    c.add_argument("target")
    c.add_argument("--args", default="{}")
    c.add_argument("--confirm", metavar="TOKEN")
    c.add_argument("--request", help="what the user asked, for the audit log")
    c.add_argument("--session", default=os.environ.get("FALKEN_SESSION") or None,
                   help="the conversation, to keep undo apart (default: $FALKEN_SESSION)")
    c.add_argument("--print-view", action="store_true", help="print a view instead of showing it")
    c = sub.add_parser("undo")
    c.add_argument("app", nargs="?")
    c.add_argument("--confirm", metavar="TOKEN")
    c.add_argument("--request")
    c.add_argument("--session", default=os.environ.get("FALKEN_SESSION") or None,
                   help="only changes of this conversation are taken back (default: $FALKEN_SESSION)")
    c = sub.add_parser("hide")
    c.add_argument("app")
    c = sub.add_parser("log")
    c.add_argument("--last", type=int, default=20)
    c.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    if a.cmd == "apps":
        return emit(list_apps())
    if a.cmd == "caps":
        return emit(list_caps(a.app))
    if a.cmd == "call":
        try:
            args = json.loads(a.args)
        except ValueError:
            return emit(fail("BAD_ARGS", "--args must be a JSON object"))
        if not isinstance(args, dict):
            return emit(fail("BAD_ARGS", "--args must be a JSON object"))
        return emit(call(a.target, args, a.confirm, a.request, views=not a.print_view, session=a.session))
    if a.cmd == "undo":
        return emit(undo(a.app, a.confirm, a.request, session=a.session))
    if a.cmd == "hide":
        return emit(hide(a.app))
    if a.cmd == "log":
        entries = read_log(a.last)
        if a.json:
            return emit(Result(data={"entries": entries}))
        for e in entries:
            print(describe(e))
        return 0


if __name__ == "__main__":
    sys.exit(main())
