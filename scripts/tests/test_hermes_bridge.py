"""The Hermes bridge with a fake claude CLI: no network, no subscription use."""
import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

BRIDGE = Path(__file__).resolve().parents[1] / "claude-max-proxy/hermes_bridge.py"

# Speaks just enough of the CLI's stream-json and MCP client behaviour.
FAKE = r'''#!/usr/bin/env python3
import json, sys, threading, urllib.request
args = sys.argv[1:]
opt = lambda n: args[args.index(n) + 1]
def emit(row): print(json.dumps(row), flush=True)
def ev(**e): emit({"type": "stream_event", "event": e})
def message(blocks, stop):
    ev(type="message_start", message={"usage": {"input_tokens": 5, "cache_read_input_tokens": 100, "output_tokens": 1}})
    for i, b in enumerate(blocks):
        if isinstance(b, str):
            ev(type="content_block_start", index=i, content_block={"type": "text", "text": ""})
            ev(type="content_block_delta", index=i, delta={"type": "text_delta", "text": b})
        else:
            ev(type="content_block_start", index=i, content_block={"type": "tool_use", "id": b[0], "name": b[1], "input": {}})
            ev(type="content_block_delta", index=i, delta={"type": "input_json_delta", "partial_json": json.dumps(b[2])})
    ev(type="message_delta", delta={"stop_reason": stop}, usage={"output_tokens": 9})
    ev(type="message_stop")
prompt = json.loads(sys.stdin.readline())["message"]["content"]
text = prompt[-1]["text"]
if "LIMIT" in text:
    emit({"type": "result", "is_error": True, "result": "You've hit your weekly limit"}); sys.exit(1)
if "CRASH" in text:
    sys.exit("boom")
if text.startswith("/"):  # it looks for a command of its own, asks no model and says nothing
    emit({"type": "result", "is_error": False}); sys.exit()
servers = json.load(open(opt("--mcp-config")))["mcpServers"]
def rpc(method, params):
    req = urllib.request.Request(servers["hermes"]["url"], json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode())
    raw = urllib.request.urlopen(req).read().decode()
    rows = [json.loads(l[6:]) for l in raw.splitlines() if l.startswith("data: ")] or [json.loads(raw)]
    return rows[-1]["result"]
if "TOOLS" in text:
    names = [t["name"] for t in rpc("tools/list", {})["tools"]]
    ids = ["toolu_%s_%d" % (servers["hermes"]["url"][-6:], i) for i in range(2)]
    message(["Looking. "] + [(ids[i], "mcp__hermes__" + names[0], {"n": i}) for i in range(2)], "tool_use")
    got = [rpc("tools/call", {"name": names[0], "arguments": {}, "_meta": {"claudecode/toolUseId": i, "progressToken": 1}})["content"][0]["text"] for i in ids]
    message(["got " + "+".join(got)], "end_turn")
else:
    message([json.dumps({"args": args, "system": open(opt("--system-prompt-file")).read(), "prompt": prompt,
                         "attachments": __import__("os").getenv("CLAUDE_CODE_DISABLE_ATTACHMENTS")})], "end_turn")
emit({"type": "result", "is_error": False})
'''
TOOL = {"type": "function", "function": {"name": "skill_view", "description": "x" * 3000,
                                         "parameters": {"type": "object", "properties": {"n": {"type": "integer"}}}}}


class HermesBridge(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        fake = Path(cls.tmp.name) / "claude"
        fake.write_text(FAKE)
        fake.chmod(0o755)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            cls.port = s.getsockname()[1]
        cls.socket = Path(cls.tmp.name) / "own/bridge.sock"
        cls.env = dict(os.environ, CLAUDE_BIN=str(fake), CLAUDE_HERMES_BRIDGE_PORT=str(cls.port),
                       CLAUDE_HERMES_BRIDGE_SOCKET=str(cls.socket), CLAUDE_MAX_PROXY_API_KEY="k", TMPDIR=cls.tmp.name, HOME=cls.tmp.name)
        cls.start()

    @classmethod
    def start(cls):
        cls.proc = subprocess.Popen([sys.executable, str(BRIDGE)], env=cls.env, stdout=subprocess.DEVNULL)
        cls.wait(cls.port)

    @staticmethod
    def wait(port):
        for _ in range(100):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/health").close()
                return
            except OSError:
                time.sleep(0.05)
        raise RuntimeError("bridge did not start")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait()
        cls.tmp.cleanup()

    def post(self, messages, key="k", **more):
        body = {"model": "claude-opus-5-6", "messages": messages, **more}
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}/v1/chat/completions",
                                         json.dumps(body).encode(), {"Authorization": f"Bearer {key}"})
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read().decode()
        return raw if more.get("stream") else json.loads(raw)

    def status(self, *args, **more):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.post(*args, **more)
        caught.exception.close()
        return caught.exception.code

    def echo(self, messages, **more):
        return json.loads(self.post(messages, **more)["choices"][0]["message"]["content"])

    def finish(self, first, ask):
        calls = first["tool_calls"]
        return ask + [first] + [{"role": "tool", "tool_call_id": c["id"], "content": f"r{i}"}
                                for i, c in enumerate(calls)]

    def test_hermes_runs_the_tools_and_the_same_process_continues(self):
        ask = [{"role": "system", "content": "S"}, {"role": "user", "content": "TOOLS"}]
        answer = self.post(ask, tools=[TOOL])
        choice = answer["choices"][0]
        self.assertEqual(choice["finish_reason"], "tool_calls")
        self.assertEqual([c["function"] for c in choice["message"]["tool_calls"]],
                         [{"name": "skill_view", "arguments": json.dumps({"n": i})} for i in range(2)])
        self.assertEqual(answer["usage"]["prompt_tokens"], 105)
        done = self.post(self.finish(choice["message"], ask), tools=[TOOL])["choices"][0]
        self.assertEqual((done["finish_reason"], done["message"]["content"]), ("stop", "got r0+r1"))

    def test_streaming(self):
        ask = [{"role": "user", "content": "TOOLS"}]
        rows = [r[6:] for r in self.post(ask, tools=[TOOL], stream=True).splitlines() if r.startswith("data: ")]
        self.assertEqual(rows.pop(), "[DONE]")
        rows = [json.loads(r) for r in rows]
        self.assertEqual(rows[-1]["usage"]["completion_tokens"], 9)
        self.assertEqual(rows[-2]["choices"][0]["finish_reason"], "tool_calls")
        calls = rows[-3]["choices"][0]["delta"]["tool_calls"]
        self.assertEqual([c["index"] for c in calls], [0, 1])
        self.assertIn("got r0+r1".split("+")[0], self.post(
            self.finish({"role": "assistant", "content": "", "tool_calls": calls}, ask), tools=[TOOL], stream=True))

    def test_only_the_hermes_tools_and_the_hermes_prompt_reach_claude(self):
        seen = self.echo([{"role": "system", "content": "You are Hermes Agent."}, {"role": "user", "content": "hi"}],
                         tools=[TOOL], reasoning_effort="medium")
        args = seen["args"]
        self.assertEqual(args[args.index("--tools") + 1], "")
        self.assertEqual(args[args.index("--setting-sources") + 1], "")
        self.assertEqual(args[args.index("--effort") + 1], "medium")
        self.assertIn("--strict-mcp-config", args)
        self.assertNotIn("--dangerously-skip-permissions", args)
        self.assertTrue(seen["system"].startswith("You are Hermes Agent."))
        self.assertIn("x" * 3000, seen["system"])  # a long description is not lost
        self.assertEqual(seen["prompt"], [{"type": "text", "text": "hi"}])

    def test_a_prompt_opens_no_file_and_runs_no_command_of_this_computer(self):
        """The CLI reads a file that a prompt names with @, and runs its own / commands. It would do so for every worker."""
        seen = self.echo([{"role": "user", "content": "look at @/etc/hostname"}])
        self.assertEqual((seen["prompt"], seen["attachments"]), ([{"type": "text", "text": "look at @/etc/hostname"}], "1"))
        self.assertIn("--disable-slash-commands", seen["args"])

    def test_a_message_that_begins_with_a_slash_gets_an_answer(self):
        answer = self.post([{"role": "user", "content": "/init does not work, why?"}])["choices"][0]["message"]["content"]
        self.assertIn("/init does not work, why?", answer or "nothing, it was taken for a command")

    def over_the_socket(self, method, path, body=None, key="k"):
        connection = http.client.HTTPConnection("bridge", timeout=30)
        connection.sock = socket.socket(socket.AF_UNIX)
        connection.sock.connect(str(self.socket))
        connection.request(method, path, body and json.dumps(body), {"Authorization": f"Bearer {key}"})
        response = connection.getresponse()
        text = response.read().decode()
        connection.close()
        return response.status, text

    def test_the_socket_is_the_same_door_as_the_port(self):
        ask = {"model": "claude-opus-5-6", "messages": [{"role": "user", "content": "hi"}]}
        status, text = self.over_the_socket("POST", "/v1/chat/completions", ask)
        self.assertEqual((status, json.loads(json.loads(text)["choices"][0]["message"]["content"])["prompt"][0]["text"]), (200, "hi"))
        self.assertIn("chat.completion.chunk", self.over_the_socket("POST", "/v1/chat/completions", dict(ask, stream=True))[1])
        for method, path, key, status in (("POST", "/v1/chat/completions", "wrong", 401), ("GET", "/v1/models", "", 401),
                                          ("GET", "/v1/models", "k", 200), ("GET", "/health", "", 200), ("GET", "/etc/passwd", "k", 404),
                                          ("POST", "/mcp/guess", "k", 404), ("POST", "/v1/other", "k", 404)):
            self.assertEqual(self.over_the_socket(method, path, ask if method == "POST" else None, key)[0], status, (path, key))
        self.assertEqual((self.socket.stat().st_mode & 0o077, self.socket.parent.stat().st_mode & 0o777), (0, 0o700))

    def test_a_restart_takes_the_socket_again_and_a_bridge_without_one_opens_none(self):
        with tempfile.TemporaryDirectory() as folder:
            place = Path(folder) / "own/bridge.sock"
            for setting, expected in ((str(place), True), (str(place), True), ("", False)):
                with socket.socket() as s:
                    s.bind(("127.0.0.1", 0))
                    port = s.getsockname()[1]
                bridge = subprocess.Popen([sys.executable, str(BRIDGE)], stdout=subprocess.DEVNULL, cwd=folder, env=dict(
                    self.env, CLAUDE_HERMES_BRIDGE_PORT=str(port), CLAUDE_HERMES_BRIDGE_SOCKET=setting))
                try:
                    self.wait(port)
                    with socket.socket(socket.AF_UNIX) as s:
                        self.assertEqual(s.connect_ex(str(place)) == 0, expected)
                finally:
                    bridge.kill()  # leaves its socket behind
                    bridge.wait()
            self.assertEqual([p.name for p in Path(folder).iterdir()], ["own"])

    def test_history_and_images(self):
        seen = self.echo([{"role": "user", "content": "one"}, {"role": "assistant", "content": "two"},
                          {"role": "user", "content": [{"type": "text", "text": "three"}, {
                              "type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}]}])
        self.assertEqual(seen["prompt"][0]["source"], {"type": "base64", "media_type": "image/png", "data": "QUJD"})
        self.assertRegex(seen["prompt"][1]["text"], r"(?s)\[user\]\none.*\[assistant\]\ntwo.*</conversation_so_far>\n\nthree$")

    def test_a_lost_process_restarts_from_the_conversation(self):
        ask = [{"role": "user", "content": "start"}]
        lost = {"role": "assistant", "content": "", "tool_calls": [
            {"id": "gone", "type": "function", "function": {"name": "skill_view", "arguments": "{}"}}]}
        seen = self.echo(ask + [lost, {"role": "tool", "tool_call_id": "gone", "content": "the result"}], tools=[TOOL])
        self.assertIn("the result", seen["prompt"][0]["text"])
        self.assertTrue(seen["prompt"][0]["text"].endswith("Continue from where the conversation stopped."))

    def test_errors_let_hermes_fall_back(self):
        self.assertEqual(self.status([{"role": "user", "content": "LIMIT"}]), 429)
        self.assertEqual(self.status([{"role": "user", "content": "CRASH"}], stream=True), 502)
        self.assertEqual(self.status([{"role": "user", "content": "hi"}], key="wrong"), 401)
        self.assertEqual(self.status([{"role": "user", "content": "hi"}], model="gpt-6.1-terra"), 404)

    def test_nothing_is_left_behind(self):
        self.post([{"role": "user", "content": "hi"}])
        for _ in range(60):
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/health") as r:
                if json.load(r)["turns"] == 0 and not list(Path(self.tmp.name).glob("claude-hermes-*")):
                    return
            time.sleep(0.1)
        self.fail("a finished turn left files or a process")


if __name__ == "__main__":
    unittest.main()
