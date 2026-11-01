"""Ayudante para escribir una aplicación Falken: un servidor MCP por stdio.

    app = App("notes", "0.1.0")

    @app.capability(risk="delete", description="Move a note to the trash.",
                    params={"id": {"type": "string"}}, required=["id"],
                    postcondition={"call": "get", "args": {"id": "$args.id"},
                                   "expect": {"code": "NOT_FOUND"}},
                    preview=lambda id: ok({"will": f"move note {id} to the trash"}))
    def delete(id): ...

    app.run()

Cada capacidad se publica como herramienta MCP con sus anotaciones estándar
(readOnlyHint, destructiveHint…) y, en `_meta`, lo que añade Falken: riesgo,
postcondición, uso de red, vista previa y parámetros secretos.

La aplicación no pide confirmaciones ni escribe el registro: eso lo hace el
sistema operativo (principio 11). Lo único que hace es, si el anfitrión lo pide
con `_meta["falken/dry_run"]`, describir lo que haría sin hacerlo.
"""
import json
import sys
import traceback

from . import (META_DRY_RUN, META_NETWORK, META_POSTCONDITION, META_PREVIEW, META_RISK,
               META_SECRETS, RISKS, mcp)
from .result import Result, fail

# Anotaciones estándar de MCP que se derivan de cada categoría de riesgo.
ANNOTATIONS = {
    "read":   {"readOnlyHint": True},
    "create": {"readOnlyHint": False, "destructiveHint": False},
    "modify": {"readOnlyHint": False, "destructiveHint": True},
    "delete": {"readOnlyHint": False, "destructiveHint": True},
    "send":   {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": True},
    "spend":  {"readOnlyHint": False, "destructiveHint": True, "openWorldHint": True},
}

JSON_TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool,
              "array": list, "object": dict}


class Capability:
    def __init__(self, fn, name, description, risk, params, required, postcondition,
                 preview, network, secrets, idempotent):
        if risk not in RISKS:
            raise ValueError(f"unknown risk {risk!r}; use one of {RISKS}")
        self.fn = fn
        self.name = name
        self.description = description
        self.risk = risk
        self.params = params or {}
        self.required = required or []
        self.postcondition = postcondition
        self.preview = preview
        self.network = network
        self.secrets = secrets or []
        self.idempotent = idempotent

    def tool(self):
        annotations = dict(ANNOTATIONS[self.risk])
        if self.idempotent is not None:
            annotations["idempotentHint"] = self.idempotent
        if self.network:
            annotations["openWorldHint"] = True
        annotations.setdefault("openWorldHint", False)
        meta = {META_RISK: self.risk, META_NETWORK: bool(self.network),
                META_PREVIEW: self.preview is not None}
        if self.postcondition:
            meta[META_POSTCONDITION] = self.postcondition
        if self.secrets:
            meta[META_SECRETS] = list(self.secrets)
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": {"type": "object", "properties": self.params,
                            "required": self.required, "additionalProperties": False},
            "annotations": annotations,
            "_meta": meta,
        }

    def check_args(self, args):
        """Comprobación mínima de los argumentos; devuelve un error corto o None."""
        if not isinstance(args, dict):
            return "arguments must be an object"
        for name in self.required:
            if name not in args:
                return f"missing argument: {name}"
        for name, value in args.items():
            spec = self.params.get(name)
            if spec is None:
                return f"unknown argument: {name}"
            t = JSON_TYPES.get(spec.get("type"))
            if t and (not isinstance(value, t) or (t is int and isinstance(value, bool))):
                return f"argument {name} must be {spec['type']}"
            if "enum" in spec and value not in spec["enum"]:
                return f"argument {name} must be one of {spec['enum']}"
        return None


class App:
    def __init__(self, name, version, title=None, instructions=None):
        self.name = name
        self.version = version
        self.title = title
        self.instructions = instructions
        self.caps = {}

    def capability(self, risk, description, params=None, required=None, postcondition=None,
                   preview=None, network=False, secrets=None, idempotent=None, name=None):
        def wrap(fn):
            cap = Capability(fn, name or fn.__name__, description, risk, params, required,
                             postcondition, preview, network, secrets, idempotent)
            self.caps[cap.name] = cap
            return fn
        return wrap

    # --- MCP -------------------------------------------------------------

    def handle(self, msg):
        """Atiende un mensaje JSON-RPC; devuelve la respuesta o None si es notificación."""
        method = msg.get("method")
        rid = msg.get("id")
        params = msg.get("params") or {}
        try:
            if method == "initialize":
                result = self._initialize(params)
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": [c.tool() for c in self.caps.values()]}
            elif method == "tools/call":
                result = self._call(params)
            elif rid is None:
                return None  # notificación (initialized, cancelled…): nada que responder
            else:
                raise mcp.RPCError(mcp.METHOD_NOT_FOUND, f"method not found: {method}")
        except mcp.RPCError as e:
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": e.code, "message": e.message}}
        if rid is None:
            return None
        return {"jsonrpc": "2.0", "id": rid, "result": result}

    def _initialize(self, params):
        asked = params.get("protocolVersion")
        version = asked if asked in mcp.PROTOCOL_VERSIONS else mcp.LATEST
        info = {"name": self.name, "version": self.version}
        if self.title:
            info["title"] = self.title
        res = {"protocolVersion": version, "capabilities": {"tools": {}}, "serverInfo": info}
        if self.instructions:
            res["instructions"] = self.instructions
        return res

    def _call(self, params):
        cap = self.caps.get(params.get("name"))
        if cap is None:
            raise mcp.RPCError(mcp.INVALID_PARAMS, f"unknown tool: {params.get('name')}")
        args = params.get("arguments") or {}
        dry_run = bool((params.get("_meta") or {}).get(META_DRY_RUN))
        err = cap.check_args(args)
        if err:
            res = fail("BAD_ARGS", hint=err)
        elif dry_run and cap.preview is None:
            res = fail("NO_PREVIEW", hint=f"{cap.name} has no preview")
        else:
            try:
                res = (cap.preview if dry_run else cap.fn)(**args)
            except Exception:
                traceback.print_exc(file=sys.stderr)
                res = fail("INTERNAL", hint="unexpected error in the application")
        if not isinstance(res, Result):
            res = Result(data=res)
        body = res.as_dict()
        return {"content": [{"type": "text", "text": json.dumps(body, ensure_ascii=False)}],
                "structuredContent": body, "isError": not res.ok}

    def run(self, stdin=None, stdout=None):
        stdin = stdin or sys.stdin
        stdout = stdout or sys.stdout
        for line in stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                mcp.send(stdout, {"jsonrpc": "2.0", "id": None,
                                  "error": {"code": mcp.PARSE_ERROR, "message": "parse error"}})
                continue
            reply = self.handle(msg)
            if reply is not None:
                mcp.send(stdout, reply)
