#!/usr/bin/env python3
"""Claude as a plain model for Hermes: Hermes keeps the agent loop and every tool.

claude-max-proxy runs Claude Code as the agent and drops the tools a client
sends. This service is the other half. It starts the unmodified `claude` CLI
with no built-in tools and offers it exactly the tools Hermes sent, over MCP.
When Claude calls one, the call goes back to Hermes as an ordinary `tool_calls`
answer; Hermes runs it (with its own approvals) and the next request carries the
result to the waiting CLI. Same login and plan limits as claude-max-proxy.

One CLI process lives for one user turn. If it is gone (restart, idle limit),
the next request starts a new one from the conversation Hermes sends.
"""
import hmac
import json
import os
import queue
import re
import runpy
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import ThreadingUnixStreamServer

PORT = int(os.getenv("CLAUDE_HERMES_BRIDGE_PORT") or 3457)
SOCKET = os.getenv("CLAUDE_HERMES_BRIDGE_SOCKET")  # the workers' bridge has one, because their sandbox has no network
CLAUDE = os.getenv("CLAUDE_BIN") or "claude"
VERSION = os.getenv("CLAUDE_BIN_VERSION")  # the one that the operator tried with bridge_check.py
KEY = os.getenv("CLAUDE_MAX_PROXY_API_KEY", "")
LIMIT = int(os.getenv("CLAUDE_HERMES_BRIDGE_MAX_TURNS") or 12)
IDLE = 7200  # seconds a tool may run before its turn is given up
MODELS = ("claude-opus-5-6", "claude-fable-5-2", "claude-sonnet-5-6", "claude-haiku-5-5")
PREFIX = "mcp__hermes__"
EFFORTS = {"none": "low", "minimal": "low", **{e: e for e in ("low", "medium", "high", "xhigh", "max")}}
DESCRIPTION = 2000  # the CLI cuts longer MCP tool descriptions
MAX_BODY = 64 * 1024 * 1024
without_sign_in = runpy.run_path(str(Path(__file__).resolve().parents[1] / "git_sign_in.py"))["without_sign_in"]

lock = threading.Lock()
turns = {}  # MCP path token -> Turn
calls = {}  # tool call id -> Turn
tested = set()  # claude programs that have said VERSION


def say(text):
    print(f"[claude-hermes-bridge] {text}", flush=True)


def own_env():
    """The environment of the claude program. It must not replace itself with a version that nobody tried."""
    env = {k: v for k, v in without_sign_in().items()
           if not k.startswith(("ANTHROPIC_", "CLAUDE_CODE_USE_")) and k not in ("CLAUDECODE", "CLAUDE_MAX_PROXY_API_KEY")}
    env.update(MCP_TOOL_TIMEOUT=str(IDLE * 1000), MAX_MCP_OUTPUT_TOKENS="250000", ENABLE_TOOL_SEARCH="false",
               DISABLE_AUTOUPDATER="1", DISABLE_UPDATES="1",
               CLAUDE_CODE_DISABLE_ATTACHMENTS="1")  # or it sends any file that a prompt names with @
    return env


def mark(handle):
    """Another value after each change of an open file, also after one that keeps its size and date."""
    info = os.fstat(handle)
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@contextmanager
def tested_claude():
    """The options with which subprocess starts exactly the version that the operator named, or an OSError. The checked
    file is open until it has started, so an update in the meantime changes the name but not the program."""
    if not VERSION:
        if SOCKET:
            raise OSError("CLAUDE_BIN_VERSION is empty, and workers get no version that nobody tried. See docs/proxies.md")
        yield {}
        return
    if not os.path.isabs(CLAUDE):
        raise OSError("CLAUDE_BIN must be a full path, because CLAUDE_BIN_VERSION is set")
    handle = os.open(CLAUDE, os.O_RDONLY)
    try:
        if SOCKET and os.pread(handle, 4, 0) != b"\x7fELF":
            raise OSError(f"{CLAUDE} is no native program (ELF). A script could start another claude that nobody tried")
        options, now = dict(executable=f"/proc/self/fd/{handle}", pass_fds=[handle]), mark(handle)
        if now not in tested:
            try:
                said = subprocess.run([CLAUDE, "--version"], **options, cwd="/", env=own_env(), stdin=subprocess.DEVNULL,
                                      capture_output=True, text=True, errors="replace", timeout=60).stdout.split()
            except subprocess.TimeoutExpired:
                said = []
            if said[:1] != [VERSION]:
                raise OSError(f"{CLAUDE} says {(said or ['nothing'])[0][:40]} and CLAUDE_BIN_VERSION names {VERSION}. "
                              "Try the new version with make claude-bridge-check first")
            tested.add(now)
        yield options
        if mark(handle) != now:  # also when only the name went to another file
            raise OSError(f"{CLAUDE} changed while it was started")
    finally:
        os.close(handle)


def parts(content):
    """OpenAI message content as (text, [(mime, base64), ...])."""
    if isinstance(content, str) or content is None:
        return content or "", []
    text, images = [], []
    for part in content if isinstance(content, list) else [content]:
        if isinstance(part, str):
            text.append(part)
        elif isinstance(part, dict) and part.get("type") in ("image_url", "input_image"):
            url = part.get("image_url")
            url = url.get("url", "") if isinstance(url, dict) else url or ""
            found = re.fullmatch(r"data:(image/[\w.+-]+);base64,(.+)", url, re.S)
            if found:
                images.append(found.groups())
            else:
                text.append(f"[image: {url}]")
        elif isinstance(part, dict):
            text.append(str(part.get("text") or ""))
    return "\n".join(filter(None, text)), images


def split(messages):
    """(system prompt, results of the last tool calls, prompt text, images)."""
    system = "\n\n".join(parts(m.get("content"))[0] for m in messages if m["role"] in ("system", "developer"))
    talk = [m for m in messages if m["role"] not in ("system", "developer")]
    last = max((i for i, m in enumerate(talk) if m["role"] == "assistant"), default=-1)
    results = {}
    if last >= 0 and talk[last].get("tool_calls"):
        for m in talk[last + 1:]:
            if m["role"] == "tool":
                results[m.get("tool_call_id")] = parts(m.get("content"))
        note = "\n".join(parts(m.get("content"))[0] for m in talk[last + 1:] if m["role"] == "user")
        if results and note:
            key = list(results)[-1]
            text, images = results[key]
            results[key] = (f"{text}\n\n[The user added while you were working:]\n{note}", images)
    if talk and talk[-1]["role"] == "user":
        prompt, images = parts(talk.pop()["content"])
    else:
        prompt, images = "Continue from where the conversation stopped.", []
    if talk:
        rows = []
        for m in talk:
            text, more = parts(m.get("content"))
            images = more + images
            if text:
                rows.append(f"[{'tool result' if m['role'] == 'tool' else m['role']}]\n{text}")
            for call in m.get("tool_calls") or []:
                f = call["function"]
                rows.append(f"[assistant called {f['name']}]\n{f.get('arguments') or '{}'}")
        prompt = ("<conversation_so_far>\n" + "\n\n".join(rows)
                  + f"\n</conversation_so_far>\n\n{prompt}")
    return system, results, prompt, images


class Turn:
    """One user turn: a CLI process and the tool calls Hermes still owes it."""

    def __init__(self, body, system, prompt, images):
        self.token = secrets.token_urlsafe(24)
        self.out = queue.Queue()
        self.waiting = {}  # tool call id -> Queue(1) with (text, images)
        self.used = time.monotonic()
        self.dead = False
        self.tools, notes = [], []
        for tool in body.get("tools") or []:
            f = tool["function"]
            text = f.get("description") or ""
            if len(text) > DESCRIPTION:
                notes.append(f"## {f['name']}\n{text}")
                text = text[:DESCRIPTION - 60] + " … (full text: Tool notes in the system prompt)"
            self.tools.append({"name": f["name"], "description": text,
                               "inputSchema": f.get("parameters") or {"type": "object", "properties": {}},
                               "_meta": {"anthropic/maxResultSizeChars": 500000}})
        if self.tools:
            system += (f"\n\n# Tools\nThe harness provides your tools. A tool named `x` here is "
                       f"`{PREFIX}x` in your tool list.")
        if notes:
            system += "\n\n# Tool notes\n" + "\n\n".join(notes)
        effort = body.get("reasoning_effort") or (body.get("reasoning") or {}).get("effort")
        if not isinstance(body.get("model"), str):  # before the folder is there, for a caller that did not look
            raise ValueError("The model must be text")
        self.dir = Path(tempfile.mkdtemp(prefix="claude-hermes-"))
        args = [CLAUDE, "-p", "--model", body["model"],
                "--system-prompt-file", str(self.dir / "system.txt"),
                "--mcp-config", str(self.dir / "mcp.json"), "--strict-mcp-config",
                "--tools", "", "--allowedTools", PREFIX + "*", "--setting-sources", "",
                "--no-session-persistence", "--disable-slash-commands", "--input-format", "stream-json",
                "--output-format", "stream-json", "--verbose", "--include-partial-messages"]
        if effort in EFFORTS:
            args += ["--effort", EFFORTS[effort]]
        with lock:
            if len(turns) >= LIMIT:
                shutil.rmtree(self.dir, ignore_errors=True)
                raise BusyError(f"{LIMIT} turns are already running")
            turns[self.token] = self
        if prompt.startswith("/"):  # or the CLI takes it for a command of its own, asks no model and answers nothing
            prompt = " " + prompt
        try:
            (self.dir / "system.txt").write_text(system or "You are a helpful assistant.")
            servers = {"hermes": {"type": "http", "url": f"http://127.0.0.1:{PORT}/mcp/{self.token}"}}
            (self.dir / "mcp.json").write_text(json.dumps({"mcpServers": servers if self.tools else {}}))
            (self.dir / "cwd").mkdir()
            with tested_claude() as options:
                self.proc = subprocess.Popen(args, **options, cwd=self.dir / "cwd", env=own_env(), stdin=subprocess.PIPE,
                                             stdout=subprocess.PIPE, stderr=(self.dir / "stderr").open("wb"))
            content = [{"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}}
                       for mime, data in images] + [{"type": "text", "text": prompt or "(empty message)"}]
            self.proc.stdin.write(json.dumps(
                {"type": "user", "message": {"role": "user", "content": content}}).encode() + b"\n")
            self.proc.stdin.flush()
        except (OSError, ValueError):  # ValueError is a fault in the block of the sign-in, or text that is not valid UTF-8
            if hasattr(self, "proc"):
                self.proc.kill()  # it may be a version that nobody tried, so it gets no time to end by itself
            self.close()
            raise
        threading.Thread(target=self.read, daemon=True).start()

    def read(self):
        """Turn the CLI's events into ("text"|"think"|"tools"|"done"|"error", value, usage)."""
        blocks, usage, stop, finished = {}, {}, None, False
        for line in self.proc.stdout:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            self.used = time.monotonic()
            if row.get("type") == "result":
                finished = True
                if row.get("is_error"):
                    self.out.put(("error", str(row.get("result") or row.get("errors") or row.get("subtype")), usage))
                else:
                    self.out.put(("done", "length" if stop == "max_tokens" else "stop", usage))
                break
            if row.get("type") != "stream_event" or row.get("parent_tool_use_id"):
                continue
            event = row["event"]
            kind = event["type"]
            if kind == "message_start":
                blocks, stop, usage = {}, None, dict(event["message"].get("usage") or {})
            elif kind == "content_block_start" and event["content_block"]["type"] == "tool_use":
                blocks[event["index"]] = dict(event["content_block"], json="")
            elif kind == "content_block_delta":
                delta = event["delta"]
                if delta["type"] == "text_delta":
                    self.out.put(("text", delta["text"], None))
                elif delta["type"] == "thinking_delta":
                    self.out.put(("think", delta["thinking"], None))
                elif delta["type"] == "input_json_delta" and event["index"] in blocks:
                    blocks[event["index"]]["json"] += delta["partial_json"]
            elif kind == "message_delta":
                stop = event["delta"].get("stop_reason")
                usage.update({k: v for k, v in (event.get("usage") or {}).items() if v is not None})
            elif kind == "message_stop" and stop == "tool_use":
                wanted = [b for b in blocks.values() if b["name"].startswith(PREFIX)]
                with lock:
                    for block in wanted:
                        self.waiting.setdefault(block["id"], queue.Queue(1))
                        calls[block["id"]] = self
                if wanted:
                    self.out.put(("tools", [{"id": b["id"], "type": "function", "function": {
                        "name": b["name"][len(PREFIX):], "arguments": b["json"] or "{}"}} for b in wanted], usage))
        if not finished and not self.dead:
            self.proc.wait()
            detail = (self.dir / "stderr").read_bytes()[-400:].decode(errors="replace") if self.dir.exists() else ""
            self.out.put(("error", f"claude exited with {self.proc.returncode}: {detail}".strip(), usage))
        self.close()

    def slot(self, call):
        with lock:
            return self.waiting.setdefault(call, queue.Queue(1))

    def deliver(self, results):
        self.used = time.monotonic()
        with lock:
            owed = {i: self.waiting[i] for i, turn in list(calls.items()) if turn is self}
            for i in owed:
                calls.pop(i, None)
        for i, slot in owed.items():
            slot.put(results.get(i, ("The harness returned no result for this call.", [])))

    def close(self):
        with lock:
            if self.dead:
                return
            self.dead = True
            turns.pop(self.token, None)
            for i in [i for i, turn in calls.items() if turn is self]:
                calls.pop(i)
        proc = getattr(self, "proc", None)
        if proc:
            try:
                proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.terminate()
                try:
                    proc.wait(5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        shutil.rmtree(self.dir, ignore_errors=True)

    def abort(self):
        if not self.dead and self.proc.poll() is None:
            self.proc.terminate()
        self.close()


class BusyError(Exception):
    pass


def tally(usage):
    usage = usage or {}
    cached = usage.get("cache_read_input_tokens") or 0
    sent = (usage.get("input_tokens") or 0) + cached + (usage.get("cache_creation_input_tokens") or 0)
    made = usage.get("output_tokens") or 0
    return {"prompt_tokens": sent, "completion_tokens": made, "total_tokens": sent + made,
            "prompt_tokens_details": {"cached_tokens": cached}}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 120

    def log_message(self, *args):
        pass

    def reply(self, status, body=None):
        data = b"" if body is None else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def fail(self, status, text):
        self.reply(status, {"error": {"message": text, "type": "bridge_error", "code": status}})

    def stream(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def event(self, body):
        self.wfile.write(b"data: " + (body if isinstance(body, bytes) else json.dumps(body).encode()) + b"\n\n")
        self.wfile.flush()

    def allowed(self):
        given = self.headers.get("Authorization", "").removeprefix("Bearer ").strip()
        return not KEY or hmac.compare_digest(given.encode(), KEY.encode())

    def do_GET(self):
        if self.path == "/health":
            return self.reply(200, {"status": "ok", "turns": len(turns)})
        if self.path == "/v1/models" and self.allowed():
            return self.reply(200, {"object": "list", "data": [
                {"id": m, "object": "model", "owned_by": "anthropic"} for m in MODELS]})
        self.fail(404 if self.allowed() else 401, "Not found" if self.allowed() else "Wrong or missing key")

    def do_POST(self):
        try:
            size = int(self.headers.get("Content-Length") or 0)
            if not 0 < size <= MAX_BODY:
                self.close_connection = True
                return self.fail(413, "Unexpected request size")
            body = json.loads(self.rfile.read(size))
            if self.path.startswith("/mcp/"):
                return self.mcp(self.path[5:], body)
            if not self.allowed():
                return self.fail(401, "Wrong or missing key")
            if self.path != "/v1/chat/completions":
                return self.fail(404, "Not found")
            self.chat(body)
        except (BrokenPipeError, ConnectionError, TimeoutError):
            self.close_connection = True
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            self.fail(400, f"Bad request: {type(exc).__name__}: {exc}")

    # ---- the CLI's side -------------------------------------------------
    def mcp(self, token, body):
        turn = turns.get(token)
        if not turn:
            return self.fail(404, "Unknown turn")
        if "id" not in body:
            return self.reply(202)
        method, params = body.get("method"), body.get("params") or {}
        if method == "initialize":
            result = {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                      "capabilities": {"tools": {}}, "serverInfo": {"name": "hermes", "version": "1"}}
        elif method == "tools/list":
            result = {"tools": turn.tools}
        elif method == "ping":
            result = {}
        elif method == "tools/call":
            return self.call(turn, body["id"], params)
        else:
            return self.reply(200, {"jsonrpc": "2.0", "id": body["id"],
                                    "error": {"code": -32601, "message": "Method not found"}})
        self.reply(200, {"jsonrpc": "2.0", "id": body["id"], "result": result})

    def call(self, turn, request, params):
        meta = params.get("_meta") or {}
        slot = turn.slot(meta["claudecode/toolUseId"])
        self.stream()
        ticks = 0
        while not turn.dead:
            try:
                text, images = slot.get(timeout=10)
                break
            except queue.Empty:
                ticks += 1
                if "progressToken" in meta:
                    self.event({"jsonrpc": "2.0", "method": "notifications/progress", "params": {
                        "progressToken": meta["progressToken"], "progress": ticks}})
                else:
                    self.wfile.write(b": waiting\n\n")
                    self.wfile.flush()
        else:
            return
        content = [{"type": "image", "mimeType": mime, "data": data} for mime, data in images]
        self.event({"jsonrpc": "2.0", "id": request, "result": {
            "content": [{"type": "text", "text": text or "(no output)"}] + content}})

    # ---- Hermes's side --------------------------------------------------
    def chat(self, body):
        if not re.fullmatch(r"claude-[a-z0-9.-]+|opus|sonnet|haiku|fable", str(body.get("model"))):
            return self.fail(404, f"Unknown model {body.get('model')!r}")
        system, results, prompt, images = split(body["messages"])
        with lock:
            turn = next((calls[i] for i in results if i in calls), None)
        started = time.monotonic()
        if turn:
            turn.deliver(results)
        else:
            try:
                turn = Turn(body, system, prompt, images)
            except BusyError as exc:
                return self.fail(503, str(exc))
            except (OSError, ValueError) as exc:
                return self.fail(502, f"Could not start claude: {exc}")
        keep = False
        try:
            keep = self.answer(turn, body)
        finally:
            say(f"model={body['model']} tools={len(turn.tools)} resumed={bool(results)} "
                f"open={keep} seconds={time.monotonic() - started:.1f}")
            if not keep:
                turn.abort()

    def answer(self, turn, body):
        """Send one model message. True while the CLI waits for tool results."""
        head = {"id": "chatcmpl-" + secrets.token_hex(12), "created": int(time.time()), "model": body["model"]}
        live, open_ = bool(body.get("stream")), False
        text, think = [], []

        def chunk(delta, finish=None, **more):
            self.event({**head, "object": "chat.completion.chunk", **more,
                        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]})

        while True:
            try:
                kind, value, usage = turn.out.get(timeout=10)
            except queue.Empty:
                if turn.dead:
                    kind, value, usage = "error", "The Claude process stopped", None
                else:
                    if live:
                        if not open_:
                            self.stream()
                            open_ = True
                            chunk({"role": "assistant", "content": ""})
                        self.wfile.write(b": waiting\n\n")  # also notices a client that left
                        self.wfile.flush()
                    continue
            if kind == "error":
                say("error: " + value[:300])
                if open_:
                    self.event({"error": {"message": value, "type": "upstream_error"}})
                    return False
                self.fail(429 if re.search(r"limit|429|overloaded", value, re.I) else 502, value)
                return False
            if live and not open_:
                self.stream()
                open_ = True
                chunk({"role": "assistant", "content": ""})
            if kind == "text":
                chunk({"content": value}) if live else text.append(value)
            elif kind == "think":
                chunk({"reasoning_content": value}) if live else think.append(value)
            else:
                finish = "tool_calls" if kind == "tools" else value
                if live:
                    if kind == "tools":
                        chunk({"tool_calls": [dict(c, index=i) for i, c in enumerate(value)]})
                    chunk({}, finish)
                    self.event({**head, "object": "chat.completion.chunk", "choices": [], "usage": tally(usage)})
                    self.event(b"[DONE]")
                else:
                    message = {"role": "assistant", "content": "".join(text) or None}
                    if think:
                        message["reasoning_content"] = "".join(think)
                    if kind == "tools":
                        message["tool_calls"] = value
                    self.reply(200, {**head, "object": "chat.completion", "usage": tally(usage),
                                     "choices": [{"index": 0, "message": message, "finish_reason": finish}]})
                return kind == "tools"


def sweep():
    while True:
        time.sleep(60)
        for turn in list(turns.values()):
            if time.monotonic() - turn.used > IDLE:
                say("closing a turn whose tool results never came")
                turn.abort()


def main():
    os.umask(0o077)
    without_sign_in()  # a fault ends the start here, not each answer later
    try:
        with tested_claude():
            pass
    except OSError as exc:
        sys.exit(f"[claude-hermes-bridge] {exc}")
    if not VERSION:
        say("warning: this bridge starts any claude version, because CLAUDE_BIN_VERSION is empty. See docs/proxies.md")
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    server.daemon_threads = True
    if SOCKET:  # the same handler, key and limits as the port
        path = Path(SOCKET)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_socket():  # left by the last run; a second copy has already failed on the port
            path.unlink()
        local = ThreadingUnixStreamServer(SOCKET, Handler)
        local.daemon_threads = True
        threading.Thread(target=local.serve_forever, daemon=True).start()
    threading.Thread(target=sweep, daemon=True).start()
    say(f"listening on 127.0.0.1:{PORT}")
    server.serve_forever()


if __name__ == "__main__":
    sys.exit(main())
