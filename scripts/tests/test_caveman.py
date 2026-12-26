"""Synthetic output only, no installed plugins or engines required."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from _loader import submodule, load_plugin

cm = submodule("caveman")
HANDLE = "ccr_" + "0" * 32


class Compression(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for name, value in dict(ROOT=root, FLAG=root / "enabled", ENGINE=root / "engine").items():
            swap = patch.object(cm, name, value)
            swap.start()
            self.addCleanup(swap.stop)
        regular = patch.object(cm, "regular", return_value=True)
        regular.start()
        self.addCleanup(regular.stop)
        cm.ENGINE.touch()
        cm.FLAG.touch()
        self.rows = "test_case (test_module.Example.test_case) ... ok\n" * 200
        self.summary = "\n------\nRan 200 tests in 0.02s\n\nOK\n"
        self.args = dict(command="python3 -m unittest -v", output=self.rows + self.summary,
                         returncode=0)
        self.result = Mock(stdout=b"short", stderr=json.dumps(dict(recovery_handle=HANDLE)))

    def test_shortened_with_exact_recovery_and_summary(self):
        with patch.object(cm.subprocess, "run", side_effect=[
                self.result, Mock(stdout=self.rows.encode())]) as run:
            result = cm.transform(**self.args)
            self.assertIn(HANDLE, result)
            self.assertTrue(result.endswith(self.summary))
            self.assertEqual(set(run.call_args.kwargs["env"]), {"HOME", "CAVEMAN_HOME"})

    def test_bypasses(self):
        with patch.object(cm.subprocess, "run") as run:
            for change in [dict(returncode=1), dict(command="cat tests"),
                           dict(command="pytest | tail"), dict(output="ok"), dict(command="make test-security"),
                           dict(command="pytest tests/test_refunds.py"), dict(command="pytest tests/ledger")]:
                self.assertIsNone(cm.transform(**(self.args | change)))
            for extra in ("WARNING", "Traceback", "FAILED", "unknown", "security", "token", "payment"):
                self.assertIsNone(cm.transform(**(self.args | dict(output=self.rows + extra))))
                if extra == "unknown":
                    continue
                self.assertIsNone(cm.transform(**(self.args | dict(output=self.rows.replace("case", extra)))))
            self.assertIn("context", cm.concise(user_message="Ask the coder to check this"))
            cm.FLAG.unlink()
            self.assertIsNone(cm.transform(**self.args))
            self.assertIsNone(cm.concise())
            run.assert_not_called()

    def test_engine_failure_and_bad_recovery_passthrough(self):
        for effects in [[OSError()], [subprocess.TimeoutExpired("engine", 2)],
                        [self.result, Mock(stdout=b"different")], [Mock(stderr=b"{}")]]:
            with patch.object(cm.subprocess, "run", side_effect=effects):
                self.assertIsNone(cm.transform(**self.args))

    def test_registration_scope(self):
        for regular, profile in [(True, "default"), (True, "other"), (False, "default")]:
            ctx = Mock(profile_name=profile, get_config=lambda k, d=None: d)
            with patch.object(cm, "regular", return_value=regular):
                load_plugin().register(ctx)
            self.assertEqual(any(c.args[1] is cm.tool_result for c in ctx.register_hook.call_args_list),
                             regular and profile == "default")

    def test_only_successful_terminal_envelope_changes(self):
        data = dict(output=self.rows, exit_code=0, error=None, verification_evidence={"count": 200})
        cm.concise(user_message="Run pytest", session_id="one", turn_id="t")
        fields = dict(tool_name="terminal", args={"command": "pytest"}, status="ok", session_id="one", turn_id="t")
        with patch.object(cm, "transform", return_value="short") as compress:
            for changes in ({"status": "error"}, {"tool_name": "read_file"}):
                self.assertIsNone(cm.tool_result(**(fields | changes), result=json.dumps(data)))
            self.assertIsNone(cm.tool_result(**fields, result=json.dumps(data | {"hint": "review"})))
            compress.assert_not_called()
            result = cm.tool_result(**fields, result=json.dumps(data))
            self.assertEqual(json.loads(result), data | {"output": "short"})


    def test_unbound_calls_preserve_even_large_outputs(self):
        fields = dict(tool_name="terminal", args={"command": "make lint"}, status="ok",
                      result=json.dumps(dict(output="All checks passed!\n"*300, exit_code=0)))
        self.assertIsNone(cm.tool_result(**fields))
        for i, task in enumerate(("Run lint", "Give full output", "Review this", "#private", "#caveman off")):
            ids = dict(session_id="distinct", turn_id=str(i))
            cm.concise(user_message=task, **ids)
            self.assertEqual(bool(cm.tool_result(**fields, **ids)), i == 0)

    def test_task_controls_and_isolation(self):
        def result(session, turn):
            return cm.tool_result(tool_name="terminal", session_id=session, turn_id=turn,
                                  args={"command": "make lint"}, status="ok",
                                  result=json.dumps(dict(output="All checks passed!\n"*100, exit_code=0)))

        for session, turn, task in [
            ("a", "1", "#caveman aggressive\nRun lint"),
            ("a", "2", "#caveman off\nRun lint"),
            ("b", "1", "Run lint"),
            ("b", "2", "Research options"),
        ]:
            cm.concise(user_message=[{"type": "text", "text": task}], session_id=session, turn_id=turn)
        self.assertIn("100 identical", result("a", "1"))
        for pair in [("a", "2"), ("b", "1"), ("b", "2"), ("missing", "1"), ("", "")]:
            self.assertIsNone(result(*pair))
        (cm.ROOT / "compression-mode").write_text("off")
        self.assertIsNone(result("a", "1"))
        self.assertIsNone(cm.concise(user_message="#caveman aggressive\nrun lint"))

    def test_guidance_and_no_rewrites_for_critical_work(self):
        self.assertIsNone(cm.concise(user_message="Hello"))
        self.assertIsNone(cm.concise(user_message="Prepare a launch plan for a small local bakery"))
        for text in ("#private", "#privacy", "security review", "verbatim logs", "full output",
                     "audit", "payment", "release", "deployment", "raw data", "[Content of body]:"):
            self.assertIsNone(cm.concise(user_message="#caveman aggressive\n" + text))
        self.assertIn("uncertainty", cm.concise(user_message="Research coffee")["context"])
        self.assertIn("--compact", cm.concise(user_message="Browse the website")["context"])
        self.assertIn("handoffs", cm.concise(user_message="Prepare a product plan with the marketing team")["context"])
        self.assertIn("counts", cm.concise(user_message="Run a batch of tests")["context"])
        self.assertEqual(cm.choose("Show this example #caveman off", "adaptive"), "adaptive")
        self.assertIsNone(cm.concise(user_message="#caveman typo\nrun tests"))
        self.assertEqual(cm.choose("Review sources", "adaptive"), "minimal")
        self.assertEqual(cm.choose("#caveman adaptive\nReview sources", "aggressive"), "minimal")
        self.assertEqual(cm.choose("#caveman minimal\nRun a batch", "adaptive"), "minimal")
        self.assertEqual(cm.choose("#caveman aggressive\nCheck payments", "adaptive"), "off")

    def test_hint_does_not_change_task_or_tier(self):
        intent = submodule("task_intent")
        text = "#sol\nBrowse the web for examples of testing tools"
        hint = cm.concise(user_message=text)["context"]
        for suffix in ("", "\n\n<specialist-routing>\nexample"):
            self.assertEqual(intent.task_from_text(text + "\n\n" + hint + suffix),
                             intent.task_from_text(text))
        self.assertIn("#private", intent.genuine_user_text(hint + "\n#private"))
        self.assertIsNone(cm.concise(user_message="#max\n#caveman off\nReview project"))

    def test_repeats_strict_and_lossless(self):
        rows = "All checks passed!\n"*300
        with patch.object(cm.subprocess, "run") as run:
            short = cm.transform("make lint", rows, 0)
            self.assertIn("300 identical", short)
            self.assertIn("with final LF", short)
            trimmed = cm.transform("make lint", rows.rstrip("\n"), 0)
            self.assertIn("300 identical lines, LF separators, no final LF", trimmed)
            self.assertEqual("\n".join([trimmed.splitlines()[1]] * 300), rows[:-1])
            self.assertIsNone(cm.transform("make lint", rows + "\n", 0))
            self.assertEqual(short.split("\n", 1)[1]*300, rows)
            for change in ("unexpected", "Warning", "OK\n", "⚠"):
                self.assertIsNone(cm.transform("make lint", rows+change, 0))
            for cmd in ("cat file", "make lint && echo ok", "npm run deploy"):
                self.assertIsNone(cm.transform(cmd, rows, 0))
            for code in (1, False, None):
                self.assertIsNone(cm.transform("make lint", rows, code))
            for mode in ("minimal", "off", "unknown"):
                self.assertIsNone(cm.transform("make lint", rows, 0, mode))
            run.assert_not_called()
