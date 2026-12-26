"""Exercise the packaged private plugin and sync against disposable profiles."""
import hashlib
import importlib
import json
from pathlib import Path
import sys
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

import yaml

HERE = Path(__file__).resolve().parents[2] / "docker/orca-local"
sys.path.insert(0, str(HERE))
import library
import prepare
import sync_specialists as sync
import verify_specialists as verify
sys.path.pop(0)


class PrivateRouter(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.public = self.root / "public"
        self.home = self.root / "private"
        plugin = self.root / "honcho"
        plugin.mkdir()
        prepare.write_profile(self.home, ["test"], "hermes", plugin, None)
        profile = self.public / "profiles/software-engineering"
        self.books = profile / "knowledge"
        self.books.mkdir(parents=True)
        (self.books / "manual.md").write_text("synthetic" * 800)
        (profile / ".env").write_text("SECRET")
        (profile / "config.yaml").write_text("SECRET")
        self.skill = profile / "skills/knowledge/software-engineering-knowledge"
        (self.skill / "references").mkdir(parents=True)
        (self.skill / "SKILL.md").write_text("synthetic skill")
        (self.skill / "references/chapter.md").write_text("reference")
        self.stage = self.root / "stage"

    def test_private_sync_preserves_and_verifies(self):
        self.assertEqual(sync.prepare(self.stage, self.public, self.home), {"software-engineering": 1})
        changes = sync.plan(self.stage, self.home)
        sync.publish(changes, self.home, self.root / "backup")
        self.assertFalse(sync.plan(self.stage, self.home))
        dst = self.home / "profiles/software-engineering"
        self.assertEqual((dst / ".env").read_text(), "")
        self.assertEqual(sync.validate(dst)["plugins"]["enabled"], ["honcho"])
        skill = dst / self.skill.relative_to(self.books.parent)
        self.assertEqual((skill / "references/chapter.md").read_text(), "reference")
        self.assertEqual("".join(p.read_text() for p in sorted(skill.glob("books/*/*.md"))), "synthetic" * 800)
        (self.skill / "SKILL.md").write_text("updated")
        stage = self.root / "next"
        sync.prepare(stage, self.public, self.home)
        backup = self.root / "backup"
        sync.publish(sync.plan(stage, self.home), self.home, backup)
        self.assertEqual((backup / skill.relative_to(self.home) / "SKILL.md").read_text(), "synthetic skill")
        (self.home / "plugins/local-specialist/router.py").write_text("custom")
        with self.assertRaises(ValueError):
            sync.plan(stage, self.home)

    def test_busy_defers_reload_without_reading_messages(self):
        db = sqlite3.connect(self.home / "state.db")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE session_turn_leases(expires_at)")
        db.execute("CREATE TABLE session_admissions(status)")
        db.execute("INSERT INTO session_admissions VALUES ('started')")
        db.commit()
        with patch.object(sync, "HOME", self.home):
            with self.assertRaises(SystemExit):
                sync.wait_idle(False)
            db.execute("UPDATE session_admissions SET status='terminal'")
            db.commit()
            sync.wait_idle(False)
            db.execute("INSERT INTO session_turn_leases VALUES (unixepoch() + 60)")
            db.commit()
            self.assertTrue(sync.busy(self.home))

    def test_relocated_refs_and_integrity(self):
        store = self.root / "canonical"
        path = store / "sources/test/text.md"
        path.parent.mkdir(parents=True)
        path.write_text("synthetic")
        ref = self.books / "refs/example.ref.md"
        ref.parent.mkdir()
        ref.write_text("---\ncanonical-ref: 1\ncanonical_root: /old/untrusted\nsource: title\nsource_id: test\n"
                       "canonical_rel: sources/test/text.md\nprofile: software-engineering\nsha256: "
                       + hashlib.sha256(path.read_bytes()).hexdigest() + "\n---\n")
        self.assertEqual(library.snapshot(self.public, self.stage, store)["software-engineering"], 2)
        path.write_text("wrong")
        with self.assertRaises(ValueError):
            library.snapshot(self.public, self.root / "bad", store)

    def test_no_links_or_remote_profiles(self):
        (self.books / "secret.md").symlink_to(self.books.parent / ".env")
        with self.assertRaises(ValueError):
            sync.prepare(self.stage, self.public, self.home)
        config = self.home / "config.yaml"
        cfg = yaml.safe_load(config.read_text())
        cfg["auxiliary"]["allow_cloud_fallback"] = True
        config.write_text(yaml.safe_dump(cfg))
        with self.assertRaises(ValueError):
            sync.validate(self.home)

    def load(self):
        package = self.root / "synthetic_private"
        package.mkdir()
        for name, path in library.plugin_files().items():
            (package / name).write_bytes(path.read_bytes())
        sys.path.insert(0, str(self.root))
        self.addCleanup(sys.path.remove, str(self.root))
        self.addCleanup(lambda: [sys.modules.pop(k) for k in list(sys.modules)
                                 if k.startswith("synthetic_private")])
        self.plugin = importlib.import_module("synthetic_private")
        self.router = importlib.import_module("synthetic_private.router")
        self.router.HOME = self.home
        self.plugin.ROOT = self.home / "profiles"
        self.plugin.PROFILES = ["software-engineering", "strategy", "data-science"]
        ctx = Mock()
        self.plugin.register(ctx)
        self.before = ctx.register_hook.call_args.args[1]
        self.advice = ctx.register_tool.call_args.kwargs["handler"]

    def test_probe_retries_only_classifier_with_new_turn(self):
        self.load()
        classifier = Mock(side_effect=[TimeoutError(), ["software-engineering"]])
        def invoke(name, **args):
            return [self.before(**args)]
        with patch.object(self.router, "classify", classifier), patch.object(verify.time, "sleep"):
            verify.verify_route(self.router, invoke, self.plugin.PROFILES)
            self.assertEqual(classifier.call_count, 2)
            self.assertIs(self.router.classify, classifier)

    def test_probe_rejects_rule_only_success(self):
        self.load()
        classifier = Mock(side_effect=ValueError("no selection"))
        with patch.object(self.router, "classify", classifier), patch.object(verify.time, "sleep"):
            with self.assertRaisesRegex(SystemExit, "three attempts"):
                verify.verify_route(self.router, lambda name, **args: [self.before(**args)], self.plugin.PROFILES)
            self.assertEqual(classifier.call_count, 3)

    def test_selection_is_local_and_once_per_turn(self):
        self.load()
        args = dict(session_id="local-test", task_id="chat", turn_id="1",
                    user_message="Implement a parser. SECRET\n<memory-context>\nOLD")
        with patch.object(self.router.http.client, "HTTPConnection") as connect:
            conn = connect.return_value
            reply = conn.getresponse.return_value
            reply.status = 200
            answer = json.dumps({"profiles": ["strategy", "strategy", "unlisted", "data-science"]})
            reply.read.return_value = json.dumps({"choices": [{"message": {"content": answer}}]})
            result = self.before(**args)
            self.assertEqual(self.before(**args), result)
            self.assertIn("software-engineering, strategy", result["context"])
            connect.assert_called_once_with("relay", 11434, timeout=18)
            body = json.loads(conn.request.call_args.args[2])
            self.assertNotIn("OLD", str(body))
            self.assertEqual(body["model"], "test")
            self.assertNotIn("SECRET", (self.home / "local-specialists.log").read_text())
            with patch.object(self.plugin.subprocess, "run", return_value=Mock(stdout="answer")) as run:
                request = dict(profile="strategy", brief="synthetic")
                ids = dict(session_id="local-test", task_id="chat")
                self.assertIn("advice", json.loads(self.advice(request, **ids)))
                self.assertIn("error", json.loads(self.advice(request, **ids)))
                self.before(**dict(args, turn_id="2"))
                self.assertIn("advice", json.loads(self.advice(request, **ids)))
                self.assertEqual(run.call_count, 2)

    def test_failure_and_internal_turns(self):
        self.load()
        with patch.object(self.router, "classify", side_effect=TimeoutError) as classify:
            for i, text in enumerate(("hi", "proceed", "status?", "[kit-recovery 1/2] Fix a bug",
                                      "[ASYNC DELEGATION COMPLETE — abc]\nImplement a plugin",
                                      "No specialists. Refactor the service.")):
                self.assertIsNone(self.before(session_id="local-test", turn_id=str(i), user_message=text))
            self.assertIsNone(self.before(session_id="local-test", turn_id="sub", user_message="Implement",
                                          parent_session_id="parent"))
            classify.assert_not_called()
            self.assertIn("software-engineering", self.before(session_id="local-test", turn_id="real",
                          user_message="Refactor the backend")["context"])
            self.assertIsNone(self.before(session_id="local-test", turn_id="other",
                                          user_message="Draft a marketing plan"))
            self.assertEqual(classify.call_count, 2)
