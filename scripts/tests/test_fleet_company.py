import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fleet_company as company
import fleet_team as team


class Company(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "sample"
        self.handoffs = self.folder / "managers/handoffs"
        self.handoffs.mkdir(parents=True)
        self.put("state.json", dict(paused=False, tasks={}))
        self.put("managers/team.json", dict(enabled=True, business="Business bot", timezone="UTC"))
        self.put("managers/company.json", dict(enabled=True, timezone="UTC"))
        self.asked = []
        self.ruling = dict(kind="company", decision="Hide it", reason="It fails for customers", options=[])
        self.brief = dict(summary="Good day", directions=[], roadmap=[], release=dict(ready=False, why="Tests", missing=["x"]))
        self.posts = []
        for item in (patch.object(company.board, "ROOT", self.folder.parent / "paperclip"),
                     patch.object(company.board, "api", side_effect=self.post), patch.object(company.mission, "ask", side_effect=self.ask),
                     patch.object(company.time, "time", return_value=1704067200)):  # Monday 00:00 UTC
            item.start()
            self.addCleanup(item.stop)

    def put(self, name, value):
        (self.folder / name).write_text(json.dumps(value))

    def post(self, path, body=None, method=None):
        self.posts.append((path, body, method))
        return dict(id=f"issue-{len(self.posts)}")

    def ask(self, profile, prompt, provider=None, model=None):
        self.asked.append((profile, provider, model))
        if '{"ask"' in prompt:
            return json.dumps(dict(ask=["product", "cfo", "nobody"]))
        if '"kind"' in prompt:
            return json.dumps(self.ruling)
        if '"directions"' in prompt:
            return json.dumps(self.brief)
        return "Advice"

    def request(self, name="engineering-to-ceo-import", body="Show the import?"):
        path = self.handoffs / (name + ".md")
        path.write_text(body)
        return path, path.with_suffix(".reply.md")

    def test_company_decides_and_the_reply_wakes_the_sender(self):
        path, reply = self.request()
        (self.folder / "managers/BACKGROUND.md").write_text("Sells to small shops")
        self.assertEqual(company.facts(self.folder)["background"], "Sells to small shops")
        self.assertEqual(company.run(self.folder)["answered"], [path.name])
        self.assertIn("Decision: Hide it", reply.read_text())
        self.assertIn("Do not ask the owner", reply.read_text())
        self.assertEqual(sorted(a[0] for a in self.asked), ["business", "strategy", "strategy", "strategy"])
        self.assertEqual(self.asked[0][1:], ("claude-max", "claude-sonnet-5-6"))
        self.assertEqual(json.loads((self.folder / "managers/owner.json").read_text()), {})
        self.assertIn("Hide it", (self.folder / "managers/COMPANY.md").read_text())
        self.assertIn(reply.name, team.incoming(self.handoffs, "engineering"))
        company.run(self.folder)
        self.assertEqual(len(self.asked), 4)

    def test_a_role_answers_the_operator(self):
        path, reply = self.request("operator-to-cto-checks-passed", "All checks passed")
        self.assertEqual(company.run(self.folder)["answered"], [path.name])
        self.assertIn("Reply from Chief Technology Officer", reply.read_text())

    def test_owner_decision_needs_options_and_is_listed(self):
        self.ruling.update(kind="spending", decision="Buy the plan")
        _, reply = self.request()
        company.run(self.folder)
        self.assertFalse(reply.exists())  # no options for the owner is refused twice
        self.ruling.update(options=["Buy it", "Wait"])
        company.run(self.folder)
        self.assertIn("belongs to the owner (spending)", reply.read_text())
        self.assertIn("engineering-to-ceo-import.md", json.loads((self.folder / "managers/owner.json").read_text()))
        self.assertIn("Buy the plan", company.show(self.folder))

    def test_board_shows_the_decision_until_the_owner_answers(self):
        link = self.folder.parent / "paperclip/sample/ceo.json"
        link.parent.mkdir(parents=True)
        link.write_text(json.dumps(dict(company="c", project="p", parent="t", agent="a")))
        path, _ = self.request()
        self.ruling.update(kind="release", options=["Release", "Wait"])
        company.run(self.folder)
        self.assertEqual([self.posts[0][1][k] for k in ("title", "status")],
                         ["Owner decision for engineering: import", "in_review"])
        self.ruling.update(kind="company", options=[])
        path.write_text("Show the import? Owner answer: Wait")
        company.run(self.folder)
        self.assertEqual(self.posts[-1], ("issues/issue-1", dict(status="done"), "PATCH"))
        self.assertEqual(json.loads((self.folder / "managers/owner.json").read_text()), {})
        path.write_text("Another question")
        with patch.object(company.board, "api", side_effect=OSError("down")):
            self.assertTrue(company.run(self.folder)["answered"])

    def test_failures_stop_and_a_changed_request_starts_again(self):
        self.ruling = dict(kind="anything", decision="x", reason="y")
        path, reply = self.request()
        for _ in range(company.ATTEMPTS + 2):
            company.run(self.folder)
        self.assertEqual(json.loads((self.folder / "company-state.json").read_text())["count"], company.ATTEMPTS)
        self.ruling["kind"] = "company"
        path.write_text("Clearer question")
        company.run(self.folder)
        self.assertTrue(reply.exists())

    def test_roles_with_a_bot_are_left_to_the_bot(self):
        self.assertNotIn("business", company.desks(self.folder))
        self.assertIn("marketing", company.desks(self.folder))
        _, waiting = self.request("ceo-to-business-plan")
        _, drafted = self.request("ceo-to-marketing-page")
        company.run(self.folder)
        self.assertFalse(waiting.exists())
        self.assertIn("Advice", drafted.read_text())

    def test_daily_review_once_with_directions(self):
        self.brief["directions"] = [dict(to="engineering", topic="finish-refunds", request="Finish refunds first")]
        self.brief["roadmap"] = [dict(title="Reports", evidence="Three requests")]
        with patch.object(company.time, "time", return_value=1704103200):  # 10:00 UTC
            self.assertTrue(company.run(self.folder)["reviewed"])
            self.assertFalse(company.run(self.folder)["reviewed"])
        self.assertIn("Finish refunds first", (self.handoffs / "ceo-to-engineering-finish-refunds.md").read_text())
        page = (self.folder / "managers/OWNER.md").read_text()
        for part in ("Not ready. Tests", "Reports", "Nothing."):
            self.assertIn(part, page)
        self.ruling.update(kind="spending", decision="Buy the plan", options=["Buy it", "Wait"])
        self.request()
        company.run(self.folder)
        page = (self.folder / "managers/OWNER.md").read_text()
        self.assertNotIn("Nothing.", page)
        for part in ("Buy the plan", "Not ready. Tests", "Reports"):
            self.assertEqual(page.count(part), 1)

    def test_switches_and_daily_cap(self):
        _, reply = self.request()
        self.put("managers/company.json", dict(enabled=False))
        self.assertIn("skip", company.run(self.folder))
        self.put("managers/company.json", dict(enabled=True, timezone="UTC"))
        self.put("state.json", dict(paused=True, tasks={}))
        self.assertIn("skip", company.run(self.folder))
        self.put("state.json", dict(paused=False, tasks={}))
        self.put("company-state.json", dict(seen={}, count=company.DAILY_CAP, day="2024-01-01"))
        company.run(self.folder)
        self.assertFalse(reply.exists())


if __name__ == "__main__":
    unittest.main()
