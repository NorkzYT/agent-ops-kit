from pathlib import Path
import sys
import tempfile
import unittest

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import notion_mcp as notion


class Registration(unittest.TestCase):
    def test_install_repeat_retain(self):
        for extra in ("", "mcp_servers: {}\n", "mcp_servers:\n  local: {command: example}\n"):
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "config.yaml"
                before = "# operator\nother: 42\n" + extra
                path.write_text(before)
                notion.register(path)
                self.assertEqual(path.read_text(), before)
                notion.register(path, True)
                notion.register(path, True)
                backup, = path.parent.glob("before-*/config.yaml")
                self.assertEqual(backup.read_text(), before)
                self.assertTrue(path.read_text().startswith("# operator"))
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                expected = yaml.safe_load(before).get("mcp_servers", {})
                self.assertEqual(yaml.safe_load(notion.retained(path))["mcp_servers"],
                                 {**expected, "notion": notion.SERVER})

    def test_custom_endpoint_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yaml"
            path.write_text("mcp_servers: {notion: {url: other}}")
            with self.assertRaises(ValueError):
                notion.register(path, True)
            self.assertEqual(path.read_text(), "mcp_servers: {notion: {url: other}}")
