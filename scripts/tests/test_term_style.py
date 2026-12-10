"""scripts/term_style.py and the human output that uses it (local-route, specialist-activate, make-ui).

Offline. Real entry points run as subprocesses with stdout/stderr on a
pseudo-terminal or a pipe: local-route catalog against an in-process stub
endpoint on 127.0.0.1 (synthetic models), specialist-activate with the stub
hermes/systemctl/proc fixture from test_specialist_activate. Nothing touches
~/.hermes, the gateway, Ollama or the network.

Checked: colour follows the stream written to (COLOR=0/1, NO_COLOR incl.
whitespace, TERM=dumb); stripping the codes gives the plain (pipe) output
exactly; only term_style tokens are used; forced-colour JSON is byte-identical
plain JSON; loading by path works without scripts/ on sys.path.
"""
from __future__ import annotations

import http.server
import shutil
import tempfile
import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
from _loader import REPO  # noqa: E402
import test_make_ui as tmu  # noqa: E402  (pty helpers; its tests are not re-collected here)
import test_specialist_activate as tsa  # noqa: E402

TS_PATH = REPO / "scripts" / "term_style.py"
LOCAL_ROUTE = REPO / "scripts" / "local-route.py"
ANSI = re.compile(r"\x1b\[([0-9;]*)m")
PROXY_VARS = ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ts = load("term_style_under_test", TS_PATH)
ALLOWED_CODES = set(ts.TOKENS.values()) | {"0"}


def env(**extra):
    e = {k: v for k, v in tmu.BASE_ENV.items() if k not in PROXY_VARS
         and not k.startswith(("HERMES_", "STUB_", "OLLAMA_", "MODEL_ROUTER_", "SPECIALIST_"))}
    e.update(extra)
    return e


def strip(text):
    return ANSI.sub("", text)


class RuleTest(unittest.TestCase):
    def test_matrix_matches_make_ui(self):
        tty, pipe = tmu.ColorRuleTest.Tty(True), tmu.ColorRuleTest.Tty(False)
        envs = [{}, {"COLOR": "1"}, {"COLOR": "0"}, {"NO_COLOR": "1"}, {"NO_COLOR": "0"}, {"NO_COLOR": ""},
                {"NO_COLOR": " "}, {"NO_COLOR": "\t"}, {"TERM": "dumb"}, {"COLOR": "1", "NO_COLOR": "1"},
                {"COLOR": "0", "TERM": "xterm"}]
        for e in envs:
            for stream in (tty, pipe):
                with self.subTest(env=e, tty=stream.tty):
                    self.assertIs(ts.want_color(stream, e), tmu.make_ui.want_color(stream, e))
        self.assertIs(ts.want_color(tty, {"NO_COLOR": " "}), False)
        self.assertIs(ts.want_color(None, {}), False)

    def test_style_tokens_and_plain_text(self):
        on, off = ts.Style(on=True), ts.Style(on=False)
        for name, code in ts.TOKENS.items():
            painted = getattr(on, name)("x y")
            self.assertEqual(painted, f"\x1b[{code}mx y\x1b[0m")
            self.assertEqual(strip(painted), "x y")
            self.assertEqual(getattr(off, name)("x y"), "x y")
        self.assertEqual(on.ok(""), "")
        with self.assertRaises(AttributeError):
            on.nonsense

    def test_make_ui_reuses_the_same_tokens(self):
        for kind, (_, code) in tmu.make_ui.STATUS.items():
            self.assertEqual(code, ts.TOKENS[kind])
        self.assertIs(tmu.make_ui.want_color, sys.modules["term_style"].want_color)

    def test_by_path_loaders_need_no_sys_path(self):
        code = ("import importlib.util,sys\n"
                "assert not any(p.rstrip('/').endswith('scripts') for p in sys.path)\n"
                "for n,f in (('make_ui','make-ui.py'),('local_route','local-route.py'),"
                "('specialist_activate','specialist-activate.py')):\n"
                "    s=importlib.util.spec_from_file_location(n,sys.argv[1]+'/'+f)\n"
                "    m=importlib.util.module_from_spec(s); s.loader.exec_module(m)\n"
                "    if hasattr(m,'style'): assert m.style().on is False  # stdout is a pipe\n"
                "print(sorted(k for k in sys.modules if k=='term_style'))\n")
        r = subprocess.run([sys.executable, "-I", "-c", code, str(REPO / "scripts")], cwd="/",
                           capture_output=True, text=True, env=env(), timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "['term_style']")


MODELS = {"qwen-route:8b": {"caps": ["completion", "tools"], "size": "8B", "quant": "Q4_K_M", "ctx": 32768},
          "tiny-embed": {"caps": ["embedding"], "size": "300M", "quant": "F16", "ctx": 2048}}


class StubEndpoint(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/v1/models":
            return self._json({"data": [{"id": m} for m in MODELS]})
        if self.path == "/api/ps":
            return self._json({"models": [{"name": "qwen-route:8b"}]})
        self.send_error(404)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        name = json.loads(self.rfile.read(n) or b"{}").get("model")
        m = MODELS.get(name)
        if not m:
            return self.send_error(404)
        self._json({"capabilities": m["caps"], "details": {"parameter_size": m["size"], "quantization_level": m["quant"]},
                    "model_info": {"llama.context_length": m["ctx"]}})


class LocalRouteCatalogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), StubEndpoint)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/v1"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def argv(self, *extra):
        return [sys.executable, str(LOCAL_ROUTE), "catalog", "--base-url", self.url, *extra]

    def pipe(self, *extra, **e):
        return subprocess.run(self.argv(*extra), capture_output=True, env=env(**e), cwd=REPO, timeout=60)

    def test_human_catalog_on_tty_strips_to_the_pipe_output(self):
        plain = self.pipe()
        self.assertEqual(plain.returncode, 0, plain.stderr)
        self.assertNotIn(b"\x1b", plain.stdout)
        self.assertIn(b"qwen-route:8b", plain.stdout)
        rc, text = tmu.run_on_tty(self.argv(), env())
        self.assertEqual(rc, 0, text)
        self.assertIn(f"\x1b[{ts.TOKENS['head']}mlocal models at {self.url}\x1b[0m", text)
        self.assertEqual(strip(text), plain.stdout.decode())
        self.assertLessEqual(set(ANSI.findall(text)), ALLOWED_CODES)

    def test_off_switches_on_a_tty(self):
        plain = self.pipe().stdout.decode()
        for e in ({"COLOR": "0"}, {"NO_COLOR": "1"}, {"NO_COLOR": " "}, {"TERM": "dumb"}):
            with self.subTest(env=e):
                rc, text = tmu.run_on_tty(self.argv(), env(**e))
                self.assertEqual(rc, 0)
                self.assertEqual(text, plain)

    def test_forced_colour_json_stays_exact_plain_json(self):
        base = self.pipe("--json")
        forced = self.pipe("--json", COLOR="1")
        self.assertEqual(forced.stdout, base.stdout)
        self.assertNotIn(b"\x1b", forced.stdout)
        data = json.loads(forced.stdout)
        self.assertEqual(sorted(data["models"]), sorted(MODELS))
        rc, text = tmu.run_on_tty(self.argv("--json"), env(COLOR="1"))
        self.assertEqual(rc, 0)
        self.assertEqual(text, base.stdout.decode())

    def test_unreachable_keeps_exit_status(self):
        argv = [sys.executable, str(LOCAL_ROUTE), "catalog", "--base-url", "http://127.0.0.1:9/v1"]
        plain = subprocess.run(argv, capture_output=True, text=True, env=env(), timeout=60)
        self.assertEqual(plain.returncode, 1)
        rc, text = tmu.run_on_tty(argv, env())
        self.assertEqual(rc, 1)
        self.assertIn(f"\x1b[{ts.TOKENS['fail']}munreachable", text)
        self.assertEqual(strip(text), plain.stdout)


    def test_forced_colour_json_unreachable_has_no_ansi(self):
        """--json on an unreachable endpoint: the diagnostic is not JSON, but stays on stdout, rc 1, no ANSI."""
        argv = [sys.executable, str(LOCAL_ROUTE), "catalog", "--json", "--base-url", "http://127.0.0.1:9/v1"]
        plain = subprocess.run(argv, capture_output=True, env=env(), timeout=60)
        self.assertEqual(plain.returncode, 1)
        self.assertTrue(plain.stdout.startswith(b"http://127.0.0.1:9/v1: unreachable ("), plain.stdout)
        self.assertEqual(plain.stderr, b"")
        forced = subprocess.run(argv, capture_output=True, env=env(COLOR="1"), timeout=60)
        self.assertEqual((forced.returncode, forced.stdout, forced.stderr), (1, plain.stdout, b""))
        rc, text = tmu.run_on_tty(argv, env(COLOR="1"))
        self.assertEqual(rc, 1)
        self.assertNotIn("\x1b", text)
        self.assertEqual(text, plain.stdout.decode())


def _route(model, url, provider="custom"):
    return {"provider": provider, "model": model, "base_url": url}


LOCAL = "http://127.0.0.1:11434/v1"
CLIPROXY = "http://127.0.0.1:8317/v1"
EXPECTED_NATIVE = {
    "main": _route("gpt-6.1-terra", CLIPROXY),
    "fallback_providers": [_route("gpt-6.1-terra", CLIPROXY), _route("opus", "http://127.0.0.1:3456/v1")],
    "delegation_fallback_providers": [_route("qwen-route:8b", LOCAL)],
    "auxiliary": {"compression": dict(_route("qwen-route:8b", LOCAL), fallback_chain=[]),
                  "title_generation": dict(_route("", "", "auto"), fallback_chain=[])},
    "auxiliary_allow_cloud_fallback": False,
    "plugins_enabled": ["model-router"],
    "model_router": {"privacy_routing": True, "ollama_base_url": LOCAL},
}
STUB_PY = """#!/bin/sh
# stub Hermes venv python: answers hermes-native-check.py --config PATH with synthetic JSON
for a; do cfg=$a; done
if [ "$cfg" = "$STUB_LIVE_CONFIG" ]; then cat "$STUB_LIVE_JSON"; else cat "$STUB_EXPECTED_JSON"; fi
"""


class LocalRouteStatusReadbackTest(unittest.TestCase):
    """status and readback through a stub Hermes venv (synthetic native JSON) and a stub catalog endpoint."""

    @classmethod
    def setUpClass(cls):
        LocalRouteCatalogTest.setUpClass.__func__(cls)

    @classmethod
    def tearDownClass(cls):
        LocalRouteCatalogTest.tearDownClass.__func__(cls)

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="termstyle-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.config = self.home / "config.yaml"
        self.config.write_text(
            "plugins:\n  enabled:\n  - model-router\n  entries:\n    model-router:\n      settings:\n"
            f"        privacy_routing: false\n        ollama_base_url: {self.url}\n"
            "        ollama_routine_model: qwen-route:8b\n        ollama_agent_model: absent:27b\n")
        agent = self.tmp / "agent"
        (agent / "venv" / "bin").mkdir(parents=True)
        py = agent / "venv" / "bin" / "python"
        py.write_text(STUB_PY)
        py.chmod(0o755)
        self.agent = agent
        self.expected = self.tmp / "expected.json"
        self.expected.write_text(json.dumps(EXPECTED_NATIVE))
        self.live = self.tmp / "live.json"
        self.live.write_text(json.dumps(EXPECTED_NATIVE))
        envf = self.tmp / "fixture.env"
        envf.write_text("CLIPROXY_PORT=8317\nCLIPROXY_API_KEY=cptest\nCLAUDE_MAX_PROXY_PORT=3456\n"
                        "CLAUDE_MAX_PROXY_API_KEY=t0ken\nHERMES_MODEL=gpt-6.1-terra\nHERMES_CODING_MODEL=opus\n"
                        f"REPOS_DIR={self.tmp}/repos\nHERMES_HOME={self.home}\nOLLAMA_BASE_URL={LOCAL}\n")
        self.envfile = envf

    def env(self, **extra):
        base = dict(HERMES_HOME=str(self.home), HERMES_AGENT_DIR=str(self.agent), HOME=str(self.tmp),
                    ENV_FILE=str(self.envfile), HERMES_SKIP_INSTALL="1", HERMES_SKIP_GATEWAY="1",
                    STUB_LIVE_CONFIG=str(self.config), STUB_LIVE_JSON=str(self.live),
                    STUB_EXPECTED_JSON=str(self.expected))
        base.update(extra)
        return env(**base)

    def both(self, *args, rc):
        argv = [sys.executable, str(LOCAL_ROUTE), *args]
        plain = subprocess.run(argv, capture_output=True, text=True, env=self.env(), cwd=REPO, timeout=120)
        self.assertEqual(plain.returncode, rc, plain.stdout + plain.stderr)
        self.assertNotIn("\x1b", plain.stdout + plain.stderr)
        tty_rc, text = tmu.run_on_tty(argv, self.env(), timeout=120)
        self.assertEqual(tty_rc, rc, text)
        self.assertEqual(strip(text), plain.stdout + plain.stderr)
        self.assertLessEqual(set(ANSI.findall(text)), ALLOWED_CODES)
        for off in ({"COLOR": "0"}, {"NO_COLOR": " "}, {"TERM": "dumb"}):
            with self.subTest(off=off):
                self.assertEqual(tmu.run_on_tty(argv, self.env(**off), timeout=120), (rc, plain.stdout + plain.stderr))
        return plain.stdout, text

    def paint(self, token, text):
        return f"\x1b[{ts.TOKENS[token]}m{text}\x1b[0m"

    def test_status_on_tty(self):
        plain, text = self.both("status", rc=0)
        self.assertIn("role agent      : absent:27b  [MISSING on endpoint]", plain)
        self.assertIn("fallback chain  : gpt-6.1-terra@127.0.0.1:8317 -> opus@127.0.0.1:3456", plain)
        for token, word in (("head", f"local route status  (HERMES_HOME={self.home})"),
                            ("warn", "WARN: #privacy turns are NOT kept local"), ("ok", "yes, 2 models"),
                            ("ok", "present"), ("fail", "MISSING on endpoint")):
            self.assertIn(self.paint(token, word), text)

    def test_readback_match_on_tty(self):
        plain, text = self.both("readback", rc=0)
        self.assertIn("live config matches the render", plain)
        self.assertIn(self.paint("ok", "live config matches the render; local-only invariants hold"), text)
        self.assertIn(self.paint("ok", "ok") + "   auxiliary.title_generation follows main", text)

    def test_readback_drift_on_tty(self):
        live = json.loads(json.dumps(EXPECTED_NATIVE))
        live["auxiliary"]["compression"] = dict(_route("qwen-route:8b", "", "auto"), fallback_chain=[])
        live["model_router"]["privacy_routing"] = False
        self.live.write_text(json.dumps(live))
        plain, text = self.both("readback", rc=1)
        self.assertIn("  DIFF auxiliary\n", plain)
        self.assertIn("  FAIL invariant: auxiliary.compression: provider auto", plain)
        for token, word in (("warn", "DIFF"), ("fail", "FAIL"), ("warn", "WARN"),
                            ("fail", "2 difference(s), 1 invariant failure(s)"),
                            ("hint", "HERMES_SKIP_GATEWAY=1 bash scripts/hermes-install.sh --force, "
                                     "then make hermes-restart from your own terminal")):
            self.assertIn(self.paint(token, word), text)

    def test_readback_without_venv_error_is_plain(self):
        argv = [sys.executable, str(LOCAL_ROUTE), "readback"]
        e = self.env(COLOR="1", HERMES_AGENT_DIR=str(self.tmp / "none"))
        plain = subprocess.run(argv, capture_output=True, text=True, env=e, cwd=REPO, timeout=60)
        self.assertEqual(plain.returncode, 1)
        self.assertEqual(plain.stdout, "")
        self.assertTrue(plain.stderr.startswith("error: Hermes venv not found"), plain.stderr)
        rc, text = tmu.run_on_tty(argv, e)
        self.assertEqual((rc, text), (1, plain.stderr))


class SpecialistActivateStyleTest(unittest.TestCase):
    """Borrows the stub fixture from test_specialist_activate without re-running its tests."""
    setUp = tsa.ActivateTest.setUp
    settings_store = tsa.ActivateTest.settings_store
    gateway = tsa.ActivateTest.gateway
    fake_proc = tsa.ActivateTest.fake_proc

    def env(self, **extra):
        return env(PATH=f"{self.bin}:/usr/bin:/bin", HERMES_HOME=str(self.home), HOME=str(self.tmp),
                   SPECIALIST_PROC_ROOT=str(self.proc), **extra)

    def argv(self, *args):
        return [sys.executable, str(tsa.SCRIPT), *args]

    def test_status_on_tty_strips_to_the_pipe_output(self):
        self.gateway()
        plain = subprocess.run(self.argv("status"), capture_output=True, text=True, env=self.env(),
                               stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(plain.returncode, 0, plain.stderr)
        self.assertNotIn("\x1b", plain.stdout)
        rc, text = tmu.run_on_tty(self.argv("status"), self.env())
        self.assertEqual(rc, 0, text)
        self.assertIn(f"\x1b[{ts.TOKENS['warn']}mnot installed\x1b[0m", text)
        self.assertEqual(strip(text), plain.stdout + plain.stderr)
        self.assertLessEqual(set(ANSI.findall(text)), ALLOWED_CODES)
        rc, dumb = tmu.run_on_tty(self.argv("status"), self.env(TERM="dumb"))
        self.assertEqual(dumb, plain.stdout + plain.stderr)

    def test_colour_is_decided_per_stream(self):
        """stdout piped, stderr a terminal: warnings coloured, stdout byte-identical to a plain run."""
        args = ("install", "--dry-run", "--classifier", "cliproxy")
        plain = subprocess.run(self.argv(*args), capture_output=True, env=self.env(),
                               stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(plain.returncode, 0, plain.stderr)
        rc, out, err = tmu.run_stderr_on_tty(self.argv(*args), self.env())
        self.assertEqual(rc, 0, err)
        self.assertEqual(out, plain.stdout)
        self.assertIn(f"\x1b[{ts.TOKENS['warn']}mwarn:\x1b[0m classifier cliproxy", err)
        self.assertEqual(strip(err), plain.stderr.decode())

    def test_error_path_keeps_stream_and_exit(self):
        (self.home / "config.yaml").unlink()
        plain = subprocess.run(self.argv("install"), capture_output=True, text=True, env=self.env(),
                               stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(plain.returncode, 1)
        self.assertTrue(plain.stderr.startswith("error: "), plain.stderr)
        rc, out, err = tmu.run_stderr_on_tty(self.argv("install"), self.env())
        self.assertEqual(rc, 1)
        self.assertEqual(out.decode(), plain.stdout)
        self.assertTrue(err.startswith(f"\x1b[{ts.TOKENS['fail']}merror:\x1b[0m "), err)
        self.assertEqual(strip(err), plain.stderr)


if __name__ == "__main__":
    unittest.main()
