import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fleet_guard as guard
import kit_incidents as kit

A, B, C = "a" * 24, "b" * 24, "c" * 24
SHA, OTHER = "1" * 40, "2" * 40
DAY = 86400
NOW = 1_800_000_000


class Incidents(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "fleet"
        self.homes = Path(temp.name) / "homes"
        self.out = Path(temp.name) / "improve"
        self.folder = self.root / "sample"
        self.folder.mkdir(parents=True)
        self.tasks = {}
        self.state()

    def write(self, name, body, at=NOW, folder=None):
        path = (folder or self.folder) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body if isinstance(body, str) else json.dumps(body))
        os.utime(path, (at, at))
        return path

    def state(self, **tasks):
        self.tasks.update(tasks)
        self.write("state.json", dict(paused=False, tasks=self.tasks))

    def result(self, key="task", attempt=A, at=NOW, **fields):
        row = dict(type="result", subtype="success", num_turns=10, total_cost_usd=1.0, duration_ms=100_000,
                   permission_denials=[], result="PRIVATE TEXT")
        self.write(f"{key}-{attempt}.log", json.dumps(dict(row, **fields)) + "\n", at)

    def rows(self, **options):
        return kit.collect(self.root, self.homes, **options)

    def found(self, cls):
        return {row["detail"]: row for row in self.rows()["incidents"] if row["class"] == cls}

    def test_refused_calls_are_grouped_by_two_words_and_cost_one_average_turn(self):
        def bash(command):
            return dict(tool_name="Bash", tool_use_id="x", tool_input=dict(command=command))

        self.result(permission_denials=[bash("git log --oneline"), bash("git log -3"), bash("TOKEN=abc /usr/bin/sed 's/a/b/' x"),
                                        dict(tool_name="Write", tool_input=dict(file_path="/srv/private"))])
        found = self.found("refused-tool-call")
        self.assertEqual(set(found), {"git log", "sed", "Write"})
        row = found["git log"]
        self.assertEqual((row["count"], row["turns"], row["price"], row["seconds"]), (2, 2, 0.2, 20))
        self.assertEqual((row["projects"], row["first"], row["last"]), (["sample"], NOW, NOW))
        self.assertEqual(row["evidence"], [f"sample/task-{A}.log:1"])

    def test_refusal_log_of_a_worker_home(self):
        log = self.homes / "fleet-sample/refusals.jsonl"
        line = dict(time="2027-01-15T08:00:00Z", task="t", tool="Bash", command_head="git push", reason="no")
        self.write(log.name, json.dumps(line) + "\n{half\n" + json.dumps(dict(line, time=NOW + 5)) + "\n", folder=log.parent)
        row = self.found("refused-tool-call")["git push"]
        self.assertEqual((row["count"], row["first"], row["last"]), (2, NOW, NOW + 5))
        self.assertEqual(row["evidence"], ["home:fleet-sample/refusals.jsonl:1", "home:fleet-sample/refusals.jsonl:3"])
        self.assertEqual(self.rows()["skipped"], 1)

    def test_the_log_that_the_worker_guard_writes_is_counted(self):
        home = self.homes / "fleet-coder"
        home.mkdir(parents=True)
        with mock.patch.object(guard, "HOME", home):
            guard.record(dict(task="t"), "terminal", dict(command="sed -i s/a/b/ x"), "no")
            guard.record(dict(task="t"), "write_file", dict(path="../x"), "no")
        self.assertEqual({k: v["count"] for k, v in self.found("refused-tool-call").items()}, {"sed -i": 1, "write_file": 1})

    def test_sent_back_by_review_costs_the_repair_run(self):
        self.result(attempt=B, num_turns=7, total_cost_usd=0.5)
        self.state(task=dict(state="done", created=NOW, updated=NOW + 9, attempt=B, logs=[f"task-{B}.log"],
                             review_feedback=dict(previous="/w/task-" + A[:8], reason="PRIVATE reviewer words")))
        self.write("reviews/x.json", dict(accept=False, reason="PRIVATE reviewer words", at=NOW - 5, digest="x"))
        self.write("reviews/y.json", dict(accept=False, reason="Another", at=NOW - 7, digest="y"))
        self.write("reviews/z.json", dict(accept=True, reason="Fine", at=NOW, digest="z"))
        row = self.found("sent-back-by-review")["reviewer"]
        self.assertEqual((row["count"], row["turns"], row["price"]), (2, 7, 0.5))
        self.assertEqual((row["first"], row["last"]), (NOW - 7, NOW - 5))

    def test_other_reasons_to_send_work_back_have_their_own_detail(self):
        for number, reason in enumerate(("Unsupported change: a/b.txt. Leave it", "Integration changed worker files. Reapply")):
            self.state(**{f"task{number}": dict(state="ready", created=NOW, review_feedback=dict(previous="", reason=reason))})
        self.assertEqual(set(self.found("sent-back-by-review")), {"file not allowed", "base moved"})

    def test_repair_failed(self):
        self.state(task=dict(state="blocked", created=NOW, updated=NOW + 3, review_feedback=dict(previous="", reason="First"),
                             evidence="Independent review requires follow-up: Second"),
                   closed=dict(state="done", created=NOW, updated=NOW, review_feedback=dict(previous="", reason="First"), evidence="x",
                               previous_evidence="Independent review requires follow-up: Unsupported change: x"),
                   once=dict(state="blocked", created=NOW, updated=NOW, evidence="Independent review requires follow-up: Only"))
        self.assertEqual({k: v["count"] for k, v in self.found("repair-failed").items()}, {"operator or sign-off": 1, "file not allowed": 1})
        self.assertEqual(self.found("sent-back-by-review")["operator or sign-off"]["count"], 3)

    def test_failed_suite_names_the_test(self):
        self.write("handoff.log", "passed web\nFAILED js, see /tmp/x\n FAIL  src/a.test.ts > adds > two\n FAIL  src/a.test.ts > adds > two\n"
                   "--- FAIL: TestAdd (0.02s)\nlogs /tmp/x\n" + self.crash(SHA) +
                   '{"dispatched": []}\n\x1b[31mFAILED go, see /tmp/y\x1b[0m\nlogs /tmp/y\n')
        found = self.found("suite-failed")
        self.assertEqual({k: v["count"] for k, v in found.items()},
                         {"src/a.test.ts > adds > two": 1, "TestAdd": 1, "group go": 1})
        self.assertEqual(found["TestAdd"]["evidence"], ["sample/handoff.log:5"])
        self.assertEqual(self.found("service-alert"), {})  # the failed suite is the cause of that stop

    def test_failed_suite_in_the_reason_of_a_task_and_in_ci(self):
        self.state(task=dict(state="ready", created=NOW, updated=NOW + 1, review_feedback=dict(
                       previous="", reason="Operator checks failed: FAIL: test_sum (test_a.Sums.test_sum)\nRan 3 tests")),
                   ci=dict(state="done", created=NOW, updated=NOW, ci="abc",
                           objective='CI job "web" failed at step "Unit tests" for integration commit ' + SHA))
        self.assertEqual(set(self.found("suite-failed")), {"test_sum", "CI web: Unit tests"})

    @staticmethod
    def crash(sha):
        return ('Traceback (most recent call last):\n  File "/srv/x.py", line 1, in run\n'
                f"subprocess.CalledProcessError: Command '['/srv/runner', 'prepare', '{sha}']' returned non-zero exit status 1.\n")

    def test_flaky_is_the_same_revision_that_failed_and_passed(self):
        self.write("handoff.log", "--- FAIL: TestSlow (9.0s)\nlogs /tmp/x\n" + self.crash(SHA)
                   + "--- FAIL: TestReal (1.0s)\nlogs /tmp/y\n" + self.crash(OTHER))
        self.write(f"handoff-{SHA}.json", dict(revision=SHA, tasks={}, reviews={}, retried=True), at=NOW - 50)
        self.assertEqual(set(self.found("suite-failed")), {"TestReal"})
        row = self.found("flaky")["TestSlow"]
        self.assertEqual((row["count"], row["last"]), (1, NOW - 50))
        (self.folder / f"handoff-{SHA}.json").unlink()
        self.assertEqual(self.found("flaky"), {})

    def test_a_ci_step_that_passed_on_the_second_try_is_flaky(self):
        row = dict(at=NOW, revision=SHA, run=7, failures=[["web", "Bundle size"], ["images", None]])
        again = dict(row, at=NOW + 5, run=8, failures=[["web", "Bundle size"]])
        broken = "{half", [], dict(run=9), dict(row, failures=[["web", "Bundle size"], 5]), dict(row, at="soon")
        self.write("ci-reruns.jsonl", "".join((line if isinstance(line, str) else json.dumps(line)) + "\n"
                                              for line in (row, *broken, again)))
        found = self.found("flaky")
        self.assertEqual({k: v["count"] for k, v in found.items()}, {"CI web: Bundle size": 2, "CI images": 1})
        row = found["CI web: Bundle size"]
        self.assertEqual((row["first"], row["last"]), (NOW, NOW + 5))
        self.assertEqual(row["evidence"], ["sample/ci-reruns.jsonl:1", "sample/ci-reruns.jsonl:7"])
        self.assertEqual(self.rows()["skipped"], len(broken))

    def test_budget_stop(self):
        self.result("json", subtype="error_max_turns", num_turns=40)
        self.write(f"text-{B}.log", "work\n⚠ Iteration budget reached (40/40) — response may be incomplete\n\nSession: x\nDuration:       2m 5s\n"
                   "Messages: 9 (1 user, 8 tool calls)\n")
        self.state(late=dict(state="blocked", created=NOW, updated=NOW, attempt=C, logs=[f"late-{C}.log"],
                             evidence=f"Exit 124. Inspect late-{C}.log and /w. Budget stop (timeout). Review prior logs"))
        self.write(f"late-{C}.log", "work\nDuration: 1h 0m 1s\n")
        found = self.found("budget-stop")
        self.assertEqual({k: v["count"] for k, v in found.items()}, {"turns": 2, "timeout": 1})
        self.assertEqual(found["turns"]["seconds"], 225)
        self.assertEqual(found["timeout"]["seconds"], 3601)

    def test_a_continued_budget_stop_is_counted_once(self):
        self.result(attempt=A, subtype="error_max_turns")
        self.result(attempt=B)
        self.state(task=dict(state="done", created=NOW, updated=NOW, attempt=B, logs=[f"task-{B}.log"], review_feedback=dict(
            previous="/w/task-" + A[:8], reason="The previous worker ran out of budget before finishing. Review")))
        self.assertEqual({k: v["count"] for k, v in self.found("budget-stop").items()}, {"turns": 1})

    def test_launch_failed(self):
        self.result("hook", attempt="d" * 24, num_turns=0)
        self.write(f"silent-{B}.log", "")
        self.write(f"crash-{C}.log", 'Traceback (most recent call last):\n  File "x", line 1\nValueError: PRIVATE\n')
        self.write(f"busy-{A}.log", "")
        self.state(busy=dict(state="running", created=NOW, attempt=A), lost=dict(state="uncertain", created=NOW, updated=NOW))
        self.assertEqual({k: v["count"] for k, v in self.found("launch-failed").items()},
                         {"no turn": 1, "no output": 1, "ValueError": 1, "uncertain": 1})

    def test_unreadable_answers(self):
        self.write("handoff.log", 'Traceback (most recent call last):\n  File "x", line 1\nRuntimeError: Review adapter failed for task-one\n')
        self.write("company.log", "company: a-to-ceo-x.md: Expecting value: line 1 column 1 (char 0)\n"
                   "company: change y: Expected one JSON object\ncompany: board: Command 'x' timed out after 9 seconds\n")
        self.assertEqual({k: v["count"] for k, v in self.found("unreadable-answer").items()}, {"reviewer": 1, "role": 2})
        self.assertEqual({k: v["count"] for k, v in self.found("service-alert").items()}, {"company": 1})

    def test_service_alerts_take_their_time_from_the_alert_file(self):
        self.write("handoff.log", 'Traceback (most recent call last):\n  File "x", line 1\nValueError: Staging verification missing\n')
        self.write("handoff-alert.json", dict(at=NOW - 3, attempts=1, error="Staging verification missing"))
        self.write("handoff-last-alert.json", dict(at=NOW - 9, attempts=2, error="Something else"))
        self.write("company-state.json", dict(checks=dict(api=dict(open=True, at=NOW - 1), web=dict(open=False, at=NOW))))
        self.write("ci-status.json", dict(status="interrupted", revision=SHA, failures=[]))
        found = self.found("service-alert")
        self.assertEqual({k: v["count"] for k, v in found.items()},
                         {"handoff ValueError": 1, "handoff": 1, "signed-out check": 1, "CI interrupted": 1})
        self.assertEqual(found["handoff ValueError"]["last"], NOW - 3)

    def test_two_passes_are_two_stops_and_an_adapter_error_belongs_to_its_pass(self):
        def crash(file, last):
            return f'Traceback (most recent call last):\n  File "/srv/{file}", line 1, in <module>\n{last}\n'

        self.write("handoff.log", crash("fleet_handoff.py", "ValueError: One") + crash("fleet_handoff.py", "ValueError: One")
                   + crash("review-patch", "json.decoder.JSONDecodeError: Expecting value: line 1") + crash("fleet_handoff.py", "KeyError: 1")
                   + "\nThe above exception was the direct cause of the following exception:\n\n"
                   + crash("fleet_handoff.py", "RuntimeError: Review adapter failed for x"))
        self.assertEqual({k: v["count"] for k, v in self.found("service-alert").items()}, {"handoff ValueError": 2})
        self.assertEqual(self.found("unreadable-answer")["reviewer"]["count"], 1)

    def test_waiting_for_the_owner_longer_than_a_day(self):
        self.write("handoff-status.json", dict(at=NOW + 2 * DAY))
        row = dict(digest="d", at=NOW, paths=[])
        self.write("approvals.json", dict(old=row, fresh=dict(row, at=NOW + 2 * DAY - 60), yes=dict(row, approved="d")))
        self.write("managers/owner.json", {"a.md": dict(at=NOW - DAY, kind="release")})
        found = self.found("owner-wait")
        self.assertEqual({k: v["count"] for k, v in found.items()}, {"held change": 1, "decision": 1})
        self.assertIsNone(found["held change"]["price"])

    def test_broken_files_are_skipped_and_counted(self):
        self.write(f"half-{A}.log", '{"type":"result","num_tur')
        self.write(f"list-{B}.log", "[1, 2]\n")
        self.result("odd", attempt=C, permission_denials=[None, dict(tool_name=7)], num_turns="many", total_cost_usd=None)
        self.write("approvals.json", "{")
        self.write("reviews/x.json", "[]")
        self.write("state.json", '{"tasks": {"a": 5}}')
        self.write("company-state.json", '{"checks": [1]}')
        (self.folder / "handoff.log").write_bytes(b"\xff\xfe--- FAIL: TestX (0s)\n")
        result = self.rows()
        self.assertGreaterEqual(result["skipped"], 5)
        self.write("state.json", "")
        self.rows()

    def test_same_input_gives_the_same_output(self):
        self.test_refused_calls_are_grouped_by_two_words_and_cost_one_average_turn()
        self.test_budget_stop()
        self.assertEqual(json.dumps(self.rows()), json.dumps(self.rows()))
        self.assertEqual(kit.table(self.rows()), kit.table(self.rows()))

    def test_a_repeated_mistake_asks_for_a_check_before_a_rule(self):
        book = kit.Book()
        book.add("suite-failed", "test a", "sample", "handoff.log:1")
        self.assertNotIn("first add a check", kit.table(book.result()))
        book.add("suite-failed", "test a", "sample", "handoff.log:9")
        self.assertIn("first add a check that needs no model", kit.table(book.result()))

    def test_order_is_how_often_times_how_much(self):
        def refused(count, word):
            return [dict(tool_name="Bash", tool_input=dict(command=word))] * count

        self.result("dear", total_cost_usd=100.0, permission_denials=refused(1, "make x"))
        self.result("cheap", attempt=B, total_cost_usd=1.0, permission_denials=refused(5, "git log"))
        self.assertEqual([row["detail"] for row in self.rows()["incidents"]], ["make x", "git log"])

    def run_main(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = kit.main(["--fleet", str(self.root), "--homes", str(self.homes), "--out", str(self.out), *args])
        return code, out.getvalue()

    def test_output_never_shows_content_and_apply_writes_a_private_file(self):
        self.test_sent_back_by_review_costs_the_repair_run()
        code, text = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn("sent-back-by-review", text)
        self.assertNotIn("PRIVATE", text)
        self.assertFalse(self.out.exists())
        self.run_main("--apply")
        path = self.out / "incidents.json"
        self.assertEqual((path.stat().st_mode & 0o777, self.out.stat().st_mode & 0o777), (0o600, 0o700))
        self.assertEqual(json.loads(path.read_text()), json.loads(json.dumps(self.rows())))
        self.assertNotIn("PRIVATE", path.read_text())
        self.assertEqual([p.name for p in self.out.iterdir()], ["incidents.json"])

    def test_one_project_and_no_change_to_the_fleet_folders(self):
        self.result(permission_denials=[dict(tool_name="Write", tool_input={})])
        self.write(f"x-{A}.log", "", folder=self.root / "second")
        before = sorted((str(p), p.stat().st_mtime_ns) for p in self.root.rglob("*"))
        self.assertEqual({p for row in self.rows(project="second")["incidents"] for p in row["projects"]}, {"second"})
        self.assertEqual({p for row in self.rows()["incidents"] for p in row["projects"]}, {"sample", "second"})
        self.assertEqual(sorted((str(p), p.stat().st_mtime_ns) for p in self.root.rglob("*")), before)
        with self.assertRaises(ValueError):
            self.rows(project="../sample")
        with self.assertRaises(ValueError):
            self.rows(project="missing")


if __name__ == "__main__":
    unittest.main()
