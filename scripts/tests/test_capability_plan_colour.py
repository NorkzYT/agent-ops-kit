"""capability-plan.py human colour: summary lines and stderr errors follow the kit's colour rule
per stream; JSON is never coloured; stripping the escapes gives the plain text exactly; and the
script still runs standalone from an installed (rehearsal) capability root, which does not carry
scripts/term_style.py. Everything runs in temp dirs; nothing live is touched.
"""

from __future__ import annotations

import hashlib
import importlib.util
import itertools
import json
import os
import pty
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "scripts"
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


cp = _load("capability_plan_under_test", SCRIPTS / "capability-plan.py")
ts = _load("term_style_reference", SCRIPTS / "term_style.py")
sys.path.insert(0, str(SCRIPTS))
import capability_activation as ca  # noqa: E402

TASK = {"schema_version": 1, "task_id": "t-c", "request_id": "r-c", "requester_ref": "requester:example-a-operator",
        "destination_ref": "discord-thread:example-a-ops", "company_id": "example-a", "project_id": "example-web",
        "companies_involved": ["example-a"], "intent": "synthetic evaluation", "requested_outcome": "A plan.",
        "data_classification": "synthetic", "egress_class": "deny", "input_artifacts": [],
        "acceptance_criteria": ["ok"], "workflow_version": "0.1.0", "recovery_generation": 0}

# Every branch of summary() at once (synthetic; shape only).
FULL_PLAN = {
    "task_id": "t-x", "status": "blocked", "executable_now": False,
    "selection_provenance": {"label": "explicit offline evaluation input", "outcome": "ok"},
    "reasons": ["r1"], "errors": ["e1"],
    "stages": [{"capability_id": "pm.lean-prd", "mode": "lean", "action": "run", "added_because": "selected",
                "required_by": ["x.y"], "after": ["kit.problem-definition"],
                "readiness": {"dimensions": {"inputs": {"state": "ready"}, "tools": {"state": "missing"}}},
                "tool_needs": {"required": ["read"], "optional": [], "note": "requirements, not grants"},
                "approvals_required": [{"action": "publish", "when": "before send"}], "blockers": ["b1"]}],
    "needs_input": [{"capability_id": "pm.lean-prd", "input": "brief", "kinds": ["doc"]}],
    "reused_artifacts": [{"artifact_id": "a1", "kind": "prd", "used_by": "pm.lean-prd", "content_check": "unverified"}],
    "stale_artifacts": [{"artifact_id": "a2", "reason": "old"}],
    "advisory_profiles": [{"profile": "marketing", "execution": "advisory", "knowledge_status": "none"}],
    "permission_effect": "none",
}


class _Stream:
    def __init__(self, tty):
        self.tty = tty

    def isatty(self):
        return self.tty


class RuleParityTest(unittest.TestCase):
    def test_embedded_rule_equals_term_style(self):
        values = {"COLOR": (None, "", "0", "1", "2"), "NO_COLOR": (None, "", "0", " ", "1"), "TERM": (None, "dumb", "xterm")}
        for combo in itertools.product(*values.values()):
            env = {k: v for k, v in zip(values, combo) if v is not None}
            for tty in (True, False):
                self.assertEqual(cp.want_color(_Stream(tty), env), ts.want_color(_Stream(tty), env), (env, tty))
        self.assertFalse(cp.want_color(object(), {}))

    def test_codes_match_term_style_tokens(self):
        for token, code in cp._CODES.items():
            self.assertEqual(code, ts.TOKENS[token], token)


class SummaryTest(unittest.TestCase):
    def test_stripped_colour_equals_plain_exactly(self):
        plain = cp.summary(FULL_PLAN)
        coloured = cp.summary(FULL_PLAN, color=True)
        self.assertNotEqual(plain, coloured)
        self.assertIsNone(ANSI.search(plain))
        self.assertEqual(ANSI.sub("", coloured), plain)
        for line in coloured.splitlines():  # every escape closed on its own line
            self.assertEqual(line.count("\x1b[0m"), len(ANSI.findall(line)) // 2, line)


class CliColourTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.d = Path(self._tmp.name)
        (self.d / "home").mkdir()
        self.task = self.d / "task.json"
        self.task.write_text(json.dumps(TASK))

    def tearDown(self):
        self._tmp.cleanup()

    def env(self, **kw):
        e = {"PATH": "/usr/bin:/bin", "HOME": str(self.d / "home"), "TMPDIR": str(self.d), "LANG": "C.UTF-8",
             "PYTHONDONTWRITEBYTECODE": "1"}
        e.update(kw)
        return e

    def run_plan(self, *args, script=SCRIPTS / "capability-plan.py", **env):
        return subprocess.run([sys.executable, str(script), "--task", str(self.task), "--capability", "pm.lean-prd", *args],
                              capture_output=True, text=True, env=self.env(**env), cwd=str(self.d), timeout=120)

    def test_pipe_is_plain_and_color1_strips_to_it(self):
        plain = self.run_plan("--format", "summary")
        self.assertEqual(plain.returncode, 0, plain.stderr)
        self.assertIsNone(ANSI.search(plain.stdout))
        forced = self.run_plan("--format", "summary", COLOR="1")
        self.assertEqual(forced.returncode, 0, forced.stderr)
        self.assertIn("\x1b[", forced.stdout)
        self.assertEqual(ANSI.sub("", forced.stdout), plain.stdout)
        self.assertEqual(forced.stderr, "")
        for env in ({"COLOR": "0"}, {"NO_COLOR": "1"}, {"TERM": "dumb"}):
            self.assertEqual(self.run_plan("--format", "summary", **env).stdout, plain.stdout, env)

    def test_json_is_never_coloured(self):
        base = self.run_plan()
        forced = self.run_plan(COLOR="1")
        self.assertEqual(forced.returncode, 0, forced.stderr)
        self.assertIsNone(ANSI.search(forced.stdout))
        self.assertEqual(forced.stdout, base.stdout)
        json.loads(forced.stdout)

    def test_tty_stdout_colours_summary_json_stays_plain(self):
        for fmt, expect in (("summary", True), ("json", False)):
            master, slave = pty.openpty()
            try:
                p = subprocess.Popen([sys.executable, str(SCRIPTS / "capability-plan.py"), "--task", str(self.task),
                                      "--capability", "pm.lean-prd", "--format", fmt],
                                     stdout=slave, stderr=subprocess.PIPE, env=self.env(TERM="xterm"), cwd=str(self.d))
                os.close(slave)
                out = b""
                while True:
                    try:
                        chunk = os.read(master, 65536)
                    except OSError:
                        break
                    if not chunk:
                        break
                    out += chunk
                _, err = p.communicate(timeout=120)
            finally:
                os.close(master)
            self.assertEqual(p.returncode, 0, err)
            text = out.decode().replace("\r\n", "\n")
            self.assertEqual(bool(ANSI.search(text)), expect, fmt)
            if fmt == "json":
                json.loads(text)
            self.assertEqual(err, b"")

    def test_errors_go_to_stderr_coloured_only_by_stderr_rule(self):
        r = subprocess.run([sys.executable, str(SCRIPTS / "capability-plan.py"), "--task", str(self.task), "--format", "summary"],
                           capture_output=True, text=True, env=self.env(), cwd=str(self.d), timeout=120)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stdout, "")
        self.assertEqual(r.stderr, "capability-plan: give exactly one of --selection or --capability\n")
        r = subprocess.run([sys.executable, str(SCRIPTS / "capability-plan.py"), "--task", str(self.task)],
                           capture_output=True, text=True, env=self.env(COLOR="1"), cwd=str(self.d), timeout=120)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stdout, "")
        self.assertIn("\x1b[", r.stderr)
        self.assertEqual(ANSI.sub("", r.stderr), "capability-plan: give exactly one of --selection or --capability\n")
        bad = self.run_plan("--mode", "nosep", COLOR="1")
        self.assertEqual(bad.returncode, 2)
        self.assertEqual(bad.stdout, "")
        self.assertEqual(ANSI.sub("", bad.stderr), "capability-plan: --mode needs ID=MODE, got 'nosep'\n")

    def test_installed_bundle_runs_standalone_with_colour(self):
        """Bundle -> rehearsal apply -> run the installed copy from outside the repo."""
        self.assertNotIn("scripts/term_style.py", {f["source"] for f in ca.build_manifest()["files"]},
                         "capability-plan.py must not need a file the bundle does not carry")
        bundle = self.d / "bundle"
        ca.write_bundle(bundle)
        msha = hashlib.sha256((bundle / "manifest.json").read_bytes()).hexdigest()
        home = self.d / "rehearsal-home"
        nonce = ca.make_rehearsal_home(home)
        ca.apply(home, bundle, nonce, msha, self.d / "journal.json", sys.executable)
        self.assertTrue(ca.verify_installed(home, bundle)["ok"])
        installed = home / ca.ROOT_DEST / "scripts" / "capability-plan.py"
        self.assertEqual(installed.read_bytes(), (SCRIPTS / "capability-plan.py").read_bytes())
        self.assertFalse((installed.parent / "term_style.py").exists())
        hh = {"HERMES_HOME": str(home)}
        plain = self.run_plan("--format", "summary", script=installed, **hh)
        self.assertEqual(plain.returncode, 0, plain.stderr)
        self.assertIsNone(ANSI.search(plain.stdout))
        forced = self.run_plan("--format", "summary", script=installed, COLOR="1", **hh)
        self.assertEqual(forced.returncode, 0, forced.stderr)
        self.assertIn("\x1b[", forced.stdout)
        self.assertEqual(ANSI.sub("", forced.stdout), plain.stdout)
        self.assertEqual(plain.stdout, self.run_plan("--format", "summary").stdout, "installed == source output")
        js = self.run_plan(script=installed, COLOR="1", **hh)
        self.assertEqual(js.returncode, 0, js.stderr)
        self.assertIsNone(ANSI.search(js.stdout))
        json.loads(js.stdout)


if __name__ == "__main__":
    unittest.main()
