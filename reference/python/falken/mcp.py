"""The least of MCP over stdio: JSON-RPC 2.0, one JSON message per line.

Written by hand so as not to depend on the MCP SDK, which Buildroot does not have.
"""
import json
import os
import select
import subprocess
import time

PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
LATEST = PROTOCOL_VERSIONS[0]

# JSON-RPC error codes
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
    """MCP client that starts a server as a child process and talks to it over stdio."""

    def __init__(self, command, env=None, client_name="falken-host", client_version="0.0.2", timeout=30):
        self.proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env)
        self.timeout = timeout  # seconds an application has to answer one request
        self._buf = b""
        self._next_id = 1
        try:
            init = self.request("initialize", {
                "protocolVersion": LATEST,
                "capabilities": {},
                "clientInfo": {"name": client_name, "version": client_version},
            })
            self.server_info = init.get("serverInfo", {})
            self.instructions = init.get("instructions")
            self.protocol_version = init.get("protocolVersion")
            self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except Exception:
            self.close()
            raise

    def _send(self, msg):
        try:
            self.proc.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"))
            self.proc.stdin.flush()
        except (OSError, ValueError):
            raise RPCError(INTERNAL_ERROR, "server closed the connection")

    def _readline(self):
        """One line of the server's output. Read from the descriptor itself, so that
        waiting with a time limit never misses what a buffered reader already holds."""
        deadline = time.monotonic() + self.timeout
        fd = self.proc.stdout.fileno()
        while b"\n" not in self._buf:
            left = deadline - time.monotonic()
            if left <= 0:
                raise RPCError(INTERNAL_ERROR, f"the application did not answer within {self.timeout:g} s")
            ready, _, _ = select.select([fd], [], [], left)
            if not ready:
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                raise RPCError(INTERNAL_ERROR, "server closed the connection")
            self._buf += chunk
        line, _, self._buf = self._buf.partition(b"\n")
        return line.decode("utf-8", "replace")

    def request(self, method, params=None):
        rid = self._next_id
        self._next_id += 1
        msg = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        self._send(msg)
        while True:
            line = self._readline()
            if not line.strip():
                continue
            try:
                reply = json.loads(line)
            except ValueError:
                continue  # not JSON-RPC (a stray print of the application): skipped
            if not isinstance(reply, dict) or reply.get("id") != rid:
                continue  # notifications from the server: ignored for now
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
