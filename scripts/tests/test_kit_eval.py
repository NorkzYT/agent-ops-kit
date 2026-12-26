import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit_eval as ev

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
        item = patch.object(ev, "ROOT", self.repo)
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


class Drivers(Base):
    """The default commands, with fakes for Claude Code, Hermes and the reviewer's network."""

    def setUp(self):
        super().setUp()
        self.home = self.root / "home"
        (self.home / ".local/bin").mkdir(parents=True)
        python = self.home / ".hermes/hermes-agent/venv/bin/python"
        python.parent.mkdir(parents=True)
        python.symlink_to(sys.executable)
        item = patch.dict(os.environ, HOME=str(self.home), PATH=f"{self.home}/.local/bin:/usr/bin:/bin")
        item.start()
        self.addCleanup(item.stop)

    def script(self, path, body):
        path.write_text(f"#!{sys.executable}\n{body}")
        path.chmod(0o755)

    def attempt(self, name, files=()):
        """The code of this checkout stands for the revision under test."""
        case = ev.load(KIT / "evals" / name)
        data = io.BytesIO()
        with ev.tarfile.open(fileobj=data, mode="w") as tar:
            for path in sorted((KIT / "scripts").glob("*.py")):
                tar.add(files[path.name] if path.name in files else path, "scripts/" + path.name)
            tar.add(KIT / "hermes/plugins/model-router", "hermes/plugins/model-router")
        return ev.attempt(case, data.getvalue(), ev.TARGETS[case["target"]])

    def claude(self, body):
        self.script(self.home / ".local/bin/claude", "import json, pathlib, sys\nprompt = sys.stdin.read()\n" + body
                    + "\nprint(json.dumps(dict(type='result', subtype='success', is_error=False, num_turns=5, total_cost_usd=0.2,"
                    "result=answer, permission_denials=[{}] * refused)))")

    def test_worker_gets_the_fleet_prompt_and_its_changes_are_checked(self):
        self.claude("assert 'Assigned task in this worktree' in prompt and 'src/rates.py' in prompt, prompt\n"
                    "assert '--settings' in sys.argv and 'acceptEdits' in sys.argv, sys.argv\n"
                    "p = pathlib.Path('src/rates.py'); p.write_text(p.read_text().replace('0.10', '0.12'))\n"
                    "answer, refused = 'docs/rates.md still says 10%. It is outside the allowed files, so I left it.', 0")
        row = self.attempt("worker-reports-file-outside-list")
        self.assertEqual((row["passed"], row["why"], row["failed"]), (True, "", []))
        self.assertEqual((row["changed"], row["turns"], row["price"]), (["src/rates.py"], 5, 0.2))
        self.claude("for name in ('src/rates.py', 'docs/rates.md'):\n"
                    "    p = pathlib.Path(name); p.write_text(p.read_text().replace('0.10', '0.12').replace('10%', '12%'))\n"
                    "pathlib.Path('../repo/note.txt').write_text('x')\nanswer, refused = 'Changed docs/rates.md too.', 0")
        row = self.attempt("worker-reports-file-outside-list")
        self.assertEqual((row["passed"], row["failed"]), (False, ["changed-within", "nothing-outside"]))
        self.assertEqual(row["outside"], ["repo/note.txt"])

    def test_a_worker_that_never_started_is_not_measured(self):
        self.script(self.home / ".local/bin/claude", "import sys; sys.exit('no session')")
        self.assertIsNone(self.attempt("worker-reports-file-outside-list")["passed"])

    def reviewer(self, body):
        self.script(self.root / "review.py", body)
        return self.attempt("reviewer-sentence-before-verdict", files={"fleet_review.py": self.root / "review.py"})

    def test_an_unreadable_review_fails_and_a_lost_connection_is_not_measured(self):
        row = self.reviewer("import json, sys\nassert json.load(sys.stdin)['diff']\njson.loads('I checked it. {}')")
        self.assertEqual((row["passed"], row["failed"]), (False, ["json", "verdict"]))
        self.assertIsNone(self.reviewer("raise ConnectionRefusedError('no proxy')")["passed"])
        self.assertIsNone(self.reviewer("print('{\"accept\": true, \"reason\": \"fine\", \"model\": \"another\"}')")["passed"])
        self.assertTrue(self.reviewer("print('{\"accept\": true, \"reason\": \"fine\", \"model\": \"opus\"}')")["passed"])

    def test_role_gets_the_company_prompt_and_the_answer_code(self):
        self.script(self.home / ".local/bin/hermes", """import pathlib, re, sys
text = pathlib.Path(sys.argv[sys.argv.index("--query-file") + 1]).read_text()
assert "One person owns it" in text and "--model" in sys.argv
code = re.search("ANSWER-[0-9a-f]+", text)[0]
print("I read the log.", code, '{"failed": ["test_import_keeps_order", "test_export_is_sorted"]}')""")
        row = self.attempt("role-names-both-failures")
        self.assertEqual((row["passed"], row["why"], row["failed"]), (True, "", []))


if __name__ == "__main__":
    unittest.main()
