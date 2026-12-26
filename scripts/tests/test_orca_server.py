import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import orca_server as server


class RestartTests(unittest.TestCase):
    def test_slow_restart_waits_for_systemd_before_verification(self):
        calls = []

        def command(args, *, timeout, **kwargs):
            calls.append((args[2], timeout))
            if args[2] == "restart" and timeout is not None and timeout < 90:
                raise server.subprocess.TimeoutExpired(args, timeout)
            return ""

        with patch.object(server.subprocess, "check_output", side_effect=command), \
                patch.object(server, "live") as live:
            server.restart(Path("candidate"))
        self.assertEqual(calls, [("daemon-reload", 45), ("restart", None)])
        live.assert_called_once_with(Path("candidate"))


class ServerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.old, self.new = root / "1.0.9", root / "1.0.10"
        for build in (self.old, self.new):
            cli = build / server.BIN
            cli.parent.mkdir(parents=True)
            cli.write_text(build.name)
        self.link = root / "cli"
        self.link.symlink_to(self.old / server.BIN)
        self.files = [root / name for name in ("service", "dispatcher", "shim")]
        for path in self.files:
            path.write_text(f"exec {self.link.readlink()} serve --refuse-public")
        self.enterContext(patch.multiple(server, ROOT=root, CLI=self.link, FILES=self.files))
        self.enterContext(patch.object(server, "live"))
        self.restart = self.enterContext(patch.object(server, "restart"))
        self.info = dict(truncated=False, hostScope=dict(hostIds=["local"]), agents=[dict(state="done")])

        def run(cmd, *args):
            if cmd == "systemctl":
                return "no"
            if args[0] == "agent":
                return json.dumps(dict(ok=True, result=self.info))
            return cmd.read_text()

        self.enterContext(patch.object(server, "run", side_effect=run))

    def check_build(self, build):
        self.assertEqual(self.link.readlink(), build / server.BIN)
        for path in self.files:
            self.assertEqual(path.read_text(), f"exec {build / server.BIN} serve --refuse-public")

    def test_switch_then_rollback(self):
        server.switch(self.old, self.new)
        self.check_build(self.new)
        server.main("rollback")
        self.check_build(self.old)
        self.assertEqual(self.restart.call_count, 2)

    def test_failed_restart_restores_all_paths(self):
        self.restart.side_effect = [RuntimeError("offline"), None]
        with self.assertRaisesRegex(RuntimeError, "offline"):
            server.switch(self.old, self.new)
        self.check_build(self.old)
        self.restart.assert_called_with(self.old)

    def test_busy_or_truncated_is_refused(self):
        for state, partial in (("working", False), ("waiting", False), ("done", True)):
            self.info.update(agents=[dict(state=state)], truncated=partial)
            with self.assertRaisesRegex(RuntimeError, "unfinished"):
                server.switch(self.old, self.new)
            self.check_build(self.old)
        self.restart.assert_not_called()

    def test_bad_hash_blocks_extraction(self):
        with patch.object(server.subprocess, "run"):
            (self.new / "orca.deb").write_bytes(b"corrupt")
            with self.assertRaisesRegex(RuntimeError, "digest"):
                server.stage(self.new, "1.1.0", "https://example.invalid", "0" * 64, self.old)
