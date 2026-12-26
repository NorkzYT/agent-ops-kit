"""Offline single-peer bridge checks. Never connect to a remote machine."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

HERE = Path(__file__).resolve().parents[2] / "docker/orca-local"
sys.path.insert(0, str(HERE))
import enable_ssh
import prepare
import tail_ssh
from enable_neo import replace
sys.path.pop(0)

IP = "100.64.8.9"
USER = "operator"


def network():
    return dict(BackendState="Running", Peer={"test": dict(
        TailscaleIPs=[IP], Online=True, sshHostKeys=["ssh-ed25519 YWJjZA=="])})


class UserRuntimeTest(unittest.TestCase):
    def test_remote_shell_uses_current_users_runtime(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(Path, "is_dir", return_value=True), \
                patch.object(Path, "stat") as stat:
            stat.return_value.st_uid = os.getuid()
            enable_ssh.user_runtime()
            self.assertEqual(os.environ["XDG_RUNTIME_DIR"], f"/run/user/{os.getuid()}")
            stat.return_value.st_uid += 1
            with self.assertRaisesRegex(SystemExit, "without sudo"):
                enable_ssh.user_runtime()

    def test_preserve_existing_directory_and_report_missing_login(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, XDG_RUNTIME_DIR=folder):
            enable_ssh.user_runtime()
            self.assertEqual(os.environ["XDG_RUNTIME_DIR"], folder)
            os.environ["XDG_RUNTIME_DIR"] = folder + "/missing"
            with self.assertRaisesRegex(SystemExit, "without sudo"):
                enable_ssh.user_runtime()


class SshTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name).resolve()
        home = root / "state/.hermes"
        home.mkdir(parents=True)
        (root / "compose.yaml").write_bytes((HERE / "compose.yaml").read_bytes())
        (home / "SOUL.md").write_text("existing")
        (home / "config.yaml").write_text(yaml.safe_dump(prepare.config(["local"])))
        (home / "honcho.json").write_text('{"baseUrl":"http://memory:8000","hosts":{}}')
        paths = patch.multiple(enable_ssh, ROOT=root, HOME=home, UNITS=root / "units")
        paths.start()
        self.addCleanup(paths.stop)
        for path, data in enable_ssh.plan(USER, IP, network()).items():
            replace(path, data)

    def test_repeat_install_and_refuse_drift(self):
        self.assertEqual(enable_ssh.plan(USER, IP, network()), {})
        config = self.root / "state/.hermes/config.yaml"
        cfg = yaml.safe_load(config.read_bytes())
        self.assertEqual(cfg["mcp_servers"]["tail_ssh"]["trust"], "untrusted")
        self.assertIn("tail_ssh", cfg["platform_toolsets"]["acp"])
        self.assertFalse((self.root / "state/peer.json").exists())
        with self.assertRaises(SystemExit):
            enable_ssh.plan("other", IP, network())
        for change in [dict(Online=False), dict(TailscaleIPs=["100.64.8.10"]),
                       dict(sshHostKeys=[]), dict(sshHostKeys=["ssh-ed25519 ZGVm"])]:
            status = network()
            status["Peer"]["test"].update(change)
            with self.subTest(change=change), self.assertRaises(SystemExit):
                enable_ssh.plan(USER, IP, status)
        cfg["auxiliary"]["allow_cloud_fallback"] = True
        config.write_text(yaml.safe_dump(cfg))
        with self.assertRaises(ValueError):
            enable_ssh.plan(USER, IP, network())

    def test_hosted_bridge_separate_socket_and_existing_pin_only(self):
        root = self.root / "refuseless"
        home = root / "state/.hermes"
        home.mkdir(parents=True)
        (home / "SOUL.md").write_text("existing")
        cfg = prepare.config(["test"])
        config = home / "config.yaml"
        config.write_text(yaml.safe_dump(cfg))
        with self.assertRaisesRegex(SystemExit, "Refuseless"):
            enable_ssh.plan(USER, IP, network(), hosted=True)
        cfg["model"].update(provider="custom:refuseless", base_url="http://hosted:8080/v1")
        config.write_text(yaml.safe_dump(cfg))
        for user in ("other", USER):
            status = network()
            if user == USER:
                status["Peer"]["test"]["sshHostKeys"] = ["ssh-ed25519 ZGVm"]
            with self.assertRaisesRegex(SystemExit, "host key"):
                enable_ssh.plan(user, IP, status, hosted=True)
        changes = enable_ssh.plan(USER, IP, network(), hosted=True)
        self.assertIn(b"/refuseless/state/tail-ssh.sock", changes[enable_ssh.UNITS / enable_ssh.HOSTED_SOCKET])
        self.assertIn(b"PartOf=orca-refuseless-ssh.socket", changes[enable_ssh.UNITS / enable_ssh.HOSTED_SERVICE])
        self.assertIn("tail_ssh", yaml.safe_load(changes[config])["platform_toolsets"]["acp"])
        for path, data in changes.items():
            self.assertTrue(path.is_relative_to(root) or path.name.startswith("orca-refuseless-ssh"))
            replace(path, data)
        self.assertEqual(enable_ssh.plan(USER, IP, network(), hosted=True), {})
        self.assertEqual(enable_ssh.plan(USER, IP, network()), {})

    def test_invalid_input_cannot_launch_ssh(self):
        for user, ip in [("root", IP), ("-F", IP), ("a@b", IP), (USER, "127.0.0.1"), (USER, "example.org")]:
            with self.assertRaises(ValueError):
                tail_ssh.destination(user, ip)
        with patch("tail_ssh.subprocess.Popen") as popen:
            for args in [None, {}, dict(command=""), dict(command="a\x00b"),
                         dict(command="x" * (tail_ssh.LIMIT + 1)), dict(command="id", user="other"),
                         dict(command="id", host="example.org"), dict(command="id", options=["-A"])]:
                with self.assertRaises(ValueError):
                    tail_ssh.remote(args, self.root / "ssh")
            popen.assert_not_called()

    def simulate(self, output):
        command = "echo 'shell input'; exit 7"
        with patch("tail_ssh.subprocess.Popen") as popen, patch("tail_ssh.select.select", return_value=([9], [], [])), \
                patch("tail_ssh.os.read", side_effect=[output, b""]):
            child = popen.return_value.__enter__.return_value
            child.wait.return_value = 7
            result = tail_ssh.remote(dict(command=command), self.root / "ssh")
            popen.assert_called_once()
            argv = popen.call_args.args[0]
            self.assertEqual(argv[-2:], [f"{USER}@{IP}", "/bin/sh -s"])
            self.assertNotIn(command, " ".join(argv))
            self.assertIn("-oIdentityAgent=none", argv)
            self.assertIn("-oStrictHostKeyChecking=yes", argv)
            self.assertIn("-oClearAllForwardings=yes", argv)
            self.assertIn("tailscale0", argv)
            child.stdin.write.assert_called_once_with(command.encode() + b"\n")
            return result

    def test_exit_status_no_replay_and_limits(self):
        self.assertEqual(self.simulate(b"finished"), dict(output="finished", exit_code=7))
        self.assertEqual(self.simulate(b"https://login.tailscale.com/a/test"), dict(error=tail_ssh.CHECK))
        self.assertIn("error", self.simulate(b"x" * (tail_ssh.LIMIT + 1)))
