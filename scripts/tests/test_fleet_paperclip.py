import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fleet_paperclip as board


class Sync(unittest.TestCase):
    def test_replay_and_manual_status(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "engineering.json").write_text(json.dumps(dict(
                company="c", project="p", parent="parent", agent="a")))
            issues = {"parent": dict(projectId="p", assigneeAgentId="a", title="Parent")}
            row = dict(status="open", tasks={"test": "ready"}, title="Test", owner="engineering",
                       condition="Run fixture", gate=None, evidence=None)
            report = dict(outcomes={"one": row}, revision="abc", counts={"open": 1})

            def write(path, body, method=None):
                if method == "PATCH":
                    issues["child"].update(body)
                else:
                    self.assertNotIn("child", issues)
                    issues["child"] = dict(body, id="child", identifier="EX-1", priority="medium")
                return issues["child"]

            with patch.object(board, "list_issues", return_value=issues), patch.object(
                    board.fleet, "run", return_value=report), patch.object(board, "api", write):
                self.assertEqual(board.sync(root, root, False)["changes"], {"create": 1})
                board.sync(root, root, True)
                self.assertEqual(board.sync(root, root, True)["changes"], {})
                row["tasks"]["test"] = "running"
                self.assertEqual(board.sync(root, root, True)["changes"], {"update": 1})
                row["tasks"]["test"] = "blocked"
                board.sync(root, root, True)
                descriptor = issues["child"]["unblockDescriptor"]
                self.assertEqual(descriptor["owner"], {"agentId": "a"})
                self.assertIn("test", descriptor["action"])
                issues["child"]["status"] = "done"
                self.assertEqual(board.sync(root, root, True)["conflicts"], ["one"])
                self.assertEqual(row["status"], "open")
                issues["child"]["projectId"] = "other"
                with self.assertRaises(ValueError):
                    board.sync(root, root, True)
