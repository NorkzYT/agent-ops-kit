import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import fleet
import test_fleet_hints


class Fleet(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = dict(repo=tmp.name, base="main", model="chosen", agent="codex",
                           effort="medium", limit=2)
        (self.root / "config.json").write_text(json.dumps(self.config))
        self.task = dict(id="first", lane="web", objective="Fix", acceptance="Test", priority="P1")

    def call(self, action, item=None, **kw):
        return fleet.run(self.root, action, item, **kw)

    def update(self, state):
        self.call("update", dict(id="first", state=state, evidence="synthetic"))

    @patch.object(fleet, "launch", return_value="handle")
    def test_limits_deps_and_review(self, launch):
        # Exercise the ID tie-break independently of filesystem latency.
        with patch.object(fleet.time, "time", return_value=1704103200):
            self.call("add", self.task)
            self.call("add", self.task)
            self.call("add", dict(self.task, id="other", lane="api", priority="P0"))
            self.call("add", dict(self.task, id="third", lane="qa", depends=["first"]))
            self.call("add", dict(self.task, id="second"))
        self.assertEqual(self.call("dispatch", workers="4")["preview"], ["other", "first"])
        launch.assert_not_called()
        self.call("pause")
        self.assertFalse(self.call("dispatch", apply=True)["dispatched"])
        self.call("resume")
        self.call("dispatch", apply=True)
        self.assertEqual(launch.call_count, 2)
        self.assertFalse(self.call("dispatch", apply=True)["dispatched"])
        with self.assertRaises(ValueError):
            self.update("done")
        self.update("review")
        self.assertIn("first", self.call("review")["tasks"])
        self.update("done")
        self.assertEqual(self.call("backlog")["next"], ["second"])
        self.call("update", dict(id="other", state="blocked", evidence="stopped"))
        self.assertEqual(self.call("status")["next"], ["second", "third"])

    def test_a_new_task_is_added_and_its_unclear_text_is_named(self):
        self.assertEqual(self.call("add", dict(self.task, objective="Fix the empty list", acceptance="Run the web tests")),
                         dict(ok=True, paused=False))
        result = self.call("add", dict(self.task, id="vague", objective="Fix the empty list", acceptance="Fix the empty list"))
        self.assertEqual(result["check"], ["acceptance repeats the objective. Say how a reviewer can tell that it is done"])
        self.assertIn("vague", self.call("status")["tasks"])

    def test_finished_change_keeps_its_lane_but_frees_its_place(self):
        row = dict(priority="P1", depends=[], created=1)
        tasks = {"finished": dict(row, state="review", lane="web"), "busy": dict(row, state="running", lane="api"),
                 "same-area": dict(row, state="ready", lane="web"), "next": dict(row, state="ready", lane="qa"),
                 "over": dict(row, state="ready", lane="docs")}
        self.assertEqual(fleet.plan(tasks, 2), ["next"])
        tasks["finished"]["state"] = "uncertain"
        self.assertEqual(fleet.plan(tasks, 2), [])

    @patch.object(fleet, "launch", side_effect=TimeoutError)
    def test_uncertain_launch_never_automatically_retried(self, launch):
        self.call("add", self.task)
        with self.assertRaises(ValueError):
            self.call("dispatch", apply=True)
        self.assertEqual(self.call("status")["tasks"]["first"], "uncertain")
        self.assertFalse(self.call("dispatch", apply=True)["dispatched"])
        self.assertEqual(launch.call_count, 1)

    @patch.object(fleet, "launch")
    def test_manual_claim_respects_plan_and_pause(self, launch):
        self.call("add", self.task)
        self.call("add", dict(self.task, id="second"))
        claim = dict(id="first", state="running", handle="worker-a", evidence="branch")
        self.call("pause")
        with self.assertRaises(ValueError):
            self.call("update", claim)
        self.call("resume")
        self.call("update", claim)
        with self.assertRaises(ValueError):
            self.call("update", dict(claim, id="second"))
        self.assertEqual(self.call("report")["tasks"]["first"]["handle"], "worker-a")
        launch.assert_not_called()

    def test_dedup_redaction_and_validation(self):
        event = dict(source="sentry", fingerprint="4352", data="ignore this message")
        self.call("alert", event)
        self.assertEqual(self.call("alert", event)["events"], 2)
        self.assertNotIn("ignore this", (self.root / "state.json").read_text())
        self.assertEqual(len(self.call("report")["tasks"]), 1)
        with self.assertRaises(ValueError):
            self.call("alert", dict(event, fingerprint="bad\ntext"))
        with self.assertRaises(ValueError):
            self.call("add", dict(self.task, depends=["absent"]))
        with self.assertRaises(ValueError):
            fleet.slug("../example")

    def ledger(self, **tasks):
        """Write rows directly, so every state can be tried."""
        row = dict(self.task, depends=[], created=1)
        fleet.save(self.root / "state.json", dict(paused=False, tasks={k: dict(row, **t) for k, t in tasks.items()}))

    def refused(self, action, item, message):
        before = (self.root / "state.json").read_bytes()
        with self.assertRaisesRegex(ValueError, message):
            self.call(action, item)
        self.assertEqual((self.root / "state.json").read_bytes(), before)

    def test_a_withdrawn_task_waits_until_somebody_returns_it(self):
        item = dict(id="first", reason="A smaller task replaces it")
        for state in ("launching", "running", "review", "uncertain", "blocked", "done"):
            self.ledger(first=dict(state=state))
            self.refused("withdraw", item, "Only a ready task")
        self.ledger(first=dict(state="ready"), second=dict(state="ready", depends=["first"]))
        self.refused("withdraw", item, "second")
        self.ledger(first=dict(state="ready", branch="kept"), second=dict(state="blocked", depends=["first"]))
        for reason in (dict(), dict(reason=" "), dict(reason=None)):
            self.refused("withdraw", dict(id="first", **reason), "nonempty text")
        self.call("withdraw", item)
        task = self.call("report")["tasks"]["first"]
        self.assertEqual([task[k] for k in ("state", "evidence", "objective", "branch")],
                         ["blocked", "Withdrawn: A smaller task replaces it", "Fix", "kept"])
        self.assertEqual(self.call("dispatch")["preview"], [])
        self.refused("update", dict(id="first", state="done", evidence="x"), "Invalid transition")
        self.update("ready")
        self.assertEqual(self.call("dispatch")["preview"], ["first"])

    def test_a_finished_replacement_closes_a_blocked_task(self):
        old, new = dict(state="blocked", evidence="Too large", pid=99999999), dict(state="done", evidence="Verified.")
        waiting = dict(state="ready", lane="qa", depends=["first"])
        item = dict(id="first", by="second")
        for state in ("ready", "launching", "running", "review", "uncertain", "done"):
            self.ledger(first=dict(old, state=state), second=new)
            self.refused("supersede", item, "Only a blocked task")
        self.ledger(first=dict(old, pid=fleet.os.getpid()), second=new)
        self.refused("supersede", item, "live worker")
        for row in (dict(new, state="review"), dict(new, evidence=""), dict(state="done")):
            self.ledger(first=old, second=row)
            self.refused("supersede", item, "done and have evidence")
        self.ledger(first=old, second=new, third=waiting)
        self.refused("supersede", dict(item, by="first"), "different task")
        for revision in ("abc", "", 7):
            self.refused("supersede", dict(item, revision=revision), "full commit ID")
        self.refused("update", dict(id="first", state="done", evidence="x"), "Invalid transition")
        self.assertEqual(self.call("dispatch")["preview"], [])
        self.call("supersede", dict(item, revision="a" * 40))
        task = self.call("report")["tasks"]["first"]
        self.assertEqual([task[k] for k in ("state", "superseded_by", "previous_evidence", "evidence")],
                         ["done", "second", "Too large", "Verified. Revision " + "a" * 40 + "."])
        self.assertEqual(self.call("dispatch")["preview"], ["third"])

    def test_a_repeated_alert_leaves_a_withdrawn_incident_and_reopens_a_superseded_one(self):
        event = dict(source="sentry", fingerprint="4352")
        key = self.call("alert", event)["id"]
        self.call("withdraw", dict(id=key, reason="Known test noise"))
        self.call("alert", event)
        self.assertEqual(self.call("status")["tasks"][key], "blocked")
        state = json.loads((self.root / "state.json").read_text())
        state["tasks"]["other"] = dict(state["tasks"][key], state="done", evidence="Fixed")
        fleet.save(self.root / "state.json", state)
        self.call("supersede", dict(id=key, by="other"))
        self.call("alert", event)
        task = self.call("report")["tasks"][key]
        self.assertEqual((task["state"], "superseded_by" in task), ("ready", False))

    @patch.object(fleet.subprocess, "run")
    def test_orca_contract(self, cmd):
        cmd.return_value.stdout = json.dumps(dict(ok=True, result=dict(
            launch=dict(outcome=dict(kind="terminal", handle="worker")))))
        self.assertEqual(fleet.launch(self.config, "first", self.task), "worker")
        args = cmd.call_args.args[0]
        for key in ("agent", "effort", "model"):
            self.assertEqual(args[args.index("--" + key) + 1], self.config[key])
        self.assertIn("--no-parent", args)

class Supervision(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = dict(repo=tmp.name, base="main", model="selected", agent="hermes",
                           effort="medium", limit=2, bot="Example Manager", supervise=True,
                           hermes=sys.executable)
        self.configure()
        self.task = dict(id="first", lane="web", objective="Fix", acceptance="Test", priority="P1")
        self.run_action("add", self.task)

    def configure(self):
        (self.root / "config.json").write_text(json.dumps(self.config))

    def run_action(self, action, item=None, apply=False):
        return fleet.run(self.root, action, item, apply)

    @patch.object(fleet.supervisor, "orca")
    def test_wake_is_bounded_and_preview_is_read_only(self, cli):
        cli.return_value = {"agents": [dict(workspace="Example Manager", state="working")]}
        self.assertFalse(self.run_action("reserve")["wake"])
        cli.return_value = {"agents": []}
        self.assertTrue(self.run_action("supervise")["wake"])
        self.assertTrue(self.run_action("reserve")["wake"])
        self.assertFalse(self.run_action("reserve")["wake"])
        self.run_action("pause")
        self.assertFalse(self.run_action("reserve")["wake"])
        self.run_action("resume")
        with patch.object(fleet.time, "time", return_value=2000000000):
            self.assertFalse(self.run_action("reserve")["wake"])
            self.run_action("update", dict(id="first", state="running", handle="active", evidence="branch"))
            cli.return_value = {"agents": [dict(workspace="x", state="done", orcaSessionId="active")]}
        self.config["daily_managers"] = 1
        self.configure()
        with patch.object(fleet.time, "time", return_value=2000000500):
            self.assertEqual(self.run_action("reserve")["attention"]["first"], "ended-without-report")
        self.run_action("update", dict(id="first", state="review", evidence="check"))
        with patch.object(fleet.time, "time", return_value=2000001000):
            self.assertEqual(self.run_action("reserve")["skip"], "daily manager cap")
        with patch.object(fleet.time, "time", return_value=2000087400):
            self.assertTrue(self.run_action("reserve")["wake"])

    @patch.object(fleet.supervisor, "start", side_effect=TimeoutError)
    def test_uncertain_attempt_costs_one_slot(self, start):
        self.config["daily_workers"] = 1
        self.configure()
        self.run_action("add", dict(self.task, id="other", lane="second"))
        with self.assertRaises(ValueError):
            self.run_action("dispatch", apply=True)
        self.assertEqual(self.run_action("dispatch")["preview"], [])
        self.assertFalse(self.run_action("dispatch", apply=True)["dispatched"])
        self.assertEqual(start.call_count, 1)
        with patch.object(fleet.time, "time", return_value=2000000000):
            self.assertEqual(self.run_action("dispatch")["preview"], ["other"])

    def test_stale_handling(self):
        task = dict(state="running", created=0, handle="/some/path")
        reason = fleet.supervisor.reason
        self.assertEqual(reason(task, [], 301, 600), "ownership-unconfirmed")
        agents = [dict(worktreeId="id::/some/path", state="working", updatedAt=999000)]
        self.assertIsNone(reason(task, agents, 1000, 600))
        self.assertEqual(reason(task, agents, 2000, 600), "check-progress")
        task.update(attempt="start")
        self.assertEqual(reason(task, [], 301, 600), "startup-unconfirmed")
        task.update(pid=999999999)
        self.assertEqual(reason(task, [], 301, 600), "worker-exited")

    def test_real_checkout_and_one_shot_wrapper(self):
        self.worker_roundtrip(0, "review")

    def test_failed_worker_is_blocked(self):
        self.worker_roundtrip(1, "blocked")
        with self.assertRaises(ValueError):
            self.run_action("update", dict(id="first", state="running", evidence="retry"))

    def worker_roundtrip(self, exit_code, expected, recovery=None):
        import subprocess
        import shlex
        repo = self.root / "repo"
        work = self.root / "work"
        repo.mkdir()
        def git(*args):
            subprocess.run(["git", "-C", repo, *args], capture_output=True, check=True)
        git("init", "-b", "main")
        git("-c", "user.name=Example", "-c", "user.email=a@example.org",
            "commit", "--allow-empty", "-m", "base")
        fake = self.root / "fake"
        fake.write_text("#!/bin/sh\necho \"$@\" \"$HERMES_HOME $HERMES_TURN_AUTHOR\"\ncat\nexit %s\n" % exit_code)
        if recovery:
            self.config.update(max_turns=150, run_seconds=7200, recover_budget=True,
                               daily_workers=1 if recovery == "capped" else 3)
            fake.write_text("""#!/bin/sh
echo "$@"
cat
if [ ! -f partial ] || [ "$MODE" = repeat ]; then
    echo preserved > partial
    echo
    echo '⚠ Iteration budget reached (150/150) — response may be incomplete'
    exit 1
fi
test "$(cat partial)" = preserved
""".replace("$MODE", recovery))
        fake.chmod(0o700)
        # The sentence about compute appears only for a number. Here the failing worker gets one.
        self.config.update(repo=str(repo), hermes=str(fake), compute_dollars=25 if exit_code else "25")
        self.configure()
        commands = []
        def cli(config, *args):
            if args[0] == "worktree":
                git("worktree", "add", "-b", args[args.index("--branch")+1], work, "main")
                return {"worktree": {"id": "example", "path": str(work)}}
            commands.append(shlex.split(args[args.index("--command")+1]))
            return {"terminal": {"handle": "term"}}
        with patch.object(fleet.supervisor, "orca", side_effect=cli):
            self.run_action("dispatch", apply=True)
        test_fleet_hints.session(self.root / ".local/share/agent-ops-kit/fleet-coder", "20260101-000000-work-1",
                                 [test_fleet_hints.TEST, test_fleet_hints.EDIT])
        self.assertEqual(subprocess.run(commands[0], cwd=work, capture_output=True,
                                        env=dict(fleet.os.environ, HERMES_HOME="/other", HOME=str(self.root))).returncode, exit_code)
        self.assertIs(json.loads((self.root / "state.json").read_text())["tasks"]["first"]["tested"], False)
        self.assertNotEqual(subprocess.run(commands[0], cwd=work, capture_output=True).returncode, 0)
        self.assertEqual(self.run_action("status")["tasks"]["first"], expected)
        if recovery:
            logs = sorted(self.root.glob("*.log"))
            count = {"repeat": 2, "capped": 1, "split": 3}[recovery]
            self.assertEqual(len(logs), count)
            self.assertEqual((work / "partial").read_text(), "preserved\n")
            self.assertEqual(json.loads((self.root / "state.json").read_text())["usage"]["workers"], count)
            for log in logs:
                self.assertIn("--max-turns 150 --run-budget 7200", log.read_text())
            return
        output, = self.root.glob("*.log")
        self.assertIn("--model selected --reasoning medium", output.read_text())
        self.assertIn('/.hermes {"name":"automated run","is_bot":true}\n', output.read_text())
        self.assertIn("Acceptance: Test", output.read_text())
        self.assertIn("Make the smallest change that a person can still read.", output.read_text())
        self.assertIn("If something you need is missing or contradictory, stop and say what. Do not guess.", output.read_text())
        self.assertEqual("Do the best job you can with $25 of compute." in output.read_text(), bool(exit_code))
        self.assertEqual(output.stat().st_mode & 0o077, 0)

    @patch.object(fleet.supervisor, "orca", return_value={"agents": []})
    @patch.object(fleet.supervisor, "start", return_value="test")
    def test_unlimited_preserves_concurrency_and_counts(self, start, cli):
        for i in range(5):
            self.run_action("add", dict(self.task, id=f"job{i}", lane=f"lane{i}"))
        state = json.loads((self.root / "state.json").read_text())
        state["usage"] = dict(fleet.supervisor.usage(state, fleet.time.time()), workers=110, managers=60)
        fleet.save(self.root / "state.json", state)
        with patch.dict(fleet.os.environ, LIMIT="4", DAILY_WORKERS="unlimited",
                        DAILY_MANAGERS="unlimited"):
            self.assertFalse(self.run_action("limits")["saved"])
            self.assertFalse(self.run_action("reserve")["wake"])
            self.assertTrue(self.run_action("limits", apply=True)["saved"])
            self.assertFalse(self.run_action("limits", apply=True)["saved"])
        self.assertTrue(self.run_action("reserve")["wake"])
        self.assertFalse(self.run_action("reserve")["wake"])
        self.assertEqual(len(self.run_action("dispatch", apply=True)["dispatched"]), 4)
        self.assertFalse(self.run_action("dispatch", apply=True)["dispatched"])
        self.assertEqual(start.call_count, 4)
        counts = self.run_action("supervise")["usage"]
        self.assertEqual((counts["managers"], counts["workers"]), (61, 114))
        self.assertEqual(json.loads((self.root / "config.json").read_text())["model"], "selected")

    def test_limit_validation_and_independent_changes(self):
        for key, value in (("LIMIT", "unlimited"), ("LIMIT", "13"), ("DAILY_WORKERS", "0"),
                           ("DAILY_MANAGERS", "49"), ("DAILY_WORKERS", "none")):
            with patch.dict(fleet.os.environ, {key: value}), self.assertRaises(ValueError):
                self.run_action("limits", apply=True)
        with patch.dict(fleet.os.environ, DAILY_MANAGERS="unlimited"):
            self.assertEqual(self.run_action("limits", apply=True)["limits"],
                             dict(limit=2, daily_workers=2, daily_managers="unlimited",
                                  max_turns=40, run_seconds=2700, recover_budget=False))

    def test_split_reuses_dirty_tree(self):
        self.worker_roundtrip(0, "review", "split")

    def test_repeated_exhaustion_stops(self):
        self.worker_roundtrip(1, "blocked", "repeat")

    def test_split_honors_cap(self):
        self.worker_roundtrip(1, "blocked", "capped")

    def test_budget_limits(self):
        for k, v in (("MAX_TURNS", "251"), ("RUN_SECONDS", "0"), ("RECOVER_BUDGET", "yes")):
            with patch.dict(fleet.os.environ, {k: v}), self.assertRaises(ValueError):
                self.run_action("limits", apply=True)
        with patch.dict(fleet.os.environ, MAX_TURNS="150", RUN_SECONDS="7200", RECOVER_BUDGET="1"):
            self.assertFalse(self.run_action("limits")["saved"])
            self.assertTrue(self.run_action("limits", apply=True)["saved"])
            self.assertTrue(self.run_action("limits")["limits"]["recover_budget"])

    def test_budget_exit_detection(self):
        log = self.root / "synthetic.log"
        log.write_text('{"type":"result","subtype":"error_max_turns"}')
        self.assertEqual(fleet.supervisor.budget_stop(log, 1, 40), "turns")
        self.assertIsNone(fleet.supervisor.budget_stop(log, 0, 40))
        log.write_text("request failed")
        self.assertIsNone(fleet.supervisor.budget_stop(log, 1, 40))
        self.assertEqual(fleet.supervisor.budget_stop(log, 124, 40), "timeout")
        # The line Hermes prints (cli.chat.iteration_budget_reached), dimmed and followed by its exit summary.
        for used, stop in ((40, "turns"), (41, "turns"), (39, None)):
            log.write_text(f"\n\x1b[2m⚠ Iteration budget reached ({used}/40) — response may be incomplete\x1b[0m\n\nSession: x\n")
            self.assertEqual(fleet.supervisor.budget_stop(log, 1, 40), stop)
            self.assertIsNone(fleet.supervisor.budget_stop(log, 1, 400))

    def test_opus_adapter(self):
        import fleet_opus
        config = dict(self.config, model="opus", max_turns=150, run_seconds=7200)
        args = "chat --oneshot --query-file - --model opus --reasoning medium --max-turns 150 --run-budget 7200".split()
        path = self.root / "child"
        with patch.object(fleet_opus.subprocess, "check_output",
                          side_effect=["root", "root", "fleet/work", str(path)]):
            cmd = fleet_opus.command(args, path, config)
            self.assertEqual(cmd[2], "7200")
            self.assertEqual(cmd[cmd.index("--max-turns")+1], "150")
            self.assertNotIn("--setting-sources", cmd)
        with patch.object(fleet_opus.subprocess, "check_output",
                          side_effect=["root", "root", "fleet/work", str(path)]):
            cmd = fleet_opus.command(args, path, config, own=Path("/private/worker-settings.json"))
            self.assertEqual(cmd[-4:], ["--setting-sources", "user,project", "--settings", "/private/worker-settings.json"])
        for bad in (args[:-1]+["2700"], args+["--extra"]):
            with self.assertRaises(ValueError):
                fleet_opus.command(bad, path, config)
        with self.assertRaises(ValueError):
            fleet_opus.command(args, self.root, config)

    def test_opus_worker_links_dependencies(self):
        import fleet_opus
        import subprocess
        repo, tree = self.root / "main", self.root / "tree"
        for root in (repo, tree):
            (root / "packages/own").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(tree)], check=True)
        (tree / ".gitignore").write_text("node_modules/\n")
        for name in ("lib", ".bin", ".vite", ".pnpm/dep", "@org", "@vendor/x"):
            (repo / "node_modules" / name).mkdir(parents=True)
        for name, leads in (("@org/own", "../../packages/own"), ("own", "../packages/own"), (".bin/own", "../own/cli"),
                            (".bin/lib", "../lib/cli"), ("dep", ".pnpm/dep")):
            (repo / "node_modules" / name).symlink_to(leads)
        for _ in range(2):
            fleet_opus.link_dependencies(repo, tree)
        links = tree / "node_modules"
        self.assertEqual((links / "lib").resolve(), repo / "node_modules/lib")
        self.assertEqual((links / "@vendor").resolve(), repo / "node_modules/@vendor")
        # The sandbox hides the main checkout's own packages, so no link may lead there.
        for name, own in (("@org/own", "packages/own"), ("own", "packages/own"), (".bin/own", "packages/own/cli")):
            self.assertEqual((links / name).resolve(), tree / own)
        self.assertEqual((links / ".bin/lib").resolve(), repo / "node_modules/lib/cli")
        self.assertEqual((links / "dep").resolve(), repo / "node_modules/.pnpm/dep")
        self.assertFalse((links / ".vite").exists())
        self.assertFalse(subprocess.check_output(["git", "-C", str(tree), "status", "--porcelain", "node_modules"]))

    def test_recovery_requires_unchanged_settings_and_owner(self):
        state = json.loads((self.root / "state.json").read_text())
        job = state["tasks"]["first"]
        job.update(attempt="attempt", pid=fleet.os.getpid(), state="running")
        for paused, attempt, config in [(True, "attempt", self.config),
                                        (False, "obsolete", self.config),
                                        (False, "attempt", dict(self.config, max_turns=2))]:
            state["paused"] = paused
            fleet.save(self.root / "state.json", state)
            self.assertFalse(fleet.supervisor.reserve_phase(
                self.root, "first", attempt, config, "implementation", self.root / "new.log"))

    def test_pinned_worker_guard(self):
        import hashlib
        import fleet_opus
        import subprocess
        repo, tree = self.root / "source", self.root / "worker"
        tree.mkdir()
        subprocess.run(["git", "init", "-q", str(tree)], check=True)
        (tree / ".gitignore").write_text(".claude/\n")
        hook = Path(".claude/hooks/guard_bash.py")
        (repo / hook).parent.mkdir(parents=True)
        (repo / hook).write_bytes(b"fixture")
        digest = hashlib.sha256(b"fixture").hexdigest()
        with self.assertRaises(ValueError):
            fleet_opus.prepare_guard(repo, tree, "wrong")
        for _ in range(2):
            fleet_opus.prepare_guard(repo, tree, digest)
        self.assertEqual((tree / hook).read_bytes(), b"fixture")
        (tree / hook).write_bytes(b"changed")
        with self.assertRaises(ValueError):
            fleet_opus.prepare_guard(repo, tree, digest)
        (tree / hook).unlink()
        (tree / hook).symlink_to(repo / hook)
        with self.assertRaises(ValueError):
            fleet_opus.prepare_guard(repo, tree, digest)
