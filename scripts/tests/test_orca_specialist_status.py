"""Run both operator commands against synthetic homes only."""
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest


class SpecialistStatus(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.private = self.home / ".local/share/agent-ops-kit/orca-local/state/.hermes"
        self.private.mkdir(parents=True)

    def command(self, target, expected=0):
        result = subprocess.run(
            ["make", "--no-print-directory", target], cwd=Path(__file__).resolve().parents[2],
            env={"HOME": str(self.home), "PATH": os.environ["PATH"]},
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, expected, result.stderr)
        self.assertNotIn("SECRET", result.stdout + result.stderr)
        return result.stdout

    def test_config_only_and_acp_override(self):
        for name in ("plugins/local-specialist/__init__.py", "plugins/local-specialist/plugin.yaml",
                     "profiles/software-engineering/config.yaml", "profiles/software-engineering/SOUL.md",
                     "profiles/software-engineering/skills/knowledge/software-engineering-knowledge/SKILL.md"):
            path = self.private / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        config = self.private / "config.yaml"
        config.write_text("plugins: {enabled: [local-specialist]}\ntoolsets: [local_specialist]\n")
        output = self.command("orca-local-specialists")
        self.assertIn("local_specialist: configured", output)
        self.assertIn("model-router plugin enabled: no", output)
        self.assertIn("profiles: software-engineering", output)
        config.write_text(config.read_text() + "platform_toolsets: {acp: []}\n")
        self.assertIn("not configured", self.command("orca-local-specialists"))
        config.write_text("broken: [SECRET")
        self.command("orca-local-specialists", expected=2)

    def test_history_is_private_and_bounded(self):
        path = self.private / "state.db"
        self.command("orca-local-specialist-logs", expected=2)
        self.assertFalse(path.exists())
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        db.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, timestamp, role, tool_name, content)")
        db.execute("""INSERT INTO messages VALUES (1,0,'user','local_specialist','SECRET')""")
        db.commit()
        self.assertIn("No saved", self.command("orca-local-specialist-logs"))
        db.executemany("INSERT INTO messages VALUES (NULL,0,'tool','local_specialist',?)",
                       [(x,) for x in ["SECRET"] * 21 + ['{"error":"SECRET"}',
                        '{"profile":"SECRET","advice":"SECRET"}',
                        '{"profile":"software-engineering","advice":"SECRET"}']])
        db.commit()
        lines = self.command("orca-local-specialist-logs").splitlines()
        self.assertEqual(len(lines), 20)
        self.assertTrue(lines[0].endswith("software-engineering advice returned"))
        self.assertTrue(lines[1].endswith("- advice returned"))
        self.assertTrue(lines[2].endswith("- error"))
        self.assertTrue(lines[3].endswith("- unknown"))
        (self.private / "local-specialists.log").write_text(
            "1797000000 selected software-engineering\n1797000001 selected SECRET\nSECRET\n")
        self.assertIn("route selected software-engineering", self.command("orca-local-specialist-logs"))
