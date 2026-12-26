import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

GUARD = Path(__file__).resolve().parents[1] / "claude_guard.py"
FAKE = '''
def detect_hardline_command(command):
    return (True, "hard") if "wipe" in command else (False, None)
def detect_dangerous_command(command):
    return (True, "key", "stop service") if "stop" in command else (False, None, None)
'''


class Guard(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        agent = self.home / "hermes-agent"
        (agent / "approval/detection").mkdir(parents=True)
        (agent / "approval/detection/patterns.py").write_text(FAKE)
        (agent / "yaml.py").write_text("import json\nsafe_load = json.loads\n")
        self.allow([])

    def allow(self, rules):
        (self.home / "config.yaml").write_text(json.dumps(dict(command_allowlist=rules)))

    def run_guard(self, payload):
        return subprocess.run([sys.executable, "-B", str(GUARD)], input=payload, text=True, capture_output=True,
                              env={"HERMES_HOME": str(self.home), "PATH": "/usr/bin:/bin"})

    def bash(self, command):
        return self.run_guard(json.dumps(dict(tool_name="Bash", tool_input=dict(command=command))))

    def test_refuses_what_hermes_flags_unless_allowlisted(self):
        self.assertEqual(self.bash("ls").returncode, 0)
        blocked = self.bash("stop it")
        self.assertEqual(blocked.returncode, 2)
        self.assertIn("stop service", blocked.stderr)
        self.allow(["stop service"])
        self.assertEqual(self.bash("stop it").returncode, 0)
        self.allow(["hard"])
        self.assertEqual(self.bash("wipe").returncode, 2)  # never allowlisted

    def test_fails_closed_and_ignores_other_tools(self):
        self.assertEqual(self.run_guard("not json").returncode, 2)
        self.assertEqual(self.run_guard('{"tool_name":"Read","tool_input":{}}').returncode, 0)
        (self.home / "hermes-agent/approval/detection/patterns.py").unlink()
        self.assertEqual(self.bash("ls").returncode, 2)


if __name__ == "__main__":
    unittest.main()
