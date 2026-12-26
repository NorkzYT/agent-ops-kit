import io
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch


class OnDemandTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        with patch.object(Path, "home", return_value=self.home):
            self.api = runpy.run_path(str(Path(__file__).resolve().parents[1] / "on_demand.py"))
        self.manage = self.api["manage"]
        self.skills = self.api["SKILLS"]

    def test_no_network_or_process_on_discovery_preview_or_unrelated_tasks(self):
        with patch("urllib.request.urlopen") as fetch, patch("subprocess.run") as run:
            for task in ("Draft a business plan", "Fix styling", "Plan a marketing launch",
                         "Write about GitContribute", "Analyze traces"):
                with patch.dict(os.environ, {"TASK": task, "TOOL": ""}):
                    self.api["main"]("list")
                    self.api["main"]("status")
            for tool in self.api["VERSIONS"]:
                self.manage("update", tool)
                with self.assertRaises(SystemExit):
                    self.manage("enable", tool)
            fetch.assert_not_called()
            run.assert_not_called()
            self.assertEqual(list(self.home.iterdir()), [])

    def test_independent_enable_disable_and_remove(self):
        for tool in ("social-preview", "re-reference"):
            link = self.skills / ("kit-" + tool)
            self.manage("install", tool)
            self.manage("install", tool)
            self.assertFalse(link.exists())
            self.manage("enable", tool)
            self.manage("enable", tool)
            self.manage("doctor", tool)
            self.assertIn("name: kit-" + tool, (link / "SKILL.md").read_text())
            with self.assertRaises(SystemExit):
                self.manage("remove", tool)
            self.manage("disable", tool)
            self.manage("remove", tool)
            self.assertFalse(link.exists())
            self.assertFalse(self.api["release"](tool).exists())

    def test_conflict_and_unknown_tool(self):
        self.skills.mkdir(parents=True)
        conflict = self.skills / "kit-gitcontribute"
        conflict.symlink_to(self.home / "unmanaged")
        with self.assertRaises(SystemExit):
            self.manage("disable", "gitcontribute")
        self.assertTrue(conflict.is_symlink())
        with self.assertRaises(SystemExit):
            self.manage("install", "../bad")

    def test_manual_edits_are_preserved(self):
        tool = "social-preview"
        self.manage("install", tool)
        self.manage("enable", tool)
        path = self.skills / "kit-social-preview/SKILL.md"
        path.write_text("custom" + path.read_text())
        with self.assertRaises(SystemExit):
            self.manage("disable", tool)
        self.assertTrue(path.read_text().startswith("custom"))

    def test_failed_checksum_never_exposes_skill(self):
        with patch("platform.machine", return_value="x86_64"), patch("platform.system", return_value="Linux"), \
                patch("urllib.request.urlopen", return_value=io.BytesIO(b"bad")):
            with self.assertRaisesRegex(SystemExit, "checksum"):
                self.manage("install", "gitcontribute")
        self.assertFalse(self.api["release"]("gitcontribute").exists())
        self.assertFalse(self.skills.exists())

    def test_upgrade_preserves_choice_and_old_version(self):
        for enabled, tool in enumerate(("social-preview", "re-reference")):
            link = self.skills / ("kit-" + tool)
            self.manage("install", tool)
            old = self.api["release"](tool)
            if enabled:
                self.manage("enable", tool)
            self.api["VERSIONS"][tool] = "2"
            new = self.api["release"](tool)
            self.manage("update", tool)
            self.assertFalse(new.exists())
            self.manage("update", tool, apply=True)
            self.assertTrue(old.exists())
            self.assertTrue(new.exists())
            self.assertEqual(link.exists(), bool(enabled))
            if enabled:
                self.assertEqual(self.api["active"](tool, link), new)
