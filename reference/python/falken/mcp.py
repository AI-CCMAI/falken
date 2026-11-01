"""Lo mínimo de MCP por stdio: JSON-RPC 2.0, un mensaje JSON por línea.

Escrito a mano para no depender del SDK de MCP, que no está en Buildroot.
"""
import json
import subprocess

PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
LATEST = PROTOCOL_VERSIONS[0]

# Códigos de error de JSON-RPC
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603


class RPCError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def send(stream, msg):
    stream.write(json.dumps(msg, ensure_ascii=False) + "\n")
    stream.flush()


class Client:
    """Cliente MCP que arranca un servidor como proceso hijo y le habla por stdio."""

    def __init__(self, command, env=None, client_name="falken-host", client_version="0.0.1"):
        self.proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     text=True, encoding="utf-8", env=env)
        self._next_id = 1
        init = self.request("initialize", {
            "protocolVersion": LATEST,
            "capabilities": {},
            "clientInfo": {"name": client_name, "version": client_version},
        })
        self.server_info = init.get("serverInfo", {})
        self.instructions = init.get("instructions")
        self.protocol_version = init.get("protocolVersion")
        send(self.proc.stdin, {"jsonrpc": "2.0", "method": "notifications/initialized"})

    def request(self, method, params=None):
        rid = self._next_id
        self._next_id += 1
        msg = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        send(self.proc.stdin, msg)
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise RPCError(INTERNAL_ERROR, "server closed the connection")
            reply = json.loads(line)
            if reply.get("id") != rid:
                continue  # notificaciones del servidor: se ignoran por ahora
            if "error" in reply:
                raise RPCError(reply["error"].get("code"), reply["error"].get("message"))
            return reply.get("result", {})

    def list_tools(self):
        tools, cursor = [], None
        while True:
            res = self.request("tools/list", {"cursor": cursor} if cursor else {})
            tools.extend(res.get("tools", []))
            cursor = res.get("nextCursor")
            if not cursor:
                return tools

    def call_tool(self, name, arguments, meta=None):
        params = {"name": name, "arguments": arguments}
        if meta:
            params["_meta"] = meta
        return self.request("tools/call", params)

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()
            self.proc.wait()
        finally:
            self.proc.stdout.close()
