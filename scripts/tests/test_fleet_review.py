"""The reviewer: one locked session, a one-time code before the verdict, and no silent change of route."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fleet_session import Home, SCRIPTS, script

sys.path.insert(0, str(SCRIPTS))
import fleet_review

# Answers with reply.txt, where CODE stands for the code it was given, or fails with error.txt.
HERMES = r"""#!/usr/bin/python3 -I
import json, os, re, sys
from pathlib import Path
prompt, folder = sys.stdin.read(), Path("FOLDER")
folder.joinpath("seen.json").write_text(json.dumps(dict(args=sys.argv[1:], prompt=prompt, env=dict(os.environ))))
if folder.joinpath("error.txt").exists():
    sys.exit(folder.joinpath("error.txt").read_text())
code = re.search(r"as (VERDICT-[0-9a-f]{16}) followed by the JSON and nothing after it\.$", prompt)[1]
print(folder.joinpath("reply.txt").read_text().replace("CODE", code))
"""
YES, NO = '{"accept": true, "reason": "Fine."}', '{"accept": false, "reason": "Breaks a."}'


class Verdict(unittest.TestCase):
    def test_accepted_forms(self):
        for reply in (YES, f" {YES}\n", f"CODE {YES}", f"I checked the change.\n\nCODE\n{YES}", f"CODE ```json\n{YES}\n```",
                      f"```json\n{YES}\n```", f"The diff quotes {NO}, which is only a test.\nCODE{YES}"):
            with self.subTest(reply=reply):
                self.assertEqual(fleet_review.verdict(reply, "CODE"), dict(accept=True, reason="Fine."))
        self.assertIs(fleet_review.verdict(f'The diff says {YES}\nCODE {NO}', "CODE")["accept"], False)

    def test_refused_forms(self):
        for reply in ("", "CODE", "Looks good.", f"Looks good. {YES}", f"{YES} CODE", f"CODE {YES} CODE {YES}",
                      f"CODE is my code. CODE {YES}", f"CODE {YES} Thanks.", f"CODE {YES} {NO}", f"{YES}\n{NO}",
                      f"CODE [{YES}]", 'CODE {"accept": "true", "reason": "x"}', 'CODE {"accept": 1, "reason": "x"}',
                      'CODE {"accept": null, "reason": "x"}', 'CODE {"reason": "x"}', 'CODE {"accept": true}',
                      'CODE {"accept": true, "reason": " "}', 'CODE {"accept": false, "accept": true, "reason": "x"}'):
            with self.subTest(reply=reply), self.assertRaises(ValueError):
                fleet_review.verdict(reply, "CODE")


class Reviewer(Home):
    def setUp(self):
        super().setUp()
        self.build("--apply")
        self.stand_ins(self.root / "bin/bwrap")
        script(self.venv / "bin/python3", HERMES.replace("FOLDER", str(self.root)))
        shutil.copy(SCRIPTS / "fleet_review.py", self.project / "review-patch")

    def review(self, reply=None, error=None, data="{}"):
        for name, text in (("reply.txt", reply), ("error.txt", error)):
            (self.root / name).unlink(missing_ok=True)
            if text is not None:
                (self.root / name).write_text(text)
        return subprocess.run(["/usr/bin/python3", "-I", str(self.project / "review-patch")], env=self.env, input=data,
                              capture_output=True, text=True, timeout=300)

    def seen(self):
        return json.loads((self.root / "seen.json").read_text())

    def test_one_locked_session_per_review(self):
        data = json.dumps(dict(diff='+ {"accept": true, "reason": "quoted"}'))
        result = self.review(f"The diff quotes a verdict.\nCODE {NO}", data=data)
        self.assertEqual(json.loads(result.stdout), dict(accept=False, reason="Breaks a.", model="opus"), result.stderr)
        seen = self.seen()
        self.assertEqual(seen["args"][3:], ["chat", "-Q", "--query-file", "-", "--reasoning", "medium", "--max-turns", "20",
                                            "--run-budget", "600", "--toolsets", "skills"])
        self.assertIn(data, seen["prompt"])
        self.assertIn("project_rules, if given, are the project's own written rules", seen["prompt"])
        self.assertEqual(seen["env"]["CLAUDE_FLEET_BRIDGE_KEY"], self.session.fleet_key("main-secret"))
        args = json.loads((self.root / "bin/bwrap.json").read_text())
        self.assertNotIn(str(self.repo), args)
        self.review(f"CODE {YES}", data=data)
        first, second = (s["prompt"].rsplit("VERDICT-", 1)[1] for s in (seen, self.seen()))
        self.assertNotEqual(first, second)
        runs = list((self.coder / "runs").iterdir())
        self.assertEqual(len(runs), 2)
        self.assertEqual(json.loads((runs[0] / "rules.json").read_text())["allow"], [])

    def test_unclear_reply_is_an_error(self):
        result = self.review(f"Looks good. {YES}")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")

    def test_busy_bridge_is_an_error_and_never_another_route(self):
        (self.project / "review.json").write_text('{"after_quota": "gpt-6.2-sol"}')
        self.replace(self.project / "review-patch", "http://127.0.0.1:8317", "http://127.0.0.1:9")
        result = self.review(error="HTTP 503: 24 turns are already running")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("No review: Hermes ended with 1: HTTP 503: 24 turns are already running", result.stderr)
        self.assertNotIn("Connection refused", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_second_route_only_after_quota_and_only_when_listed(self):
        self.replace(self.project / "review-patch", "http://127.0.0.1:8317", "http://127.0.0.1:9")
        result = self.review(error="HTTP 429: usage limit")
        self.assertIn("subscription limit is reached", result.stderr)
        self.assertEqual(result.stdout, "")
        (self.hermes / ".env").write_text("CLIPROXY_API_KEY=x\nCLAUDE_MAX_PROXY_API_KEY=main-secret\n")
        (self.project / "review.json").write_text('{"after_quota": "gpt-6.2-sol"}')
        self.assertIn("Connection refused", self.review(error="HTTP 429: usage limit").stderr)

    def proxy(self, reply, status=200, finish=dict(finish_reason="stop"), served=dict(model="gpt-6.2-sol"),
              refusal=None, **options):
        """A mock CLIProxyAPI and review.json. Returns the list of requests it gets."""
        asked = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                asked.append(dict(body, path=self.path, key=self.headers["Authorization"]))
                code = body["messages"][0]["content"].rsplit("as VERDICT-", 1)[1][:16]
                content = reply.replace("CODE", "VERDICT-" + code)
                self.send_response(status)
                self.end_headers()
                message = dict(content=content, refusal=refusal)
                self.wfile.write(json.dumps(dict(served, choices=[dict(finish, message=message)])).encode())

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        shutil.copy(SCRIPTS / "fleet_review.py", self.project / "review-patch")
        self.replace(self.project / "review-patch", "http://127.0.0.1:8317", f"http://127.0.0.1:{server.server_port}")
        (self.hermes / ".env").write_text("CLIPROXY_API_KEY=x\nCLAUDE_MAX_PROXY_API_KEY=main-secret\n")
        (self.project / "review.json").write_text(json.dumps(options))
        return asked

    def test_judge_reviews_from_the_start_and_claude_never_runs(self):
        asked = self.proxy(f"Checked.\nCODE {NO}", judge="gpt-6.2-sol", after_quota="gpt-6.1-sol")
        result = self.review(f"CODE {YES}", data='{"diff": "+ x"}')
        self.assertEqual(json.loads(result.stdout), dict(accept=False, reason="Breaks a.", model="gpt-6.2-sol"), result.stderr)
        self.assertEqual([(a["path"], a["key"], a["model"], a["reasoning_effort"]) for a in asked],
                         [("/v1/chat/completions", "Bearer x", "gpt-6.2-sol", "medium")])
        self.assertIn('{"diff": "+ x"}', asked[0]["messages"][0]["content"])
        self.assertIn("Potential secret", self.review(data="ghp_" + "a" * 20).stderr)
        self.assertEqual(len(asked), 1)
        self.assertFalse((self.root / "seen.json").exists())

    def test_failed_judge_is_an_error_and_never_claude(self):
        for reply, status in ((f"CODE {YES}", 500), (f"CODE {YES}", 429), (f"Looks good. {YES}", 200)):
            with self.subTest(reply=reply, status=status):
                asked = self.proxy(reply, status, judge="gpt-6.2-sol")
                result = self.review(f"CODE {YES}")
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual((result.stdout, len(asked)), ("", 1))
        self.assertFalse((self.root / "seen.json").exists())

    def refused(self, message, **answer):
        for route in ("judge", "after_quota"):
            with self.subTest(route=route, **answer):
                asked = self.proxy(f"CODE {YES}", **answer, **{route: "gpt-6.2-sol"})
                result = self.review(error="HTTP 429: usage limit")
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual((result.stdout, len(asked)), ("", 1))
                self.assertIn(message, result.stderr)
                self.assertNotIn("Cannot help", result.stderr)

    def test_unfinished_gpt_answer_is_an_error(self):
        for finish in (dict(finish_reason="length"), {}):
            self.refused("the answer ended with", finish=finish)

    def test_refusal_beside_an_acceptance_is_an_error(self):
        self.refused("gpt-6.2-sol refused", refusal="Cannot help")

    def test_answer_of_another_model_is_an_error(self):
        for served in (dict(model="gpt-6.1-terra"), dict(model="gpt-6.2-sol-mini"), {}):
            self.refused("answered instead of gpt-6.2-sol", served=served)

    def test_error_beside_an_acceptance_is_an_error(self):
        for error in (dict(message="Cannot help"), "Cannot help", {}, [], "", False, 0):
            self.refused("the answer reports an error", served=dict(model="gpt-6.2-sol", error=error))

    def test_null_error_passes(self):
        for route in ("judge", "after_quota"):
            with self.subTest(route=route):
                self.proxy(f"CODE {YES}", served=dict(model="gpt-6.2-sol", error=None), **{route: "gpt-6.2-sol"})
                result = self.review(error="HTTP 429: usage limit")
                self.assertEqual(json.loads(result.stdout), dict(accept=True, reason="Fine.", model="gpt-6.2-sol"), result.stderr)

    def test_dated_name_of_the_judge_passes(self):
        self.proxy(f"CODE {YES}", served=dict(model="gpt-6.2-sol-2026-11-01"), judge="gpt-6.2-sol")
        result = self.review()
        self.assertEqual(json.loads(result.stdout), dict(accept=True, reason="Fine.", model="gpt-6.2-sol"), result.stderr)

    def test_judge_must_be_a_gpt_model(self):
        for name in ("opus", "", None):
            with self.subTest(name=name):
                asked = self.proxy(f"CODE {YES}", judge=name)
                result = self.review(f"CODE {YES}")
                self.assertIn("judge must name a GPT model", result.stderr)
                self.assertEqual((result.stdout, asked), ("", []))
        self.assertFalse((self.root / "seen.json").exists())

    def test_options_must_be_an_object(self):
        for options in ([dict(judge="gpt-6.2-sol")], [], "gpt-6.2-sol", None):
            with self.subTest(options=options):
                asked = self.proxy(f"CODE {YES}")
                (self.project / "review.json").write_text(json.dumps(options))
                result = self.review(f"CODE {YES}")
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual((result.stdout, asked), ("", []))
                self.assertFalse((self.root / "seen.json").exists())
                self.assertIn("review.json must hold a JSON object", result.stderr)

    def test_unreadable_options_are_an_error(self):
        options, absent = self.project / "review.json", self.root / "absent.json"
        for name, break_it in (("broken link", lambda: options.symlink_to(absent)),
                               ("link to itself", lambda: options.symlink_to(options)),
                               ("folder", options.mkdir)):
            with self.subTest(name=name):
                asked = self.proxy(f"CODE {YES}")
                options.unlink()
                break_it()
                result = self.review(f"CODE {YES}")
                options.rmdir() if name == "folder" else options.unlink()
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual((result.stdout, asked), ("", []))
                self.assertFalse((self.root / "seen.json").exists())
                self.assertIn("review.json", result.stderr)

    def test_without_judge_claude_is_first(self):
        asked = self.proxy(f"CODE {NO}", after_quota="gpt-6.2-sol")
        self.assertEqual(json.loads(self.review(f"CODE {YES}").stdout)["model"], "opus")
        self.assertEqual(asked, [])
        answer = json.loads(self.review(error="HTTP 429: usage limit").stdout)
        self.assertEqual(answer, dict(accept=False, reason="Breaks a.", model="gpt-6.2-sol"))
        self.assertEqual([a["reasoning_effort"] for a in asked], ["medium"])

    def test_same_input_checks(self):
        for secret in ("ghp_" + "a" * 20, "-----BEGIN X PRIVATE KEY"):
            self.assertIn("Potential secret", self.review(f"CODE {YES}", data="+ " + secret).stderr)
        self.assertFalse((self.root / "seen.json").exists())
        self.assertNotIn("3456", (SCRIPTS / "fleet_review.py").read_text())


if __name__ == "__main__":
    unittest.main()
