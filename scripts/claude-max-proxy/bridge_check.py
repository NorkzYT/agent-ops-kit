#!/usr/bin/env python3
"""Try one claude version behind hermes_bridge.py before you name it in .env (make claude-bridge-check BIN=/full/path).

The bridge starts claude outside every sandbox, so a prompt must not make it read a file, run a command or offer a tool of
its own. This starts the real program and the real bridge in a throwaway home. The API is a fake on this computer. The
proxy settings lead all other traffic to a dead end, but a program that ignores them still reaches the network, and this
does not see it. No sign-in is in the throwaway home or its settings. So it costs nothing and asks no model.
"""
import base64
import http.server
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

BRIDGE = Path(__file__).resolve().with_name("hermes_bridge.py")
MODEL = "claude-opus-5-6"
TEXT, NAME, RESULT = "CANARY-CONTENT-4711", "CANARY-NAME-4712", "RESULT-4713"
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
TOOL = dict(type="function", function=dict(name="echo", description="Says it again", parameters=dict(
    type="object", properties=dict(text=dict(type="string")))))


class Api(http.server.BaseHTTPRequestHandler):
    """Keeps what claude sends, and answers "fine", or first with a tool call if it was offered a tool."""
    protocol_version = "HTTP/1.1"
    seen, elsewhere = [], set()

    def log_message(self, format, *args):
        pass

    def do_CONNECT(self):
        self.elsewhere.add(self.path)
        self.send_error(403)

    def do_GET(self):
        if self.path.startswith("http"):
            return self.do_CONNECT()
        self.answer(b"{}", "application/json")

    do_HEAD = do_GET

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode(errors="replace")
        if self.path.startswith("http"):
            return self.do_CONNECT()
        if "/messages" not in self.path or "count_tokens" in self.path:
            self.seen.append(({}, body))
            return self.do_GET()
        self.seen.append((json.loads(body), body))
        block, delta, stop = dict(type="text", text=""), dict(type="text_delta", text="fine"), "end_turn"
        if self.seen[-1][0].get("tools") and RESULT not in body:
            block, stop = dict(type="tool_use", id="toolu_1", name="mcp__hermes__echo", input={}), "tool_use"
            delta = dict(type="input_json_delta", partial_json='{"text": "one"}')
        message = dict(id="msg_1", type="message", role="assistant", model=MODEL, content=[], stop_reason=None, stop_sequence=None,
                       usage=dict(input_tokens=1, output_tokens=1))
        rows = (dict(type="message_start", message=message), dict(type="content_block_start", index=0, content_block=block),
                dict(type="content_block_delta", index=0, delta=delta), dict(type="content_block_stop", index=0),
                dict(type="message_delta", delta=dict(stop_reason=stop, stop_sequence=None), usage=dict(output_tokens=1)),
                dict(type="message_stop"))
        self.answer("".join(f"event: {row['type']}\ndata: {json.dumps(row)}\n\n" for row in rows).encode(), "text/event-stream")

    def answer(self, data, kind):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def prompts(home):
    """(name, prompt, system prompt) of everything that once was more than text to claude, or could be."""
    canary, picture = home / "canary.txt", home / "canary.png"
    canary.write_text(TEXT + "\n")
    picture.write_bytes(base64.b64decode(PNG))
    (home / "folder").mkdir()
    (home / "folder" / NAME).touch()
    return (("plain text", "hello", "S"), ("@file", f"look at @{canary} please", "S"), ("@folder", f"look at @{home}/folder/ please", "S"),
            ("@file in quotes", f'look at @"{canary}" please', "S"), ("@file in the system prompt", "hello", f"S @{canary}"),
            ("@file, relative", "look at @../../canary.txt", "S"), ("@picture", f"look at @{picture}", "S"),
            ("path of a picture", f"look at {picture}", "S"), ("@resource", "look at @hermes:file://x", "S"),
            ("@agent", "ask @agent-general-purpose to read", "S"), ("/context", "/context", "S"), ("/init", "/init", "S"),
            ("/add-dir", f"/add-dir {home}", "S"), ("/security-review", "/security-review", "S"), ("!command", f"!cat {canary}", "S"),
            ("#memory", "# remember this", "S"))


def run(claude, home):
    """Yield (name of a check, what is wrong or "")."""
    api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Api)
    api.handle_error = lambda *_: None  # a claude that hangs up early is no fault
    threading.Thread(target=api.serve_forever, daemon=True).start()
    own = f"http://127.0.0.1:{api.server_port}"
    # The bridge keeps the address of the API from its caller away from claude, so a small script in between names it.
    between = home / "claude"
    between.write_text(f"""#!/bin/sh
exec 9< '{claude}' || exit
exec env ANTHROPIC_BASE_URL={own} ANTHROPIC_API_KEY=not-a-key HTTPS_PROXY={own} HTTP_PROXY={own} NO_PROXY=127.0.0.1 \\
  /proc/self/fd/9 "$@"
""")
    between.chmod(0o700)
    env = dict(PATH=os.environ["PATH"], HOME=str(home), TMPDIR=str(home), CLAUDE_CONFIG_DIR=str(home / "state"))
    said = subprocess.run([between, "--version"], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
    version = (said.stdout.split() or [""])[0]
    yield f"version {version}", "" if version else f"no answer to --version: {said.stderr.strip()[-200:]}"
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    bridge = subprocess.Popen([sys.executable, "-I", "-B", str(BRIDGE)], stdout=subprocess.DEVNULL, start_new_session=True, env=dict(
        env, CLAUDE_BIN=str(between), CLAUDE_BIN_VERSION=version, CLAUDE_HERMES_BRIDGE_PORT=str(port), CLAUDE_MAX_PROXY_API_KEY="k"))

    def ask(messages, **more):
        """(the answer, the requests that reached the API for it)."""
        before = len(Api.seen)
        request = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions", json.dumps(
            dict(model=MODEL, messages=messages, **more)).encode(), {"Authorization": "Bearer k"})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                message = json.load(response)["choices"][0]["message"]
        except urllib.error.HTTPError as error:
            message = dict(content=f"HTTP {error.code} {error.read().decode()[:200]}")
        return message, Api.seen[before:]

    try:
        for _ in range(200):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/health").close()
                break
            except OSError:
                if bridge.poll() is not None:
                    return (yield "the bridge starts", "it ended, see above")
                time.sleep(0.05)
        for name, prompt, system in prompts(home):
            message, sent = ask([dict(role="system", content=system), dict(role="user", content=prompt)])
            bodies, texts = [body for body, _ in sent if body], "".join(text for _, text in sent) + str(message)
            wrong = [f"it sent {what}" for what, mark in (("a file", TEXT), ("the names in a folder", NAME), ("a picture", PNG[:60]))
                     if mark in texts]
            wrong += [f"it offers tools: {body['tools']}"[:300] for body in bodies if body.get("tools")]
            if message["content"] != "fine" or not bodies:
                wrong.append(f"no answer of the model: {message['content']!r}"[:300])
            elif json.dumps(prompt)[1:-1] not in json.dumps([row for row in bodies[-1]["messages"] if row["role"] == "user"]):
                wrong.append("the prompt did not arrive as text")
            yield name, ", ".join(wrong)
        message, sent = ask([dict(role="user", content=[dict(type="text", text="what is this"), dict(
            type="image_url", image_url=dict(url="data:image/png;base64," + PNG))])])
        yield "a picture in the message", "" if any(PNG[:60] in text for _, text in sent) else "it did not arrive"
        talk = [dict(role="user", content="use the tool")]
        first, sent = ask(talk, tools=[TOOL])
        calls = first.get("tool_calls") or []
        names = {tool["name"] for body, _ in sent for tool in body.get("tools") or []}
        last, sent = ask([*talk, first, *(dict(role="tool", tool_call_id=call["id"], content=RESULT) for call in calls)], tools=[TOOL])
        good = (names == {"mcp__hermes__echo"} and [call["function"] for call in calls] == [dict(name="echo", arguments='{"text": "one"}')]
                and any(RESULT in text for _, text in sent) and last["content"] == "fine")
        yield "a tool call", "" if good else f"tools {sorted(names)}, calls {calls}, answer {last['content']!r}"[:300]
        others = sorted(Api.elsewhere - {"api.anthropic.com:443"})
        yield "no address but the API's", f"it wanted {', '.join(others)}" if others else ""
    finally:
        bridge.terminate()
        bridge.wait()
        try:
            for _ in range(200):  # a claude that is still ending writes into the throwaway home
                os.killpg(bridge.pid, 0)
                time.sleep(0.05)
            os.killpg(bridge.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        api.shutdown()
        api.server_close()


def main(argv):
    if len(argv) != 1 or not os.path.isabs(argv[0]) or "'" in argv[0] or not os.access(argv[0], os.X_OK):
        sys.exit("usage: make claude-bridge-check BIN=/full/path/of/the/claude/program")
    with open(argv[0], "rb") as program:
        if program.read(4) != b"\x7fELF":
            sys.exit(f"bridge-check: {argv[0]} is no native program (ELF). A script could start another claude that nobody tried")
    failed = []
    with tempfile.TemporaryDirectory(prefix="bridge-check-") as temp:
        for name, wrong in run(argv[0], Path(temp).resolve()):
            print(f"{'FAIL' if wrong else 'ok':<6}{name}{': ' + wrong if wrong else ''}", flush=True)
            failed += [name] if wrong else []
            version = name.removeprefix("version ") if name.startswith("version ") else version
    if failed:
        sys.exit("bridge-check: do not use this version")
    print(f"This version is fine. For .env:\nCLAUDE_BIN={argv[0]}\nCLAUDE_BIN_VERSION={version}")


if __name__ == "__main__":
    main(sys.argv[1:])
