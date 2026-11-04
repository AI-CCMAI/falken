"""El anfitrión Falken: la parte del sistema operativo entre el agente y las aplicaciones.

    falken-host apps
    falken-host caps [APP]
    falken-host call APP.CAPABILITY [--args JSON] [--confirm TOKEN] [--request TEXT]
    falken-host log [--last N] [--json]

Qué hace por cada llamada:
1. Arranca la aplicación (servidor MCP por stdio) y lee sus capacidades.
2. Mira el riesgo declarado. Si la acción exige confirmación (borrar, enviar,
   gastar, o riesgo no declarado), no la ejecuta: pide a la aplicación una vista
   previa y devuelve CONFIRM_REQUIRED con un token de un solo uso. Solo se
   ejecuta al repetir la llamada con ese token, que el agente debe pasar solo
   tras el sí del usuario (principios 3 y 4).
3. Ejecuta y, si la capacidad tiene postcondición, la comprueba llamando a una
   capacidad de lectura (principio 5).
4. Escribe una línea en el registro de auditoría del usuario (principio 6).

Siempre responde con el contrato de `osyr --json`: {ok, code, data, hint,
confirm}, más `say` (resumen para voz), `verified` y `undo` cuando los hay.
"""
import argparse
import json
import os
import secrets
import sys
import time

from . import META_DRY_RUN, META_POSTCONDITION, META_PREVIEW, META_RISK, META_SECRETS, mcp
from .result import Result, fail

CONFIRM_RISKS = {"delete", "send", "spend"}
TOKEN_TTL = 300  # segundos
LIB_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _xdg(var, default):
    return os.environ.get(var) or os.path.expanduser(default)


def app_dirs():
    if os.environ.get("FALKEN_APPS"):
        return os.environ["FALKEN_APPS"].split(os.pathsep)
    return ["/usr/lib/falken/apps", os.path.join(_xdg("XDG_DATA_HOME", "~/.local/share"),
                                                 "falken", "apps")]


def audit_path():
    return os.environ.get("FALKEN_AUDIT") or os.path.join(
        _xdg("XDG_DATA_HOME", "~/.local/share"), "falken", "audit.jsonl")


def state_dir():
    return os.environ.get("FALKEN_STATE") or os.path.join(
        _xdg("XDG_STATE_HOME", "~/.local/state"), "falken")


# --- Registro de aplicaciones ----------------------------------------------

def load_manifests():
    """Cada aplicación instalada es un fichero <nombre>.json con {name, command}.
    En `command`, {dir} se sustituye por la carpeta del manifiesto."""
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
                apps.setdefault(m["name"], m)  # el primero gana: el sistema antes que el usuario
            except (OSError, ValueError, KeyError):
                continue
    return apps


def connect(manifest):
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (LIB_DIR, env.get("PYTHONPATH")) if p)
    return mcp.Client(manifest["command"], env=env)


# --- Confirmaciones pendientes ----------------------------------------------

def _pending_file():
    return os.path.join(state_dir(), "pending.json")


def _load_pending():
    try:
        with open(_pending_file(), encoding="utf-8") as fh:
            pending = json.load(fh)
    except (OSError, ValueError):
        return {}
    now = time.time()
    return {t: p for t, p in pending.items() if p["expires"] > now}


def _save_pending(pending):
    os.makedirs(state_dir(), mode=0o700, exist_ok=True)
    tmp = _pending_file() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(pending, fh)
    os.replace(tmp, _pending_file())


# --- Registro de auditoría ---------------------------------------------------

def redact(args, secret_names):
    return {k: ("[secret]" if k in secret_names else v) for k, v in args.items()}


def audit(entry):
    entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **entry}
    path = audit_path()
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def describe(e):
    """Una línea del registro en lenguaje claro."""
    args = ", ".join(f"{k}={json.dumps(v, ensure_ascii=False)}" for k, v in e.get("args", {}).items())
    s = f"{e['ts'][:16].replace('T', ' ')}  {e['app']}.{e['capability']}({args}) [{e['risk']}]"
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
    if e.get("undo"):
        s += f" (undo: {e['app']}.{e['undo']['call']})"
    if e.get("request"):
        s += f"\n    request: {e['request']}"
    return s


# --- Postcondiciones -------------------------------------------------------------

def _resolve(value, ctx):
    """Sustituye "$args.x" y "$result.data.x" por su valor."""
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
    """Coincidencia parcial: cada clave de `expect` debe estar en `actual` con ese valor.
    {"$contains": x} comprueba que x está dentro de un texto o de una lista."""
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
    """Ejecuta la comprobación de la postcondición. Devuelve True/False."""
    check = tools.get(post.get("call"))
    if check is None or (check.get("_meta") or {}).get(META_RISK) != "read":
        return False  # solo se verifica con capacidades de lectura
    ctx = {"args": args, "result": body}
    check_args = _resolve(post.get("args", {}), ctx)
    expect = _resolve(post.get("expect", {"ok": True}), ctx)
    try:
        out = _structured(client.call_tool(post["call"], check_args))
    except mcp.RPCError:
        return False
    return matches(out, expect)


# --- Llamada ---------------------------------------------------------------

def call(target, args=None, token=None, request=None):
    args = args or {}
    if "." not in target:
        return fail("BAD_TARGET", "Use APP.CAPABILITY, e.g. notes.list")
    app_name, cap_name = target.split(".", 1)
    manifest = load_manifests().get(app_name)
    if manifest is None:
        return fail("UNKNOWN_APP", "Run: falken-host apps")
    client = connect(manifest)
    try:
        return _call(client, app_name, cap_name, args, token, request)
    finally:
        client.close()


def _call(client, app_name, cap_name, args, token, request):
    tools = {t["name"]: t for t in client.list_tools()}
    tool = tools.get(cap_name)
    if tool is None:
        return fail("UNKNOWN_CAPABILITY", f"Run: falken-host caps {app_name}",
                    {"capabilities": sorted(tools)})
    meta = tool.get("_meta") or {}
    risk = meta.get(META_RISK, "unknown")
    secret_names = meta.get(META_SECRETS, [])
    needs_confirm = risk in CONFIRM_RISKS or risk == "unknown"
    entry = {"app": app_name, "capability": cap_name, "risk": risk,
             "args": redact(args, secret_names), "request": request}

    confirmed = False
    if needs_confirm:
        pending = _load_pending()
        if token is None:
            # Vista previa: qué va a pasar, sin hacerlo
            if meta.get(META_PREVIEW):
                preview = _structured(client.call_tool(cap_name, args, {META_DRY_RUN: True}))
                if not preview.get("ok"):
                    return Result(False, preview.get("code", "ERROR"), preview.get("data"),
                                  preview.get("hint"))
                will = preview.get("data")
            else:
                will = {"will": f"run {app_name}.{cap_name}", "args": entry["args"]}
            token = secrets.token_hex(4)
            pending[token] = {"target": f"{app_name}.{cap_name}", "args": args,
                              "expires": time.time() + TOKEN_TTL}
            _save_pending(pending)
            audit({"event": "confirmation_requested", **entry})
            r = Result(False, "CONFIRM_REQUIRED", will,
                       f"Ask the user. Only if they say yes, run again with --confirm {token}")
            r.confirm = token
            return r
        p = pending.pop(token, None)
        _save_pending(pending)
        if p is None or p["target"] != f"{app_name}.{cap_name}" or p["args"] != args:
            audit({"event": "confirmation_rejected", **entry,
                   "result": {"ok": False, "code": "CONFIRM_INVALID"}})
            return fail("CONFIRM_INVALID",
                        "The token is wrong, expired or for other arguments. Run without --confirm.")
        confirmed = True

    try:
        body = _structured(client.call_tool(cap_name, args))
    except mcp.RPCError as e:
        body = {"ok": False, "code": "APP_ERROR", "data": {}, "hint": e.message}

    verified = None
    post = meta.get(META_POSTCONDITION)
    if body.get("ok") and post:
        verified = verify(client, tools, post, args, body)

    audit({"event": "call", **entry, "confirmed": confirmed,
           "result": {"ok": bool(body.get("ok")), "code": body.get("code")},
           "verified": verified, "undo": body.get("undo")})

    r = Result(bool(body.get("ok")), body.get("code", "OK"), body.get("data"), body.get("hint"),
               body.get("say"), body.get("undo"))
    r.verified = verified
    if verified is False:
        r.ok, r.code = False, "NOT_VERIFIED"
        r.hint = "The application reported success but the check failed; tell the user."
    return r


# --- Descubrimiento ------------------------------------------------------

def compact_tool(t):
    """Capacidad en forma corta para un modelo pequeño."""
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
    apps = load_manifests()
    names = [app_name] if app_name else sorted(apps)
    out = {}
    for n in names:
        if n not in apps:
            return fail("UNKNOWN_APP", "Run: falken-host apps")
        client = connect(apps[n])
        try:
            out[n] = [compact_tool(t) for t in client.list_tools()]
        finally:
            client.close()
    return Result(data=out)


def read_log(last=20):
    try:
        with open(audit_path(), encoding="utf-8") as fh:
            lines = fh.readlines()[-last:]
    except OSError:
        lines = []
    return [json.loads(line) for line in lines if line.strip()]


# --- CLI -----------------------------------------------------------------------

def emit(r):
    d = {"ok": r.ok, "code": r.code, "data": r.data, "hint": r.hint,
         "confirm": r.confirm}
    for k in ("say", "undo"):
        if getattr(r, k, None):
            d[k] = getattr(r, k)
    if r.verified is not None:
        d["verified"] = r.verified
    print(json.dumps(d, ensure_ascii=False))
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
        return emit(call(a.target, args, a.confirm, a.request))
    if a.cmd == "log":
        entries = read_log(a.last)
        if a.json:
            return emit(Result(data={"entries": entries}))
        for e in entries:
            print(describe(e))
        return 0


if __name__ == "__main__":
    sys.exit(main())
