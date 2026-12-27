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


class Bridge(unittest.TestCase):
    """install.sh from a copied kit with a synthetic .env and a systemctl that only notes its calls."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.kit, self.units = self.root / "kit", self.root / "home/.config/systemd/user"
        shutil.copytree(SCRIPTS / "claude-max-proxy", self.kit / "scripts/claude-max-proxy")
        shutil.copy(SCRIPTS / "lib.sh", self.kit / "scripts/lib.sh")
        self.calls = self.root / "calls"
        script(self.root / "bin/systemctl", f'#!/bin/sh\necho "$@" >> {self.calls}\n')
        self.data = self.kit / "data/claude-max-proxy"

    def install(self, mode, extra=""):
        (self.kit / ".env").write_text(f"REPOS_DIR={self.root}/repos\nCLAUDE_MAX_PROXY_API_KEY=main-secret\n{extra}")
        env = dict(HOME=str(self.root / "home"), PATH=f"{self.root}/bin:/usr/bin:/bin", TMPDIR=str(self.root))
        return subprocess.run(["bash", str(self.kit / "scripts/claude-max-proxy/install.sh"), mode], env=env,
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

    def test_fleet_install_leaves_the_other_services_alone(self):
        result = self.install("--fleet-bridge", "CLAUDE_FLEET_BRIDGE_PORT=4000\nCLAUDE_FLEET_BRIDGE_MAX_TURNS=5\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([p.name for p in self.units.iterdir()], ["claude-hermes-bridge-fleet.service"])
        self.assertFalse((self.data / "proxy.env").exists())
        self.assertEqual(self.settings()["CLAUDE_HERMES_BRIDGE_PORT"], "4000")
        self.assertEqual(self.calls.read_text().splitlines(), [
            "--user daemon-reload", "--user enable claude-hermes-bridge-fleet.service",
            "--user restart claude-hermes-bridge-fleet.service"])

    def test_no_key_no_bridge(self):
        result = self.install("--fleet-bridge", "CLAUDE_MAX_PROXY_API_KEY=\n")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.calls.exists() or self.units.exists() and any(self.units.iterdir()))


if __name__ == "__main__":
    unittest.main()
