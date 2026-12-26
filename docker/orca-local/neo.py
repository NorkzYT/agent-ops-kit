"""Private Hermes stdio client and socket-activated host adapter for Neo's loopback MCP gate."""
import contextlib
import http.client
import json
from pathlib import Path
import socket
import sys

SOCKET = "/neo/gate.sock"
PAUSED = Path.home() / ".local/share/agent-ops-kit/browseros-neo/state-browseros-neo/agent-paused"
VERSION = "2025-06-18"
# Keep browser interaction separate from arbitrary scripts, transfers, account
# management and Neo's own services. New upstream tools require review.
TOOLS = frozenset(("tabs", "tab_groups", "navigate", "snapshot", "diff", "act",
                   "read", "read_output", "grep", "screenshot", "wait", "setViewport"))
MAX_REQUEST = 1024 * 1024
MAX_REPLY = 16 * MAX_REQUEST


def gate_request(headers, message):
    """Use only the published gate. Never follow redirects or log browser content."""
    if PAUSED.exists():
        raise ValueError("Browser gate paused")
    with contextlib.closing(http.client.HTTPConnection("127.0.0.1", 19010, timeout=80)) as conn:
        conn.request("POST" if message else "DELETE", "/mcp",
                     json.dumps(message) if message else None, headers)
        reply = conn.getresponse()
        if reply.status == 202:
            return
        if reply.status != 200:
            raise ValueError("Neo gate unavailable")
        sid = reply.getheader("Mcp-Session-Id")
        if sid:
            headers["Mcp-Session-Id"] = sid
        body = reply.read(MAX_REPLY + 1)
        if len(body) > MAX_REPLY:
            raise ValueError("Neo response exceeds limit")
        if reply.getheader("Content-Type", "").startswith("text/event-stream"):
            frames = (json.loads(line[5:]) for line in body.splitlines() if line.startswith(b"data: {"))
            return next(frame for frame in frames if frame.get("id") == message["id"])
        return json.loads(body)


def browser(method, params):
    # Each call has its own session, so pause/resume needs no agent restart.
    if method == "tools/list":
        payload = {}
    elif method == "tools/call" and params["name"] in TOOLS and isinstance(params.get("arguments", {}), dict):
        payload = {"name": params["name"], "arguments": params.get("arguments", {})}
    else:
        raise ValueError("Unsupported browser operation")
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    try:
        gate_request(headers, dict(jsonrpc="2.0", id=1, method="initialize", params=dict(
            protocolVersion=VERSION, capabilities={}, clientInfo=dict(name="private-hermes", version="1"))))
        if "Mcp-Session-Id" not in headers:
            raise ValueError("Missing session")
        gate_request(headers, dict(jsonrpc="2.0", method="notifications/initialized", params={}))
        reply = gate_request(headers, dict(jsonrpc="2.0", id=2, method=method, params=payload))
        result = reply["result"]
        if method == "tools/list":
            return {"tools": [tool for tool in result["tools"] if tool["name"] in TOOLS]}
        return result
    finally:
        if "Mcp-Session-Id" in headers:
            with contextlib.suppress(Exception):
                gate_request(headers, None)


def client(method, params):
    if method == "initialize":
        return dict(protocolVersion=VERSION, capabilities={"tools": {}},
                    serverInfo=dict(name="browseros_neo", version="1"))
    if method == "ping":
        return {}
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(88)
        conn.connect(SOCKET)
        conn.sendall(json.dumps(dict(method=method, params=params, id=1)).encode() + b"\n")
        with conn.makefile("rb") as remote:
            return json.loads(remote.readline(MAX_REPLY + 1))["result"]


def serve(reader, writer, host=False):
    while line := reader.readline(MAX_REQUEST + 1):
        if len(line) > MAX_REQUEST:
            return
        reply = dict(jsonrpc="2.0", id=None)
        try:
            request = json.loads(line)
            if "id" not in request:
                if host:
                    return
                continue
            reply["id"] = request["id"]
            reply["result"] = (browser if host else client)(request["method"], request.get("params", {}))
        except Exception:
            reply["error"] = dict(code=-32000, message="Neo paused, unavailable or operation refused")
        writer.write(json.dumps(reply).encode() + b"\n")
        writer.flush()
        if host:
            return


if __name__ == "__main__":
    serve(sys.stdin.buffer, sys.stdout.buffer, host=sys.argv[1:] == ["--host"])
