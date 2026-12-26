"""Display-only colour for the Hermes lifecycle helpers (scripts/lifecycle_term_style.py).

Run: python3 -m unittest discover -s scripts/tests -p 'test_lifecycle_term_style.py'

Covers apply-dev-workflow.py, model-floor-migrate.py and hermes-native-patch.py on a pipe,
a PTY, COLOR=0/1, NO_COLOR and TERM=dumb: colour appears only on human lines of a coloured
stream, stripping it gives the plain output byte for byte, exit codes and written files are
the same, and JSON / emitted patch bytes are never styled, even with COLOR=1 on a terminal.
Offline: throwaway Hermes homes under $TMPDIR, synthetic values, no network or runtime.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import pty
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "scripts"
HELPER = SCRIPTS / "lifecycle_term_style.py"
ADW = SCRIPTS / "apply-dev-workflow.py"
MFM = SCRIPTS / "model-floor-migrate.py"
HNP = SCRIPTS / "hermes-native-patch.py"
ART = REPO / "hermes" / "native-patches" / "aux-model-floor"

_spec = importlib.util.spec_from_file_location("lifecycle_term_style_under_test", HELPER)
lts = importlib.util.module_from_spec(_spec)
_prev, sys.dont_write_bytecode = sys.dont_write_bytecode, True
try:
    _spec.loader.exec_module(lts)
finally:
    sys.dont_write_bytecode = _prev

ESC = re.compile(rb"\x1b\[[0-9;]*m")
SECRET = "synthetic-not-a-key-41c9"
STALE_CONFIG = """model:
  provider: custom
  default: gpt-5.6-luna
fallback_providers:
  - provider: custom
    model: gpt-5.6-sol
"""


def base_env(home: Path, **extra: str) -> dict:
    env = {k: v for k, v in os.environ.items()
           if k not in ("COLOR", "NO_COLOR", "TERM", "HERMES_HOME", "PYTHONDONTWRITEBYTECODE")}
    env.update(HOME=str(home), LC_ALL="C.UTF-8", **extra)
    return env


def run_pipe(argv, env):
    r = subprocess.run([sys.executable, "-I", *map(str, argv)], capture_output=True, env=env,
                       stdin=subprocess.DEVNULL, timeout=60)
    return r.returncode, r.stdout, r.stderr


def run_pty(argv, env, stderr_tty=True):
    """stdout (and stderr unless stderr_tty is False) on a PTY; returns rc, tty bytes, piped stderr."""
    master, slave = pty.openpty()
    try:
        p = subprocess.Popen([sys.executable, "-I", *map(str, argv)], stdin=subprocess.DEVNULL, stdout=slave,
                             stderr=slave if stderr_tty else subprocess.PIPE, env=env)
    finally:
        os.close(slave)
    chunks = []
    try:
        while True:
            try:
                b = os.read(master, 65536)
            except OSError:  # EIO once the child closed the PTY
                break
            if not b:
                break
            chunks.append(b)
    finally:
        os.close(master)
    err = b""
    if p.stderr:
        with p.stderr:
            err = p.stderr.read()
    rc = p.wait(timeout=60)
    return rc, b"".join(chunks).replace(b"\r\n", b"\n"), err


class RuleTests(unittest.TestCase):
    class Tty:
        def __init__(self, tty):
            self.tty = tty

        def isatty(self):
            return self.tty

    def test_rule_matrix(self):
        tty, pipe = self.Tty(True), self.Tty(False)
        cases = [({}, tty, True), ({}, pipe, False), ({"COLOR": "1"}, pipe, True),
                 ({"COLOR": "1", "NO_COLOR": "1", "TERM": "dumb"}, pipe, True),
                 ({"COLOR": "0"}, tty, False), ({"NO_COLOR": "1"}, tty, False),
                 ({"NO_COLOR": "0"}, tty, False), ({"NO_COLOR": " "}, tty, False),
                 ({"NO_COLOR": ""}, tty, True), ({"TERM": "dumb"}, tty, False),
                 ({"TERM": "xterm-256color"}, tty, True), ({"COLOR": "yes"}, pipe, False),
                 ({"COLOR": "yes"}, tty, True)]
        for env, stream, want in cases:
            self.assertEqual(lts.want_color(stream, env), want, (env, stream.tty))
        self.assertFalse(lts.want_color(None, {}))
        self.assertFalse(lts.want_color(object(), {}))

    def test_paint_strip_and_field_width(self):
        on, off = lts.Style(on=True), lts.Style(on=False)
        for tok in lts.CODES:
            self.assertEqual(lts.strip(on.paint(tok, "x y")), "x y")
            self.assertEqual(off.paint(tok, "x y"), "x y")
        self.assertEqual(on.ok(""), "")
        for text, width in (("update", 12), ("remove", 12), ("a-very-long-action", 12), ("skip", 7)):
            self.assertEqual(lts.strip(on.field("change", text, width)), f"{text:<{width}}")
            self.assertEqual(off.field("change", text, width), f"{text:<{width}}")
        with self.assertRaises(KeyError):
            on.paint("secret", "x")

    def test_helper_is_pure(self):
        src = HELPER.read_text()
        for banned in ("import subprocess", "os.system", "os.popen", "open(", ".write(", "write_text", "write_bytes", "environ[",
                       "shutil", "tempfile", "socket", "urllib"):
            self.assertNotIn(banned, src, banned)


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="lts-", dir=os.environ.get("TMPDIR") or None))
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", "--", str(self.tmp)], check=False))

    def assert_same_modulo_colour(self, plain: bytes, coloured: bytes, expect_colour=True):
        self.assertEqual(ESC.sub(b"", coloured), plain)
        if expect_colour:
            self.assertRegex(coloured, ESC)
        else:
            self.assertNotRegex(coloured, ESC)


class ApplyDevWorkflowTests(Fixture):
    def home(self, name):
        h = self.tmp / name
        (h / "profiles" / "coder").mkdir(parents=True, mode=0o700)
        (h / ".env").write_text(f"CLIPROXY_API_KEY={SECRET}\n")
        return h

    def tree(self, root: Path):
        return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*"))
                if p.is_file() and ".bak-" not in p.name}

    def test_plan_pipe_pty_forced_and_disabled(self):
        h = self.home("h")
        argv = [ADW, "--plan", "--hermes-home", h]
        rc0, plain, err0 = run_pipe(argv, base_env(self.tmp))
        self.assertEqual((rc0, err0), (0, b""))
        self.assertNotRegex(plain, ESC)
        self.assertIn(b"plan: 8 to write", plain)
        rc, tty, _ = run_pty(argv, base_env(self.tmp))
        self.assertEqual(rc, 0)
        self.assert_same_modulo_colour(plain, tty)
        self.assertIn(b"\x1b[33mcreate\x1b[0m ", tty)
        rc, forced, _ = run_pipe(argv, base_env(self.tmp, COLOR="1"))
        self.assertEqual(rc, 0)
        self.assert_same_modulo_colour(plain, forced)
        for off in ({"COLOR": "0"}, {"NO_COLOR": "1"}, {"TERM": "dumb"}):
            rc, out, _ = run_pty(argv, base_env(self.tmp, **off))
            self.assertEqual((rc, out), (0, plain), off)
        self.assertNotIn(SECRET.encode(), plain + tty + forced)

    def test_apply_writes_same_bytes_coloured_or_not(self):
        a, b = self.home("a"), self.home("b")
        rc_a, out_a, _ = run_pipe([ADW, "--apply", "--hermes-home", a], base_env(self.tmp))
        rc_b, out_b, _ = run_pty([ADW, "--apply", "--hermes-home", b], base_env(self.tmp, COLOR="1"))
        self.assertEqual((rc_a, rc_b), (0, 0))
        self.assertEqual(self.tree(a), self.tree(b))
        self.assertEqual(ESC.sub(b"", out_b).replace(str(b).encode(), str(a).encode()), out_a)
        self.assertIn(b"\x1b[32mcreated\x1b[0m ", out_b)
        rc, again, _ = run_pty([ADW, "--apply", "--hermes-home", b], base_env(self.tmp))
        self.assertIn(b"\x1b[2munchanged\x1b[0m ", again)

    def test_refusal_exit_and_stderr(self):
        missing = self.tmp / "nope"
        rc0, out0, err0 = run_pipe([ADW, "--plan", "--hermes-home", missing], base_env(self.tmp))
        self.assertEqual(rc0, 1)
        self.assertTrue(err0.startswith(b"refused: "), err0)
        rc, tty, _ = run_pty([ADW, "--plan", "--hermes-home", missing], base_env(self.tmp))
        self.assertEqual(rc, 1)
        self.assert_same_modulo_colour(out0 + err0, tty)
        self.assertIn(b"\x1b[1;31mrefused:\x1b[0m ", tty)
        # stdout on a terminal does not colour a piped stderr
        rc, _, err = run_pty([ADW, "--plan", "--hermes-home", missing], base_env(self.tmp), stderr_tty=False)
        self.assertEqual((rc, err), (1, err0))


class ModelFloorTests(Fixture):
    def make(self, name):
        h = self.tmp / name
        (h / "profiles" / "coder").mkdir(parents=True)
        for p in (h / "config.yaml", h / "profiles" / "coder" / "config.yaml"):
            p.write_text(STALE_CONFIG)
            p.chmod(0o600)
        (h / ".env").write_text(f"CLIPROXY_API_KEY={SECRET}\n")
        (h / ".env").chmod(0o600)
        return h

    def snap(self, h):
        return {str(p.relative_to(h)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(h.rglob("*")) if p.is_file()}

    def test_plan_json_and_check_under_every_mode(self):
        h = self.make("h")
        before = self.snap(h)
        argv = [MFM, "--hermes-home", h]
        rc0, plain, _ = run_pipe(argv, base_env(self.tmp))
        self.assertEqual(rc0, 0)
        self.assertNotRegex(plain, ESC)
        self.assertRegex(plain, rb"plan digest: [0-9a-f]{16}\n")
        rc, tty, _ = run_pty(argv, base_env(self.tmp))
        self.assertEqual(rc, 0)
        self.assert_same_modulo_colour(plain, tty)
        rc, forced, _ = run_pipe(argv, base_env(self.tmp, COLOR="1"))
        self.assert_same_modulo_colour(plain, forced)
        # grep-able substrings stay contiguous even when colour is forced into a capture
        self.assertRegex(forced, rb"plan digest: [0-9a-f]{16}")
        self.assertIn(b"home:config.yaml model.default: gpt-5.6-luna -> gpt-6.1-terra", forced)
        self.assertIn(b"\x1b[33mreplace\x1b[0m      home:", forced)
        for off in ({"COLOR": "0"}, {"NO_COLOR": "1"}, {"TERM": "dumb"}):
            self.assertEqual(run_pty(argv, base_env(self.tmp, **off))[:2], (0, plain), off)

        rc_j, js, _ = run_pipe([*argv, "--json"], base_env(self.tmp))
        for env in (base_env(self.tmp, COLOR="1"), base_env(self.tmp)):
            for runner in (run_pipe, run_pty):
                rc, out, _ = runner([*argv, "--json"], env)
                self.assertEqual((rc, out), (rc_j, js), (runner.__name__, env.get("COLOR")))
        self.assertNotRegex(js, ESC)
        json.loads(js)

        rc0, c_plain, _ = run_pipe([*argv, "--check"], base_env(self.tmp))
        rc1, c_tty, _ = run_pty([*argv, "--check"], base_env(self.tmp, COLOR="1"))
        self.assertEqual((rc0, rc1), (5, 5))
        self.assert_same_modulo_colour(c_plain, c_tty)
        self.assertIn(b"\x1b[1;31mmodel floor: NOT clean", c_tty)
        self.assertNotIn(SECRET.encode(), plain + tty + forced + js + c_tty)
        self.assertEqual(self.snap(h), before, "plan/check wrote something")

    def test_apply_same_bytes_and_errors(self):
        a, b = self.make("a"), self.make("b")
        dig = {h: json.loads(run_pipe([MFM, "--hermes-home", h, "--json"], base_env(self.tmp))[1])["digest"]
               for h in (a, b)}
        # wrong digest: same exit, same message, stderr coloured only on a terminal
        rc0, out0, err0 = run_pipe([MFM, "--hermes-home", a, "--apply", "--approve", "0" * 16], base_env(self.tmp))
        rc1, tty, _ = run_pty([MFM, "--hermes-home", a, "--apply", "--approve", "0" * 16], base_env(self.tmp))
        self.assertEqual((rc0, rc1), (3, 3))
        self.assertNotRegex(err0, ESC)
        self.assert_same_modulo_colour(err0 + out0, tty)
        rc_a, out_a, _ = run_pipe([MFM, "--hermes-home", a, "--apply", "--approve", dig[a]], base_env(self.tmp))
        rc_b, out_b, _ = run_pty([MFM, "--hermes-home", b, "--apply", "--approve", dig[b]],
                                 base_env(self.tmp, COLOR="1"))
        self.assertEqual((rc_a, rc_b), (0, 0))
        for rel in ("config.yaml", "profiles/coder/config.yaml", ".env"):
            self.assertEqual((a / rel).read_bytes(), (b / rel).read_bytes(), rel)
        self.assertIn(b"\x1b[32mwrote\x1b[0m  ", out_b)
        self.assertEqual(len(ESC.sub(b"", out_b).splitlines()), len(out_a.splitlines()))
        rc, done, _ = run_pty([MFM, "--hermes-home", b], base_env(self.tmp))
        self.assertIn(b"\x1b[32mmodel floor: nothing to change\x1b[0m", done)


class NativePatchTests(Fixture):
    def test_verify_report_and_emitted_bytes(self):
        env = base_env(self.tmp)
        rc0, plain, err0 = run_pipe([HNP, "verify"], env)
        self.assertEqual((rc0, err0), (0, b""))
        self.assertNotRegex(plain, ESC)
        rc, tty, _ = run_pty([HNP, "verify"], env)
        self.assertEqual(rc, 0)
        self.assert_same_modulo_colour(plain, tty)
        self.assertTrue(tty.startswith(b"\x1b[32mverified\x1b[0m (offline"))
        for off in ({"COLOR": "0"}, {"NO_COLOR": "x"}, {"TERM": "dumb"}):
            self.assertEqual(run_pty([HNP, "verify"], base_env(self.tmp, **off))[:2], (0, plain), off)

        m = json.loads((ART / "manifest.json").read_text())
        want = (ART / m["patch"]["file"]).read_bytes()
        rc_e, raw, rep = run_pipe([HNP, "verify", "--emit-patch"], base_env(self.tmp, COLOR="1"))
        self.assertEqual(rc_e, 0)
        self.assertEqual(raw, want, "emitted patch bytes must never be styled")
        self.assertEqual(hashlib.sha256(raw).hexdigest(), m["patch"]["sha256"])
        self.assertEqual(ESC.sub(b"", rep), plain)
        self.assertRegex(rep, ESC)
        rc_p, raw_p, rep_p = run_pipe([HNP, "verify", "--emit-patch"], env)
        self.assertEqual((rc_p, raw_p, rep_p), (0, want, plain))

    def test_failure_exit(self):
        bad = self.tmp / "missing-artifact"
        rc0, out0, err0 = run_pipe([HNP, "verify", "--dir", bad], base_env(self.tmp))
        self.assertEqual((rc0, out0), (1, b""))
        self.assertTrue(err0.startswith(b"failed: "))
        rc, tty, _ = run_pty([HNP, "verify", "--dir", bad], base_env(self.tmp))
        self.assertEqual(rc, 1)
        self.assert_same_modulo_colour(err0, tty)
        self.assertEqual(run_pipe([HNP, "bogus"], base_env(self.tmp))[0], 2)

    def test_read_only_verifier_writes_no_bytecode(self):
        # A private copy of the verifier + helper: any __pycache__ it wrote would appear here.
        d = self.tmp / "scripts"
        d.mkdir()
        for src in (HNP, HELPER):
            (d / src.name).write_bytes(src.read_bytes())
        for env in (base_env(self.tmp), base_env(self.tmp, COLOR="1")):
            r = subprocess.run([sys.executable, str(d / HNP.name), "verify", "--dir", str(ART)],
                               capture_output=True, env=env, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(p.name for p in d.iterdir()), sorted([HNP.name, HELPER.name]))

if __name__ == "__main__":
    unittest.main()
