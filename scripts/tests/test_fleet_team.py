import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fleet_team as team


class TeamFixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "managers/handoffs"
        self.folder.mkdir(parents=True)
        (self.root / "config.json").write_text(json.dumps(dict(
            limit=4, bot="Engineer", supervise=True, daily_managers="unlimited")))
        (self.root / "state.json").write_text('{"paused":false,"tasks":{}}')
        (self.folder.parent / "team.json").write_text(json.dumps(dict(
            business="Business", marketing="Marketing", timezone="UTC", enabled=True)))
        self.listing = {"agents": []}
        team.handoff.flaw.cache_clear()
        for obj in [patch.object(team.supervisor, "orca", return_value=self.listing),
                    patch.object(team.handoff.work, "CONFIG", self.root / "work-push.json"),
                    patch.object(team.handoff.work, "scanner", return_value=["gitleaks"]),
                    patch.object(team.handoff.work, "leaks", return_value=[]),
                    patch.object(team.time, "time", return_value=1704103200)]:  # Monday 10 UTC
            obj.start()
            self.addCleanup(obj.stop)


class Team(TeamFixture):
    def run_check(self, role="business"):
        return team.check(self.root, role, True)

    def test_ci_problem_wakes_engineering_once(self):
        report = self.root / "ci-status.json"
        with patch.object(team.time, "time", side_effect=range(1704067200, 1704080000, 400)):  # before 09:00
            for status, wake in (("passed", False), ("failed", True), ("failed", False), ("stalled", True)):
                report.write_text(json.dumps(dict(revision="a", status=status, failures=[], misses=0)))
                self.assertIs(self.run_check("engineering")["wake"], wake, status)

    def test_a_change_with_the_chief_executive_does_not_wake_engineering(self):
        task = dict(state="review", created=1, lane="x", priority="P1")
        (self.root / "state.json").write_text(json.dumps(dict(paused=False, tasks=dict(change=task))))
        held = dict(digest="d", objective="x")
        (self.root / "managers/evidence").mkdir()
        (self.root / "managers/evidence/change-d.md").write_text("Digest d")
        with patch.object(team.time, "time", side_effect=range(1704067200, 1704090000, 400)):  # before 09:00
            self.assertTrue(self.run_check("engineering")["wake"])  # the finished task itself
            for approves, row, wake in ((True, held, False), (True, dict(held, refused="d"), False),
                                        (True, dict(held, owner="old"), False), (True, dict(held, owner="d"), True),
                                        (True, dict(held, owner="d"), False), (True, dict(held, approved="d"), False),
                                        (False, dict(held, digest="e"), True), (False, dict(held, digest="e"), False)):
                (self.root / "managers/company.json").write_text(json.dumps(dict(enabled=True, approves=approves)))
                (self.root / "approvals.json").write_text(json.dumps(dict(change=row)))
                self.assertIs(self.run_check("engineering")["wake"], wake, (approves, row))

    def test_a_missing_evidence_note_wakes_engineering_once(self):
        task = dict(state="review", created=1, lane="x", priority="P1")
        (self.root / "state.json").write_text(json.dumps(dict(paused=False, tasks=dict(change=task))))
        first, second = "d" * 64, "e" * 64
        notes = self.root / "managers/evidence"
        notes.mkdir()

        def news(digest, approves=True, **marks):
            (self.root / "managers/company.json").write_text(json.dumps(dict(enabled=True, approves=approves)))
            (self.root / "approvals.json").write_text(json.dumps(dict(change=dict(digest=digest, objective="x", **marks))))
            result = self.run_check("engineering")
            return result["wake"] and result["files"]

        with patch.object(team.time, "time", side_effect=range(1704067200, 1704090000, 400)):  # before 09:00
            self.assertTrue(self.run_check("engineering")["wake"])  # the finished task itself
            self.assertEqual(news(first), ["managers/evidence/change-dddddddddddd.md"])
            self.assertFalse(news(first))
            request = self.folder / "cto-to-engineering-plan.md"
            request.write_text("Which tool?")
            self.assertEqual(news(first), [request.name])  # other news does not repeat it
            self.assertFalse(news(first))
            (notes / "change-dddddddddddd.md").write_text("Digest " + first + "x" * 12000)
            self.assertEqual(news(first), ["managers/evidence/change-dddddddddddd.md: longer than 12,000 characters"])
            self.assertFalse(news(first))
            (notes / "change-dddddddddddd.md").write_text("Digest " + first)
            self.assertFalse(news(first))
            self.assertEqual(news(second), ["managers/evidence/change-eeeeeeeeeeee.md"])
            self.assertFalse(news(second))
            self.assertFalse(news(second, refused=second))
            self.assertEqual(news(second, owner=second), ["approvals.json"])
            self.assertEqual(news("f" * 64, approves=False), ["approvals.json"])

    def test_verified_dispatch_opt_in(self):
        report = dict(revision="abc", eligible=["first"])
        settings = self.folder.parent / "team.json"
        with patch.object(team, "check", return_value=dict(wake=True, roadmap=report)), patch.object(
                team.supervisor, "git", side_effect=["abc", "", "abc", "", "abc", ""]), patch.object(
                team.fleet, "run", return_value=dict(dispatched=["first"])) as run:
            team.tick(self.root, "engineering", True)
            settings.write_text(json.dumps(dict(dispatch_verified=True)))
            (self.root / "integration.json").write_text('{"worktree":"test","branch":"integration/demo"}')
            candidate = self.root / "candidate.json"
            candidate.write_text('{"revision":"abc","status":"preparing"}')
            team.tick(self.root, "engineering", True)
            candidate.write_text('{"revision":"abc","status":"verified"}')
            team.tick(self.root, "engineering")
            team.tick(self.root, "marketing", True)
            run.assert_not_called()
            team.tick(self.root, "engineering", True)
            run.assert_called_once_with(self.root, "dispatch", apply=True)
            run.side_effect = ValueError("unknown launch")
            team.tick(self.root, "engineering", True)
            self.assertIn("dispatch_error", json.loads((self.root / "review-now.json").read_text()))

    def test_role_specific_board_change(self):
        settings = self.folder.parent / "team.json"
        settings.write_text(json.dumps(dict(json.loads(settings.read_text()), paperclip=True)))
        board = self.root / "paperclip-inbox.json"
        groups = dict(business={}, marketing={})
        for i in range(3):
            groups["marketing"]["x"] = i
            if i == 2:
                groups["business"]["y"] = "todo"
            board.write_text(json.dumps(dict(at=i, managers=groups)))
            self.assertEqual(self.run_check()["wake"], i != 1)

    def test_daily_weekly_and_replies(self):
        self.assertTrue(team.check(self.root, "business")["weekly"])
        self.assertTrue(self.run_check()["weekly"])
        self.assertFalse(self.run_check()["wake"])
        self.assertFalse(self.run_check("marketing")["weekly"])
        reply = self.folder / "business-to-engineering-plan.reply.md"
        reply.write_text("evidence")
        self.assertEqual(self.run_check()["files"], [reply.name])
        reply.touch()
        self.assertFalse(self.run_check()["wake"])
        reply.write_text("revision")
        self.assertTrue(self.run_check()["wake"])

    def test_refill_and_handoff(self):
        self.assertTrue(self.run_check("engineering")["refill"])
        self.assertFalse(self.run_check("engineering")["wake"])
        request = self.folder / "business-to-engineering-plan.md"
        request.write_text("request")
        self.assertFalse(self.run_check("engineering")["wake"])  # cooldown
        with patch.object(team.time, "time", return_value=1704104200):
            self.assertEqual(self.run_check("engineering")["files"], [request.name])
            self.assertFalse(self.run_check("engineering")["wake"])
        request.with_suffix(".reply.md").write_text("answered")
        self.assertFalse(team.incoming(self.folder, "engineering"))
        (self.folder / "marketing-to-engineering-other.md").symlink_to(request)
        self.assertFalse(team.incoming(self.folder, "engineering"))

    def test_an_unmarked_checksum_is_the_same_content(self):
        self.run_check()
        (self.folder / "marketing-to-business-access.md").write_text("request")
        self.assertTrue(self.run_check()["wake"])
        path = self.root / "state.json"
        state = json.loads(path.read_text())
        inbox = state["team"]["business"]["inbox"]
        self.assertTrue(inbox and all(value.startswith("sha256:") for value in inbox.values()))
        state["team"]["business"]["inbox"] = {key: value[7:] for key, value in inbox.items()}
        path.write_text(json.dumps(state))
        self.assertFalse(self.run_check()["wake"])

    def test_operator_notes_reach_the_role(self):
        note = self.folder / "operator-to-engineering-fault.md"
        note.write_text("A tool hangs")
        answer = self.folder / "engineering-to-operator-limits.reply.md"
        answer.write_text("Done")
        self.assertEqual(sorted(team.incoming(self.folder, "engineering")), sorted([note.name, answer.name]))
        self.assertFalse(team.incoming(self.folder, "business"))

    def test_receipt_once_per_role(self):
        (self.root / "integration.json").write_text("{}")
        for role in team.ROLES:
            self.run_check(role)
        (self.root / "candidate.json").write_text('{"status":"verified","at":1}')
        with patch.object(team.time, "time", return_value=1704104200):
            for role in team.ROLES:
                self.assertTrue(self.run_check(role)["candidate"])
                self.assertFalse(self.run_check(role)["wake"])

    def test_stops(self):
        self.listing["truncated"] = True
        self.assertFalse(self.run_check()["wake"])
        self.listing["truncated"] = False
        for status in ("working", "blocked"):
            self.listing["agents"] = [dict(workspace="Engineer", state=status)]
            self.assertFalse(self.run_check("engineering")["wake"])
        self.listing["agents"] = []
        config = self.root / "config.json"
        config.write_text(json.dumps(dict(json.loads(config.read_text()), daily_managers=1)))
        self.assertTrue(self.run_check()["wake"])
        self.assertFalse(self.run_check("engineering")["wake"])
        team.fleet.run(self.root, "pause")
        self.assertEqual(self.run_check()["skip"], "disabled or paused")


class Roadmap(TeamFixture):
    def setUp(self):
        super().setUp()
        self.config = self.root / "config.json"
        self.config.write_text(json.dumps(dict(json.loads(self.config.read_text()), roadmap=True)))
        baseline = patch.object(team.fleet.roadmap, "baseline", return_value="a" * 40)
        self.baseline = baseline.start()
        self.addCleanup(baseline.stop)
        self.path = self.root / "state.json"
        self.plan = self.root / "roadmap.json"
        self.plan.touch(mode=0o600)
        self.item = dict(id="second", priority="P1", lane="api", depends=["first"],
                         objective="Verify results", acceptance="Fixture passes")
        self.row = dict(id="goal", title="Test", owner="engineering", tasks=["first"], next=self.item)
        self.plan.write_text(json.dumps([self.row]))
        self.first = dict(state="review", lane="ui", priority="P1", created=10,
                          worktree=str(self.root / "missing"))
        self.path.write_text(json.dumps(dict(paused=False, tasks=dict(first=self.first))))

    def check(self, delta=0, reserve=True):
        with patch.object(team.time, "time", return_value=1704103200 + delta):
            return team.check(self.root, "engineering", reserve)

    def test_review_backoff_and_successor(self):
        initial = self.path.read_bytes()
        self.assertEqual(self.check(reserve=False)["roadmap"]["missing"], ["first"])
        self.assertEqual(initial, self.path.read_bytes())
        self.assertTrue(self.check()["wake"])
        receipt = json.loads(self.path.read_text())["team"]["engineering"]["reasons"]["roadmap"]
        self.assertEqual(receipt["counts"], {"open": 1})
        self.assertEqual(receipt["eligible"], [])
        self.assertEqual(receipt["revision"], "a" * 40)
        self.assertFalse(self.check(1799)["wake"])
        self.assertTrue(self.check(1800)["roadmap"]["retry"])
        self.assertFalse(self.check(5399)["wake"])
        self.assertTrue(self.check(5400)["wake"])
        self.assertFalse(self.check(15000)["wake"])
        self.assertTrue(self.check(15000)["roadmap"]["exhausted"])
        team.fleet.run(self.root, "update", dict(id="first", state="done", evidence="reviewed"))
        self.assertEqual(self.check(16000)["roadmap"]["queued"], ["second"])
        self.assertEqual(json.loads(self.path.read_text())["tasks"]["second"]["state"], "ready")
        self.assertFalse(self.check(17000)["wake"])

    def test_a_superseded_task_starts_its_successor(self):
        done = dict(self.first, state="done", evidence="reviewed")
        self.first.update(state="blocked", evidence="stopped")
        self.path.write_text(json.dumps(dict(paused=False, tasks=dict(first=self.first, replacement=done))))
        self.assertEqual(team.fleet.run(self.root, "roadmap")["queued"], [])
        team.fleet.run(self.root, "supersede", dict(id="first", by="replacement"))
        self.assertEqual(team.fleet.run(self.root, "roadmap")["queued"], ["second"])

    def test_no_enqueue_on_busy_paused_cap_or_mismatch(self):
        self.first.update(state="done", evidence="reviewed")
        self.path.write_text(json.dumps(dict(paused=True, tasks=dict(first=self.first))))
        self.assertFalse(self.check()["wake"])
        team.fleet.run(self.root, "resume")
        self.listing["agents"].append(dict(workspace="Engineer", state="working"))
        self.assertFalse(self.check()["wake"])
        self.listing["agents"].clear()
        self.baseline.return_value = None
        self.assertEqual(self.check()["roadmap"]["queued"], [])
        self.baseline.return_value = "a" * 40
        self.config.write_text(json.dumps(dict(json.loads(self.config.read_text()), daily_managers=1)))
        self.assertEqual(self.check(3600)["skip"], "daily manager cap")
        self.assertNotIn("second", json.loads(self.path.read_text())["tasks"])

    def test_gates_conflicts_and_proof(self):
        self.plan.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "owner-only"):
            self.check()
        self.plan.chmod(0o600)
        for rows in [[dict(self.row, gate="approval")], [self.row, self.row],
                     [dict(self.row, owner="marketing")], [dict(self.row, tasks=["absent"])]]:
            self.plan.write_text(json.dumps(rows))
            with self.assertRaises(ValueError):
                self.check()
        del self.row["next"]
        self.row.update(accepted_revision="a" * 40, evidence="tested")
        self.plan.write_text(json.dumps([self.row]))
        team.fleet.run(self.root, "update", dict(id="first", state="done", evidence="checked"))
        def status():
            return team.fleet.run(self.root, "roadmap")["outcomes"]["goal"]["status"]
        self.assertEqual(status(), "verified")
        self.baseline.return_value = "b" * 40
        self.assertEqual(status(), "needs-evidence")
        self.plan.write_text(json.dumps([dict(self.row, gate="owner")]))
        self.assertEqual(status(), "gated")
