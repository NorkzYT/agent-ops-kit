"""The workers' own Claude bridge. install.sh runs from a copied kit; no service is started."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fleet_session import SCRIPTS, load, script


PIN = "CLAUDE_BIN=/opt/claude/1.2.3/claude\nCLAUDE_BIN_VERSION=1.2.3\n"


class Bridge(unittest.TestCase):
    """install.sh from a copied kit with a synthetic .env and a systemctl that only notes its calls."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.kit, self.units = self.root / "kit", self.root / "home/.config/systemd/user"
        shutil.copytree(SCRIPTS / "claude-max-proxy", self.kit / "scripts/claude-max-proxy")
        for name in ("lib.sh", "git_sign_in.py"):
            shutil.copy(SCRIPTS / name, self.kit / "scripts" / name)
        self.calls = self.root / "calls"
        script(self.root / "bin/systemctl", f'#!/bin/sh\necho "$@" >> {self.calls}\n')
        # The bridge answers the second question, so nothing asks a real one.
        self.asked = self.root / "asked"
        script(self.root / "bin/curl", f'#!/bin/sh\necho "$@" >> {self.asked}\ntest "$(wc -l < {self.asked})" = 2\n')
        script(self.root / "bin/sleep", "#!/bin/sh\n")
        self.data = self.kit / "data/claude-max-proxy"

    def install(self, mode, extra="", pin=PIN, kit=None, **more):
        (self.kit / ".env").write_text(f"REPOS_DIR={self.root}/repos\nCLAUDE_MAX_PROXY_API_KEY=main-secret\n{pin}{extra}")
        env = {"HOME": str(self.root / "home"), "PATH": f"{self.root}/bin:/usr/bin:/bin", "TMPDIR": str(self.root), **more}
        return subprocess.run(["bash", str((kit or self.kit) / "scripts/claude-max-proxy/install.sh"), mode], env=env,
                              capture_output=True, text=True, timeout=120)

    def settings(self):
        return dict(line.split("=", 1) for line in (self.data / "fleet.env").read_text().splitlines() if line[0] != "#")

    def test_render_only_covers_both_bridges(self):
        result = self.install("--render-only")
        self.assertEqual(result.returncode, 0, result.stderr)
        settings = self.settings()
        self.assertEqual((settings["CLAUDE_HERMES_BRIDGE_PORT"], settings["CLAUDE_HERMES_BRIDGE_MAX_TURNS"]), ("3458", "24"))
        with patch.dict(os.environ, HOME=str(self.root / "home")):  # the sandbox shows the folder of exactly this socket
            self.assertEqual(settings["CLAUDE_HERMES_BRIDGE_SOCKET"], str(load("s", SCRIPTS / "fleet_session.py").BRIDGE / "bridge.sock"))
        self.assertNotIn("CLAUDE_HERMES_BRIDGE_SOCKET", (self.data / "proxy.env").read_text(), "the owner's own bridge has none")
        self.assertEqual(settings["CLAUDE_MAX_PROXY_API_KEY"], load("s", SCRIPTS / "fleet_session.py").fleet_key("main-secret"))
        self.assertNotIn("main-secret", (self.data / "fleet.env").read_text() + result.stdout + result.stderr)
        self.assertEqual((self.data / "fleet.env").stat().st_mode & 0o777, 0o600)
        own, fleet = ((self.units / f"claude-hermes-bridge{n}.service").read_text() for n in ("", "-fleet"))
        self.assertNotRegex(fleet, "__[A-Z_]+__")
        self.assertEqual(own.replace("proxy.env", "fleet.env"), fleet)
        self.assertIn(f"EnvironmentFile={self.data}/proxy.env\n", own)
        self.assertFalse(self.calls.exists())

    def test_the_install_makes_the_empty_folder_of_gh(self):
        folder = self.root / "home/.local/share/agent-ops-kit/no-github-sign-in"
        for mode in ("--render-only", "--fleet-bridge"):
            with self.subTest(mode):
                self.assertEqual(self.install(mode).returncode, 0)
                self.assertEqual((folder.stat().st_mode & 0o777, list(folder.iterdir())), (0o500, []))
                folder.rmdir()
        folder.mkdir()
        (folder / "hosts.yml").write_text("x")
        self.calls.unlink()
        result = self.install("--fleet-bridge")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must be empty", result.stderr)
        self.assertFalse(self.calls.exists(), "no service starts with a fault")

    def test_fleet_install_leaves_the_other_services_alone(self):
        result = self.install("--fleet-bridge", "CLAUDE_FLEET_BRIDGE_PORT=4000\nCLAUDE_FLEET_BRIDGE_MAX_TURNS=5\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([p.name for p in self.units.iterdir()], ["claude-hermes-bridge-fleet.service"])
        self.assertFalse((self.data / "proxy.env").exists())
        self.assertEqual(self.settings()["CLAUDE_HERMES_BRIDGE_PORT"], "4000")
        self.assertEqual(self.calls.read_text().splitlines(), [
            "--user daemon-reload", "--user enable claude-hermes-bridge-fleet.service",
            "--user restart claude-hermes-bridge-fleet.service"])

    def test_it_says_started_only_after_the_bridge_answers(self):
        result = self.install("--fleet-bridge")
        self.assertIn("fleet bridge started", result.stdout)
        self.assertEqual(self.asked.read_text().splitlines(), [
            f"-fsS -m 3 --noproxy * --unix-socket {self.settings()['CLAUDE_HERMES_BRIDGE_SOCKET']} http://bridge/health"] * 2)
        script(self.root / "bin/curl", f"#!/bin/sh\necho >> {self.root}/tries\nexit 7\n")
        result = self.install("--fleet-bridge")
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("started", result.stdout + result.stderr)
        self.assertIn("the fleet bridge does not answer. Logs: journalctl --user -u claude-hermes-bridge-fleet.service", result.stderr)
        self.assertIn("still enabled and may still run. To stop it: systemctl --user disable --now claude-hermes-bridge-fleet.service",
                      result.stderr)
        self.assertEqual(len((self.root / "tries").read_text().splitlines()), 90, "more seconds than claude has for its version")

    def test_without_curl_no_service_is_touched(self):
        (self.root / "bin/curl").unlink()
        for path in Path("/usr/bin").iterdir():
            if path.name not in ("curl", "systemctl", "sleep"):
                (self.root / "bin" / path.name).symlink_to(path)
        result = self.install("--fleet-bridge", PATH=str(self.root / "bin"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("curl not found", result.stderr)
        self.assertFalse(self.calls.exists())

    def test_only_the_operators_checkout_will_do(self):
        other = self.root / "other"
        other.mkdir()
        (other / ".env").write_text("CLAUDE_MAX_PROXY_API_KEY=other-secret\n")  # some project of the operator
        clone = self.root / "clone"
        shutil.copytree(self.kit / "scripts", clone / "scripts")
        (clone / ".env").write_text("# CLAUDE_MAX_PROXY_API_KEY=other-secret\nA=b\n")
        for folder in (other, clone):
            for mode in ("--fleet-bridge", "--render-only"):
                result = self.install(mode, KIT_CHECKOUT=str(folder))
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"{folder} is not your kit checkout", result.stderr)
                self.assertNotIn("secret", result.stdout + result.stderr)
                self.assertFalse(self.calls.exists() or self.units.exists() or (folder / "data").exists())

    def test_both_bridges_get_the_one_claude_version(self):
        self.assertEqual(self.install("--render-only").returncode, 0)
        for name in ("proxy.env", "fleet.env"):
            self.assertIn("\n" + PIN, (self.data / name).read_text(), name)

    def test_no_claude_version_no_bridge_for_workers(self):
        for pin in ("", *PIN.splitlines(keepends=True)):
            with self.subTest(pin):
                result = self.install("--fleet-bridge", pin=pin)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("CLAUDE_BIN and CLAUDE_BIN_VERSION must name one tested claude", result.stderr)
                self.assertFalse(self.calls.exists() or any(self.units.iterdir()) or (self.data / "fleet.env").exists())
        result = self.install("--render-only", pin="")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("must name one tested claude", result.stderr + result.stdout)

    def test_a_read_only_copy_installs_for_the_checkout(self):
        """Behind a link, as an operator changes to the next copy. Only the code comes from there."""
        copy, link = self.root / "copies/one", self.root / "copies/current"
        shutil.copytree(self.kit / "scripts", copy / "scripts")
        link.symlink_to("one")
        folders = [copy, *(path for path in copy.rglob("*") if path.is_dir())]
        for folder in folders:
            folder.chmod(0o500)
            self.addCleanup(folder.chmod, 0o700)
        self.assertIn("one/.env not found", self.install("--fleet-bridge", kit=copy).stderr)
        self.assertIn("must be a full path", self.install("--fleet-bridge", kit=copy, KIT_CHECKOUT="kit").stderr)
        self.assertFalse(self.calls.exists())
        for mode, names in (("--fleet-bridge", ("-fleet",)), ("--render-only", ("", "-fleet"))):
            result = self.install(mode, kit=link, KIT_CHECKOUT=str(self.kit))
            self.assertEqual(result.returncode, 0, result.stderr)
            for name in names:
                unit = (self.units / f"claude-hermes-bridge{name}.service").read_text()
                self.assertIn(f"ExecStart=/usr/bin/env python3 {link}/scripts/claude-max-proxy/hermes_bridge.py\n", unit)
                self.assertIn(f"EnvironmentFile={self.data}/{'fleet' if name else 'proxy'}.env\n", unit)
        self.assertIn(f"{link}/scripts/claude-max-proxy/run.sh {self.kit}/vendor/", (self.units / "claude-max-proxy.service").read_text())
        self.assertEqual({path.name for path in copy.iterdir()}, {"scripts"})

    def test_no_key_no_bridge(self):
        result = self.install("--fleet-bridge", "CLAUDE_MAX_PROXY_API_KEY=\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.calls.exists() or self.units.exists() and any(self.units.iterdir()))


if __name__ == "__main__":
    unittest.main()
