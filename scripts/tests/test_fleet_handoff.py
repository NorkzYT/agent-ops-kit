import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fleet_handoff as h


class Handoff(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = self.p = Path(tmp.name)
        r = self.repo = p / "repo"
        r.mkdir()
        w = self.w = p / "integration"
        u = self.u = p / "worker"
        self.git(r, "init", "-b", "main")
        self.git(r, "config", "user.name", "Test")
        self.git(r, "config", "user.email", "test@example.org")
        (r / "src").mkdir()
        (r / "src/a.py").write_text("a = 1\n")
        self.git(r, "add", "src")
        self.git(r, "commit", "-m", "fixture")
        branch = "integration/demo"
        worker = "fleet/test-cccccccc"
        self.git(r, "worktree", "add", "-b", branch, str(w))
        self.git(r, "worktree", "add", "-b", worker, str(u))
        self.base = self.git(r, "rev-parse", "HEAD")
        (u / "src/a.py").write_text("a = 2\n")
        (u / "src/test.py").write_text("assert 1\n")
        h.save(p / "config.json", dict(repo=str(r), base=branch, limit=2, roadmap=True,
                                       agent="hermes", model="fixture", effort="medium", hermes=sys.executable, supervise=True))
        h.save(p / "integration.json", dict(worktree=str(w), branch=branch))
        h.save(p / "handoff.json", dict(enabled=True, prefixes=["src/"], extensions=[".py"]))
        h.save(p / "candidate.json", dict(status="verified", revision=self.base))
        task = dict(state="review", branch=worker, worktree=str(u), base=self.base, pid=99999999,
                    objective="test", acceptance="test", attempt="c"*24, lane="x", priority="P0",
                    created=1, evidence="Exit 0. Inspect test-"+"c"*24+".log")
        h.save(p / "state.json", dict(paused=False, tasks=dict(test=task)))
        self.script("review-patch", """echo '{"accept":true,"reason":"covered"}'""")
        self.script("check-patch", "test -f src/test.py")
        self.script("staging-runner", 'echo "$1" >> ../steps')
        (p / "publish.py").write_text('import shutil; shutil.copyfile(__file__[:-10]+"candidate.json",__file__[:-10]+"published.json")')
        (p / "publish.py").chmod(0o600)

    def test_reviewed_work_waits_for_running_ci(self):
        policy = json.loads((self.p / "handoff.json").read_text())
        h.save(self.p / "handoff.json", dict(policy, ci=dict(hold=True)))
        h.save(self.p / "ci-status.json", dict(revision=self.base, status="pending"))
        with patch.object(h.fleet_ci, "check", return_value={}):
            h.run(self.p)
            self.assertEqual(self.git(self.w, "rev-parse", "HEAD"), self.base)
            self.assertEqual(json.loads((self.p / "state.json").read_text())["tasks"]["test"]["state"], "review")
            h.save(self.p / "ci-status.json", dict(revision=self.base, status="passed"))
            h.run(self.p)
        self.assertNotEqual(self.git(self.w, "rev-parse", "HEAD"), self.base)

    def test_only_a_repair_merges_after_ci_failed(self):
        policy = json.loads((self.p / "handoff.json").read_text())
        h.save(self.p / "handoff.json", dict(policy, ci=dict(hold=True)))
        h.save(self.p / "ci-status.json", dict(revision=self.base, status="failed"))
        with patch.object(h.fleet_ci, "check", return_value={}):
            h.run(self.p)
            self.assertEqual((self.git(self.w, "rev-parse", "HEAD"), self.status()), (self.base, "review"))
            state = h.read(self.p / "state.json")
            state["tasks"]["test"]["lane"] = "ci"
            h.save(self.p / "state.json", state)
            h.run(self.p)
        self.assertEqual(self.status(), "done")
        self.assertNotEqual(self.git(self.w, "rev-parse", "HEAD"), self.base)

    def script(self, name, body):
        path = self.p / name
        path.write_text("#!/bin/sh\n"+body+"\n")
        path.chmod(0o700)

    def git(self, root, *args):
        return subprocess.check_output(["git", *args], cwd=root, text=True, stderr=subprocess.PIPE).strip()

    def status(self):
        return h.read(self.p / "state.json")["tasks"]["test"]["state"]

    def test_end_to_end_and_replay(self):
        h.run(self.p)
        self.assertEqual(self.status(), "done")
        h.run(self.p)
        self.assertEqual((self.p / "steps").read_text().splitlines(), ["prepare","switch","verify"])
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), self.base)
        self.assertTrue(self.git(self.u, "status", "--porcelain"))
        self.assertFalse(self.git(self.w, "status", "--porcelain"))

    def test_new_workers_start_before_the_long_checks(self):
        state = h.read(self.p / "state.json")
        state["tasks"]["next"] = dict(state="ready", lane="y", priority="P1", created=2, depends=[],
                                      objective="test", acceptance="test")
        h.save(self.p / "state.json", state)
        self.script("check-patch", "cp ../state.json ../during-checks.json")
        with patch.object(h.fleet.supervisor, "start", return_value="handle") as start:
            h.run(self.p)
        self.assertEqual(h.read(self.p / "during-checks.json")["tasks"]["next"]["state"], "running")
        self.assertEqual(self.status(), "done")
        start.assert_called_once()

    def test_sensitive_change_waits_for_the_owner(self):
        policy = self.p / "handoff.json"
        h.save(policy, dict(h.read(policy), approval=["src/a.py"]))
        with patch.object(h.fleet, "run", return_value={}):
            h.run(self.p)
            self.assertEqual(self.status(), "review")
            self.assertEqual(self.git(self.w, "rev-parse", "HEAD"), self.base)
            with self.assertRaisesRegex(ValueError, "waits for approval"):
                h.approve(self.p, "other")
            self.assertEqual(h.approve(self.p, "test")["files"], ["src/a.py", "src/test.py"])
            (self.u / "src/a.py").write_text("a = 3\n")  # no longer the approved change
            h.run(self.p)
            self.assertEqual(self.status(), "review")
            h.approve(self.p, "test")
            h.run(self.p)
        self.assertEqual(self.status(), "done")
        self.assertEqual(h.read(self.p / "approvals.json"), {})

    def test_rejection(self):
        self.script("review-patch", """echo '{"accept":false,"reason":"missing tests"}'""")
        h.run(self.p)
        self.assertEqual(self.status(), "blocked")
        self.assertFalse((self.p/"steps").exists())

    def test_preflight(self):
        self.script("check-patch", "exit 1")
        with self.assertRaises(subprocess.CalledProcessError):
            h.run(self.p)
        self.assertFalse(self.git(self.w,"status","--porcelain"))
        self.assertEqual(self.status(), "review")

    @patch.object(h.fleet, "run", return_value={})
    def test_failed_checks_get_one_repair(self, dispatch):
        policy = self.p / "handoff.json"
        h.save(policy, dict(h.read(policy), repair_once=True))
        self.script("check-patch", "printf '\\033[31mover budget\\033[0m'; exit 1")
        h.run(self.p)
        task = h.read(self.p / "state.json")["tasks"]["test"]
        self.assertEqual(task["state"], "ready")
        self.assertEqual(task["review_feedback"]["reason"], "Operator checks failed: over budget")
        self.assertFalse(self.git(self.w, "status", "--porcelain"))
        self.assertFalse((self.p / "steps").exists())
        self.assertFalse((self.p / "handoff-alert.json").exists())
        state = h.read(self.p / "state.json")
        state["tasks"]["test"]["state"] = "review"
        h.save(self.p / "state.json", state)
        h.run(self.p)
        self.assertEqual(self.status(), "blocked")

    @patch.object(h.fleet, "run", return_value={})
    def test_failed_batch_isolates_one_change(self, dispatch):
        policy = self.p / "handoff.json"
        h.save(policy, dict(h.read(policy), repair_once=True))
        other = self.p / "other"
        self.git(self.repo, "worktree", "add", "-b", "fleet/zeta-dddddddd", str(other))
        (other / "src/z.py").write_text("bad\n")
        state = h.read(self.p / "state.json")
        state["tasks"]["zeta"] = dict(state["tasks"]["test"], branch="fleet/zeta-dddddddd", attempt="d"*24,
                                      worktree=str(other), evidence="Exit 0. Inspect zeta-"+"d"*24+".log")
        h.save(self.p / "state.json", state)
        self.script("check-patch", "test ! -f src/z.py")
        h.run(self.p)
        states = {k: t["state"] for k, t in h.read(self.p / "state.json")["tasks"].items()}
        self.assertEqual(states, dict(test="done", zeta="ready"))
        self.assertFalse(self.git(self.w, "status", "--porcelain"))

    @patch.object(h.fleet, "run", return_value={})
    def test_failed_batch_returns_only_the_broken_change(self, dispatch):
        policy = self.p / "handoff.json"
        h.save(policy, dict(h.read(policy), repair_once=True))
        state = h.read(self.p / "state.json")
        for name, letter in (("ua", "b"), ("va", "c"), ("za", "d")):
            tree, branch = self.p / name, f"fleet/{name}-" + letter * 8
            self.git(self.repo, "worktree", "add", "-b", branch, str(tree))
            (tree / f"src/{name}.py").write_text("x\n")
            state["tasks"][name] = dict(state["tasks"]["test"], branch=branch, attempt=letter * 24, worktree=str(tree),
                                        evidence=f"Exit 0. Inspect {name}-" + letter * 24 + ".log")
        h.save(self.p / "state.json", state)
        self.script("check-patch", "test ! -f src/ua.py")
        h.run(self.p)
        states = {k: t["state"] for k, t in h.read(self.p / "state.json")["tasks"].items()}
        self.assertEqual(states, dict(test="done", ua="ready", va="done", za="done"))
        self.assertFalse(self.git(self.w, "status", "--porcelain"))

    @patch.object(h.fleet, "run", return_value={})
    def test_shared_file_waits_for_the_higher_priority(self, dispatch):
        state = h.read(self.p / "state.json")
        name = next(iter(self.git(self.u, "ls-files", "--others", "--modified", "--exclude-standard").split()))
        tree = self.p / "urgent"
        self.git(self.repo, "worktree", "add", "-b", "fleet/urgent-dddddddd", str(tree))
        (tree / name).write_text("urgent\n")
        state["tasks"]["test"]["priority"] = "P2"
        state["tasks"]["urgent"] = dict(state["tasks"]["test"], priority="P1", branch="fleet/urgent-dddddddd",
                                        attempt="d"*24, worktree=str(tree), evidence="Exit 0. Inspect urgent-"+"d"*24+".log")
        h.save(self.p / "state.json", state)
        h.run(self.p)
        states = {k: t["state"] for k, t in h.read(self.p / "state.json")["tasks"].items()}
        self.assertEqual(states, dict(test="review", urgent="done"))

    def reviewed(self, state, name, letter, files, **fields):
        """Add one more finished change with its own worktree."""
        tree = self.p / name
        self.git(self.repo, "worktree", "add", "-b", f"fleet/{name}-" + letter * 8, str(tree), self.base)
        for file, text in files.items():
            (tree / file).write_text(text)
        state["tasks"][name] = dict(state["tasks"]["test"], branch=f"fleet/{name}-" + letter * 8,
                                    attempt=letter * 24, worktree=str(tree),
                                    evidence=f"Exit 0. Inspect {name}-" + letter * 24 + ".log", **fields)

    def states(self):
        return {k: t["state"] for k, t in h.read(self.p / "state.json")["tasks"].items()}

    @patch.object(h.fleet, "run", return_value={})
    def test_files_of_a_change_waiting_for_the_owner_are_reserved(self, dispatch):
        policy = self.p / "handoff.json"
        h.save(policy, dict(h.read(policy), approval=["src/a.py"]))
        self.script("check-patch", "true")
        state = h.read(self.p / "state.json")
        state["tasks"]["test"]["priority"] = "P2"
        h.save(self.p / "state.json", state)
        h.run(self.p)
        digest = h.read(self.p / "approvals.json")["test"]["digest"]
        self.reviewed(state, "urgent", "d", {"src/test.py": "urgent\n"}, priority="P0")
        self.reviewed(state, "apart", "e", {"src/apart.py": "x = 1\n"}, priority="P1")
        h.save(self.p / "state.json", state)
        h.run(self.p)
        self.assertEqual(self.states(), dict(test="review", urgent="review", apart="done"))
        self.assertEqual(h.read(self.p / "approvals.json")["test"]["digest"], digest)
        h.approve(self.p, "test")
        h.run(self.p)
        self.assertEqual(self.states()["test"], "done")

    @patch.object(h.fleet, "run", return_value={})
    def test_a_blocked_change_frees_its_files(self, dispatch):
        policy = self.p / "handoff.json"
        h.save(policy, dict(h.read(policy), approval=["src/a.py"]))
        self.script("check-patch", "true")
        h.run(self.p)
        state = h.read(self.p / "state.json")
        self.reviewed(state, "next", "d", {"src/test.py": "next\n"})
        state["tasks"]["test"]["state"] = "blocked"
        h.save(self.p / "state.json", state)
        h.run(self.p)
        self.assertEqual(self.states(), dict(test="blocked", next="done"))

    @patch.object(h.fleet, "run", return_value={})
    def test_two_waiting_changes_on_one_file_go_oldest_first(self, dispatch):
        policy = self.p / "handoff.json"
        h.save(policy, dict(h.read(policy), approval=["src/"]))
        self.script("check-patch", "true")
        h.run(self.p)
        state = h.read(self.p / "state.json")
        self.reviewed(state, "late", "d", {"src/test.py": "late\n"}, priority="P0")
        state["tasks"]["test"]["priority"] = "P2"
        h.save(self.p / "state.json", state)
        rows = h.read(self.p / "approvals.json")
        h.save(self.p / "approvals.json", dict(rows, late=dict(rows["test"], at=rows["test"]["at"] + 1,
                                                               digest="late", paths=["src/test.py"])))
        h.run(self.p)
        self.assertEqual(self.states(), dict(test="review", late="review"))
        h.approve(self.p, "test")
        h.run(self.p)
        self.assertEqual(self.states()["test"], "done")

    def moved_integration(self, theirs, count=9):
        """The worker edits the last line of a file. Meanwhile integration releases its own version of it."""
        lines = [f"v{n} = {n}\n" for n in range(count)]
        (self.w / "src/shared.py").write_text("".join(lines))
        self.git(self.w, "add", "src")
        self.git(self.w, "commit", "-m", "shared file")
        base = self.git(self.w, "rev-parse", "HEAD")
        self.git(self.u, "reset", "-q", "--hard", base)
        (self.u / "src/shared.py").write_text("".join(lines[:-1] + ["v8 = 'worker'\n"]))
        (self.w / "src/shared.py").write_text(theirs(lines))
        self.git(self.w, "commit", "-am", "newer release")
        tip = self.git(self.w, "rev-parse", "HEAD")
        h.save(self.p / "candidate.json", dict(status="verified", revision=tip))
        state = h.read(self.p / "state.json")
        state["tasks"]["test"]["base"] = base
        h.save(self.p / "state.json", state)
        h.save(self.p / "handoff.json", dict(h.read(self.p / "handoff.json"), repair_once=True))
        return tip

    @patch.object(h.fleet, "run", return_value={})
    def test_edits_in_different_places_are_combined_and_reviewed(self, dispatch):
        self.script("review-patch", """cat > "$(dirname "$0")/seen"; echo '{"accept":true,"reason":"covered"}'""")
        tip = self.moved_integration(lambda lines: "".join(["v0 = 'newer'\n"] + lines[1:]))
        h.run(self.p)
        self.assertEqual(self.status(), "done")
        self.assertEqual(self.git(self.w, "rev-parse", "HEAD^"), tip)
        text = (self.w / "src/shared.py").read_text()
        self.assertIn("v0 = 'newer'", text)
        self.assertIn("v8 = 'worker'", text)
        seen = (self.p / "seen").read_text()
        self.assertIn("+v8 = 'worker'", seen)
        self.assertNotIn("v0 = 0", seen)

    @patch.object(h.fleet, "run", return_value={})
    def test_colliding_edits_go_back_to_the_worker(self, dispatch):
        tip = self.moved_integration(lambda lines: "".join(lines[:8] + ["v8 = 'newer'\n"]))
        h.run(self.p)
        self.assertEqual(self.status(), "ready")
        self.assertIn("Reapply the change", h.read(self.p / "state.json")["tasks"]["test"]["review_feedback"]["reason"])
        self.assertEqual(self.git(self.w, "rev-parse", "HEAD"), tip)
        self.assertEqual(self.git(self.w, "status", "--porcelain"), "")

    @patch.object(h.fleet, "run", return_value={})
    def test_only_the_listed_task_may_change_an_extra_file(self, dispatch):
        config, policy = h.read(self.p / "config.json"), h.read(self.p / "handoff.json")
        task = h.read(self.p / "state.json")["tasks"]["test"]
        extra = Path(task["worktree"]) / "src/cases.json"
        extra.write_text("{}\n")
        for files in ({}, {"other": ["src/cases.json"]}, {"test": ["src/case.json"]}):
            with self.assertRaises(h.Correctable):
                h.snapshot(config, "test", task, dict(policy, files=files))
        paths, _ = h.snapshot(config, "test", task, dict(policy, files={"test": ["src/cases.json"]}))
        self.assertIn("src/cases.json", paths)

    @patch.object(h.fleet, "run", return_value={})
    def test_failed_checks_with_a_changed_tree_stop(self, dispatch):
        policy = self.p / "handoff.json"
        h.save(policy, dict(h.read(policy), repair_once=True))
        self.script("check-patch", "echo x > src/stray.py; git add src/stray.py; exit 1")
        with self.assertRaises(subprocess.CalledProcessError):
            h.run(self.p)
        self.assertEqual(self.status(), "review")

    @patch.object(h.fleet, "run", return_value={})
    def test_budget_stop_resumes_once(self, dispatch):
        policy = self.p / "handoff.json"

        def stop(evidence):
            state = h.read(self.p / "state.json")
            state["tasks"]["test"].update(state="blocked", evidence=evidence)
            h.save(self.p / "state.json", state)
            h.run(self.p)
            return self.status()

        spent = "Exit 1. Inspect x.log. Budget stop (turns). Review prior logs."
        self.assertEqual(stop(spent), "blocked")  # opt-in
        h.save(policy, dict(h.read(policy), repair_once=True))
        self.assertEqual(stop("Exit 1. Inspect x.log."), "blocked")
        self.assertEqual(stop("Operator hold. Budget stop (turns)."), "blocked")
        self.assertEqual(stop(spent), "ready")
        self.assertEqual(h.read(self.p / "state.json")["tasks"]["test"]["review_feedback"]["previous"], str(self.u))
        self.assertEqual(stop(spent), "blocked")

    def test_a_withdrawn_task_is_never_restarted(self):
        policy = self.p / "handoff.json"
        h.save(policy, dict(h.read(policy), repair_once=True))
        state = h.read(self.p / "state.json")
        state["tasks"]["test"].update(state="ready", depends=[])
        h.save(self.p / "state.json", state)
        item = {k: state["tasks"]["test"][k] for k in ("priority", "lane", "depends", "objective", "acceptance")}
        h.save(self.p / "roadmap.json", [dict(id="goal", title="Goal", owner="engineering", next=dict(item, id="test"))])
        h.fleet.run(self.p, "withdraw", dict(id="test", reason="Exit 1. Budget stop (turns)."))
        with patch.object(h.fleet.supervisor, "start") as start:
            for _ in range(2):
                h.run(self.p)
        start.assert_not_called()
        self.assertEqual(self.status(), "blocked")
        self.assertEqual(h.fleet.run(self.p, "roadmap")["queued"], [])

    def ledger(self):
        return h.read(self.p / "state.json")["tasks"]["test"]

    def task(self, **fields):
        state = h.read(self.p / "state.json")
        state["tasks"]["test"].update(fields)
        h.save(self.p / "state.json", state)

    def finished_again(self):
        self.task(state="review", evidence="Exit 0. Inspect test-" + "c"*24 + ".log")

    def refused(self, message, key="test", reason="It fails on a phone"):
        """A refusal says why and leaves the ledger and the approvals as they were."""
        files = [self.p / name for name in ("state.json", "approvals.json") if (self.p / name).exists()]
        before = [file.read_bytes() for file in files]
        with self.assertRaisesRegex(ValueError, message):
            h.send_back(self.p, key, reason)
        self.assertEqual([file.read_bytes() for file in files], before)

    @patch.object(h.fleet.supervisor, "start", return_value="handle")
    def test_a_task_sent_back_gets_the_feedback_of_a_refused_review(self, start):
        policy = self.p / "handoff.json"
        h.save(policy, dict(h.read(policy), repair_once=True))
        self.task(depends=[])
        self.script("review-patch", """echo '{"accept":false,"reason":"missing tests"}'""")
        with patch.object(h.fleet, "run", return_value={}):
            h.run(self.p)
            theirs = self.ledger()
            self.finished_again()
            h.run(self.p)
        self.assertEqual((theirs["state"], self.status()), ("ready", "blocked"))  # its one repair is used
        self.assertEqual(h.send_back(self.p, "test", " missing tests\n"), dict(sent_back="test", previous=str(self.u)))
        ours = self.ledger()
        self.assertEqual([ours[k] for k in ("state", "review_feedback")], [theirs[k] for k in ("state", "review_feedback")])
        self.assertEqual((ours.keys(), ours["evidence"]), (theirs.keys(), "Sent back: missing tests"))
        self.assertEqual((self.p / "state.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual(h.fleet.run(self.p, "dispatch", apply=True)["dispatched"], ["test"])
        self.assertEqual(start.call_args.args[3]["review_feedback"], ours["review_feedback"])

    def test_only_a_finished_attempt_can_be_sent_back(self):
        for state in ("ready", "launching", "running", "uncertain", "done"):
            self.task(state=state)
            self.refused("Only a task in review or blocked")
        for state in ("review", "blocked"):
            self.task(state=state)
            self.refused("Unknown task ID", key="other")
            for reason in ("", " \n", "x" * 4001):
                self.refused("nonempty text up to 4000", reason=reason)
            for gone in (dict(attempt=None), dict(pid=None), dict(worktree=None), dict(worktree=str(self.p / "gone"))):
                before = self.ledger()
                self.task(**gone)
                self.refused("no finished attempt")
                self.task(**before)
            self.task(pid=h.os.getpid())
            self.refused("may still be alive")
            self.task(pid=99999999)
            h.send_back(self.p, "test", "x" * 4000)
            self.assertEqual(self.status(), "ready")

    def test_a_task_in_an_unfinished_merge_is_not_sent_back(self):
        (self.p / "publish.py").write_text("raise SystemExit(1)")
        with self.assertRaises(subprocess.CalledProcessError):
            h.run(self.p)
        self.assertEqual(self.status(), "review")
        self.refused("part of a merge")
        pending = self.p / "handoff-pending.json"
        h.save(pending, dict(h.read(pending), tasks=dict(other={})))
        h.send_back(self.p, "test", "Broken")
        self.assertEqual(self.status(), "ready")

    def test_nothing_is_sent_back_while_the_handoff_service_works(self):
        check, tried = h.check_patch, []

        def checks(*args):
            self.refused("handoff service is working")
            tried.append(True)
            return check(*args)

        with patch.object(h, "check_patch", side_effect=checks):
            h.run(self.p)
        self.assertEqual((tried, self.status()), ([True], "done"))

    @patch.object(h.fleet, "run", return_value={})
    def test_the_service_cannot_start_before_both_files_are_written(self, dispatch):
        h.save(self.p / "handoff.json", dict(h.read(self.p / "handoff.json"), approval=["src/a.py"]))
        h.run(self.p)
        save, written = h.save, []

        def write(path, rows):
            for name in (".handoff.lock", ".lock"):
                with (self.p / name).open("a") as lock, self.assertRaises(BlockingIOError):
                    h.fcntl.flock(lock, h.fcntl.LOCK_EX | h.fcntl.LOCK_NB)
            written.append(path.name)
            save(path, rows)

        with patch.object(h, "save", side_effect=write):
            h.send_back(self.p, "test", "Broken")
        self.assertEqual(written, ["approvals.json", "state.json"])  # a crash in between leaves the change refused

    @patch.object(h.fleet, "run", return_value={})
    def test_an_approval_ends_when_the_change_is_sent_back(self, dispatch):
        h.save(self.p / "handoff.json", dict(h.read(self.p / "handoff.json"), approval=["src/a.py"]))
        h.run(self.p)
        h.approve(self.p, "test")
        first = h.read(self.p / "approvals.json")["test"]["digest"]
        h.send_back(self.p, "test", "It fails on a phone")
        self.assertEqual(h.waiting(self.p, {}), {})
        self.finished_again()  # the worker hands in the same change, so its digest is the approved one
        h.run(self.p)
        self.assertEqual((self.status(), self.git(self.w, "rev-parse", "HEAD")), ("blocked", self.base))
        self.assertIn("It fails on a phone", self.ledger()["evidence"])
        (self.u / "src/a.py").write_text("a = 3\n")
        self.finished_again()
        h.run(self.p)
        row = h.read(self.p / "approvals.json")["test"]
        self.assertEqual((self.status(), self.git(self.w, "rev-parse", "HEAD")), ("review", self.base))
        self.assertNotEqual(row["digest"], first)
        self.assertFalse({"approved", "refused"} & row.keys())
        h.approve(self.p, "test")
        h.run(self.p)
        self.assertEqual(self.status(), "done")

    def test_the_command_prints_one_line_or_one_sentence(self):
        fleets = self.p / "home/.config/agent-ops-kit/fleet"
        fleets.mkdir(parents=True)
        (fleets / "sample").symlink_to(self.p)

        def command(reason, **names):
            names = dict(dict(PROJECT="sample", ID="test"), **names)
            result = subprocess.run(["make", "-s", "fleet-send-back", *(f"{k}={v}" for k, v in names.items())], text=True,
                                    cwd=Path(h.__file__).parents[1], env=dict(h.os.environ, HOME=str(self.p / "home")),
                                    input=reason, capture_output=True)
            return result.returncode, result.stdout, result.stderr.splitlines()[:1]

        before = (self.p / "state.json").read_bytes()
        for reason, names, message in (("", {}, "Expected nonempty text up to 4000 characters"),
                                       ("Broken", dict(ID="other"), "Unknown task ID"),
                                       ("Broken", dict(PROJECT="other"), "Check the project and its ledger")):
            code, out, error = command(reason, **names)
            self.assertEqual((bool(code), out, error), (True, "", ["fleet-send-back: " + message]))
        self.assertEqual((self.p / "state.json").read_bytes(), before)
        self.assertEqual(command("It fails on a phone\n"),
                         (0, json.dumps(dict(sent_back="test", previous=str(self.u))) + "\n", []))
        self.assertEqual(self.ledger()["review_feedback"], dict(previous=str(self.u), reason="It fails on a phone"))

    @patch.object(h.fleet, "run", return_value={})
    def test_out_of_scope_change_gets_one_correction(self, dispatch):
        policy = self.p / "handoff.json"
        h.save(policy, dict(h.read(policy), repair_once=True))
        (self.u / "config.py").write_text("x = 1\n")
        for expected in ("ready", "blocked"):
            h.run(self.p)
            self.assertEqual(self.status(), expected)
            state = h.read(self.p / "state.json")
            self.assertIn("config.py", state["tasks"]["test"]["review_feedback"]["reason"])
            state["tasks"]["test"]["state"] = "review"
            state["tasks"]["test"]["evidence"] = "Exit 0. Inspect test-" + "c"*24 + ".log"
            h.save(self.p / "state.json", state)
        self.assertFalse((self.p / "steps").exists())
        self.assertFalse((self.p / "reviews").exists())
        self.assertEqual(self.git(self.w, "rev-parse", "HEAD"), self.base)

    @patch.object(h.fleet, "run", return_value={})
    def test_an_exact_hidden_file_and_the_proof_a_project_names(self, dispatch):
        policy = self.p / "handoff.json"
        (self.u / ".tool").mkdir()
        (self.u / ".tool/rollback.json").write_text("{}\n")
        h.save(policy, dict(h.read(policy), prefixes=["src/", ".tool/"], extensions=[".py", ".json"]))
        h.run(self.p)
        self.assertEqual(self.status(), "blocked")
        state = h.read(self.p / "state.json")
        state["tasks"]["test"].update(state="review", evidence="Exit 0. Inspect test-" + "c"*24 + ".log")
        h.save(self.p / "state.json", state)
        h.save(policy, dict(h.read(policy), files=dict(test=[".tool/rollback.json"]), verified="full test suites"))
        h.run(self.p)
        self.assertEqual(self.status(), "done")
        self.assertIn(", full test suites verified at ",
                      h.read(self.p / "state.json")["tasks"]["test"]["evidence"])
        receipt = next(row for row in map(h.read, self.p.glob("handoff-*.json")) if "reviews" in row)
        self.assertRegex(receipt["reviews"]["test"], "^sha256:[0-9a-f]{64}$")
        self.assertNotIn("sha256:", h.read(self.p / "state.json")["tasks"]["test"]["evidence"])

    def large(self, size, lines=1):
        """A released file of exactly this size, in which the worker changed the first lines."""
        file, rest = "src/large.py", ("a = 1\n" * (size // 6 + 1))[:size - 6 * lines - 1] + "\n"
        (self.w / file).write_text("a = 0\n" * lines + rest)
        self.git(self.w, "add", file)
        self.git(self.w, "commit", "-m", "large file")
        base = self.git(self.w, "rev-parse", "HEAD")
        self.git(self.u, "reset", "-q", "--hard", base)
        (self.u / file).write_text("a = 2\n" * lines + rest)
        self.assertEqual((self.u / file).stat().st_size, size)
        config, policy = h.read(self.p / "config.json"), h.read(self.p / "handoff.json")
        task = dict(h.read(self.p / "state.json")["tasks"]["test"], base=base)
        return lambda **files: h.snapshot(config, "test", task, dict(policy, files={key: [file] for key in files}))

    def too_large(self, size, limit):
        return self.assertRaisesRegex(h.Correctable, f"src/large.py has {size} bytes, the limit is {limit}")

    def test_a_large_file_the_task_lists_passes(self):
        for size in (1200000, 2000000):
            paths, change = self.large(size)(test=True)
            self.assertIn("src/large.py", paths)
            self.assertLess(len(change), 1000)

    def test_a_listed_file_has_a_limit_too(self):
        with self.too_large(2000001, 2000000):
            self.large(2000001)(test=True)

    def test_a_large_file_nobody_listed_is_refused(self):
        self.assertIn("src/large.py", self.large(512000)()[0])
        with self.too_large(512001, 512000):
            self.large(512001)()

    def test_a_large_file_listed_for_another_task_is_refused(self):
        with self.too_large(1200000, 512000):
            self.large(1200000)(other=True)

    def test_a_large_file_does_not_allow_a_large_patch(self):
        with self.assertRaisesRegex(ValueError, "Unsupported diff"):
            self.large(1200000, lines=10000)(test=True)

    @patch.object(h.fleet, "run", return_value={})
    def test_a_large_file_is_combined_and_only_its_diff_is_reviewed(self, dispatch):
        self.script("review-patch", """cat > "$(dirname "$0")/seen"; echo '{"accept":true,"reason":"covered"}'""")
        tip = self.moved_integration(lambda lines: "".join(["v0 = 'newer'\n"] + lines[1:]), count=80000)
        h.save(self.p / "handoff.json", dict(h.read(self.p / "handoff.json"), files={"test": ["src/shared.py"]}))
        h.run(self.p)
        self.assertEqual(self.status(), "done")
        self.assertEqual(self.git(self.w, "rev-parse", "HEAD^"), tip)
        text = (self.w / "src/shared.py").read_text()
        self.assertGreater(len(text), 1100000)
        self.assertTrue(text.startswith("v0 = 'newer'\n") and text.endswith("v8 = 'worker'\n"))
        self.assertIn("+v8 = 'worker'", (self.p / "seen").read_text())
        self.assertLess((self.p / "seen").stat().st_size, 2000)

    @patch.object(h.fleet, "run", return_value={})
    def test_only_a_listed_script_that_was_executable_may_stay_so(self, dispatch):
        config, policy = h.read(self.p / "config.json"), h.read(self.p / "handoff.json")
        task = h.read(self.p / "state.json")["tasks"]["test"]
        script = self.u / "src/a.py"
        script.chmod(0o755)
        listed = dict(policy, files=dict(test=["src/a.py"]))
        for rules in (policy, listed):  # it was not executable in the baseline
            with self.assertRaises(h.Correctable):
                h.snapshot(config, "test", task, rules)
        self.git(self.w, "update-index", "--chmod=+x", "src/a.py")
        self.git(self.w, "commit", "-m", "executable")
        base = self.git(self.w, "rev-parse", "HEAD")
        self.git(self.u, "stash")
        self.git(self.u, "reset", "--hard", base)
        script.write_text("a = 4\n")
        script.chmod(0o755)
        task = dict(task, base=base)
        with self.assertRaises(h.Correctable):
            h.snapshot(config, "test", task, policy)
        self.assertIn("src/a.py", h.snapshot(config, "test", task, listed)[0])

    def test_publish_resume(self):
        (self.p/"publish.py").write_text("raise SystemExit(1)")
        with self.assertRaises(subprocess.CalledProcessError):
            h.run(self.p)
        self.assertEqual(self.status(), "review")
        h.save(self.p/"published.json", h.read(self.p/"candidate.json"))
        (self.p/"publish.py").write_text("")
        h.run(self.p)
        self.assertEqual(self.status(), "done")
        self.assertEqual(len((self.p/"steps").read_text().splitlines()), 3)

    def test_unsafe_file(self):
        (self.u/"src/.env").write_text("fake")
        h.run(self.p)
        self.assertEqual(self.status(), "blocked")

    def test_pause(self):
        for name, key, value in [("state", "paused", True), ("handoff", "enabled", False)]:
            path = self.p / (name + ".json")
            original = h.read(path)
            h.save(path, {**original, key: value})
            h.run(self.p)
            self.assertEqual(self.status(), "review")
            h.save(path, original)

    def test_stale(self):
        (self.w / "src/test.py").write_text("other")
        self.git(self.w, "add", ".")
        self.git(self.w, "commit", "-m", "other")
        h.save(self.p / "candidate.json", dict(status="verified", revision=self.git(self.w, "rev-parse", "HEAD")))
        h.run(self.p)
        self.assertEqual(self.status(), "blocked")

    def test_alert(self):
        self.script("check-patch", "exit 1")
        for _ in range(2):
            with self.assertRaises(subprocess.CalledProcessError):
                h.run(self.p)
        with self.assertRaisesRegex(RuntimeError, "inspection"):
            h.run(self.p)
        self.assertEqual(h.read(self.p / "handoff-alert.json")["attempts"], 2)

    @patch.object(h.fleet, "run", return_value={})
    def test_one_repair(self, dispatch):
        policy = self.p / "handoff.json"
        h.save(policy, dict(h.read(policy), repair_once=True))
        self.script("review-patch", """echo '{"accept":false,"reason":"missing tests"}'""")
        h.run(self.p)
        self.assertEqual(self.status(), "ready")
        state = h.read(self.p / "state.json")
        state["tasks"]["test"]["state"] = "review"
        h.save(self.p / "state.json", state)
        h.run(self.p)
        self.assertEqual(self.status(), "blocked")

    def test_review_unavailable(self):
        self.script("review-patch", "exit 1")
        with self.assertRaisesRegex(RuntimeError, "adapter failed"):
            h.run(self.p)
        self.assertEqual(self.status(), "review")
        self.assertFalse((self.p / "steps").exists())

    def test_preparation_retries_once(self):
        self.script("staging-runner", 'echo "$1" >> ../steps; exit 1')
        for _ in range(2):
            with self.assertRaises(subprocess.CalledProcessError):
                h.run(self.p)
        with self.assertRaisesRegex(ValueError, "verification missing"):
            h.run(self.p)
        self.assertEqual((self.p / "steps").read_text().splitlines(), ["prepare", "prepare"])
        self.assertFalse((self.p / "published.json").exists())

    def test_switch_failure(self):
        self.script("staging-runner", 'echo "$1" >> ../steps; test "$1" != switch')
        with self.assertRaises(subprocess.CalledProcessError):
            h.run(self.p)
        with self.assertRaisesRegex(ValueError, "verification missing"):
            h.run(self.p)
        self.assertEqual((self.p / "steps").read_text().splitlines(), ["prepare", "switch", "recover"])
        self.assertFalse((self.p / "published.json").exists())

    def test_manual_staging(self):
        with (self.p / ".staging.lock").open("a") as lock:
            h.fcntl.flock(lock, h.fcntl.LOCK_EX)
            h.run(self.p)
        self.assertEqual(self.status(), "review")
        self.assertFalse((self.p / "handoff-alert.json").exists())
