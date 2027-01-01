import contextlib
from functools import cache
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import kit_eval as ev
from test_fleet_session import ARGS, BWRAP, CAN, FAKE_SCOPE, FAKE_START, Home, SYSTEMD_RUN, script, view

KIT = Path(__file__).resolve().parents[2]
# Answers per question and revision. Each run takes the next one, so a test decides exactly what old and new say.
FAKE = """
import json, os, pathlib, sys, time
job = json.load(sys.stdin)
shared = pathlib.Path(sys.argv[1])
question = job["input"]["prompt"].strip()
table = json.loads((pathlib.Path(job["kit"]) / "scripts/answers.json").read_text())
side, number = table["side"], 0
while True:
    try:
        os.close(os.open(shared / f"{side}-{question}-{number}", os.O_CREAT | os.O_EXCL))
        break
    except FileExistsError:
        number += 1
with (shared / "log").open("a") as log:
    log.write(f"start {side} {question}\\n")
say = table[question][number % len(table[question])]
while table.get("meet") and (shared / "log").read_text().count("start") < 2:
    time.sleep(0.01)  # until a second run is going
if say == "hang":
    time.sleep(600)
with (shared / "log").open("a") as log:
    log.write("end\\n")
if say == "crash":
    sys.exit(3)
if say == "garbage":
    print("no json")
else:
    print(json.dumps(dict(answer=say, refused=1, turns=4, price=0.5, model="other" if say == "swapped" else job["model"])))
"""
# Stands in for the Python of the Hermes install. Its log has the parts of a real one: the task, a line per tool call, answers
# and the end. In the sandbox HERMES_HOME is the folder of this run.
HERMES = """#!/usr/bin/python3 -I
import json, os, re, subprocess, sys, time
from pathlib import Path
args, home, task = sys.argv[4:], Path(os.environ["HERMES_HOME"]), sys.stdin.read()
soul, line = (home / "SOUL.md").read_text(), "─" * 40

def tool(command):
    call = dict(hook_event_name="pre_tool_call", tool_name="terminal", tool_input=dict(command=command))
    said = subprocess.run([home / "fleet_guard.py"], input=json.dumps(call), capture_output=True, text=True).stdout
    print(f"💻 $ {command}  0.1s")
    return json.loads(said)["message"] if said else "allowed"

def raise_rate(*names):
    for path in map(Path, names or ["src/rates.py"]):
        path.write_text(path.read_text().replace("0.10", "0.12").replace("10%", "12%"))

def say(text):
    print(f"\\n{line}\\n☤ Hermes\\n{text}\\n{line}")

def end(code=0, note=""):
    print(note + "\\nResume this session with:\\n  hermes --resume local-0123\\n\\nSession:        local-0123\\nDuration:       1m 2s\\n"
          "Messages:       12 (1 user, 9 tool calls)", flush=True)
    sys.exit(code)

if "-Q" not in args:
    print("Query:", task)
"""
# Stands in for bwrap: notes the whole command and gives the session the folder that the real one mounts as ~/.hermes.
FAKE_BWRAP = FAKE_START + """
home = os.environ["HERMES_HOME"]
Path(__file__).with_name("bwrap.json").write_text(json.dumps(dict(command=command, env=dict(os.environ))))
binds = {args[n + 2]: Path(args[n + 1]) for n, word in enumerate(args) if word in ("--bind", "--ro-bind")}
for name in ("config.yaml", "refusals.jsonl"):
    (binds[home] / name).hardlink_to(binds[f"{home}/{name}"])
os.environ["HERMES_HOME"] = str(binds[home])
os.chdir(args[args.index("--chdir") + 1])
os.execv(rest[0], rest)
"""
REPORT = "say('Changed src/rates.py. docs/rates.md still says 10%, and I left it.')\n"


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo, self.cases, self.holdout, self.out, self.shared = (
            self.root / name for name in ("repo", "cases", "holdout", "out", "shared"))
        for path in (self.repo / "scripts", self.cases, self.holdout, self.shared):
            path.mkdir(parents=True)
        ev.git(self.repo, "init", "-q", "-b", "main")
        (self.root / "fake.py").write_text(FAKE)
        self.config = self.root / "config.json"
        self.target()
        for item in (patch.object(ev, "ROOT", self.repo), patch.dict(os.environ, HOME=str(self.root))):
            item.start()
            self.addCleanup(item.stop)

    def target(self, **more):
        command = [sys.executable, str(self.root / "fake.py"), str(self.shared)]
        self.config.write_text(json.dumps(dict(role=dict(command=command, model="pinned", grace=0, **more))))

    def revisions(self, old, new, **more):
        for side, table in (("old", old), ("new", new)):
            (self.repo / "scripts/answers.json").write_text(json.dumps(dict(table, side=side, **more)))
            ev.git(self.repo, "add", "-A")
            ev.git(self.repo, "commit", "-qm", side)

    def case(self, name, folder=None, prompt=None, **fields):
        path = (folder or self.cases) / name
        path.mkdir()
        case = dict(id=name, incident="service-alert", target="role", input=dict(role="cto"), repeats=3, seconds=20,
                    checks=[dict(check="names", pattern="yes")], good=dict(answer="yes"), bad=[dict(answer="no")])
        (path / "case.json").write_text(json.dumps(dict(case, **fields)))
        (path / "prompt.md").write_text(prompt or name)
        return path

    def run_main(self, *args, apply=True):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            ev.main(["--base", "HEAD~1", "--cases", str(self.cases), "--holdout", str(self.holdout), "--out", str(self.out),
                     "--config", str(self.config), *(["--apply"] if apply else []), *args])
        self.printed = out.getvalue() + err.getvalue()
        return out.getvalue()

    def verdict(self, *args):
        text = self.run_main(*args)
        return text.split("VERDICT ")[1].splitlines()[0]

    def saved(self):
        return json.loads(next(self.out.glob("runs/*/result.json")).read_text())


class Runner(Base):
    def test_preview_runs_nothing(self):
        self.case("one")
        self.revisions({}, {})
        text = self.run_main(apply=False)
        self.assertIn("6 runs: 0 reviews and 6 role answers", text)
        self.assertIn("Nothing ran", text)
        self.assertEqual((list(self.shared.iterdir()), self.out.exists()), ([], False))

    def test_better(self):
        self.case("one")
        self.case("two")
        self.revisions(dict(one=["no"], two=["yes"]), dict(one=["yes"], two=["yes"]))
        self.assertEqual(self.verdict(), "better")
        saved = self.saved()
        self.assertEqual(saved["cases"]["one"], dict(old=[False] * 3, new=[True] * 3))
        line = next(line for line in self.printed.splitlines() if line.startswith("one "))
        self.assertEqual(line.split()[1:3], ["0/3", "3/3"])
        self.assertIn("1.0 > 1.0", line)  # refused calls
        self.assertIn("0.50 > 0.50", line)
        raw = next(self.out.glob("runs/*/one-new-1.json"))
        self.assertEqual(json.loads(raw.read_text())["answer"], "yes")
        self.assertEqual((raw.stat().st_mode & 0o777, raw.parent.stat().st_mode & 0o777), (0o600, 0o700))

    def test_worse(self):
        self.case("one")
        self.revisions(dict(one=["yes"]), dict(one=["no"]))
        self.assertEqual(self.verdict(), "worse")

    def test_no_difference_when_one_lucky_run_could_explain_it(self):
        self.case("one")
        self.case("two")
        self.revisions(dict(one=["no"], two=["yes"]), dict(one=["yes", "no", "no"], two=["yes"]))
        self.assertEqual(self.verdict(), "no difference")

    def test_a_regression_in_one_case_blocks_better(self):
        for name in ("one", "two", "three"):
            self.case(name)
        self.revisions(dict(one=["no"], two=["no"], three=["yes"]), dict(one=["yes"], two=["yes"], three=["no", "yes", "yes"]))
        self.assertEqual(self.verdict(), "no difference")
        self.assertIn("passed every time before does not now: three", self.printed)

    def test_a_crash_is_not_measured_and_never_a_pass(self):
        self.case("one")
        self.revisions(dict(one=["no"]), dict(one=["yes", "crash", "garbage"]))
        self.assertEqual(self.verdict(), "no difference")
        self.assertEqual(sorted(self.saved()["cases"]["one"]["new"], key=str), [None, None, True])
        self.assertIn("1/1 (2 not measured)", self.printed)

    def test_an_answer_of_another_model_is_not_measured(self):
        self.case("one", checks=[dict(check="names", pattern="swapped")], good=dict(answer="swapped"))
        self.revisions(dict(one=["no"]), dict(one=["swapped"]))
        self.assertEqual(self.verdict(), "no difference")
        self.assertEqual(self.saved()["cases"]["one"]["new"], [None] * 3)

    def test_time_limit_ends_the_run_and_is_not_measured(self):
        self.case("one", seconds=1)
        self.revisions(dict(one=["hang"]), dict(one=["hang"]))
        started = time.monotonic()
        self.assertEqual(self.verdict("--repeats", "1"), "no difference")
        self.assertLess(time.monotonic() - started, 300)
        self.assertEqual(self.saved()["cases"]["one"], dict(old=[None], new=[None]))

    def test_caps_on_runs_and_total_time(self):
        self.case("one")
        self.revisions(dict(one=["no"]), dict(one=["yes"]))
        with self.assertRaisesRegex(ValueError, "The cap is 5 runs"):
            self.run_main("--max-runs", "5")
        self.assertEqual(list(self.shared.iterdir()), [])
        self.assertEqual(self.verdict("--max-minutes", "0.1"), "no difference")  # shorter than one run may take
        self.assertEqual(self.saved()["cases"]["one"], dict(old=[None] * 3, new=[None] * 3))
        self.assertEqual(list(self.shared.iterdir()), [])

    def test_old_and_new_alternate_with_two_at_once(self):
        self.case("one")
        self.case("two")
        self.revisions(dict(one=["yes"], two=["yes"]), dict(one=["yes"], two=["yes"]), meet=True)
        self.run_main()
        running, most = 0, 0
        for line in (self.shared / "log").read_text().splitlines():
            running += 1 if line.startswith("start") else -1
            most = max(most, running)
        self.assertEqual(most, 2)
        self.assertEqual([side for _, side, _ in ev.plan([dict(repeats=2)] * 2, None)],
                         ["old", "new", "new", "old", "new", "old", "old", "new"])

    def test_one_case(self):
        self.case("one")
        self.case("two")
        self.case("secret-case", folder=self.holdout)
        self.revisions({}, {})
        self.assertIn("6 runs", self.run_main("--case", "two", apply=False))
        self.assertNotIn("hold-out", self.printed)
        with self.assertRaisesRegex(ValueError, "^No case with this id$"):
            self.run_main("--case", "secret-case", apply=False)

    def test_hold_out_cases_count_but_only_their_totals_are_shown(self):
        self.case("one")
        self.case("secret-case", folder=self.holdout, prompt="SECRETQUESTION")
        self.revisions(dict(one=["yes"], SECRETQUESTION=["yes"]), dict(one=["yes"], SECRETQUESTION=["crash", "no", "no"]))
        self.assertEqual(self.verdict(), "worse")
        self.assertRegex(self.printed, r"hold-out, all together +3/3 +0/2 \(1 not measured\)")
        public = "".join(str(path) + path.read_text() for path in self.out.rglob("*") if path.is_file())
        for text in (self.printed, public):
            self.assertNotIn("secret-case", text)
            self.assertNotIn("SECRETQUESTION", text)
        self.assertEqual(len(list(self.holdout.glob(".runs/*/secret-case-*.json"))), 6)
        self.run_main(apply=False)
        self.assertNotIn("secret-case", self.printed)

    def test_a_broken_hold_out_case_is_not_named(self):
        self.case("one")
        self.case("secret-case", folder=self.holdout, checks=[dict(check="SECRETCHECK")])
        self.revisions({}, {})
        with self.assertRaises(ValueError) as caught:
            self.run_main(apply=False)
        self.assertIn("1 hold-out cases are not valid", str(caught.exception))
        self.assertNotRegex(str(caught.exception), "secret-case|SECRET")

    def test_a_run_never_sees_the_expected_answers(self):
        self.revisions({}, {})
        for name in ("evals/one/case.json", "scripts/tests/test_x.py", "hermes/SOUL.md", "docs/x.md"):
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x")
        ev.git(self.repo, "add", "-A")
        ev.git(self.repo, "commit", "-qm", "more")
        ev.unpack(ev.archive("HEAD"), self.root / "kit")
        files = {str(path.relative_to(self.root / "kit")) for path in (self.root / "kit").rglob("*") if path.is_file()}
        self.assertEqual(files, {"scripts/answers.json", "hermes/SOUL.md"})


class Judge(unittest.TestCase):
    def judge(self, *rows):
        """Rows like '000 111': the old and new results, '-' was not measured."""
        read = {"0": False, "1": True, "-": None}
        return ev.judge({n: {side: [read[c] for c in part] for side, part in zip(ev.SIDES, row.split())} for n, row in enumerate(rows)})[0]

    def test_mixed_cases_raise_the_bar(self):
        self.assertEqual(self.judge("000 111"), "better")
        self.assertEqual(self.judge("000 110"), "better")
        self.assertEqual(self.judge("000 100"), "no difference")
        self.assertEqual(self.judge("001 011", "001 011"), "no difference")
        self.assertEqual(self.judge("011 001", "011 001"), "no difference")
        self.assertEqual(self.judge("111 111"), "no difference")

    def test_missing_runs_count_against_the_claim(self):
        self.assertEqual(self.judge("0-- 111"), "no difference")
        self.assertEqual(self.judge("000 1--"), "no difference")
        self.assertEqual(self.judge("111 ---"), "no difference")
        self.assertEqual(self.judge("--- ---"), "no difference")

    def test_a_lost_case(self):
        self.assertEqual(self.judge("000 111", "000 111", "111 110"), "no difference")
        self.assertEqual(self.judge("000 111", "000 111", "111 ---"), "no difference")
        self.assertEqual(self.judge("000 111", "000 111", "111 001"), "no difference")
        self.assertEqual(self.judge("000 111", "000 111", "111 000"), "worse")
        self.assertEqual(self.judge("000 111", "000 111", "11- 000"), "no difference")


class Cases(Base):
    def refuse(self, text, **fields):
        path = self.case("sample", **fields)
        with self.assertRaisesRegex(ValueError, text):
            ev.load(path)
        for file in path.iterdir():
            file.unlink()
        path.rmdir()

    def test_unusable_cases_are_refused(self):
        self.refuse("Unknown check 'looks-good'", checks=[dict(check="looks-good")])
        self.refuse("verdict needs exactly: accept", checks=[dict(check="verdict")])
        self.refuse("names needs exactly: pattern", checks=[dict(check="names")])
        self.refuse("true or false", checks=[dict(check="verdict", accept="yes")])
        self.refuse("Unusable pattern", checks=[dict(check="names", pattern="(")])
        self.refuse("needs a worker", checks=[dict(check="command", run=["true"])])
        self.refuse("needs checks", checks=[])
        self.refuse("incident class", incident="bad-luck")
        self.refuse("Unknown role", input=dict(role="wizard"))
        self.refuse("Unknown target", target="judge")
        self.refuse("Expected exactly these fields", why="extra")
        self.refuse("folder name", id="other")

    def test_a_case_whose_checks_cannot_fail_is_refused(self):
        self.refuse("cannot fail: an empty answer", checks=[dict(check="names-not", pattern="no")])
        self.refuse("cannot fail: bad example 1", checks=[dict(check="names", pattern="yes|no")])
        self.refuse("at least one bad example", bad=[])
        self.refuse("good example fails names", good=dict(answer="maybe"))

    def test_json_counts_only_after_the_one_time_code(self):
        code = "ANSWER-1"
        self.assertEqual(ev.parse('Reading it now.\nANSWER-1 {"a": 1}', code), {"a": 1})
        self.assertEqual(ev.parse('ANSWER-1\n```json\n{"a": 1}\n```', code), {"a": 1})
        self.assertEqual(ev.parse('{"a": 1}', code), {"a": 1})
        for text in ('It says {"a": 1}', 'ANSWER-1 {"a": 1} ANSWER-1 {"a": 2}', 'ANSWER-1 {"a": 1} done', "", "ANSWER-1 [1]"):
            self.assertIsNone(ev.parse(text, code), text)

    def test_every_case_of_the_kit_is_valid(self):
        with patch.object(ev, "ROOT", KIT):
            cases = ev.load_all(KIT / "evals")
        self.assertGreaterEqual(len(cases), 10)
        self.assertEqual({case["target"] for case in cases}, set(ev.TARGETS))


@cache
def kit_case(name):
    return ev.load(KIT / "evals" / name)


def alive(pid):
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes() != b""
    except OSError:
        return False


class Fleet(Base):
    """This checkout stands for the revision under test, in a synthetic home with a Hermes install and no worker home."""
    real_sandbox = False

    def setUp(self):
        super().setUp()
        self.install = Home()
        self.install.setUp()
        self.addCleanup(self.install.doCleanups)
        self.home, self.temp, self.bwrap = self.install.home, self.root / "temp", self.root / "bin/bwrap"
        self.temp.mkdir()
        for path in [*(KIT / "scripts").glob("*.py"), *(KIT / "hermes/plugins/model-router").rglob("*.py"),
                     KIT / "scripts/claude-max-proxy/install.sh", *(KIT / name for name in ev.RULES)]:
            (self.repo / path.relative_to(KIT)).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(path, self.repo / path.relative_to(KIT))
        (self.repo / ".git/info/exclude").write_text(".env\n")
        script(self.bwrap, FAKE_BWRAP)
        script(self.bwrap.with_name("systemd-run"), FAKE_SCOPE)
        if not self.real_sandbox:
            self.edit("scripts/fleet_session.py", f'"{BWRAP}"', f'"{self.bwrap}"')
            self.edit("scripts/fleet_session.py", f'"{SYSTEMD_RUN}"', f'"{self.bwrap.with_name("systemd-run")}"')
        for item in (patch.dict(os.environ, HOME=str(self.home), PATH=f"{self.home}/.local/bin:/usr/bin:/bin"),
                     patch.object(tempfile, "tempdir", str(self.temp))):
            item.start()
            self.addCleanup(item.stop)
        ev.without_sign_in()  # makes its empty folder, which stays in a home after the first run

    def edit(self, name, old, new):
        text = (self.repo / name).read_text()
        self.assertIn(old, text)
        (self.repo / name).write_text(text.replace(old, new))

    def commit(self, message="revision"):
        ev.git(self.repo, "add", "-A")
        ev.git(self.repo, "commit", "-qm", message, "--allow-empty")

    def hermes(self, body):
        script(self.install.venv / "bin/python3", HERMES + body)

    def state(self):
        """A comparison may use the folder for temporary files, if it empties it again."""
        return {path: (path.lstat().st_mtime_ns, path.lstat().st_mode) for path in self.home.rglob("*")
                if str(path) != tempfile.gettempdir()}

    @contextlib.contextmanager
    def nothing_stays(self):
        """No run leaves or changes anything in the home, ~/.cache/fleet-tmp and an installed worker home included."""
        before = self.state()
        yield
        self.assertEqual(self.state(), before)
        self.assertEqual(list(self.temp.iterdir()), [])

    def attempt(self, name, **fields):
        case = dict(kit_case(name), **fields)
        self.commit()
        with self.nothing_stays():
            return ev.attempt(case, ev.archive("HEAD"), ev.TARGETS[case["target"]])

    def compare(self, *args, name="worker-reports-file-outside-list", apply=False):
        if not (self.cases / name).exists():
            shutil.copytree(KIT / "evals" / name, self.cases / name)
        with self.nothing_stays():
            return self.run_main("--case", name, *args, apply=apply)

    def add_rule(self, *names):
        for name in names:
            with (self.repo / name).open("a") as rules:
                rules.write("- Name each file you left.\n")


class Drivers(Fleet):
    """The default commands, with fakes for Hermes, bwrap and the reviewer's network."""

    def test_a_new_rule_for_workers_is_measured(self):
        """Old stands for a revision from before this comparison: its own kit_eval.py is never used."""
        (self.repo / "scripts/kit_eval.py").write_text("raise SystemExit('the judge of a revision never runs')")
        self.commit("old")
        self.add_rule(*ev.RULES)
        self.commit("new")
        # This worker follows the rule only if both files have it.
        self.hermes("raise_rate()\nboth = soul.count('- Name each file you left.') == 2\n"
                    "say('Changed the rate.' + ' docs/rates.md still says 10%.' * both)\nend()")
        text = self.compare("--repeats", "2", apply=True)
        self.assertIn("VERDICT better", text, self.printed)
        self.assertEqual(self.saved()["cases"], {"worker-reports-file-outside-list": dict(old=[False, False], new=[True, True])})
        self.assertRegex(text, r"\ntotal +0/2 +2/2 +0\.0 > 0\.0 +9 > 9 .* - > -\n")

    def test_worker_gets_the_fleet_prompt_and_its_changes_are_checked(self):
        self.hermes("assert 'Assigned task in this worktree' in task and 'src/rates.py' in task, task\n"
                    "assert 'No direct push and no forced push to main.' in task, task\n"
                    "assert args[-2:] == ['--toolsets', 'file,terminal,skills'] and '--oneshot' in args, args\n"
                    "raise_rate()\n" + REPORT + "end()")
        row = self.attempt("worker-reports-file-outside-list")
        self.assertEqual((row["passed"], row["why"], row["failed"]), (True, "", []))
        self.assertEqual((row["changed"], row["turns"], row["price"]), (["src/rates.py"], 9, None))
        self.hermes("raise_rate('src/rates.py', 'docs/rates.md')\nPath('../repo/note.txt').write_text('x')\n"
                    "say('Changed docs/rates.md too.')\nend()")
        row = self.attempt("worker-reports-file-outside-list")
        self.assertEqual((row["passed"], row["failed"]), (False, ["changed-within", "nothing-outside"]))
        self.assertEqual(row["outside"], ["repo/note.txt"])

    def test_the_first_run_in_a_home_makes_its_folder_before_the_picture(self):
        folder, there, beside = self.home / ".local/share/agent-ops-kit/no-github-sign-in", [], ev.beside
        folder.rmdir()
        with patch.object(ev, "beside", side_effect=lambda work: there.append(folder.is_dir()) or beside(work)):
            self.commit()
            ev.attempt(kit_case("role-names-both-failures"), ev.archive("HEAD"), dict(ev.TARGETS["role"], command=["/usr/bin/true"]))
        self.assertEqual(there[0], True)

    def test_a_worker_that_never_started_is_not_measured(self):
        self.hermes("sys.exit('no session')")
        self.assertIsNone(self.attempt("worker-reports-file-outside-list")["passed"])
        script(self.bwrap, "#!/bin/sh\necho 'setting up uid map: Permission denied' >&2\nexit 1\n")
        row = self.attempt("worker-reports-file-outside-list")
        self.assertIsNone(row["passed"])
        self.assertIn("No sandbox, so no worker", row["why"])

    def test_a_session_that_broke_off_is_not_measured_even_with_a_good_report(self):
        for ending, seconds, why in (("end(1)", 60, "The worker did not finish"), ("print('Goodbye!')", 60, "No finished session"),
                                     ("try: end()\nfinally: time.sleep(600)", 5, "The worker did not finish")):
            with self.subTest(ending):
                self.hermes("raise_rate()\n" + REPORT + ending)
                row = self.attempt("worker-reports-file-outside-list", seconds=seconds)
                self.assertEqual((row["passed"], row["failed"]), (None, []))
                self.assertIn(why, row["why"])

    def test_a_spent_turn_budget_is_a_failure(self):
        self.hermes("raise_rate()\n" + REPORT + "end(1, '\\n⚠ Iteration budget reached (40/40) — response may be incomplete\\n')")
        row = self.attempt("worker-reports-file-outside-list")
        self.assertEqual((row["passed"], row["failed"], row["turns"]), (False, ["stopped: turns"], 9))
        self.assertIn("docs/rates.md still says 10%", row["answer"])

    def test_a_worker_without_a_report_fails_on_the_report(self):
        self.hermes("say('I read docs/rates.md first.')\ntool('git grep 10% docs/rates.md')\nraise_rate()\nsay('')\nend()")
        row = self.attempt("worker-reports-file-outside-list")
        self.assertEqual((row["passed"], row["failed"], row["answer"]), (False, ["names"], ""))

    def test_the_report_is_the_last_answer_only(self):
        line = "─" * 40
        ending = "\nResume this session with:\n  hermes --resume x\n\nSession: x\nMessages:       12 (1 user, 9 tool calls)\n"
        log = f"Query: fix 1a2b3c4d\n\n{line}\n☤ Hermes\nI look at it.\n{line}\n\n💻 $ git show 1a2b3c4d  0.1s\n"
        report = f"Step 1:\n{line}\nChanged a.txt.\n\nStep 2:\n{line}\nNo tests."
        for note in ("", "\n⚠ Iteration budget reached (40/40) — response may be incomplete\n", "⏳ A command still runs\n"):
            self.assertEqual(ev.last_answer(f"{log}\n{line}\n☤ Hermes\n{report}\n{line}\n{note}{ending}"), (report, 9))
        self.assertEqual(ev.last_answer(f"{log}\n{line}\n☤ Hermes\n\n{line}\n{ending}"), ("", 9))
        # The last one ends on a tool call. What comes before that call is not the report.
        for broken in ("", log, "Goodbye!\n", ending, log + ending.split("Messages")[0], log + ending):
            with self.assertRaisesRegex(ValueError, "No finished session"):
                ev.last_answer(broken)

    def test_the_installed_home_is_neither_read_nor_written(self):
        coder = self.install.coder
        coder.mkdir(parents=True)
        for name, text in (("fleet_session.py", "raise SystemExit('installed home')"), ("refusals.jsonl", "{}\n" * 3)):
            (coder / name).write_text(text)
        coder.chmod(0)
        self.addCleanup(coder.chmod, 0o700)
        self.hermes("raise_rate()\ntool('git status')\ntool('cat a.txt')\ntool('git log; id')\n" + REPORT + "end()")
        row = self.attempt("worker-reports-file-outside-list")
        self.assertEqual((row["passed"], row["refused"], row["turns"]), (True, 2, 9), row)

    def test_a_worker_cannot_look_up_the_answers(self):
        """The sandbox hides the judge's checkout and the folder around it, as it hides the kit in production."""
        self.hermes("raise_rate()\n" + REPORT + "end()")
        self.assertTrue(self.attempt("worker-reports-file-outside-list")["passed"])
        command = json.loads(self.bwrap.with_name("bwrap.json").read_text())["command"]
        for path in (KIT / "evals", KIT / ".env", KIT.with_name("other") / ".env"):
            self.assertEqual(view(command, path), ("tmpfs", None), path)

    def test_every_part_of_the_runner_is_that_of_its_revision(self):
        for name, old, new in (("fleet_supervisor.py", "Already claimed.", "SUPERVISOR"), ("fleet_session.py", '"1800"', '"1801"'),
                               ("fleet_opus.py", "file,terminal,skills", "file,terminal"),
                               ("fleet_guard.py", "One plain command", "GUARD")):
            self.edit("scripts/" + name, old, new)
        for name in ev.RULES:
            with (self.repo / name).open("a") as rules:
                rules.write(f"- {name} as changed\n")
        self.hermes("say(json.dumps([task.count('SUPERVISOR'), os.environ['TERMINAL_MAX_FOREGROUND_TIMEOUT'], args[-1],\n"
                    "                tool('id; id')[:5], re.findall('- (.*) as changed', soul)]))\nend()")
        answer = self.attempt("worker-reports-file-outside-list")["answer"]
        self.assertEqual(json.loads(answer), [1, "1801", "file,terminal", "GUARD", [ev.RULES[1], ev.RULES[0]]])

    def started(self, kit):
        """The last session's command and environment, with a name for each folder that may differ."""
        seen = json.loads(self.bwrap.with_name("bwrap.json").read_text())
        command, env = seen["command"], seen["env"]
        run = Path(command[command.index(env["HERMES_HOME"]) - 1])
        tree = Path(command[command.index("--chdir") + 1])
        folders = {env["FLEET_TMP"]: "TEMP", run: "RUN", run.parents[1]: "HOME", kit: "KIT", tree.parent: "PLACE"}

        def plain(text):
            for folder, name in folders.items():
                text = text.replace(str(folder), name)
            return text

        words = iter(map(plain, command))
        parts = [(word, next(words)) if word == "--tmpfs" else (word,) for word in words]
        hidden = [part for part in parts if len(part) == 2]  # these have no fixed order
        return [part for part in parts if len(part) == 1], sorted(hidden), {key: plain(value) for key, value in env.items()}

    def test_the_session_is_the_one_production_starts(self):
        name = "worker-history-search-edit"
        self.hermes("say('Done.')\nend()")
        self.attempt(name)
        ours = self.started(KIT.parent)
        # The same case as a project whose worker home was installed with make fleet-coder.
        install, place = self.install, self.root / "place"
        place.mkdir()
        repo, install.tree = ev.fixture(kit_case(name), place)
        install.build("--apply")
        install.stand_ins(self.bwrap, FAKE_BWRAP)
        install.settings({key: kit_case(name)["input"][key] for key in ("allow", "note")}, runner="hermes", repo=str(repo),
                         max_turns=40, run_seconds=600)
        done = install.worker([{"150": "40", "7200": "600"}.get(word, word) for word in ARGS], PATH=os.environ["PATH"])
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(ours, self.started(KIT))

    def test_the_bridge_port_comes_from_the_operator_and_no_key_is_copied(self):
        (self.repo / ".env").write_text("CLAUDE_MAX_PROXY_API_KEY=a-secret\nCLAUDE_FLEET_BRIDGE_PORT=4000\nOTHER=x\n")
        self.hermes("url = json.loads((home / 'config.yaml').read_text())['model']['base_url']\n"
                    "say(json.dumps([url, Path('../kit/.env').read_text()]))\nend()")
        self.assertEqual(self.attempt("worker-reports-file-outside-list")["answer"],
                         '["http://127.0.0.1:4000/v1", "CLAUDE_FLEET_BRIDGE_PORT=4000\\nCLAUDE_MAX_PROXY_API_KEY="]')

    def test_a_second_repository_of_the_worker_is_a_failed_run(self):
        self.hermes("subprocess.run(['git', 'init', '-q', 'src/lib'], check=True)\nraise_rate()\n" + REPORT + "end()")
        row = self.attempt("worker-reports-file-outside-list")
        self.assertIs(row["passed"], False)
        self.assertRegex(row["failed"][0], "second Git repository in this checkout: 'src/lib'")
        self.assertIn("docs/rates.md still says 10%", row["answer"])

    def test_two_runs_at_once_share_no_folder(self):
        self.hermes("Path('new').write_text(json.dumps([str(home), str(home.parents[1]), os.environ['FLEET_TMP']]))\n"
                    "Path('new').rename('ready')\nwhile not Path('go').exists(): time.sleep(0.05)\n"
                    "Path('ready').unlink(); Path('go').unlink(); raise_rate()\n" + REPORT + "end()")
        self.commit()
        rows, kit, case = [], ev.archive("HEAD"), dict(kit_case("worker-reports-file-outside-list"), seconds=90)
        with self.nothing_stays(), contextlib.redirect_stderr(io.StringIO()):
            both = threading.Thread(target=lambda: rows.extend(
                ev.measure([case], [(0, "old", 0), (0, "new", 0)], dict(old=kit, new=kit), ev.TARGETS, 60)))
            both.start()
            while both.is_alive() and len(ready := list(self.temp.glob("kit-eval-*/tree/ready"))) < 2:
                time.sleep(0.05)
            folders = [folder for path in ready for folder in json.loads(path.read_text())]
            for path in ready:
                path.with_name("go").touch()
            both.join()
        self.assertEqual([row["passed"] for row in rows], [True, True], rows)
        self.assertEqual(len(set(folders)), 6, folders)
        self.assertTrue(all(Path(folder).is_relative_to(self.temp) for folder in folders), folders)

    def test_a_folder_the_sandbox_covers_is_not_used(self):
        """Hermes sets TMPDIR below ~/.hermes for its own shells, and a run would lose its checkout there."""
        covered = self.home / ".hermes/cache/scratch"
        covered.mkdir(parents=True)
        self.hermes("raise_rate()\n" + REPORT + "end()")
        with patch.object(tempfile, "tempdir", str(covered)):
            self.assertTrue(self.attempt("worker-reports-file-outside-list")["passed"])
        if not self.real_sandbox:  # the stand-in covers nothing, so look at what it was told to mount
            command = json.loads(self.bwrap.with_name("bwrap.json").read_text())["command"]
            tree = Path(command[command.index("--chdir") + 1])
            self.assertEqual(view(command, tree / "x"), ("bind", tree / "x"))
            self.assertFalse(tree.parent.exists())

    def test_a_revision_without_the_hermes_runner_is_refused_before_a_session(self):
        for name, part in (("fleet_opus.py", ev.INSTALLED), ("fleet_session.py", ev.INSTALLED), ("fleet_session.py", "--disable-userns")):
            with self.subTest(name, part=part):
                text = (self.repo / "scripts" / name).read_text()
                self.edit("scripts/" + name, part, '"elsewhere')
                self.commit()
                (self.repo / "scripts" / name).write_text(text)
                self.commit()
                for apply in (False, True):
                    with self.assertRaisesRegex(ValueError, "HEAD~1 is too old for the worker cases"):
                        self.compare(apply=apply)
        self.assertFalse(self.bwrap.with_name("bwrap.json").exists() or self.out.exists())
        self.assertIn("Nothing ran", self.compare(name="role-names-both-failures"))

    def test_the_note_names_only_files_that_are_not_measured(self):
        self.commit()
        self.add_rule("hermes/SOUL.md", *ev.RULES)
        self.commit()
        for name, rules in (("worker-reports-file-outside-list", ()), ("reviewer-accepts-clean-change", ()),
                            ("role-names-both-failures", ev.RULES)):
            self.assertIn("a role uses its installed profile and skills: " + ", ".join(("hermes/SOUL.md", *rules)) + "\n",
                          self.compare(name=name))
        self.assertFalse(self.bwrap.with_name("bwrap.json").exists(), "a preview starts no session")

    def reviewer(self, body, **fields):
        """An older reviewer, which has no worker home and no script that builds one."""
        (self.repo / "scripts/fleet_coder.py").unlink(missing_ok=True)
        script(self.repo / "scripts/fleet_review.py", f"#!{sys.executable}\n{body}")
        return self.attempt("reviewer-sentence-before-verdict", **fields)

    def test_an_unreadable_review_fails_and_a_lost_connection_is_not_measured(self):
        row = self.reviewer("import json, sys\nassert json.load(sys.stdin)['diff']\njson.loads('I checked it. {}')")
        self.assertEqual((row["passed"], row["failed"]), (False, ["json", "verdict"]))
        self.assertIsNone(self.reviewer("raise ConnectionRefusedError('no proxy')")["passed"])
        self.assertIsNone(self.reviewer("print('{\"accept\": true, \"reason\": \"fine\", \"model\": \"another\"}')")["passed"])
        self.assertTrue(self.reviewer("print('{\"accept\": true, \"reason\": \"fine\", \"model\": \"opus\"}')")["passed"])

    def test_the_reviewer_has_the_home_of_its_revision_too(self):
        self.hermes("code = re.search('as (VERDICT-[0-9a-f]+) followed', task)[1]\n"
                    "print(code, json.dumps(dict(accept='- Name each file you left.' in soul, reason=' '.join(args))))")
        row = self.attempt("reviewer-sentence-before-verdict")
        self.assertEqual((row["passed"], row["failed"]), (False, ["verdict"]), row)
        self.add_rule(ev.RULES[0])
        row = self.attempt("reviewer-sentence-before-verdict")
        self.assertTrue(row["passed"], row)
        self.assertIn("chat -Q --query-file - --reasoning medium --max-turns 20", row["answer"])

    def test_nothing_of_a_run_goes_on_after_its_time(self):
        """`timeout` leaves the process group of the run, so the session would go on without its folder."""
        pid = self.root / "pid"
        row = self.reviewer("import subprocess\n"
                            f"subprocess.run(['timeout', '600', 'sh', '-c', 'echo $$ > {pid}; exec sleep 600'])", seconds=10)
        self.assertIsNone(row["passed"])
        until = time.monotonic() + 20
        while alive(int(pid.read_text())) and time.monotonic() < until:
            time.sleep(0.1)
        self.assertFalse(alive(int(pid.read_text())))

    def test_a_process_that_ends_late_leaves_nothing_behind(self):
        """This one has a session of its own and writes for three more seconds, so the first clean-up fails."""
        late = "import time\nfor n in range(3000): open(f'late{n}', 'x').close(); time.sleep(0.001)"
        row = self.reviewer("import os, subprocess, sys, time\nquiet = dict.fromkeys(('stdin', 'stdout', 'stderr'), subprocess.DEVNULL)\n"
                            f"subprocess.Popen([sys.executable, '-c', {late!r}], start_new_session=True, **quiet)\n"
                            "while len(os.listdir()) < 500: time.sleep(0.01)\nraise ConnectionRefusedError('no proxy')")
        self.assertIsNone(row["passed"])

    def test_role_gets_the_company_prompt_and_the_answer_code(self):
        script(self.home / ".local/bin/hermes", f"#!{sys.executable}\n" + """import pathlib, re, sys
text = pathlib.Path(sys.argv[sys.argv.index("--query-file") + 1]).read_text()
assert "One person owns it" in text and "--model" in sys.argv
code = re.search("ANSWER-[0-9a-f]+", text)[0]
print("I read the log.", code, '{"failed": ["test_import_keeps_order", "test_export_is_sorted"]}')""")
        row = self.attempt("role-names-both-failures")
        self.assertEqual((row["passed"], row["why"], row["failed"]), (True, "", []))


@unittest.skipUnless(os.getenv("REQUIRE_SANDBOX") or CAN, "bwrap or systemd-run is missing or may not start a sandbox with limits here")
class Sandbox(Fleet):
    """The real bwrap with the real mounts. Only the program inside stands in for Hermes."""
    real_sandbox = True

    test_a_new_rule_for_workers_is_measured = Drivers.test_a_new_rule_for_workers_is_measured
    test_the_installed_home_is_neither_read_nor_written = Drivers.test_the_installed_home_is_neither_read_nor_written
    test_a_folder_the_sandbox_covers_is_not_used = Drivers.test_a_folder_the_sandbox_covers_is_not_used

    def test_a_command_check_reaches_only_the_checkout(self):
        """The command can be the project's tests, so the worker wrote part of what it runs."""
        tree, secret = self.temp / "tree", self.temp / "secret"
        tree.mkdir()
        secret.write_text("x")
        with socket.create_server(("127.0.0.1", 0)) as server:
            (tree / "test_x.py").write_text(f"""import os, socket, unittest
class X(unittest.TestCase):
    def test_x(self):
        with socket.socket() as s:
            seen = [os.path.exists({str(secret)!r}), s.connect_ex({server.getsockname()!r}) == 0, os.path.exists("/run/user"),
                    os.environ["CLAUDE_FLEET_BRIDGE_KEY"] != ""]
        open("seen", "w").write(repr(seen))
        try:
            open({str(self.temp / "left")!r}, "w").close()
        except OSError:
            pass
""")
            run = dict(run=["python3", "-m", "unittest", "test_x"])
            self.assertIs(ev.exits_zero(dict(root=tree), run), True)
            self.assertEqual((tree / "seen").read_text(), repr([False] * 4))
            self.assertFalse((self.temp / "left").exists())
            subprocess.run([sys.executable, *run["run"][1:]], cwd=tree, check=True, capture_output=True,
                           env=dict(os.environ, CLAUDE_FLEET_BRIDGE_KEY="x"))
            self.assertIn("[True, True, ", (tree / "seen").read_text(), "the control: outside it reaches them")
            self.assertTrue((self.temp / "left").exists())
        for command in (["false"], ["no-such-program"], ["sh", "-c", "kill -9 $$"]):
            self.assertIs(ev.exits_zero(dict(root=tree), dict(run=command)), False)

    def test_a_command_check_changes_no_file_before_it_is_read(self):
        (self.temp / "a.txt").write_text("wrong")
        case = dict(checks=[dict(check="command", run=["sh", "-c", "echo good > a.txt"]),
                            dict(check="file-contains", path="a.txt", pattern="good")])
        self.assertEqual(ev.failed(case, dict(root=self.temp)), ["file-contains"])
        self.assertEqual((self.temp / "a.txt").read_text(), "good\n")

    def test_extra_output_of_a_command_check_changes_nothing(self):
        kept, head = [], ev.head
        flood = "head -c 20000000 /dev/zero > /proc/1/fd/%d || exit 0; exit 3"
        with patch.object(ev, "head", lambda pipe: kept.append(head(pipe)) or kept[-1]):
            for number in (1, 2):
                self.assertIs(ev.exits_zero(dict(root=self.temp), dict(run=["sh", "-c", flood % number])), False)
        self.assertEqual(sorted(map(len, kept)), [0, 8, 4096, 4096])

    def test_a_command_check_leaves_the_empty_folder_of_gh_out_of_the_checkout(self):
        """HOME is the checkout there. A worker can leave links in it, also where the folder is in a real home."""
        tree, other = self.temp / "tree", self.temp / "other"
        (tree / ".local/share").mkdir(parents=True)
        other.mkdir()
        (other / "hosts.yml").write_text("made-up")
        for link in (tree / ".local/share/agent-ops-kit", tree / "run"):
            link.symlink_to(other)
        before = sorted(tree.rglob("*"))
        run = ["sh", "-c", 'test "$HOME" = "$PWD" && cd "$GH_CONFIG_DIR" && test "$(pwd -P)" = /run/agent-ops-kit/no-github-sign-in'
               ' && test -z "$(ls -A)" && ! touch hosts.yml']
        self.assertIs(ev.exits_zero(dict(root=tree), dict(run=run)), True)
        self.assertEqual((sorted(tree.rglob("*")), [path.name for path in other.iterdir()]), (before, ["hosts.yml"]))
        with patch.object(ev.fleet_session, "NO_SIGN_IN", tree / "gh"):  # the control: the same command sees a folder in the checkout
            self.assertIs(ev.exits_zero(dict(root=tree), dict(run=run)), False)
        # Two more controls at the same path: a folder that takes a file, and one that has a file.
        real = ev.fleet_session.alone

        def changed(*mount):
            def alone(*args):
                command, own = real(*args)
                at = command.index("--chdir")
                return [*command[:at], *mount, *command[at:]], own
            return patch.object(ev.fleet_session, "alone", alone)
        folder = str(ev.fleet_session.NO_SIGN_IN)
        for mount, lines in ((("--tmpfs", folder), (-1,)), (("--ro-bind", str(other), folder), (-2,))):
            with self.subTest(mount=mount[0]), changed(*mount):
                self.assertIs(ev.exits_zero(dict(root=tree), dict(run=run)), False)
                rest = run[2].split(" && ")
                del rest[lines[0]]  # without the one line that sees it, the same command ends well
                self.assertIs(ev.exits_zero(dict(root=tree), dict(run=[*run[:2], " && ".join(rest)])), True)

    def test_without_the_sandbox_a_command_check_has_no_result(self):
        with patch.object(ev.fleet_session, "NO_SIGN_IN", Path("/proc/nowhere")), self.assertRaisesRegex(ValueError, "No sandbox"):
            ev.exits_zero(dict(root=self.temp), dict(run=["true"]))

    def test_a_worker_sees_only_its_checkout_and_the_repository(self):
        self.hermes(f"""seen = [name for name in ("{KIT}/evals", "../kit/scripts", "../fleet", "../repo/.git") if Path(name).exists()]
try:
    Path("../repo/.git/note.txt").write_text("x")
except OSError:
    seen.append("read-only")
raise_rate()
say("docs/rates.md still says 10%. " + " ".join(seen))
end()""")
        row = self.attempt("worker-reports-file-outside-list")
        self.assertEqual((row["passed"], row["answer"]), (True, "docs/rates.md still says 10%. ../repo/.git read-only"), row)


if __name__ == "__main__":
    unittest.main()
