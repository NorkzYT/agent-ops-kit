"""Colour of the human `workflow.py status` lines (make workflow-status); `gate` stays plain.

Display only: status lines are painted only when stdout itself is a terminal. Pipes and
captures get the exact plain bytes even with COLOR=1 (agents parse them), --json and the
native-op envelope are never painted, and the exit codes do not change. `gate` output is a
protected stream (ledger, sync readback): it is never painted, even on a terminal with
COLOR=1, and its bytes and exit codes are those of the pre-colour script. The entrypoint
tests run the real script against a fake `hermes` (HERMES_BIN) that serves synthetic
`kanban show --json` cards from a fixture file, under a pseudo-terminal and through a pipe;
the ledger lives in a temp HERMES_WORKFLOW_STATE (never ~/.hermes, never a live board).

Run: python3 -m unittest discover -s scripts/tests -p 'test_workflow_status_colour.py'
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import pty
import re
import select
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "hermes" / "skills" / "kanban-workflow" / "scripts" / "workflow.py"

sys.dont_write_bytecode = True  # keep __pycache__ out of the skill dir
spec = importlib.util.spec_from_file_location("kanban_workflow_colour", SCRIPT)
wf = importlib.util.module_from_spec(spec)
sys.modules["kanban_workflow_colour"] = wf
spec.loader.exec_module(wf)

ESC = re.compile(r"\x1b\[[0-9;]*m")
FORCES = ({}, {"COLOR": "1"}, {"FORCE_COLOR": "1"}, {"CLICOLOR_FORCE": "1"})

FAKE_HERMES = """#!{python}
import json, os, sys
board = json.load(open(os.environ["FAKE_BOARD"]))
a = sys.argv[1:]
if a[:2] == ["kanban", "show"] and a[3:] == ["--json"] and a[2] in board:
    print(json.dumps(board[a[2]]))
    sys.exit(0)
print("unknown card: " + " ".join(a), file=sys.stderr)
sys.exit(1)
"""


def body(kind: str, **fields) -> str:
    head = [f"Workflow: {kind}", "Key: req-colour"] + [f"{k.title()}: {v}" for k, v in fields.items()]
    return "\n".join(head) + "\n\n===== Request (verbatim) =====\nsynthetic request\n"


def show(tid, kind, status, title, parents=(), children=(), assignee=None, **fields):
    return {"task": {"id": tid, "title": title, "status": status, "assignee": assignee,
                     "body": body(kind, **fields)},
            "parents": list(parents), "children": list(children), "comments": [], "runs": []}


BOARD = {
    "t_c1": show("t_c1", "code", "running", "Code round 1", children=["t_v1", "t_r1"], round=1,
                 assignee="coordinator"),
    "t_v1": show("t_v1", "validate", "todo", "Validate mac", parents=["t_c1"], round=1, lane="mac", peer="mac"),
    "t_r1": show("t_r1", "round", "blocked", "Round 1", parents=["t_c1"], children=["t_rv"], round=1,
                 repo="https://example.invalid/acme/app.git", branch="feat/x", lanes="mac=mac", coder="coder",
                 reviewer="reviewer", code="t_c1"),
    "t_rv": show("t_rv", "review", "ready", "Review", parents=["t_r1"], children=["t_rp"], round=1),
    "t_rp": show("t_rp", "report", "todo", "Report", parents=["t_c1", "t_r1", "t_rv"]),
    "t_lone": show("t_lone", "report", "todo", "Lone report"),
}


class EntrypointTest(unittest.TestCase):
    """The real script under a PTY and a pipe; fake board backend."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="wf-colour-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "board.json").write_text(json.dumps(BOARD))
        fake = self.tmp / "hermes"
        fake.write_text(FAKE_HERMES.format(python=sys.executable))
        fake.chmod(0o700)
        home = self.tmp / "hermes-home"
        home.mkdir()
        # No ambient Hermes or removed-setting variable reaches the child (an operator's
        # HERMES_HOME config.yaml, kanban home/DB/board, AOK_* in any case): every Hermes path it
        # can read is set explicitly below, inside this test's private temp dir.
        self.env = {k: v for k, v in os.environ.items()
                    if k not in ("COLOR", "NO_COLOR", "TERM", "FORCE_COLOR", "CLICOLOR_FORCE")
                    and not k.upper().startswith(("HERMES_", "AOK_", "KANBAN_"))}
        self.env.update({"HERMES_BIN": str(fake), "FAKE_BOARD": str(self.tmp / "board.json"),
                         "HERMES_WORKFLOW_STATE": str(self.tmp / "state"), "HOME": str(self.tmp / "home"),
                         "HERMES_HOME": str(home), "HERMES_KANBAN_HOME": str(home),
                         "TERM": "xterm-256color", "PYTHONDONTWRITEBYTECODE": "1"})

    def env_with(self, **extra):
        return {**self.env, **extra}

    def piped(self, argv, **extra):
        r = subprocess.run([sys.executable, str(SCRIPT), *argv], capture_output=True, env=self.env_with(**extra),
                           timeout=60)
        return r.returncode, r.stdout, r.stderr

    def tty(self, argv, **extra):
        """(exit, stdout bytes, stderr bytes) with stdout AND stderr on one pseudo-terminal each."""
        out_m, out_s = pty.openpty()
        err_m, err_s = pty.openpty()
        p = subprocess.Popen([sys.executable, str(SCRIPT), *argv], stdout=out_s, stderr=err_s,
                             stdin=subprocess.DEVNULL, env=self.env_with(**extra))
        os.close(out_s)
        os.close(err_s)
        bufs = {out_m: b"", err_m: b""}
        live = set(bufs)
        while live:
            ready, _, _ = select.select(list(live), [], [], 60)
            if not ready:
                p.kill()
                self.fail("pty read timed out")
            for fd in ready:
                try:
                    chunk = os.read(fd, 65536)
                except OSError:  # EIO: the child closed its side
                    chunk = b""
                if chunk:
                    bufs[fd] += chunk
                else:
                    live.discard(fd)
        code = p.wait(timeout=60)
        os.close(out_m)
        os.close(err_m)
        # the tty line discipline maps \n to \r\n; undo it before comparing with the pipe
        return code, bufs[out_m].replace(b"\r\n", b"\n"), bufs[err_m].replace(b"\r\n", b"\n")

    def assert_plain_tty(self, argv, **extra):
        pc, pout, perr = self.piped(argv)
        tc, tout, terr = self.tty(argv, **extra)
        self.assertEqual(tc, pc)
        self.assertNotIn(b"\x1b", tout + terr)
        self.assertEqual(tout, pout)
        self.assertEqual(terr, perr)
        return tc, tout

    def test_subprocess_never_inherits_the_ambient_home_or_removed_settings(self):
        """The child gets only private fixture paths: no ambient HERMES_HOME / HERMES_KANBAN_*
        (an operator's config.yaml or board) and no removed environment name in any case."""
        dirty = Path(tempfile.mkdtemp(prefix="wf-colour-dirty-home-"))
        self.addCleanup(shutil.rmtree, dirty, True)
        section, key = wf.OBSOLETE_CONFIG
        (dirty / "config.yaml").write_text(f"{section}:\n  {key}:\n    backend: compose\n")
        ambient = {"HERMES_HOME": str(dirty), "HERMES_KANBAN_HOME": str(dirty),
                   "HERMES_KANBAN_DB": str(dirty / "kanban.db"), "HERMES_KANBAN_BOARD": "ambient",
                   "HERMES_DELEGATED_CHILD_CONTEXT": "1", wf.OBSOLETE_ENV[1]: "compose",
                   wf.OBSOLETE_ENV[0].lower(): "1"}
        with mock.patch.dict(os.environ, ambient):
            self.setUp()
        leaked = {k: v for k, v in self.env.items() if str(dirty) in v or k.upper().startswith("AOK_")
                  or k in ("HERMES_KANBAN_DB", "HERMES_KANBAN_BOARD", "HERMES_DELEGATED_CHILD_CONTEXT")}
        self.assertEqual(leaked, {})
        for key in ("HERMES_HOME", "HERMES_KANBAN_HOME", "HERMES_WORKFLOW_STATE", "HOME"):
            self.assertTrue(Path(self.env[key]).is_relative_to(self.tmp), key)
        self.assertEqual(list(Path(self.env["HERMES_HOME"]).iterdir()), [])
        code, out, err = self.piped(["status", "t_rp"])
        self.assertEqual((code, err), (0, b""))

    # -------------------------------------------------------------- pipes ---

    def test_status_pipe_plain_even_forced(self):
        code, out, err = self.piped(["status", "t_rp"])
        self.assertEqual((code, err), (0, b""))
        text = out.decode()
        self.assertEqual(
            text.splitlines()[0],
            "t_c1  running  CODING                 coordinator      Code round 1")
        for force in ("1", "yes", ""):
            self.assertEqual(self.piped(["status", "t_rp"], COLOR=force), (0, out, b""), force)
        self.assertNotIn(b"\x1b", out)

    def test_gate_pipe_plain_even_forced_exit_1(self):
        code, out, err = self.piped(["gate", "t_lone"])
        self.assertEqual((code, out, err),
                         (1, b"FAIL t_lone  report card has no round cards\nreview gate: FAIL\n", b""))
        for force in FORCES:
            self.assertEqual(self.piped(["gate", "t_lone"], **force), (code, out, err), force)

    def test_json_pipe_unchanged_and_parseable(self):
        for argv in (["status", "t_rp", "--json"], ["gate", "t_rp", "--json"], ["gate", "t_lone", "--json"]):
            code, out, _ = self.piped(argv)
            self.assertIn(code, (0, 1))
            forced = self.piped(argv, COLOR="1")
            self.assertEqual(forced[:2], (code, out))
            json.loads(out)
            self.assertNotIn(b"\x1b", out)

    # ---------------------------------------------------------------- PTY ---

    def test_status_tty_painted_and_plain_text_identical(self):
        pc, pout, _ = self.piped(["status", "t_rp"])
        tc, tout, terr = self.tty(["status", "t_rp"])
        self.assertEqual((tc, terr), (pc, b""))
        self.assertIn(b"\x1b[", tout)
        self.assertEqual(ESC.sub("", tout.decode()), pout.decode())
        lines = tout.decode().splitlines()
        code_line = next(x for x in lines if x.startswith("t_c1"))
        # status and state fields painted, padding outside the escapes, rest untouched
        self.assertIn("\x1b[36mrunning\x1b[0m  \x1b[36mCODING\x1b[0m" + " " * 16 + " coordinator", code_line)
        self.assertIn("\x1b[1;31mblocked\x1b[0m", tout.decode())
        self.assertIn("\x1b[1;31mFIX_LOOP_BLOCKED\x1b[0m", tout.decode())
        self.assertIn("\x1b[33mtodo\x1b[0m", tout.decode())
        self.assertNotIn("\x1b", code_line.split("coordinator", 1)[1])

    def test_status_tty_forced_colour_also_paints(self):
        tc, tout, _ = self.tty(["status", "t_rp"], COLOR="1")
        self.assertEqual(tc, 0)
        self.assertIn(b"\x1b[", tout)

    def test_gate_tty_plain_even_forced_exit_1(self):
        for force in FORCES:
            with self.subTest(**force):
                code, out = self.assert_plain_tty(["gate", "t_lone"], **force)
                self.assertEqual((code, out),
                                 (1, b"FAIL t_lone  report card has no round cards\nreview gate: FAIL\n"))

    def test_gate_tty_multi_row_plain_even_forced(self):
        for force in FORCES:
            with self.subTest(**force):
                code, out = self.assert_plain_tty(["gate", "t_rp"], **force)
                self.assertEqual(code, 1)
                self.assertIn(b"\nFAIL t_c1  status is running", b"\n" + out)
                self.assertTrue(out.endswith(b"\nreview gate: FAIL\n"))

    def test_tty_off_switches(self):
        for extra in ({"COLOR": "0"}, {"NO_COLOR": "1"}, {"NO_COLOR": " "}, {"NO_COLOR": "0"}, {"TERM": "dumb"}):
            with self.subTest(**extra):
                self.assert_plain_tty(["status", "t_rp"], **extra)
                self.assert_plain_tty(["gate", "t_lone"], **extra)

    def test_tty_json_never_painted(self):
        for argv in (["status", "t_rp", "--json"], ["gate", "t_rp", "--json"], ["gate", "t_lone", "--json"]):
            with self.subTest(argv=argv):
                self.assert_plain_tty(argv)
                self.assert_plain_tty(argv, COLOR="1")

    def test_tty_errors_plain_same_exit(self):
        for argv in (["status", "t_missing"], ["gate", "t_missing"]):
            with self.subTest(argv=argv):
                code, out = self.assert_plain_tty(argv, COLOR="1")
                self.assertEqual((code, out), (2, b""))

    def test_tty_sync_without_ops_plain(self):
        code, out = self.assert_plain_tty(["sync", "t_rp"], COLOR="1")
        self.assertNotEqual(code, 0)


class TtyStream(io.StringIO):
    def isatty(self):
        return True


class InProcessTest(unittest.TestCase):
    """Contracts the entrypoint cannot reach with a read-only board: ops envelope, ledger, sync."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="wf-colour-ip-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = mock.patch.dict(os.environ, {"HERMES_WORKFLOW_STATE": str(self.tmp)})
        self.env.start()
        self.addCleanup(self.env.stop)
        for k in ("COLOR", "NO_COLOR", "FORCE_COLOR", "CLICOLOR_FORCE"):
            os.environ.pop(k, None)
        os.environ["TERM"] = "xterm"

    def lines(self, ok=False):
        rows = [{"id": "t_1", "ok": True, "reason": "fine"}, {"id": "t_2", "ok": ok, "reason": "bad"}]
        with mock.patch.object(wf, "gate", return_value=(ok, rows)):
            args = wf.parser().parse_args(["gate", "t_9"])
            return wf.run_command(args, None, None)

    def test_gate_pass_lines_value_unchanged(self):
        code, kind, out = self.lines(ok=True)
        self.assertEqual((code, kind), (0, "text"))
        self.assertEqual(out, ["OK   t_1  fine", "OK   t_2  bad", "review gate: PASS"])
        self.assertEqual([type(x) for x in out], [str] * 3)  # plain str, not a colour-carrying Line
        self.assertEqual([type(x) for x in json.loads(json.dumps(out))], [str] * 3)
        self.assertEqual(wf.certified(out), ["OK   t_1  fine", "OK   t_2  bad", "review gate: PASS"])
        for force in ({}, {"COLOR": "1"}):
            buf = TtyStream()
            with mock.patch.dict(os.environ, force), contextlib.redirect_stdout(buf):
                self.assertEqual(wf.show_outcome(code, kind, out), 0)
            self.assertEqual(buf.getvalue(), "OK   t_1  fine\nOK   t_2  bad\nreview gate: PASS\n", force)

    def test_gate_fail_plain_on_tty_exit_1(self):
        code, kind, out = self.lines(ok=False)
        self.assertEqual((code, kind), (1, "text"))
        self.assertEqual([type(x) for x in out], [str] * 3)
        buf = TtyStream()
        with mock.patch.dict(os.environ, {"COLOR": "1"}), contextlib.redirect_stdout(buf):
            self.assertEqual(wf.show_outcome(code, kind, out), 1)
        self.assertEqual(buf.getvalue(), "OK   t_1  fine\nFAIL t_2  bad\nreview gate: FAIL\n")

    def test_status_padding_matches_old_format(self):
        row = {"id": "t_1", "status": "done", "state": "MAC_PASSED", "assignee": None, "title": "x",
               "commit": "a" * 40}
        with mock.patch.object(wf, "status", return_value=[row, {**row, "status": "averyveryverylongstatus",
                                                                 "state": "S" * 30}]):
            _, _, out = wf.run_command(wf.parser().parse_args(["status", "t_1"]), None, None)
        old = [f"{r['id']}  {r['status']:<8} {r['state']:<22} {r['assignee'] or '-':<16} {r['title']}"
               f"  {r['commit'][:12]}" for r in (row, {**row, "status": "averyveryverylongstatus",
                                                         "state": "S" * 30})]
        self.assertEqual(out, old)
        # None status raised before (format spec on None); it still does, same exit path
        with mock.patch.object(wf, "status", return_value=[{**row, "status": None}]):
            with self.assertRaises(TypeError):
                wf.run_command(wf.parser().parse_args(["status", "t_1"]), None, None)

    def test_plain_str_lines_from_ledger_never_painted(self):
        buf = TtyStream()
        with contextlib.redirect_stdout(buf):
            wf.show_outcome(1, "text", ["FAIL t_1  x", "review gate: FAIL"])
        self.assertEqual(buf.getvalue(), "FAIL t_1  x\nreview gate: FAIL\n")

    def test_ops_envelope_and_ledger_plain_on_tty(self):
        code, kind, out = self.lines()
        box = wf.Outbox()
        box.ops.append({"op_id": "op1", "tool": "kanban_comment", "why": "w",
                        "args": {"task_id": "t_9", "body": "x"}})
        buf = TtyStream()
        with mock.patch.dict(os.environ, {"COLOR": "1"}), contextlib.redirect_stdout(buf):
            rc = wf.deliver(box, "t_9", ["gate", "t_9"], code, kind, out)
        self.assertEqual(rc, wf.EXIT_PENDING)
        self.assertNotIn("\x1b", buf.getvalue())
        env = json.loads(buf.getvalue())
        self.assertFalse(env["converged"])
        saved = [p for p in (self.tmp / "ops").iterdir() if ".op-" in p.name]
        self.assertEqual(len(saved), 1)
        raw = saved[0].read_text()
        self.assertNotIn("\\u001b", raw)
        self.assertNotIn("\x1b", raw)
        self.assertEqual(json.loads(raw)["outcome"],
                         {"code": 1, "kind": "text",
                          "out": ["OK   t_1  fine", "FAIL t_2  bad", "review gate: FAIL"]})

    def test_sync_compare_line_equals_stored_plain(self):
        _, _, out = self.lines()
        stored = json.loads(json.dumps(out))
        self.assertEqual(wf.certified(out), wf.certified(stored))
        self.assertEqual((1, "text", wf.certified(out)), (1, "text", wf.certified(stored)))

    def test_pipe_stream_and_broken_isatty(self):
        self.assertFalse(wf.human_colour(io.StringIO()))
        self.assertFalse(wf.human_colour(object()))
        with mock.patch.dict(os.environ, {"COLOR": "1"}):
            self.assertFalse(wf.human_colour(io.StringIO()))
            self.assertTrue(wf.human_colour(TtyStream()))

    def test_state_tones(self):
        cases = {"SHA_PUSHED": "ok", "MAC_PASSED": "ok", "REVIEW_APPROVED": "ok", "COMPLETE": "ok",
                 "MAC_FAILED": "fail", "CODING_BLOCKED": "fail", "CHANGES_REQUESTED": "fail",
                 "MAC_DONE_WITHOUT_EVIDENCE": "fail", "FIX_REQUIRED": "fail", "GATE_BLOCKED": "fail",
                 "CODING": "busy", "MAC_VALIDATING": "busy", "IN_REVIEW": "busy",
                 "WAITING_FOR_REVIEW": "warn", "CODING_QUEUED": "warn", "MAC_WAITING_FOR_SHA": "warn",
                 "SOMETHING_ELSE": None, "": None}
        for state, tone in cases.items():
            self.assertEqual(wf.state_tone(state), tone, state)


if __name__ == "__main__":
    unittest.main()
