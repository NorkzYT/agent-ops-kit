from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import notion_project as api
import notion_workspace as ws

A = '11111111-1111-1111-1111-111111111111'
B = '22222222-2222-2222-2222-222222222222'


class Workspace(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.client = Mock()

    def call(self, action, apply=False):
        return ws.run(action, self.client, self.folder, api.snapshot, apply)

    def test_multi_source_is_atomic_and_separate_from_default(self):
        (self.folder / 'tasks.json').write_text('default')
        self.client.discover.return_value = [(A, 'Tasks'), (B, 'Tasks')]
        with patch.dict(os.environ, SOURCES=A + ',' + B):
            self.assertEqual(len(self.call('sources')['preview']), 2)
            self.assertFalse((self.folder / 'sources.json').exists())
            self.call('sources', True)
        self.client.call.side_effect = [{'id': A}, {'id': B}]
        self.client.pages.return_value = []
        self.assertEqual(self.call('sync-all'), {A: 0, B: 0})
        path = self.folder / 'workspace.json'
        before = path.read_text()
        self.client.call.side_effect = [{'id': A}, api.Problem("denied")]
        with self.assertRaises(api.Problem):
            self.call('sync-all')
        self.assertEqual(before, path.read_text())
        self.assertEqual((self.folder / 'tasks.json').read_text(), 'default')

    @patch.object(api, "read_token", return_value="test_token_example")
    @patch.object(api, "update")
    def test_status_targets_selected_snapshot(self, update, token):
        folder = self.folder / "sample"
        folder.mkdir(mode=0o700)
        (folder / "token").touch()
        api.save(folder / "tasks.json", {"source": A})
        api.save(folder / "workspace.json", {B: {"source": B}})
        api.save(folder / "sources.json", {B: "Other"})
        with patch.dict(os.environ, SOURCE_ID=B, APPLY="0"):
            api.main("update", self.folder, "sample")
            self.assertEqual(update.call_args.args[1]["source"], B)
            api.save(folder / "sources.json", {})
            with self.assertRaises(api.Problem):
                api.main("update", self.folder, "sample")

    def test_get_cursor_encoded(self):
        client = api.Notion('test_token_example')
        client.call = Mock(side_effect=[dict(results=[1], has_more=True, next_cursor="a&b"),
                                        dict(results=[2], has_more=False)])
        self.assertEqual(list(client.pages("comments", method="GET", block_id=A)), [1, 2])
        self.assertIn('start_cursor=a%26b', client.call.call_args.args[0])

    def test_nested_text_stops_at_child_pages(self):
        self.client.pages.side_effect = [[dict(id=B, type='toggle', has_children=True),
                                         dict(id=A, type='child_page', has_children=True)],
                                        [dict(id=A, type='paragraph',
                                              paragraph=dict(rich_text=[dict(plain_text='hello')]))]]
        blocks = list(ws.blocks(self.client, A))
        self.assertEqual(blocks[1]['text'], 'hello')
        self.assertEqual(self.client.pages.call_count, 2)

    def test_writes_require_apply(self):
        for action in ['page', 'append', 'task', 'comment']:
            client = Mock()
            spec = dict(action=action, target=A, text='Example')
            source = dict(object='data_source', title=[], properties={'Name': {'type': 'title'}})
            client.call.return_value = source
            self.assertIn('preview', ws.change(client, spec, False))
            self.assertEqual(client.call.call_count, 1)
            client.call.side_effect = [source, dict(id=B, results=[dict(id=B)])]
            self.assertEqual(ws.change(client, spec, True)['created'], B)
            verb = 'PATCH' if action == 'append' else 'POST'
            self.assertEqual(client.call.call_args.kwargs['method'], verb)

    def test_invalid_target_and_no_replay(self):
        with self.assertRaises(ValueError):
            ws.change(self.client, dict(action='task', target='../other', text='x'), True)
        self.client.call.assert_not_called()
        with patch.object(api.http.client, 'HTTPSConnection') as conn:
            conn.return_value.getresponse.return_value.status = 429
            with self.assertRaises(api.Problem):
                api.Notion('test_token_example').call('pages', {}, method='POST')
            self.assertEqual(conn.call_count, 1)
