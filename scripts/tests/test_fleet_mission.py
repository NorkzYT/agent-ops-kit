import copy
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fleet
import fleet_mission as mission
from git_sign_in import without_sign_in


def task(key, **extra):
    return dict(dict(id=key, title="Title " + key, objective="Do it", acceptance="It works", priority="P1",
                     lane="core"), **extra)


PLAN = dict(mission="Help shops plan stock", specialists=["strategy"], assumptions=[], decisions=["Any spend"], goals=[
    dict(title="Prove value", agents=[
        dict(title="Build import", owner="engineering", tasks=[task("parser"), task("import", depends=["parser"])]),
        dict(title="Find testers", owner="business", tasks=[task("testers", depends=["import"])])])])


class Board:
    """In-memory Paperclip."""

    def __init__(self):
        self.goals, self.issues, self.patches = [], [], []

    def __call__(self, path, body=None, token=None, method=None):
        if method == "PATCH":
            return self.patches.append((path, body))
        rows = self.goals if "/goals" in path else self.issues
        if body is None:
            return copy.deepcopy(rows if "offset" not in path else rows[int(path.split("offset=")[1]):][:100])
        rows.append(dict(body, id=f"{path[-6:]}-{len(rows)}"))
        return rows[-1]


class AskTest(unittest.TestCase):
    def test_a_question_names_a_program_as_its_author(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        profile = Path(temp.name) / ".hermes/profiles/alpha"
        home = patch.dict(os.environ, HOME=temp.name, HERMES_HOME=str(Path(temp.name) / "of-the-caller"))  # as in a Hermes chat
        home.start()
        self.addCleanup(home.stop)
        profile.mkdir(parents=True)
        done = mission.subprocess.CompletedProcess([], 0, "Answer\n", "")
        with patch.object(mission.subprocess, "run", return_value=done) as run:
            self.assertEqual(mission.ask("alpha", "Question"), "Answer")
        env = run.call_args.kwargs.get("env") or {}
        self.assertIn('"is_bot":true', env.get("HERMES_TURN_AUTHOR", ""))
        expected = dict(without_sign_in(), HERMES_HOME=str(profile))  # the profile that was checked
        # Names only: a failed test must not print an environment.
        self.assertEqual(sorted(name for name, value in expected.items() if env.get(name) != value), [],
                         "The rest of the environment stays")


class MissionTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.folder = root / "fleet/sample"
        self.folder.mkdir(parents=True)
        links = root / "paperclip/sample"
        links.mkdir(parents=True)
        for role in ("engineering", "business"):
            (links / (role + ".json")).write_text(json.dumps(dict(
                agent=role, company="c", project="p", parent="parent-" + role, token="t")))
        self.board = Board()
        for name, value in dict(ROOT=root / "paperclip", api=self.board, setup=lambda *a: None).items():
            patcher = patch.object(mission.board, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def fleet(self):
        (self.folder / "config.json").write_text(json.dumps(dict(limit=2)))
        (self.folder / "state.json").write_text(json.dumps(dict(paused=False, tasks={})))

    def test_goal_chain_and_queue(self):
        self.fleet()
        mission.apply("sample", self.folder, copy.deepcopy(PLAN))
        self.assertEqual([(g["level"], g["title"]) for g in self.board.goals],
                         [("company", "Help shops plan stock"), ("team", "Prove value"),
                          ("agent", "Build import"), ("agent", "Find testers")])
        ids = [g["id"] for g in self.board.goals]
        self.assertEqual([g["parentId"] for g in self.board.goals], [None, ids[0], ids[1], ids[1]])
        self.assertEqual([(i["goalId"], i["status"], i["assigneeAgentId"]) for i in self.board.issues],
                         [(ids[2], "todo", "engineering")] * 2 + [(ids[3], "backlog", "business")])
        tasks = json.loads((self.folder / "state.json").read_text())["tasks"]
        self.assertEqual(fleet.plan(tasks, 2), ["parser"])
        self.assertNotIn("testers", tasks)
        rows = json.loads((self.folder / "roadmap.json").read_text())
        self.assertEqual([r.get("gate") for r in rows], [None, None, "It works"])
        with self.assertRaisesRegex(ValueError, "already has a roadmap"):
            mission.apply("sample", self.folder, copy.deepcopy(PLAN))

    def test_repeat_without_fleet_adds_nothing(self):
        for _ in range(2):
            mission.apply("sample", self.folder, copy.deepcopy(PLAN))
        self.assertEqual((len(self.board.goals), len(self.board.issues)), (4, 3))
        self.assertFalse((self.folder / "roadmap.json").exists())

    def test_another_mission_is_refused(self):
        self.board.goals.append(dict(id="x", title="Other", level="company", parentId=None))
        with self.assertRaisesRegex(ValueError, "another mission"):
            mission.apply("sample", self.folder, copy.deepcopy(PLAN))
        self.assertEqual((len(self.board.goals), self.board.issues, self.board.patches), (1, [], []))

    def test_bad_plans_are_refused(self):
        def broken(change):
            plan = copy.deepcopy(PLAN)
            change(plan["goals"][0]["agents"])
            return plan
        cases = [lambda a: a[0].update(owner="sales"), lambda a: a[0]["tasks"][0].update(id="Bad Id"),
                 lambda a: a[1]["tasks"][0].update(id="parser"), lambda a: a[0]["tasks"][0].update(depends=["later"]),
                 lambda a: a.reverse(), lambda a: a[0].update(tasks=[]),
                 lambda a: a.append(dict(title="More", owner="engineering", tasks=[task("x", depends=["testers"])]))]
        for change in cases:
            with self.assertRaises(ValueError):
                mission.check(broken(change))
        mission.check(copy.deepcopy(PLAN))

    def test_only_advisory_profiles_are_specialists(self):
        root = self.folder / "profiles"
        shutil.copytree(Path(__file__).resolve().parents[2] / "hermes/profiles", root)
        role = "# x\n\n## Role\nCovers a field.\n"
        default = "# Hermes Agent Persona\n<!--\nEdit this.\n-->\nYou are Hermes Agent, built by Nous Research.\n"
        for name, soul in {"fleet-demo": role, "demo-worker": role, "demo-private": role, "local-demo": role, "own-field": role,
                           "herbalism": default, "survival": "# Persona\n<!-- Edit this. -->\n"}.items():
            (root / name).mkdir(exist_ok=True)
            (root / name / "SOUL.md").write_text(soul)
        for path in root.iterdir():
            if path.is_dir():
                (path / "knowledge").mkdir()
        self.assertEqual(set(mission.specialists(root)), {
            "blue-team-security", "business", "data-science", "health-fitness", "leadership-teamwork", "life-sciences", "marketing",
            "martial-arts", "negotiation-communication", "offers-sales", "own-field", "philosophy", "psychology", "red-team",
            "security-reviewer", "software-engineering", "strategy"})
        self.assertEqual(mission.specialists(root)["own-field"], "Covers a field.")
        self.assertEqual(mission.specialists(root / "missing"), {})

    def test_draft_asks_chosen_specialists_and_retries_once(self):
        root = self.folder / "profiles"
        for name in ("strategy", "business", "coder", "_template"):
            (root / name).mkdir(parents=True)
            (root / name / "SOUL.md").write_text(f"# {name}\n\nCovers {name}.\n")
        asked = []

        def answer(profile, prompt):
            asked.append(profile)
            if "Choose the 2 to 6" in prompt:
                self.assertNotIn("coder", prompt)
                return '```json\n{"specialists": ["business", "coder", "invented"]}\n```'
            if "refused" in prompt:
                return json.dumps(PLAN)
            return "Advice" if profile == "business" else '{"goals": []}'
        with patch.object(mission, "ask", answer), patch("sys.stderr"):
            plan = mission.draft("Help shops plan stock", root)
        self.assertEqual(asked, ["strategy", "business", "strategy", "strategy"])
        self.assertEqual(plan["specialists"], ["business"])
        self.assertIn("TASK  [import]", mission.show(plan))


if __name__ == "__main__":
    unittest.main()
