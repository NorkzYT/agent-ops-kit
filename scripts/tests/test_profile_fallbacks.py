"""Advisory profiles lose the full-shell proxy from their fallback chain, and nothing else."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import yaml

SCRIPT = Path(__file__).resolve().parents[1] / "profile-fallbacks.py"
CONFIG = """# my notes
model:
  default: gpt-6.1-terra   # main
fallback_providers:
  # first hop
  - provider: custom
    model: opus
    base_url: http://127.0.0.1:3456/v1
    key_env: CLAUDE_MAX_PROXY_API_KEY
  # local hop
  - provider: custom
    model: local
    base_url: http://127.0.0.1:11434/v1

# coding stays where it is
delegation:
  base_url: http://127.0.0.1:3456/v1
  fallback_providers:
    - {provider: custom, base_url: "http://127.0.0.1:3456/v1"}
"""
ENTRY = CONFIG[CONFIG.index("  - provider: custom\n    model: opus"):CONFIG.index("  # local hop")]


class Fallbacks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.profile("software-engineering", CONFIG)

    def profile(self, name, text):
        path = self.home / "profiles" / name / "config.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        path.chmod(0o600)
        return path

    def run_tool(self, *args):
        return subprocess.run([sys.executable, str(SCRIPT), "--home", str(self.home), *args], capture_output=True, text=True)

    def test_removes_only_that_entry(self):
        path = self.home / "profiles/software-engineering/config.yaml"
        (self.home / "config.yaml").write_text(CONFIG)
        others = [self.profile(name, CONFIG) for name in ("coder", "fleet-sample", "my-own")]
        self.assertIn("would update  software-engineering", self.run_tool().stdout)
        self.assertEqual(path.read_text(), CONFIG)
        self.assertEqual(len(list(path.parent.iterdir())), 1)
        result = self.run_tool("--apply")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("left     my-own", result.stdout)
        self.assertEqual(path.read_text(), CONFIG.replace(ENTRY, ""))
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        backup, = path.parent.glob("config.yaml.bak.fallbacks.*")
        self.assertEqual(backup.read_text(), CONFIG)
        for other in [*others, self.home / "config.yaml"]:
            self.assertEqual(other.read_text(), CONFIG)
        self.assertIn("nothing to change", self.run_tool("--apply", "--profile", "software-engineering").stdout)
        self.assertEqual(len(list(path.parent.iterdir())), 2)
        self.assertIn("updated  my-own", self.run_tool("--apply", "--profile", "my-own").stdout)

    def test_only_entry_and_named_provider(self):
        path = self.profile("strategy", "a: 1\nfallback_providers:\n- provider: custom:claude-max\n  model: opus\nb: 2\n")
        self.assertEqual(self.run_tool("--apply").returncode, 0)
        self.assertEqual(path.read_text(), "a: 1\nfallback_providers: []\nb: 2\n")

    def test_unclear_layout_is_left_alone(self):
        flow = "fallback_providers: [{provider: custom, base_url: 'http://127.0.0.1:3456/v1'}]\n"
        for text in (flow, "fallback_providers: [\n"):
            path = self.profile("strategy", text)
            result = self.run_tool("--apply")
            self.assertEqual(result.returncode, 1)
            self.assertIn("FAILED   strategy", result.stderr)
            self.assertEqual(path.read_text(), text)

    def test_other_ports_and_empty_files_stay(self):
        for text in ("", "fallback_providers: []\n", CONFIG.replace("3456", "34567"), CONFIG.replace("3456", "3457")):
            path = self.profile("software-engineering", text)
            self.assertIn("nothing to change", self.run_tool("--apply").stdout)
            self.assertEqual(path.read_text(), text)
            self.assertEqual(yaml.safe_load(text), yaml.safe_load(path.read_text()))


if __name__ == "__main__":
    unittest.main()
