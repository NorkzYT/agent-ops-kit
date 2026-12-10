"""Human-output colour of knowledge-learn.py and knowledge-apply.py (scripts/term_style.py rule).

Offline. The real entry points run as subprocesses with stdout/stderr on a
pseudo-terminal or a pipe, against the temp fixtures of test_knowledge_learn
(stub hermes + stub /learn prompt) and test_knowledge_apply (synthetic library,
stub doc2md, stub hermes). Nothing touches ~/.hermes, /mnt/books or a model.

Checked: colour follows the stream written to; stripping the codes gives the
pipe output exactly (padding is applied before paint); only term_style tokens
are used; --status --json is byte-identical with COLOR=1; state, runs.jsonl,
prompts, unit logs, report/checkpoint/approval JSON never carry escapes, and
captured children (prompt builder, hermes into the unit log, doc2md, learn
--status --json) run with COLOR=0 even when the parent is forced to COLOR=1.
COLOR=1 through a pipe paints the same human paths the plain-text tests in
test_knowledge_learn / test_knowledge_approve_all check with COLOR=0.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(__file__))
import test_make_ui as tmu  # noqa: E402  (pty helpers; its tests are not re-collected here)
import test_knowledge_learn as tkl  # noqa: E402  (stubs only; module alias, its tests are not re-collected)
import test_knowledge_apply as tka  # noqa: E402
import test_knowledge_approve_all as tkaa  # noqa: E402  (plan builders only)

LEARN = tkl.SCRIPT
APPLY = tka.APPLY
ESC = "\x1b"
ANSI = re.compile(r"\x1b\[([0-9;]*)m")
ts = tka.load("term_style_kts", tkl.REPO / "scripts" / "term_style.py")
ALLOWED = set(ts.TOKENS.values()) | {"0"}

# Records COLOR seen by every captured child, then behaves like the original stub.
RECORD = 'import os; open(os.environ["COLOR_SEEN"], "a").write("%s=%s\\n" % ({who!r}, os.environ.get("COLOR", "<unset>")))\n'


def strip(text):
    return ANSI.sub("", text)


def codes(text):
    return set(ANSI.findall(text))


def files_text(root: Path):
    return {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}


class Common(unittest.TestCase):
    def assert_painted(self, coloured, plain):
        self.assertIn(ESC, coloured)
        self.assertTrue(codes(coloured) <= ALLOWED, codes(coloured) - ALLOWED)
        self.assertNotIn(ESC, plain)
        self.assertEqual(strip(coloured), plain)

    def assert_no_escape_under(self, root: Path):
        bad = [str(p) for p, b in files_text(root).items() if b"\x1b" in b]
        self.assertEqual(bad, [], "escape bytes written to files")

    def assert_children_quiet(self, seen: Path, expect):
        lines = seen.read_text().splitlines() if seen.exists() else []
        whos = {ln.split("=", 1)[0] for ln in lines}
        self.assertTrue(set(expect) <= whos, (expect, lines))
        self.assertEqual([ln for ln in lines if not ln.endswith("=0")], [], lines)


class LearnColourTest(Common):
    def setUp(self):
        self.t = tkl.Path(tkl.tempfile.mkdtemp(prefix="kts-learn-"))
        t = self.t
        self.home = t / "hermes"
        k = self.home / "profiles" / "alpha" / "knowledge"
        k.mkdir(parents=True)
        (k / "one.md").write_text("# One\nalpha\n")
        (k / "two.txt").write_text("two\n")
        (self.home / "profiles" / "beta" / "knowledge").mkdir(parents=True)
        bindir = t / "bin"
        bindir.mkdir()
        hermes = bindir / "hermes"
        hermes.write_text(tkl.STUB_HERMES.replace("import json, os, re, sys, time\n",
                                                  "import json, os, re, sys, time\n" + RECORD.format(who="hermes"), 1))
        hermes.chmod(0o755)
        agent = t / "hermes-agent" / "agent"
        agent.mkdir(parents=True)
        (agent / "__init__.py").write_text("")
        (agent / "learn_prompt.py").write_text(RECORD.format(who="prompt") + tkl.STUB_LEARN_PROMPT)
        self.seen = t / "color-seen.txt"
        self.env = tmu.BASE_ENV | {
            "HERMES_HOME": str(self.home), "HERMES_BIN": str(hermes),
            "HERMES_AGENT_DIR": str(t / "hermes-agent"), "HERMES_PYTHON": sys.executable,
            "STUB_CALLS": str(t / "calls.jsonl"), "STUB_PIDFILE": str(t / "pid"), "COLOR_SEEN": str(self.seen),
        }

    def tearDown(self):
        tkl.shutil.rmtree(self.t, ignore_errors=True)

    def pipe(self, *args, **env):
        return subprocess.run([sys.executable, str(LEARN), *args], capture_output=True, text=True,
                              env=dict(self.env, **env), stdin=subprocess.DEVNULL, timeout=120)

    def test_status_on_tty_strips_to_the_pipe_output(self):
        plain = self.pipe("--status", "alpha", "beta", "ghost")
        rc, tty = tmu.run_on_tty([sys.executable, str(LEARN), "--status", "alpha", "beta", "ghost"], self.env)
        self.assertEqual((rc, plain.returncode), (0, 0))
        self.assert_painted(tty, plain.stdout)
        # padding before paint: the plain STATUS column is still 13 wide
        self.assertIn("\nalpha" + " " * 22 + "needs-learn" + " " * 7 + "2f/0K ", plain.stdout)
        header, row = (next(ln for ln in strip(tty).splitlines() if ln.startswith(w)) for w in ("PROFILE", "alpha "))
        self.assertEqual(header.index("RAW") + 3, row.index("2f/0K") + 5)  # columns line up on the terminal too
        for off in ({"COLOR": "0"}, {"NO_COLOR": " "}, {"TERM": "dumb"}):
            rc, out = tmu.run_on_tty([sys.executable, str(LEARN), "--status", "alpha", "beta", "ghost"],
                                     dict(self.env, **off))
            self.assertEqual(out, plain.stdout, off)

    def test_forced_colour_status_json_is_byte_identical(self):
        plain = self.pipe("--status", "--json", "alpha", "beta", "ghost")
        forced = self.pipe("--status", "--json", "alpha", "beta", "ghost", COLOR="1")
        self.assertEqual(forced.stdout, plain.stdout)
        self.assertNotIn(ESC, forced.stdout + forced.stderr)
        json.loads(forced.stdout)

    def test_forced_colour_run_keeps_files_and_captured_children_plain(self):
        r = self.pipe("alpha", "--timeout", "60", COLOR="1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(ESC, r.stdout)
        self.assertTrue(codes(r.stdout) <= ALLOWED)
        self.assertIn(ts.paint("learned", ts.TOKENS["ok"], True), r.stdout)
        # copyable log path stays one plain token after the arrow
        log = re.search(r"-> (\S+\.log)\n", strip(r.stdout)).group(1)
        self.assertIn(f"-> {log}\n", r.stdout)
        self.assertTrue(Path(log).is_file())
        state_dir = self.home / "profiles" / "alpha" / "knowledge-learn"
        self.assert_no_escape_under(state_dir)
        json.loads((state_dir / "state.json").read_text())
        for line in (state_dir / "runs.jsonl").read_text().splitlines():
            json.loads(line)
        self.assert_children_quiet(self.seen, ("prompt", "hermes"))

    def test_parallel_jobs_load_the_style_once_complete(self):
        (self.home / "profiles" / "gamma" / "knowledge").mkdir(parents=True)
        (self.home / "profiles" / "gamma" / "knowledge" / "g.md").write_text("g\n")
        for _ in range(5):  # first use of the lazy loader is concurrent in every run
            r = self.pipe("alpha", "beta", "gamma", "--jobs", "3", "--dry-run", COLOR="1")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertNotIn("Traceback", r.stderr)

    def test_pipe_run_is_plain_and_matches_the_stripped_tty_run(self):
        r = self.pipe("alpha", "--dry-run")
        rc, tty = tmu.run_on_tty([sys.executable, str(LEARN), "alpha", "--dry-run"], self.env)
        self.assertEqual((r.returncode, rc), (0, 0))
        self.assert_painted(tty, r.stdout)
        self.assertIn("--query-file", r.stdout)  # the would-run command line stays unpainted
        cmd_line = next(ln for ln in tty.splitlines() if "--query-file" in ln)
        self.assertNotIn(ESC, cmd_line)

    def test_stderr_colour_is_decided_by_stderr(self):
        env = dict(self.env, HERMES_AGENT_DIR=str(self.t / "missing"))
        rc, out, err = tmu.run_stderr_on_tty([sys.executable, str(LEARN), "alpha", "--dry-run"], env)
        plain = self.pipe("alpha", "--dry-run", HERMES_AGENT_DIR=str(self.t / "missing"))
        self.assertEqual(rc, plain.returncode)
        self.assertNotIn(b"\x1b", out)
        self.assertEqual(out.decode(), plain.stdout)
        self.assert_painted(err, plain.stderr)
        self.assertIn("cannot build the /learn prompt", plain.stderr)


    def test_forced_colour_end_to_end_table_pads_then_paints(self):
        # forced-colour twin of test_knowledge_learn.test_cli_end_to_end_all
        r = self.pipe("alpha", "beta", "--timeout", "60", "--jobs", "2", COLOR="1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(ESC, r.stdout)
        self.assertTrue(codes(r.stdout + r.stderr) <= ALLOWED, codes(r.stdout + r.stderr) - ALLOWED)
        self.assertIn(ts.paint("ready".ljust(13), ts.TOKENS["ok"], True), r.stdout)
        self.assertIn(ts.paint("no-knowledge".ljust(13), ts.TOKENS["warn"], True), r.stdout)
        plain = strip(r.stdout)
        self.assertRegex(plain, r"alpha\s+ready")
        self.assertRegex(plain, r"beta\s+no-knowledge")
        header, row = (next(ln for ln in plain.splitlines() if ln.startswith(w)) for w in ("PROFILE", "alpha "))
        self.assertEqual(header.index("RAW") + 3, row.index("2f/0K") + 5)
        self.assert_no_escape_under(self.home / "profiles")
        self.assert_children_quiet(self.seen, ("prompt", "hermes"))
        status = self.pipe("--status", "--json", "alpha", "beta", COLOR="1")
        self.assertNotIn(ESC, status.stdout + status.stderr)
        self.assertEqual([x["status"] for x in json.loads(status.stdout)], ["ready", "no-knowledge"])

    def test_forced_colour_dry_run_strips_to_the_plain_output(self):
        # forced-colour twin of test_knowledge_learn.test_dry_run_writes_and_runs_nothing
        plain = self.pipe("alpha", "--dry-run", COLOR="0")
        forced = self.pipe("alpha", "--dry-run", COLOR="1")
        self.assertEqual((plain.returncode, forced.returncode), (0, 0), forced.stdout + forced.stderr)
        self.assert_painted(forced.stdout, plain.stdout)
        self.assertIn("would learn two.txt", plain.stdout)
        self.assertIn(ts.paint("would learn", ts.TOKENS["step"], True) + " two.txt", forced.stdout)
        self.assertIn("/learn prompt " + ts.paint("builds", ts.TOKENS["ok"], True), forced.stdout)
        cmds = [ln for ln in forced.stdout.splitlines() if "--query-file" in ln]
        self.assertEqual(len(cmds), 2)
        self.assertEqual([ln for ln in cmds if ESC in ln], [])  # copyable command lines stay plain
        self.assertFalse((self.home / "profiles" / "alpha" / "knowledge-learn").exists())
        self.assert_children_quiet(self.seen, ("prompt",))
        self.assertNotIn("hermes=", self.seen.read_text())


class ApplyColourTest(tka.ApplyFixture, Common):
    def setUp(self):
        super().setUp()
        self.env = {k: v for k, v in self.env.items() if k not in ("COLOR", "NO_COLOR")}
        self.env["TERM"] = "xterm"
        self.seen = self.tmp / "color-seen.txt"
        self.env["COLOR_SEEN"] = str(self.seen)
        doc2md = self.tmp / "doc2md.py"
        doc2md.write_text(RECORD.format(who="doc2md") + doc2md.read_text())
        self.hermes.write_text(tka.STUB_HERMES.replace("import json, os, re, sys\n",
                                                       "import json, os, re, sys\n" + RECORD.format(who="hermes"), 1))

    def argv(self, plan, *args):
        return [sys.executable, str(APPLY), "--plan", str(plan), *args]

    def test_dry_run_on_tty_strips_to_the_pipe_output(self):
        plan = self.plan([self.item("edu/Strategy Book"),
                          self.item("edu/Cloud Security", decision="review", profile="beta", status="needs-review")])
        plain = self.run_apply(plan, "--dry-run")
        rc, tty = tmu.run_on_tty(self.argv(plan, "--dry-run"), self.env)
        self.assertEqual((rc, plain.returncode), (0, 0), plain.stdout + plain.stderr)
        self.assert_painted(tty, plain.stdout)
        self.assertIn(ts.paint("pending review", ts.TOKENS["warn"], True), tty)
        # the next command stays a plain copyable tail
        nxt = next(ln for ln in tty.splitlines() if "Next:" in ln)
        self.assertNotIn(ESC, nxt.split("Next:" + ts.RESET, 1)[1])
        rc, off = tmu.run_on_tty(self.argv(plan, "--dry-run"), dict(self.env, NO_COLOR="1"))
        self.assertEqual(off, plain.stdout)
        self.assert_nothing_written()

    def test_forced_colour_apply_keeps_reports_and_captured_children_plain(self):
        plan = self.plan([self.item("edu/Strategy Book"),
                          self.item("edu/Amazon Selling Guide", profile="beta")])
        p = self.run_apply(plan, "--approve", COLOR="1")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn(ts.paint("complete", ts.TOKENS["ok"], True), p.stdout)
        self.assertTrue(codes(p.stdout) <= ALLOWED)
        report = Path(re.search(r"report: (\S+report\.json)\n", strip(p.stdout)).group(1))
        self.assertIn(f"report: {report}\n", p.stdout)  # path stays a plain token
        for root in (self.canon, self.kroot, self.seeds, self.home / "profiles" / "alpha" / "knowledge-learn"):
            self.assert_no_escape_under(root)
        rep = json.loads(report.read_text())
        self.assertEqual(rep["outcome"], "complete")
        self.assertTrue(all(row["status"] for row in rep["learn"]["status"]))
        self.assert_children_quiet(self.seen, ("doc2md", "hermes"))

    def test_forced_colour_approve_all_preview_strips_to_the_plain_output(self):
        # forced-colour twin of test_knowledge_approve_all.test_approve_all_preview_shows_what_changes_and_writes_nothing
        plan = tkaa.PlanStatesTest.unedited_plan(self, tkaa.complete_spec())
        plain = self.run_apply(plan, "--dry-run", "--approve-all", COLOR="0")
        forced = self.run_apply(plan, "--dry-run", "--approve-all", COLOR="1")
        self.assertEqual((plain.returncode, forced.returncode), (0, 0), forced.stdout + forced.stderr)
        self.assert_painted(forced.stdout, plain.stdout)
        self.assertEqual(forced.stderr, plain.stderr)
        self.assertNotIn(ESC, forced.stderr)
        self.assertIn("create profile cloud-security", plain.stdout)
        self.assertIn(ts.paint("create profile", ts.TOKENS["ok"], True) + " cloud-security", forced.stdout)
        self.assertIn(ts.paint("pending error", ts.TOKENS["fail"], True), forced.stdout)
        nxt = next(ln for ln in forced.stdout.splitlines() if "Next:" in ln)
        tail = nxt.split("Next:" + ts.RESET, 1)[1]
        self.assertNotIn(ESC, tail)
        self.assertRegex(tail, r"^ make knowledge-apply PLAN='\S+' APPROVE=1 APPROVE_ALL=[0-9a-f]{16} SKIP_ERRORS=1 ")
        self.assert_nothing_written()
        self.assertFalse((self.seeds / "cloud-security").exists())
        if self.seen.exists():
            self.assert_children_quiet(self.seen, ())

    def test_forced_colour_failed_step_keeps_resume_command_and_report_paths_plain(self):
        plan = self.plan([self.item("edu/Strategy Book")])
        p = self.run_apply(plan, "--approve", STUB_MODE="fail", COLOR="1")
        self.assertEqual(p.returncode, 3, p.stdout + p.stderr)
        self.assertTrue(codes(p.stdout) <= ALLOWED and codes(p.stderr) <= ALLOWED)
        self.assertIn("step learn failed", strip(p.stderr))
        res = next(ln for ln in p.stdout.splitlines() if "Resume:" in ln)
        self.assertTrue(res.startswith(ts.paint("Resume:", ts.TOKENS["warn"], True) + " "), res)
        tail = res.split("Resume:" + ts.RESET, 1)[1]
        self.assertNotIn(ESC, tail)
        self.assertRegex(tail, r"^ make knowledge-apply PLAN=\S+ APPROVE=1   \(same plan")
        ck = re.search(r"^checkpoint: (\S+checkpoint\.json)$", p.stdout, re.M)
        rp = re.search(r"^report: (\S+report\.json)$", p.stdout, re.M)
        self.assertTrue(ck and rp, p.stdout)  # whole lines plain: copyable paths
        rep = json.loads(Path(rp.group(1)).read_text())
        self.assertEqual((rep["outcome"], rep["failed_step"]), ("failed", "learn"))
        self.assertEqual(json.loads(Path(ck.group(1)).read_text())["failed_step"], "learn")
        self.assert_no_escape_under(self.canon)
        self.assert_children_quiet(self.seen, ("hermes",))

    def test_refusal_paints_stderr_only_on_its_terminal(self):
        plan = self.plan([self.item("edu/Strategy Book")])
        plain = self.run_apply(plan)
        rc, out, err = tmu.run_stderr_on_tty(self.argv(plan), self.env)
        self.assertEqual((rc, plain.returncode), (1, 1))
        self.assertEqual(out.decode(), plain.stdout)
        self.assertNotIn(b"\x1b", out)
        self.assert_painted(err, plain.stderr)
        self.assertIn("approval is required", plain.stderr)
        self.assert_nothing_written()


class ApplyStyleLoaderTest(unittest.TestCase):
    """knowledge-apply's lazy term_style loader never publishes an unexecuted module (offline, in-process)."""

    def setUp(self):
        self.ka = tka.load("knowledge_apply_loader_test", APPLY)
        self.root = Path(tempfile.mkdtemp(prefix="ka-style-"))
        self.addCleanup(shutil.rmtree, self.root, True)  # this test's own mkdtemp, nothing else
        (self.root / "scripts").mkdir()
        saved = sys.modules.pop("term_style", None)
        self.addCleanup(lambda: sys.modules.pop("term_style", None) if saved is None
                        else sys.modules.__setitem__("term_style", saved))
        self.ka.ROOT = self.root

    def fixture(self, body):
        (self.root / "scripts" / "term_style.py").write_text(body)

    def test_failed_load_leaves_no_partial_module(self):
        self.fixture('import sys\nSEEN = "term_style" in sys.modules\nraise RuntimeError("boom")\n')
        with self.assertRaisesRegex(RuntimeError, "boom"):
            self.ka._term_style()
        self.assertNotIn("term_style", sys.modules)

    def test_module_is_published_only_after_it_executed(self):
        self.fixture('import sys\nSEEN = "term_style" in sys.modules\nclass Style:\n    def __init__(self, s): self.s = s\n')
        mod = self.ka._term_style()
        self.assertFalse(mod.SEEN, "registered before execution")
        self.assertIs(sys.modules["term_style"], mod)
        self.assertIs(self.ka._term_style(), mod)
        self.assertIs(self.ka.style(sys.stderr).s, sys.stderr)

    def test_an_already_published_module_is_reused(self):
        self.fixture('raise AssertionError("must not be executed")\n')
        sys.modules["term_style"] = ts
        self.assertIs(self.ka._term_style(), ts)


if __name__ == "__main__":
    unittest.main()
