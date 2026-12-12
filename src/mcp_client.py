"""v73: the MCP client - MCP Stage 2.

The app's half of the plug: a small, faithful
implementation of the MCP client handshake over
stdio (JSON-RPC, newline-delimited), written in
the standard library on purpose. The official
`mcp` SDK is an async package with a fast-moving
dependency tree; pinning it into the app's small,
proven requirements.txt risked the Streamlit
Cloud install for every visitor, to speak a
protocol this module covers in full for the one
server the app talks to. What is implemented is
the real protocol, not a shortcut around it:
initialize -> notifications/initialized ->
tools/list -> tools/call, with the server's
protocol version and tool list read from the
server itself, and JSON-RPC errors surfaced as
errors.

One short-lived server process per call:
run_mcp_tool spawns the server, handshakes,
lists (and verifies the asked-for tool really
exists on the server), calls, and closes. No
long-lived process holds state between calls -
the QuickBooks credentials travel in the child
process environment the caller passes, and die
with the process.

Every raw message is kept on client.transcript
so tests (and a curious reviewer) can see the
actual round-trip.
"""

import json
import os
import queue
import subprocess
import sys
import threading

PROTOCOL_VERSION = "2024-11-05"
CLIENT_INFO = {"name": "mira-accounting-agent",
               "version": "v73"}
DEFAULT_TIMEOUT = 45.0


class MCPError(Exception):
    """The protocol round-trip failed (spawn,
    handshake, JSON-RPC error, timeout). Messages
    never carry credentials."""


class MCPStdioClient:
    def __init__(self, command, env=None,
                 timeout=DEFAULT_TIMEOUT):
        self.command = list(command)
        self.env = env
        self.timeout = timeout
        self.proc = None
        self._lines = queue.Queue()
        self._next_id = 0
        self.transcript = []
        self.server_info = None
        self.protocol_version = None

    # -- process plumbing -------------------------------------

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *_exc):
        self.close()
        return False

    def start(self):
        try:
            self.proc = subprocess.Popen(
                self.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env=self.env,
                text=True, encoding="utf-8",
                bufsize=1)
        except Exception as exc:
            raise MCPError(
                "Could not start the MCP server "
                "process: %s" % str(exc)[:200])
        reader = threading.Thread(target=self._pump,
                                  daemon=True)
        reader.start()

    def _pump(self):
        try:
            for line in self.proc.stdout:
                self._lines.put(line)
        except Exception:
            pass
        self._lines.put(None)

    def close(self):
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    # -- JSON-RPC ----------------------------------------------

    def _send(self, payload):
        line = json.dumps(payload)
        self.transcript.append(("send", payload))
        try:
            self.proc.stdin.write(line + "\n")
            self.proc.stdin.flush()
        except Exception as exc:
            raise MCPError(
                "Could not write to the MCP server: %s"
                % str(exc)[:200])

    def _read_message(self):
        try:
            line = self._lines.get(timeout=self.timeout)
        except queue.Empty:
            raise MCPError(
                "The MCP server did not answer within "
                "%d seconds." % int(self.timeout))
        if line is None:
            raise MCPError(
                "The MCP server closed its output "
                "before answering.")
        try:
            message = json.loads(line)
        except Exception:
            raise MCPError(
                "The MCP server sent a line that is "
                "not JSON.")
        self.transcript.append(("recv", message))
        return message

    def request(self, method, params=None):
        self._next_id += 1
        req_id = self._next_id
        self._send({"jsonrpc": "2.0", "id": req_id,
                    "method": method,
                    "params": params or {}})
        while True:
            message = self._read_message()
            if message.get("id") != req_id:
                continue  # a server notification; keep waiting
            if "error" in message:
                err = message["error"] or {}
                raise MCPError(
                    "MCP %s error %s: %s"
                    % (method, err.get("code"),
                       err.get("message", "")))
            return message.get("result") or {}

    def notify(self, method, params=None):
        self._send({"jsonrpc": "2.0", "method": method,
                    "params": params or {}})

    # -- MCP lifecycle ------------------------------------------

    def initialize(self):
        result = self.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": CLIENT_INFO,
        })
        self.server_info = result.get("serverInfo")
        self.protocol_version = result.get(
            "protocolVersion")
        self.notify("notifications/initialized")
        return result

    def list_tools(self):
        result = self.request("tools/list")
        return result.get("tools") or []

    def call_tool(self, name, arguments=None):
        return self.request("tools/call", {
            "name": name,
            "arguments": arguments or {},
        })


def server_path(filename="qb_mcp_server.py"):
    return os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        filename)


def run_mcp_tool(tool_name, arguments, qb_env,
                 timeout=DEFAULT_TIMEOUT):
    """One full round-trip against the QuickBooks
    MCP server: spawn -> initialize -> tools/list
    (the asked-for tool must be on the server's own
    list) -> tools/call -> close.

    qb_env carries ONLY the QB_* values; they are
    layered over the current environment for the
    child process and nowhere else. Returns
    (result_dict, transcript). Raises MCPError on
    any protocol failure."""
    env = dict(os.environ)
    env.update(qb_env or {})
    command = [sys.executable, server_path()]
    with MCPStdioClient(command, env=env,
                        timeout=timeout) as client:
        client.initialize()
        tools = client.list_tools()
        names = [t.get("name") for t in tools]
        if tool_name not in names:
            raise MCPError(
                "The QuickBooks MCP server does not "
                "offer a tool called '%s'. Its tools "
                "are: %s."
                % (tool_name, ", ".join(
                    str(n) for n in names)))
        result = client.call_tool(tool_name, arguments)
        return result, client.transcript
