import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fleet_candidate as candidate


class Candidate(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        home = patch.dict(os.environ, HOME=str(self.root))  # the runs below make an empty folder in it
        home.start()
        self.addCleanup(home.stop)
        repo = self.root / "source"
        tree = self.root / "test"

        def git(*args):
            return subprocess.check_output(["git", "-c", "user.name=Test", "-c", "user.email=test@example.test",
                                            "-c", "core.hooksPath=/dev/null", *args],
                                           cwd=self.root, text=True).strip()

        git("init", "-q", "-b", "main", str(repo))
        git("-C", str(repo), "commit", "-qm", "test", "--allow-empty")
        git("-C", str(repo), "worktree", "add", "-q", "-b", "integration/example", str(tree))
        self.rev = git("-C", str(repo), "rev-parse", "HEAD")
        (self.root / "config.json").write_text(json.dumps(dict(repo=str(repo), supervise=True)))
        (self.root / "state.json").write_text('{"paused":false}')
        (self.root / "integration.json").write_text(json.dumps(dict(
            worktree=str(tree), branch="integration/example")))
        self.runner = self.root / "staging-runner"
        self.runner.write_text('#!/bin/sh\necho "$1" >> ../steps\ntest ! -e "../fail-$1"\n')
        self.runner.chmod(0o700)

    def test_exact_head_once(self):
        candidate.run(self.root, self.rev)
        self.assertFalse((self.root / "steps").exists())
        for _ in range(2):
            self.assertEqual(candidate.run(self.root, self.rev, True)["status"], "verified")
        self.assertEqual((self.root / "steps").read_text().split(), ["prepare", "switch", "verify"])

    def test_recovery(self):
        for step, status in (("prepare", "preflight_failed"), ("switch", "recovered"),
                             ("verify", "recovered"), ("recover", "recovery_failed")):
            (self.root / ("fail-" + step)).touch()
            with self.assertRaises(subprocess.CalledProcessError):
                candidate.run(self.root, self.rev, True)
            self.assertEqual(json.loads((self.root / "candidate.json").read_text())["status"], status)
            if step != "verify":
                (self.root / ("fail-" + step)).unlink()
        with self.assertRaises(ValueError):
            candidate.run(self.root, self.rev, True)

    def test_post_prepare_drift(self):
        self.runner.write_text('#!/bin/sh\ntest "$1" = prepare && touch changed\n')
        with self.assertRaises(ValueError):
            candidate.run(self.root, self.rev, True)
        self.assertEqual(json.loads((self.root / "candidate.json").read_text())["status"], "preflight_failed")

    def test_guard(self):
        with self.assertRaises(ValueError):
            candidate.run(self.root, "0" * 40, True)
        self.runner.chmod(0o755)
        with self.assertRaises(ValueError):
            candidate.run(self.root, self.rev, True)
        self.runner.chmod(0o700)
        (self.root / "test/dirty").touch()
        with self.assertRaises(ValueError):
            candidate.run(self.root, self.rev, True)
        (self.root / "state.json").write_text('{"paused":true}')
        with self.assertRaises(ValueError):
            candidate.run(self.root, self.rev, True)
        self.assertFalse((self.root / "steps").exists())

    def test_roadmap_requires_verified_checkout_for_dispatch(self):
        import fleet
        cfg = self.root / "config.json"
        cfg.write_text(json.dumps(dict(repo=str(self.root / "source"), base="integration/example",
                                       supervise=True, roadmap=True, limit=2)))
        task = dict(state="ready", lane="ui", priority="P1", created=10, depends=[])
        (self.root / "state.json").write_text(json.dumps(dict(paused=False, tasks=dict(one=task))))
        candidate.run(self.root, self.rev, True)
        self.assertEqual(fleet.run(self.root, "dispatch")["preview"], ["one"])
        dirty = self.root / "test/dirty"
        dirty.touch()
        self.assertFalse(fleet.run(self.root, "dispatch")["preview"])
        dirty.unlink()
        for status, revision in [("preparing", self.rev), ("verified", "0" * 40)]:
            (self.root / "candidate.json").write_text(json.dumps(dict(status=status, revision=revision)))
            with self.assertRaisesRegex(ValueError, "verified integration"):
                fleet.run(self.root, "dispatch", apply=True)
