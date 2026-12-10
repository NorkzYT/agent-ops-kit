"""Makefile usage diagnostics and test-run headings ($(UI) / $(TEST_RUN)).

Offline and bounded: usage targets stop at their argument check before any
script runs; the $(TEST_RUN) behaviour is exercised through a throwaway probe
makefile (temp dir) that runs only `sh -c` stubs; real test targets are only
dry-run (`make -n`). Nothing under HERMES_HOME, Docker or the network is used.

Run: python3 -m unittest discover -s scripts/tests -p 'test_make_usage_test_colour.py'
"""
import os
import pty
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
ANSI = re.compile(r"\x1b\[[0-9;]*m")
BASE_ENV = {k: v for k, v in os.environ.items()
            if k not in ("COLOR", "NO_COLOR", "MAKEFLAGS", "MFLAGS", "MAKELEVEL",
                         "ID", "TASK", "SELECTION", "CAPS", "TEXT", "FIXTURE", "LIVE",
                         "SRC", "DEST", "NAME", "PLAN")}
BASE_ENV["TERM"] = "xterm"

# target -> text the usage line must contain
USAGE = {
    "workflow-status": "usage: make workflow-status ID=",
    "workflow-gate": "usage: make workflow-gate ID=",
    "capability-plan": 'usage: make capability-plan TASK=task.json SELECTION=selection.json | CAPS="pm.lean-prd ..."',
    "capability-select": "usage: make capability-select TASK=task.json TEXT=prompt.txt",
    "knowledge-convert": "usage: make knowledge-convert SRC=<book dir> DEST=<output dir>",
    "knowledge-stage": "usage: make knowledge-stage NAME=<profile>",
    "knowledge-apply": "usage: make knowledge-apply PLAN=plan-<report>.json",
    "knowledge-legacy-report": "usage: make knowledge-legacy-report PLAN=<plan.json>",
    "knowledge-learn": "usage: make knowledge-learn NAME=<profile>|all",
    "hermes-profile": "usage: make hermes-profile NAME=<profile>",
}


def run(args, **env):
    return subprocess.run(["make", "--no-print-directory", *args], cwd=REPO,
                          env=dict(BASE_ENV, **env), capture_output=True, text=True, timeout=60)


def run_on_tty(args, **env):
    """make with stdout AND stderr on one pseudo-terminal; returns (rc, text)."""
    master, slave = pty.openpty()
    try:
        p = subprocess.Popen(["make", "--no-print-directory", *args], cwd=REPO,
                             env=dict(BASE_ENV, **env), stdout=slave, stderr=slave,
                             stdin=subprocess.DEVNULL)
        os.close(slave)
        chunks = []
        while True:
            try:
                data = os.read(master, 65536)
            except OSError:
                break
            if not data:
                break
            chunks.append(data)
        p.wait(timeout=60)
        return p.returncode, b"".join(chunks).decode("utf-8", "replace").replace("\r\n", "\n")
    finally:
        os.close(master)


class UsageDiagnostics(unittest.TestCase):
    def test_every_usage_failure_is_a_ui_fail_line_on_stderr_with_exit_2(self):
        for target, text in USAGE.items():
            with self.subTest(target=target):
                r = run([target])
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertEqual(r.stdout, "", "usage must never reach machine stdout")
                self.assertNotRegex(r.stderr, ANSI, "no colour when stderr is not a terminal")
                self.assertIn(f"[FAIL] {text}", r.stderr)

    def test_usage_is_coloured_on_a_terminal_and_obeys_no_color(self):
        rc, out = run_on_tty(["knowledge-stage"])
        self.assertEqual(rc, 2)
        self.assertIn("\x1b[1;31m[FAIL]\x1b[0m usage: make knowledge-stage", out)
        rc, out = run_on_tty(["knowledge-stage"], NO_COLOR="1")
        self.assertEqual(rc, 2)
        self.assertNotRegex(out, ANSI)
        r = run(["knowledge-stage"], COLOR="1")
        self.assertIn("\x1b[1;31m[FAIL]\x1b[0m usage: make knowledge-stage", r.stderr)

    def test_with_required_vars_the_usage_line_vanishes_from_the_dry_run(self):
        good = {"workflow-status": ["ID=t_1"], "workflow-gate": ["ID=t_1"],
                "capability-plan": ["TASK=t.json", "CAPS=pm.lean-prd"],
                "capability-select": ["TASK=t.json", "TEXT=p.txt", "FIXTURE=c.json"],
                "knowledge-convert": ["SRC=/x", "DEST=/y"], "knowledge-stage": ["NAME=p"],
                "knowledge-apply": ["PLAN=p.json"], "knowledge-legacy-report": ["PLAN=p.json"],
                "knowledge-learn": ["NAME=p", "DRY_RUN=1"], "hermes-profile": ["NAME=p"]}
        self.assertEqual(set(good), set(USAGE))
        for target, args in good.items():
            with self.subTest(target=target):
                r = run(["-n", target, *args])
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertNotIn("make-ui.py", r.stdout)
                self.assertNotIn("usage:", r.stdout)

    def test_no_bare_echo_usage_left_in_the_makefile(self):
        text = (REPO / "Makefile").read_text()
        self.assertNotRegex(text, r'echo\s+"usage:')
        self.assertEqual(len(re.findall(r'\$\(UI\) fail "usage: make ', text)), len(USAGE))


PROBE = r"""
probe-ok:
	@$(TEST_RUN) "probe-ok" sh -c 'printf "out-line\n"; printf "err-line\n" >&2; printf "\033[35mraw\033[0m\n"'
probe-fail:
	@$(TEST_RUN) "probe-fail" sh -c 'echo partial; exit 3'
	@echo never-reached
probe-int:
	@$(TEST_RUN) "probe-int" sh -c 'exit 130'
probe-tty:
	@$(TEST_RUN) "probe-tty" sh -c 'if [ -t 1 ] && [ -t 2 ]; then echo child-on-tty; else echo child-piped; fi'
"""


class TestRunHandler(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.probe = Path(cls.tmp.name) / "probe.mk"
        cls.probe.write_text(PROBE)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def probe_args(self, target):
        return ["-f", "Makefile", "-f", str(self.probe), target]

    def test_success_keeps_child_output_byte_exact_and_adds_heading_and_ok(self):
        r = run(self.probe_args("probe-ok"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "out-line\n\x1b[35mraw\x1b[0m\n")     # untouched, only the child's
        self.assertEqual(r.stderr, "==> probe-ok\nerr-line\n[OK] probe-ok\n")

    def test_failure_keeps_exit_status_and_stops_the_target(self):
        r = run(self.probe_args("probe-fail"))
        self.assertEqual(r.returncode, 2)                                # make's own failure code
        self.assertIn("Error 3", r.stderr)                               # child status reaches make
        self.assertIn("[FAIL] probe-fail (exit 3)", r.stderr)
        self.assertEqual(r.stdout, "partial\n")
        self.assertNotIn("never-reached", r.stdout + r.stderr)
        r = run(self.probe_args("probe-int"))
        self.assertIn("Error 130", r.stderr)
        self.assertIn("[FAIL] probe-int (exit 130)", r.stderr)

    def test_colour_follows_the_ui_rule(self):
        r = run(self.probe_args("probe-ok"), COLOR="1")
        self.assertIn("\x1b[1;36m==>\x1b[0m \x1b[1mprobe-ok\x1b[0m", r.stderr)
        self.assertIn("\x1b[32m[OK]\x1b[0m probe-ok", r.stderr)
        rc, out = run_on_tty(self.probe_args("probe-ok"))
        self.assertEqual(rc, 0)
        self.assertIn("\x1b[32m[OK]\x1b[0m probe-ok", out)
        rc, out = run_on_tty(self.probe_args("probe-ok"), TERM="dumb")
        self.assertIn("[OK] probe-ok", out)
        self.assertNotIn("\x1b[32m", out)

    def test_child_writes_straight_to_the_terminal(self):
        rc, out = run_on_tty(self.probe_args("probe-tty"))
        self.assertEqual(rc, 0, out)
        self.assertIn("child-on-tty", out)


class TestRecipesStatic(unittest.TestCase):
    def recipes(self):
        out, target = {}, None
        for line in (REPO / "Makefile").read_text().splitlines():
            m = re.match(r"^(test-[a-z-]+):", line)
            if m:
                target = m.group(1)
                out[target] = []
            elif target and line.startswith("\t"):
                out[target].append(line)
            else:
                target = None
        return out

    def test_every_test_recipe_line_goes_through_test_run_without_a_pipe(self):
        recipes = self.recipes()
        self.assertGreaterEqual(len(recipes), 23)
        for target, lines in recipes.items():
            for line in lines:
                with self.subTest(target=target, line=line):
                    self.assertRegex(line, r'^\t@\$\(TEST_RUN\) "' + re.escape(target))
                    self.assertNotRegex(line.split('"', 2)[2], r"(?<!\|)\|(?!\|)", "no pipe/filter")
                    self.assertNotIn("$(MAKE)", line)

    def test_dry_run_shows_the_unchanged_test_commands(self):
        r = run(["-n", "test-capabilities", "test-knowledge-apply", "test-ui-audit-pilot"])
        self.assertEqual(r.returncode, 0, r.stderr)
        for cmd in ("python3 -m unittest discover -s scripts/tests -p 'test_capability_*.py'",
                    "python3 -m unittest discover -s scripts/tests -p 'test_specialist_capability_seam.py'",
                    "python3 -m unittest discover -s scripts/tests -p 'test_knowledge_approve_all.py'",
                    '"test-ui-audit-pilot" sh -c \'cd "$1" && exec npm test\' sh tools/ui-audit-pilot'):
            self.assertIn(cmd, r.stdout)


class UiAuditPilotTarget(unittest.TestCase):
    """Runs the real `make test-ui-audit-pilot` with a fake npm first on PATH."""

    def run_with_fake_npm(self, rc):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "npm.log"
            npm = Path(tmp) / "npm"
            npm.write_text('#!/bin/sh\nprintf "%s\\n%s\\n" "$(pwd -P)" "$*" > "$FAKE_NPM_LOG"\n'
                           'echo fake-npm-output\nexit "$FAKE_NPM_RC"\n')
            npm.chmod(0o755)
            r = run(["test-ui-audit-pilot"], PATH=f"{tmp}:{os.environ['PATH']}",
                    FAKE_NPM_LOG=str(log), FAKE_NPM_RC=str(rc), NO_COLOR="1")
            ran = log.read_text().splitlines() if log.exists() else None
        return r, ran

    def test_npm_test_runs_in_the_pilot_dir_and_succeeds(self):
        r, ran = self.run_with_fake_npm(0)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(ran, [str((REPO / "tools/ui-audit-pilot").resolve()), "test"])
        self.assertIn("fake-npm-output", r.stdout)
        self.assertIn("test-ui-audit-pilot", r.stderr)
        self.assertRegex(r.stderr, r"OK\]? test-ui-audit-pilot")

    def test_npm_failure_exit_propagates(self):
        r, ran = self.run_with_fake_npm(7)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(ran, [str((REPO / "tools/ui-audit-pilot").resolve()), "test"])
        self.assertIn("test-ui-audit-pilot (exit 7)", r.stderr)


if __name__ == "__main__":
    unittest.main()
