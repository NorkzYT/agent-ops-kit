"""Colour in the human summaries of specialist-route.py and local-route.py probe.

Both print a JSON trace first, then a human summary; specialist-route --plan
then prints the <specialist-routing> orchestrator payload. Only the summary
(and usage) may carry colour: the JSON prefix and the payload stay plain
bytes even with COLOR=1 on a terminal.

Offline. Real entry points run as subprocesses with stdout on a pseudo-terminal
or a pipe. specialist-route uses a temp profiles root (keywords mode, no model);
probe uses a temp HERMES_HOME whose ollama_base_url is an in-process stub on
127.0.0.1 (synthetic answers). No ~/.hermes, no Ollama, no other network.

Run: python3 -m unittest discover -s scripts/tests -p 'test_route_summary_colour.py'
"""
from __future__ import annotations

import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
from _loader import REPO, submodule  # noqa: E402
import test_make_ui as tmu  # noqa: E402  (pty helper; its tests are not re-collected here)

SPECIALIST_ROUTE = REPO / "scripts" / "specialist-route.py"
LOCAL_ROUTE = REPO / "scripts" / "local-route.py"
ANSI = re.compile(r"\x1b\[([0-9;]*)m")
TOKENS = {"step": "1;36", "ok": "32", "warn": "33", "fail": "1;31", "hint": "2", "head": "1"}
ALLOWED = set(TOKENS.values()) | {"0"}
OFF_SWITCHES = ({"COLOR": "0"}, {"NO_COLOR": "1"}, {"NO_COLOR": " "}, {"TERM": "dumb"},
                {"COLOR": "0", "NO_COLOR": ""})
DROP = ("COLOR", "NO_COLOR", "TASK", "MODE", "ALLOW", "PROFILES_ROOT", "PLAN", "REQUIRE_READY",
        "MAKEFLAGS", "MFLAGS", "CLIPROXY_API_KEY")
PROXY = ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
TASK = "Plan pricing and a sales funnel for my course, then review the login code for security holes"
NO_MATCH = "Rename the doc to final please."
AMBIGUOUS = ("I keep going back and forth on what to do next with my life and the people around "
             "me, and I would like a structured way to think it through.")
MS = re.compile(r"\b\d+ ms\b|\"elapsed_ms\": \d+")

sp = submodule("specialists")


def env(**extra):
    e = {k: v for k, v in os.environ.items() if k not in DROP and k not in PROXY
         and not k.startswith(("HERMES_", "MODEL_ROUTER_", "SPECIALIST_", "OLLAMA_"))}
    e["TERM"] = "xterm"
    e.update(extra)
    return e


def strip(text):
    return ANSI.sub("", text)


def tok(name, text):
    return f"\x1b[{TOKENS[name]}m{text}\x1b[0m"


def split_json(text):
    """(trace, raw JSON prefix, rest) — the prefix must parse on its own."""
    trace, end = json.JSONDecoder().raw_decode(text)
    return trace, text[:end], text[end:]


class SpecialistRouteColourTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="route-colour-")
        self.addCleanup(shutil.rmtree, self.root, True)
        for name in ("marketing", "offers-sales", "security-reviewer"):  # installed, no knowledge yet
            (Path(self.root) / name / "knowledge").mkdir(parents=True)

    def argv(self, *args):
        return [sys.executable, str(SPECIALIST_ROUTE), "--profiles-root", self.root, *args]

    def pipe(self, *args, **e):
        return subprocess.run(self.argv(*args), capture_output=True, text=True, env=env(**e),
                              stdin=subprocess.DEVNULL, cwd=REPO, timeout=60)

    def tty(self, *args, **e):
        return tmu.run_on_tty(self.argv(*args), env(**e))

    def test_pipe_default_is_plain_and_json_prefix_parses(self):
        p = self.pipe(TASK)
        self.assertEqual((p.returncode, p.stderr), (0, ""))
        self.assertNotIn("\x1b", p.stdout)
        trace, raw, rest = split_json(p.stdout)
        self.assertEqual(raw, json.dumps(trace, indent=2, sort_keys=True))
        self.assertTrue(rest.startswith("\n--- summary ---\n"))
        self.assertTrue(trace["routes"])

    def test_tty_paints_summary_only_and_strips_to_pipe_output(self):
        plain = self.pipe(TASK).stdout
        rc, text = self.tty(TASK)
        self.assertEqual(rc, 0, text)
        _, raw, rest = split_json(text)
        self.assertEqual(raw, split_json(plain)[1])  # JSON prefix bytes untouched
        self.assertNotIn("\x1b", raw)
        self.assertEqual(strip(text), plain)  # columns and words exactly as plain
        self.assertLessEqual(set(ANSI.findall(text)), ALLOWED)
        self.assertIn(tok("head", "--- summary ---"), rest)
        self.assertRegex(rest, re.escape("\x1b[32mselected ") + r"\d+/\d+:" + re.escape("\x1b[0m"))
        trace = split_json(plain)[0]
        for r in trace["routes"]:
            self.assertIn(tok("step", r["profile"]), rest)
            self.assertIn(tok("warn", r["knowledge"]["status"]), rest)  # temp root: not-installed
        self.assertIn(tok("hint", f"profiles root {self.root}"), rest)

    def test_forced_colour_on_pipe_keeps_json_and_plan_payload_exact(self):
        plain = self.pipe(TASK, "--plan")
        forced = self.pipe(TASK, "--plan", COLOR="1")
        self.assertEqual((plain.returncode, forced.returncode), (0, 0))
        trace, raw, rest = split_json(forced.stdout)
        self.assertEqual(raw, split_json(plain.stdout)[1])
        payload = sp.render_plan(trace) + "\n"
        self.assertTrue(payload.startswith("<specialist-routing>"))
        self.assertTrue(plain.stdout.endswith(payload))
        self.assertTrue(forced.stdout.endswith(payload))  # exact payload bytes, no ESC
        self.assertNotIn("\x1b", payload)
        self.assertIn("\x1b[", rest[: -len(payload)])  # the summary is painted
        self.assertEqual(strip(forced.stdout), plain.stdout)
        rc, text = self.tty(TASK, "--plan", COLOR="1")
        self.assertEqual(rc, 0)
        self.assertTrue(text.endswith(payload))
        self.assertEqual(strip(text), plain.stdout)

    def test_off_switches_on_a_tty_give_the_plain_bytes(self):
        plain = self.pipe(TASK, "--plan").stdout
        for e in OFF_SWITCHES:
            with self.subTest(env=e):
                rc, text = self.tty(TASK, "--plan", **e)
                self.assertEqual((rc, text), (0, plain))

    def test_no_route_and_dropped_are_warnings(self):
        rc, text = self.tty(NO_MATCH, "--plan")
        self.assertEqual(rc, 0)
        self.assertIn(tok("warn", "no specialist selected (no-match)"), text)
        self.assertIn(tok("hint", "(no specialist note: nothing routed)"), text)
        self.assertEqual(strip(text), self.pipe(NO_MATCH, "--plan").stdout)
        rc, text = self.tty(TASK, "--require-ready", "--allow", "marketing,nonesuch")
        self.assertEqual(rc, 0)
        self.assertIn(tok("warn", "dropped") + " security-reviewer", text)
        self.assertIn(tok("warn", "unknown allowlist names ignored: nonesuch"), text)
        self.assertEqual(strip(text), self.pipe(TASK, "--require-ready", "--allow", "marketing,nonesuch").stdout)

    def test_usage_is_painted_on_a_tty_and_plain_on_a_pipe(self):
        plain = self.pipe()
        self.assertEqual(plain.returncode, 0)
        self.assertNotIn("\x1b", plain.stdout)
        rc, text = self.tty()
        self.assertEqual(rc, 0)
        self.assertTrue(text.startswith("\x1b[33mspecialist-route: no task given"), text[:60])
        for title in ("Usage:", "Output:", "Related:"):
            self.assertIn("\n" + tok("head", title), text)
        self.assertEqual(strip(text), plain.stdout)

    def test_failure_exit_is_unchanged_and_uncoloured(self):
        plain = self.pipe(TASK, "--max", "lots")
        forced = self.pipe(TASK, "--max", "lots", COLOR="1")
        self.assertEqual(plain.returncode, 2)
        self.assertEqual((forced.returncode, forced.stdout, forced.stderr), (2, "", plain.stderr))
        self.assertNotIn("\x1b", forced.stderr)

    def test_summary_function_defaults_to_plain(self):
        mod = _load_script("specialist_route_colour_t", SPECIALIST_ROUTE)
        trace = json.loads(split_json(self.pipe(TASK).stdout)[1])
        self.assertNotIn("\x1b", mod.summary(trace))
        on = mod.summary(trace, mod._term_style().Style(on=True))
        self.assertEqual(strip(on), mod.summary(trace))


def _load_script(name, path):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class _Classifier(http.server.BaseHTTPRequestHandler):
    """Synthetic local classifier: model 'missing' 404s, anything else answers 'philosophy'."""

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if body.get("model") == "missing":
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b'{"error":"model not found"}')
            return
        data = json.dumps({"model": body["model"], "choices": [{"message": {"content": "philosophy"}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


class ProbeColourTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Classifier)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/v1"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="probe-colour-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        (self.home / "profiles" / "philosophy").mkdir(parents=True)
        self.configure()

    def configure(self, model="stub:1b", url=None):
        url = self.url if url is None else url
        lines = ["plugins:", "  enabled:", "  - model-router", "  entries:", "    model-router:",
                 "      settings:", "        specialist_classifier: local", "        specialist_selection_mode: ai"]
        if url:
            lines.append(f"        ollama_base_url: {url}")
        if model:
            lines.append(f"        ollama_routine_model: {model}")
        (self.home / "config.yaml").write_text("\n".join(lines) + "\n")

    def argv(self, *args):
        return [sys.executable, str(LOCAL_ROUTE), "probe", *args]

    def pipe(self, *args, **e):
        return subprocess.run(self.argv(*args), capture_output=True, text=True,
                              env=env(HERMES_HOME=str(self.home), **e),
                              stdin=subprocess.DEVNULL, cwd=REPO, timeout=60)

    def tty(self, *args, **e):
        return tmu.run_on_tty(self.argv(*args), env(HERMES_HOME=str(self.home), **e))

    def assert_strips_to(self, text, plain):
        self.assertEqual(MS.sub("<ms>", strip(text)), MS.sub("<ms>", plain))
        self.assertLessEqual(set(ANSI.findall(text)), ALLOWED)

    def test_selected_profile_and_ok_outcome_on_a_tty(self):
        plain = self.pipe(AMBIGUOUS)
        self.assertEqual((plain.returncode, plain.stderr), (0, ""))
        self.assertNotIn("\x1b", plain.stdout)
        trace, raw, _ = split_json(plain.stdout)
        self.assertEqual([r["profile"] for r in trace["routes"]], ["philosophy"])
        self.assertEqual(trace["classifier_detail"]["outcome"], "ok")
        rc, text = self.tty(AMBIGUOUS)
        self.assertEqual(rc, 0, text)
        ttrace, traw, rest = split_json(text)
        self.assertNotIn("\x1b", traw)
        self.assertEqual(traw, json.dumps(ttrace, indent=2, sort_keys=True))
        self.assertIn(tok("head", "--- summary ---"), rest)
        self.assertIn("classifier " + tok("ok", "used"), rest)
        self.assertIn("outcome " + tok("ok", "ok"), rest)
        self.assertIn("routes: " + tok("ok", "philosophy") + "(ai)", rest)
        self.assert_strips_to(text, plain.stdout)

    def test_forced_colour_on_pipe_keeps_json_prefix_plain(self):
        plain = self.pipe(AMBIGUOUS)
        forced = self.pipe(AMBIGUOUS, COLOR="1")
        self.assertEqual(forced.returncode, 0)
        ftrace, fraw, frest = split_json(forced.stdout)
        self.assertNotIn("\x1b", fraw)
        self.assertEqual(MS.sub("<ms>", fraw), MS.sub("<ms>", split_json(plain.stdout)[1]))
        self.assertIn(tok("head", "--- summary ---"), frest)
        self.assert_strips_to(forced.stdout, plain.stdout)

    def test_unavailable_outcome_none_routes_and_missing_classifier_warn(self):
        self.configure(model="missing")
        plain = self.pipe(AMBIGUOUS)
        self.assertEqual(plain.returncode, 0, plain.stderr)
        outcome = split_json(plain.stdout)[0]["classifier_detail"]["outcome"]
        self.assertTrue(outcome.startswith("unavailable"), outcome)
        rc, text = self.tty(AMBIGUOUS)
        self.assertEqual(rc, 0)
        self.assertIn("outcome " + tok("warn", outcome), text)
        self.assertIn("routes: " + tok("warn", "none"), text)
        self.assert_strips_to(text, plain.stdout)

        self.configure(model="", url="")
        plain = self.pipe(AMBIGUOUS)
        self.assertEqual(plain.returncode, 0, plain.stderr)
        self.assertIn("classifier unavailable: needs ollama_base_url", plain.stdout)
        rc, text = self.tty(AMBIGUOUS)
        self.assertEqual(rc, 0)
        self.assertIn(tok("warn", "classifier unavailable:") + " needs ollama_base_url", text)
        self.assert_strips_to(text, plain.stdout)

    def test_no_call_and_off_switches(self):
        plain = self.pipe("--no-call", AMBIGUOUS)
        self.assertEqual(plain.returncode, 0)
        self.assertIn("outcome not-called", plain.stdout)  # neutral label: unpainted
        for e in OFF_SWITCHES:
            with self.subTest(env=e):
                rc, text = self.tty("--no-call", AMBIGUOUS, **e)
                self.assertEqual(rc, 0)
                self.assertNotIn("\x1b", text)
                self.assertEqual(MS.sub("<ms>", text), MS.sub("<ms>", plain.stdout))

    def test_usage_and_failure_exit(self):
        plain = self.pipe()
        self.assertEqual((plain.returncode, plain.stdout.split(" ")[0]), (0, "usage:"))
        rc, text = self.tty()
        self.assertEqual(rc, 0)
        self.assertTrue(text.startswith(tok("head", "usage:") + " make specialist-classify-probe"))
        self.assertEqual(strip(text), plain.stdout)
        (self.home / "config.yaml").unlink()
        fail = self.pipe(AMBIGUOUS)
        forced = self.pipe(AMBIGUOUS, COLOR="1")
        self.assertEqual(fail.returncode, 1)
        self.assertIn("config.yaml not found", fail.stderr)
        self.assertEqual((forced.returncode, forced.stdout, forced.stderr), (1, "", fail.stderr))
        self.assertNotIn("\x1b", forced.stderr)


if __name__ == "__main__":
    unittest.main()
