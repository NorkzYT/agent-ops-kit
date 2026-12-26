import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fleet_company_setup as setup


class Setup(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name) / "repo"
        (self.repo / ".git").mkdir(parents=True)
        self.folder = Path(temp.name) / "sample-app"
        self.folder.mkdir()

    def files(self, mission="Help shops plan stock"):
        setup.files("sample-app", self.folder, str(self.repo), "main", mission)

    def test_new_project_is_complete_and_private(self):
        self.files()
        config = json.loads((self.folder / "config.json").read_text())
        self.assertEqual((config["bot"], config["base"]), ("Sample App Engineering Manager", "main"))
        self.assertIn(str(self.repo), (self.folder / "COORDINATOR.md").read_text())
        for path in self.folder.rglob("*"):
            self.assertFalse(path.stat().st_mode & 0o077, path)
            if path.is_file():
                self.assertNotIn("__", path.read_text() if path.suffix == ".md" else "")
        self.assertTrue(os.access(self.folder / "opus-worker", os.X_OK))
        self.assertIn("roadmap.json", setup.adapters(self.folder))

    def test_existing_files_are_kept_except_the_kit_rules(self):
        self.files()
        for name in ("MISSION.md", "COORDINATOR.md", "managers/TEAM.md", "managers/DECIDE.md"):
            (self.folder / name).write_text("mine")
        self.files("Something else")
        self.assertEqual((self.folder / "MISSION.md").read_text(), "mine")
        self.assertEqual((self.folder / "managers/TEAM.md").read_text(), "mine")
        self.assertIn("# Who decides", (self.folder / "managers/DECIDE.md").read_text())

    def test_missing_repository_or_mission_is_refused(self):
        with self.assertRaisesRegex(ValueError, "REPO"):
            setup.files("sample-app", self.folder, "", "", "Mission")
        with self.assertRaisesRegex(ValueError, "MISSION"):
            self.files("")

    def test_schedules_are_added_once_and_old_ones_get_the_rules(self):
        self.files()
        calls = []
        bots = [dict(name="Sample App Engineering Manager", id="b1"), dict(name="Sales bot", id="b2")]
        rows = []

        def orca(config, *args):
            calls.append(args)
            return dict(bots=bots) if args[0] == "bot" else dict(automations=rows)

        settings = self.folder / "managers/team.json"
        settings.write_text(json.dumps(dict(business="Sales bot", marketing="Not there")))
        config = json.loads((self.folder / "config.json").read_text())
        rows.append(dict(id="old", bot=dict(botId="b2"), precheck=dict(command="PROJECT=sample-app x"), prompt="Review."))
        with patch.object(setup.supervisor, "orca", side_effect=orca):
            self.assertEqual(setup.schedules("sample-app", config, self.folder), ["Not there"])
        created = [c for c in calls if c[1] == "create"]
        edited = [c for c in calls if c[1] == "edit"]
        self.assertEqual((len(created), created[0][3]), (1, "Sample App Engineering Manager"))
        prompt = created[0][created[0].index("--prompt") + 1]
        self.assertTrue(prompt.startswith("First read"))
        for word in ("PROJECT_SLUG", "KIT_PATH", "ROLE"):
            self.assertNotIn(word, prompt)
        self.assertEqual(edited[0][2], "old")
        self.assertTrue(edited[0][4].endswith("Review."))

    def test_chart_has_one_top_and_known_managers(self):
        self.assertEqual([r for r, row in setup.CHART.items() if row[2] is None], ["ceo"])
        self.assertEqual(set(setup.CHART), set(setup.company.STAFF) | {"engineering"})
        self.assertTrue(all(row[2] in setup.CHART for r, row in setup.CHART.items() if r != "ceo"))


if __name__ == "__main__":
    unittest.main()
