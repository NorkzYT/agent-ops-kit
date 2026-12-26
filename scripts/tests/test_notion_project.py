import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import notion_project as n

SOURCE = "11111111-1111-1111-1111-111111111111"
PAGE = "22222222-2222-2222-2222-222222222222"
SCHEMA = {"id": SOURCE, "properties": {"Status": {"type": "status",
          "status": {"options": [{"name": "Open"}, {"name": "Done"}]}}}}


def page(status="Open", edited="first"):
    return {"id": PAGE, "parent": {"data_source_id": SOURCE}, "last_edited_time": edited,
            "properties": {"Name": {"type": "title", "title": [{"plain_text": "Example"}]},
                           "Status": {"type": "status", "status": {"name": status}},
                           "Person": {"type": "people", "people": [{"email": "private"}]}}}


class Project(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cache = {"source": SOURCE, "tasks": [n.summarize(page())]}

    def test_interactive_setup_and_refresh(self):
        with patch.object(n, "Notion") as api, patch.object(n.sys.stdin, "isatty", return_value=True), \
                patch("getpass.getpass", return_value="test_token_example"), patch("builtins.input", return_value="1"):
            client = api.return_value
            client.discover.return_value = [(SOURCE, "Tasks")]
            client.call.side_effect = [{"bot": {"workspace_name": "Example"}}, SCHEMA]
            client.pages.return_value = [page()]
            old = os.umask(0o077)
            try:
                n.main("connect", self.root, "sample")
            finally:
                os.umask(old)
            token = self.root / "sample/token"
            cache = self.root / "sample/tasks.json"
            self.assertEqual(n.read_token(token), "test_token_example")
            self.assertEqual(cache.stat().st_mode & 0o777, 0o600)
            self.assertNotIn("private", cache.read_text())
            self.assertNotIn("test_token", cache.read_text())
            self.assertEqual(json.loads(cache.read_text())["tasks"], self.cache["tasks"])
            client.call.side_effect = n.Problem("unavailable")
            with self.assertRaises(n.Problem):
                n.main("sync", self.root, "sample")
            self.assertEqual(json.loads(cache.read_text())["tasks"], self.cache["tasks"])
            token.chmod(0o644)
            with self.assertRaises(n.Problem):
                n.read_token(token)

    def test_pagination(self):
        api = n.Notion("test_token_example")
        api.call = Mock(side_effect=[dict(results=[1], has_more=True, next_cursor="two"),
                                     dict(results=[2], has_more=False)])
        self.assertEqual(list(api.pages("search")), [1, 2])
        self.assertEqual(api.call.call_args.args[1]["start_cursor"], "two")

    def test_conflict_or_moved_page(self):
        for changed in (page(edited="changed"), dict(page(), parent={"data_source_id": PAGE})):
            api = Mock()
            api.call.side_effect = [SCHEMA, changed]
            with self.assertRaises(n.Problem):
                n.update(api, self.cache, PAGE, "Status", "Done", True)
            self.assertEqual(api.call.call_count, 2)

    def test_preview_and_verified_write(self):
        api = Mock()
        api.call.side_effect = [SCHEMA, page()]
        n.update(api, self.cache, PAGE, "Status", "Done", False)
        self.assertEqual(api.call.call_count, 2)
        api.call.side_effect = [SCHEMA, page(), {}, page("Done")]
        n.update(api, self.cache, PAGE, "Status", "Done", True)
        self.assertEqual(api.call.call_args_list[-2].args[1],
                         {"properties": {"Status": {"status": {"name": "Done"}}}})
        self.assertEqual(api.call.call_args_list[-2].kwargs["method"], "PATCH")

    def test_no_redirect_or_error_body(self):
        with patch.object(n.http.client, "HTTPSConnection") as connection:
            connection.return_value.getresponse.return_value.status = 302
            with self.assertRaisesRegex(n.Problem, "HTTP 302"):
                n.Notion("test_token_example").call("users/me")
            self.assertEqual(connection.call_count, 1)
