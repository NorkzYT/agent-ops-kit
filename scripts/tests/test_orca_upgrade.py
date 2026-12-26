"""Offline fixtures for candidate checks, backups, upgrade and recovery."""
import io
import socket
import sqlite3
from contextlib import closing
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

HERE = Path(__file__).resolve().parents[2] / "docker/orca-local"
sys.path.insert(0, str(HERE))
import upgrade_check as check
import upgrade
import update_runtime
from prepare import config
sys.path.pop(0)


class UpgradeCheck(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.sha = "a" * 40

    def release(self, **fields):
        release = dict(draft=False, prerelease=False, tag_name="v1.2.3", target_commitish="main")
        release.update(fields)
        return io.BytesIO(json.dumps(release).encode())

    @patch.object(check.urllib.request, "urlopen")
    def test_resolve_exact_stable_tag(self, get):
        get.side_effect = [self.release(), io.BytesIO(self.sha.encode())]
        self.assertEqual(check.stable(), ("v1.2.3", self.sha))
        self.assertEqual(get.call_args.args[0].full_url, check.API + "/commits/refs/tags/v1.2.3")
        for bad in (dict(prerelease=True), dict(draft=True), dict(tag_name="../main"),
                    dict(target_commitish="f" * 40)):
            get.side_effect = [self.release(**bad), io.BytesIO(self.sha.encode())]
            with self.assertRaises(SystemExit):
                check.stable()

    @patch.object(check.subprocess, "check_output")
    def test_snapshot_warning_uses_file_presence(self, git):
        git.return_value = self.sha
        (self.root / "state.db").touch()
        snap = self.root / "state-snapshots/20260101-120000-pre-update"
        snap.mkdir(parents=True)
        with patch.object(check, "PUBLIC", self.root), patch("builtins.print") as output:
            self.assertEqual(check.public_status(), self.sha)
            self.assertIn("lacks state.db", str(output.call_args_list))
            output.reset_mock()
            (snap / "state.db").touch()
            check.public_status()
            self.assertNotIn("lacks state.db", str(output.call_args_list))

    def test_worker_and_specialist_must_also_use_private_routes(self):
        for home in (self.root, self.root / "profiles/coder", self.root / "profiles/test"):
            home.mkdir(parents=True, exist_ok=True)
            (home / "config.yaml").write_text(yaml.safe_dump(config(["local"])))
            (home / "honcho.json").write_text('{"baseUrl":"http://memory:8000","hosts":{}}')
        with patch("builtins.print"):
            check.private_routes(self.root)
        for section, key, value in (("delegation", "fallback_providers", ["other"]),
                                    ("memory", "provider", "other"),
                                    ("auxiliary", "allow_cloud_fallback", True)):
            cfg = config(["local"])
            cfg[section][key] = value
            (home / "config.yaml").write_text(yaml.safe_dump(cfg))
            with self.assertRaises(SystemExit):
                check.private_routes(self.root)

    @patch.object(check, "run_probe")
    @patch.object(check, "dependencies", side_effect=["old", "new"])
    @patch.object(check, "archive")
    def test_different_dependencies_block_reuse(self, archive, deps, run):
        with self.assertRaisesRegex(SystemExit, "dependencies changed"):
            check.probe(self.root, self.sha)
        run.assert_not_called()

    @patch.object(check.subprocess, "run")
    def test_container_has_only_scratch_mounts(self, run):
        check.run_probe(self.root)
        cmd = run.call_args.args[0]
        for option in ("--network=none", "--read-only", "--pull=never", "--cap-drop=ALL", "--rm"):
            self.assertIn(option, cmd)
        mounts = [cmd[i+1] for i, arg in enumerate(cmd) if arg == "-v"]
        self.assertEqual(mounts, [f"{self.root}/{part}:/{part}:ro" for part in ("runtime", "python", "deps")]
                         + [f"{self.root}/state:/state:rw"])

    @patch.object(check, "check_launcher")
    @patch.object(check, "public_status")
    @patch.object(check, "verify_installed", return_value=check.REVISION)
    @patch.object(check, "private_routes")
    @patch.object(check, "probe")
    def test_check_never_activates_and_refuses_unknown_revision(self, probe, routes, installed, public, launcher):
        with patch.object(check, "stable", return_value=("v1.2.3", self.sha)), \
                patch("builtins.print") as output, patch.dict("os.environ", APPLY="1"):
            check.main()
            self.assertEqual(probe.call_args.args[1], self.sha)
            self.assertIn("No activation or restart", str(output.call_args_list))
            installed.return_value = "f" * 40
            self.enterContext(patch.object(check, "ROOT", self.root))
            with self.assertRaises(SystemExit):
                check.main()
            probe.assert_called_once()

    def test_idle_and_online_backup_with_wal(self):
        with closing(sqlite3.connect(self.root / "state.db")) as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE session_admissions(status TEXT);
                CREATE TABLE session_turn_leases(expires_at INTEGER);
                INSERT INTO session_admissions VALUES ('queued');
            """)
            with self.assertRaises(SystemExit):
                upgrade.require_idle(self.root)
            upgrade.require_idle(self.root, native=True)
            db.executescript("UPDATE session_admissions SET status='terminal';"
                             "INSERT INTO session_turn_leases VALUES (unixepoch()+300);")
            with self.assertRaises(SystemExit):
                upgrade.require_idle(self.root)
            with self.assertRaises(SystemExit):
                upgrade.require_idle(self.root, native=True)
            db.executescript("DELETE FROM session_turn_leases;")
            upgrade.require_idle(self.root)
            with patch.object(check, "PUBLIC", self.root):
                upgrade.regular_backup()
            copy, = self.root.glob("backups/before-upgrade-*/state.db")
            with closing(sqlite3.connect(copy)) as backup:
                self.assertEqual(backup.execute("SELECT status FROM session_admissions").fetchone(), ("terminal",))

    @patch.object(upgrade, "activate")
    @patch.object(upgrade, "upgrade_regular")
    @patch.object(upgrade, "private_agent")
    @patch.object(check, "probe")
    @patch.object(check, "inspect_installations")
    def test_skips_current_installations_and_refuses_release_change(self, inspect, probe, agent, regular, activate):
        inspect.return_value = (self.sha, self.sha, self.sha)
        upgrade.apply()
        probe.assert_not_called()
        agent.assert_not_called()
        inspect.return_value = (self.sha, check.LEGACY, self.sha)
        with patch.object(upgrade, "ROOT", self.root), patch.object(check, "stable") as stable, \
                patch.object(check, "public_revision", return_value=self.sha):
            stable.return_value = ("v1.2.3", "f" * 40)
            with self.assertRaises(SystemExit):
                upgrade.apply()
            activate.assert_not_called()
            stable.return_value = ("v1.2.3", self.sha)
            upgrade.apply()
            regular.assert_not_called()
            activate.assert_called_once()
            inspect.return_value = ("b" * 40, check.LEGACY, self.sha)
            with self.assertRaises(SystemExit):
                upgrade.apply(private_only=True)
            regular.assert_not_called()

    def test_failed_private_verification_restores_old_state_without_copying_sockets(self):
        root = self.root
        home = root / "state/.hermes"
        home.mkdir(parents=True)
        stage = root / "stage"
        for part in ("upstream", "deps", "python"):
            (root / part).mkdir()
            (root / part / "old").touch()
            (stage / ("runtime" if part == "upstream" else part)).mkdir(parents=True)
        with closing(sqlite3.connect(home / "state.db")) as db:
            db.execute("CREATE TABLE test(value)")
        def fail(cid):
            (home / "after").touch()
            raise RuntimeError("synthetic failure")

        with (socket.socket(socket.AF_UNIX) as sock,
              patch.object(upgrade, "ROOT", root), patch.object(update_runtime, "ROOT", root),
              patch.object(upgrade, "PRIVATE", home),
              patch.object(check, "public_revision", return_value=self.sha),
              patch.object(check, "check_launcher"), patch.object(check, "private_routes"),
              patch.object(upgrade, "private_agent", return_value="agent"),
              patch.object(upgrade, "stopped"), patch.object(upgrade, "idle"),
              patch.object(upgrade, "require_idle"), patch.object(upgrade, "start") as start,
              patch.object(upgrade, "live_check", side_effect=fail),
              patch.object(upgrade.subprocess, "run"),
              patch.object(upgrade.subprocess, "check_output", return_value="true")):
            sock.bind(str(root / "state/bridge.sock"))
            with self.assertRaisesRegex(RuntimeError, "synthetic failure"):
                upgrade.activate(stage, self.sha)
            self.assertEqual(start.call_count, 2)
            self.assertTrue((root / "upstream/old").is_file())
            self.assertFalse((root / "runtime-revision").exists())
            self.assertTrue((root / "state/bridge.sock").is_socket())
            self.assertFalse((home / "after").exists())
            self.assertTrue(next(root.glob("before-runtime-*/failed/.hermes/after")).exists())

    @patch.object(check, "check_launcher")
    @patch.object(check, "public_revision")
    @patch.object(upgrade, "regular_backup")
    @patch.object(upgrade, "require_idle")
    @patch.object(upgrade.subprocess, "run")
    @patch.object(upgrade.subprocess, "check_output", return_value=b"")
    @patch.object(upgrade.sys, "stdin")
    def test_native_update_requires_clean_checkout_backup_and_exact_result(
            self, stdin, git, run, idle, backup, revision, launcher):
        stdin.isatty.return_value = True
        git.return_value = b"local edits"
        with self.assertRaises(SystemExit):
            upgrade.upgrade_regular(self.sha)
        backup.assert_not_called()
        run.assert_not_called()
        git.return_value = b""
        revision.return_value = "b" * 40
        with self.assertRaisesRegex(SystemExit, "tested commit"):
            upgrade.upgrade_regular(self.sha)
        backup.assert_called_once()
        self.assertEqual(idle.call_count, 2)
        self.assertEqual(run.call_args.args[0][1:], ["update", "--channel", "stable", "--backup"])
        launcher.assert_not_called()
        revision.return_value = self.sha
        upgrade.upgrade_regular(self.sha)
        launcher.assert_called_once()
