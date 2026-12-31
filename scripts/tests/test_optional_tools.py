"""No downloads, live agents or third-party code."""
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch


class OptionalTools(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        home = patch.dict(os.environ, HOME=str(self.home / "own"))  # the runs below make an empty folder in it
        home.start()
        self.addCleanup(home.stop)
        with patch.object(Path, "home", return_value=self.home):
            self.tools = runpy.run_path(str(Path(__file__).resolve().parents[1] / "optional-tools.py"))
        self.run_tool = self.tools["main"]

    def test_conflict_before_download(self):
        path = next(iter(self.tools["LINKS"]))
        path.write_text("existing")
        with patch("urllib.request.urlopen") as fetch, self.assertRaises(SystemExit):
            self.run_tool("understand-install")
        fetch.assert_not_called()
        self.assertEqual(path.read_text(), "existing")

    def test_bad_digest(self):
        import io
        with patch("urllib.request.urlopen", return_value=io.BytesIO(b"wrong")), self.assertRaises(SystemExit):
            self.run_tool("caveman-install")
        self.assertFalse(self.tools["ENGINE"].exists())

    def test_preview_and_query(self):
        self.tools["UA"].mkdir(parents=True)
        self.run_tool("understand-install")
        self.run_tool("understand-install")
        with patch.dict(os.environ, PROJECT=str(self.home), QUERY="--help", APPLY="0"), patch("subprocess.run") as run:
            self.run_tool("understand-update")
            run.assert_not_called()
            self.run_tool("understand-query")
            self.assertEqual(run.call_args.args[0][-2:], ["--", "--help"])

    def test_refresh_names_a_program_as_its_author(self):
        self.tools["UA"].mkdir(parents=True)
        self.run_tool("understand-install")
        with patch.dict(os.environ, PROJECT=str(self.home), APPLY="1"), patch("subprocess.run") as run:
            os.environ.pop("HERMES_HOME", None)  # the made-up home counts, also in the shell of a Hermes chat
            with self.assertRaisesRegex(SystemExit, "folder of Hermes is missing"):
                self.run_tool("understand-update")
            run.assert_not_called()
            (self.home / "own/.hermes").mkdir(parents=True)
            self.run_tool("understand-update")
        chat = run.call_args_list[0]
        self.assertEqual(chat.args[0][:2], ["hermes", "chat"])
        self.assertIn('"is_bot":true', (chat.kwargs.get("env") or {}).get("HERMES_TURN_AUTHOR", ""))

    def test_compression_disabled_recovery_available(self):
        self.tools["ROOT"].mkdir(parents=True)
        self.tools["ENGINE"].touch()
        with patch("subprocess.run") as run, patch.dict(os.environ, HANDLE="sample"):
            self.run_tool("caveman-disable")
            with self.assertRaises(SystemExit):
                self.run_tool("caveman-compress")
            run.assert_not_called()
            self.run_tool("caveman-recover")
            self.assertEqual(run.call_args.args[0][-2:], ["retrieve", "sample"])

    def test_mode_requires_installed_hooks_and_valid_value(self):
        root = self.tools["ROOT"]
        root.mkdir(parents=True)
        self.tools["ENGINE"].touch()
        (root / "automatic-compression").touch()
        with patch.dict(os.environ, MODE="aggressive"):
            with patch.object(Path, "home", return_value=self.home), self.assertRaises(SystemExit):
                self.run_tool("caveman-mode")
            with patch.dict(self.run_tool.__globals__, automatic_installed=lambda: True):
                self.run_tool("caveman-mode")
                os.environ["MODE"] = "unexpected"
                with self.assertRaises(SystemExit):
                    self.run_tool("caveman-mode")
        self.assertEqual((root / "compression-mode").read_text().strip(), "aggressive")

    def test_gateway_status_separates_disk_from_process(self):
        status = self.tools["gateway_status"]
        for pending, text in [(True, "restart pending"), (False, "check a real turn"),
                              (None, "load state unknown")]:
            lifecycle = {"gateway_unit": lambda: "test", "gateway_state": lambda unit: {"state": "test"},
                         "restart_pending": lambda home, gw: pending}
            with patch("runpy.run_path", return_value=lifecycle):
                self.assertIn(text, status())
