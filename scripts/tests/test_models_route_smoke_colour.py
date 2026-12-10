"""Offline check of terminal colour in scripts/models.sh and scripts/route-smoke.sh.

Real entrypoints, stub boundaries only: a PATH `curl` that answers each call from a fixture
(no network, ports from any .env are irrelevant: answers go by call order) and a PATH `python3`
that replaces only the `-m unittest` suite route-smoke launches (so this file cannot recurse into
it) and execs the real interpreter for everything else, so the tier table is still rendered by the
script's own Python against the real complexity module.

On a pseudo-terminal the headings, reachable/unreachable labels, [ok]/[MISSING] and the degraded
"(refused)" label are painted; stripping SGR gives exactly the piped bytes. Pipes stay plain unless
COLOR=1 forces it, and model id lines and the copyable `make auth-*` hints are never painted.
Exit codes match in every mode; COLOR=0 / NO_COLOR / TERM=dumb turn colour off on a terminal.
"""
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

REPO = Path(__file__).resolve().parents[2]
SGR = re.compile(rb"\x1b\[[0-9;]*m")
TIMEOUT = 60
BOLD, RED, YEL, GRN, RST = b"\x1b[1m", b"\x1b[1;31m", b"\x1b[33m", b"\x1b[32m", b"\x1b[0m"

GPT_ALL = ["gpt-6.1-terra", "gpt-6.2-sol", "gpt-6.2-astra"]
GPT_NO_SOL = ["gpt-6.1-terra", "gpt-6.2-astra"]
CODE = ["opus", "fable"]

CURL_STUB = """#!/usr/bin/env bash
# Answer call N from $STUB_DIR/curl.N (missing file = connection refused, like curl -f exit 7).
n=$(( $(cat "$STUB_DIR/curl.count" 2>/dev/null || echo 0) + 1 ))
echo "$n" > "$STUB_DIR/curl.count"
[[ -f "$STUB_DIR/curl.$n" ]] || { echo "curl: (7) Failed to connect" >&2; exit 7; }
cat "$STUB_DIR/curl.$n"
"""
PY_STUB = """#!/usr/bin/env bash
# Replace only the unittest suite route-smoke launches; everything else is the real interpreter.
if [[ "${1:-}" == "-m" && "${2:-}" == "unittest" ]]; then
  echo "stub unittest: OK"
  exit "${STUB_UNITTEST_RC:-0}"
fi
exec "$REAL_PY" "$@"
"""


def models_json(ids):
    return '{"object":"list","data":[' + ",".join('{"id":"%s","object":"model"}' % i for i in ids) + "]}"


def run_pipe(argv, env):
    p = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       env=env, timeout=TIMEOUT, cwd=REPO)
    return p.returncode, p.stdout, p.stderr


def run_pty(argv, env, stderr_pipe=False):
    """stdout (and stderr unless stderr_pipe) on one pseudo-terminal; CRLF folded to LF."""
    master, slave = pty.openpty()
    p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=slave,
                         stderr=subprocess.PIPE if stderr_pipe else slave, env=env, cwd=REPO)
    os.close(slave)
    out = b""
    try:
        while True:
            r, _, _ = select.select([master], [], [], TIMEOUT)
            if not r:
                p.kill()
                raise AssertionError("pty read timed out")
            try:
                chunk = os.read(master, 65536)
            except OSError:  # EIO: the child closed the terminal
                break
            if not chunk:
                break
            out += chunk
    finally:
        os.close(master)
    err = p.stderr.read() if stderr_pipe else b""
    if stderr_pipe:
        p.stderr.close()
    return p.wait(timeout=TIMEOUT), out.replace(b"\r\n", b"\n"), err


class Base(unittest.TestCase):
    script = ""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="models-colour-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.stub = self.tmp / "stub"
        self.bin = self.tmp / "bin"
        self.stub.mkdir()
        self.bin.mkdir()
        for name, body in (("curl", CURL_STUB), ("python3", PY_STUB)):
            (self.bin / name).write_text(body)
            (self.bin / name).chmod(0o755)
        self.env = {k: v for k, v in os.environ.items() if k not in ("COLOR", "NO_COLOR", "GIT_DIR")}
        self.env.update(TERM="xterm", TMPDIR=str(self.tmp), STUB_DIR=str(self.stub), REAL_PY=sys.executable,
                        PATH=f"{self.bin}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}")

    def answers(self, *bodies):
        """Fixture bodies for curl calls 1..N (None = unreachable); resets the call counter."""
        for f in self.stub.glob("curl.*"):
            f.unlink()
        for i, body in enumerate(bodies, 1):
            if body is not None:
                (self.stub / f"curl.{i}").write_text(body)

    def run_all(self, bodies, **extra):
        """(pipe, COLOR=1 pipe, pty) runs of the script with the same fixtures."""
        env = dict(self.env, **extra)
        argv = ["bash", self.script]
        self.answers(*bodies)
        pipe = run_pipe(argv, env)
        self.answers(*bodies)
        forced = run_pipe(argv, dict(env, COLOR="1"))
        self.answers(*bodies)
        tty = run_pty(argv, env, stderr_pipe=True)
        return pipe, forced, tty

    def check_offs(self, bodies, rc):
        for off in ({"COLOR": "0"}, {"NO_COLOR": "1"}, {"TERM": "dumb"}):
            with self.subTest(off=off):
                self.answers(*bodies)
                rc_o, out, err = run_pty(["bash", self.script], dict(self.env, **off), stderr_pipe=True)
                self.assertEqual(rc_o, rc)
                self.assertNotIn(b"\x1b", out + err)


class ModelsColour(Base):
    script = "scripts/models.sh"

    def test_ids_and_headings(self):
        bodies = (models_json(GPT_ALL), models_json(CODE))
        (rc, out, err), (rc_c, f_out, f_err), (rc_t, tty, t_err) = self.run_all(bodies)
        self.assertEqual((rc, err), (0, b""))
        self.assertNotIn(b"\x1b", out)
        self.assertEqual((rc_c, rc_t), (0, 0))
        self.assertEqual((f_err, t_err), (b"", b""))
        for raw in (f_out, tty):
            self.assertEqual(SGR.sub(b"", raw), out)
            self.assertIn(BOLD + b"== CLIProxyAPI (ChatGPT subscription) http://127.0.0.1:", raw)
            self.assertIn(BOLD + b"== claude-max-proxy (Claude Max) http://127.0.0.1:", raw)
            # model id lines byte-identical to the plain output, even under COLOR=1
            for mid in GPT_ALL + CODE:
                self.assertIn(b"\n  " + mid.encode() + b"\n", raw)
            ids = [ln for ln in raw.split(b"\n") if ln.startswith(b"  ")]
            self.assertEqual(ids, [b"  " + m.encode() for m in GPT_ALL + CODE])
        self.check_offs(bodies, 0)

    def test_unreachable_and_empty_labels(self):
        bodies = (None, '{"object":"list","data":[]}')
        (rc, out, err), (rc_c, f_out, _), (rc_t, tty, t_err) = self.run_all(bodies)
        self.assertEqual((rc, rc_c, rc_t), (0, 0, 0))
        self.assertEqual((err, t_err), (b"", b""))
        self.assertIn(b"  (not reachable: make auth-codex)\n", out)
        self.assertIn(b"  (reachable, but no models yet: make auth-claude-proxy)\n", out)
        self.assertNotIn(b"\x1b", out)
        for raw in (f_out, tty):
            self.assertEqual(SGR.sub(b"", raw), out)
            # only the label is painted; the copyable command stays plain
            self.assertIn(b"  (" + RED + b"not reachable" + RST + b": make auth-codex)\n", raw)
            self.assertIn(b"  (" + YEL + b"reachable, but no models yet" + RST + b": make auth-claude-proxy)\n", raw)
        self.check_offs(bodies, 0)


class RouteSmokeColour(Base):
    script = "scripts/route-smoke.sh"

    def test_all_tiers_ok(self):
        bodies = (models_json(GPT_ALL), models_json(CODE))
        (rc, out, err), (rc_c, f_out, f_err), (rc_t, tty, t_err) = self.run_all(bodies)
        self.assertEqual((rc, rc_c, rc_t), (0, 0, 0), err)
        self.assertEqual((err, f_err, t_err), (b"", b"", b""))
        self.assertNotIn(b"\x1b", out)
        self.assertIn(b"stub unittest: OK\n", out)
        self.assertIn(b"    degraded gpt max (astra removed) -> (refused)\n", out)
        self.assertEqual(out.count(b"[ok]"), 10)
        for raw in (f_out, tty):
            self.assertEqual(SGR.sub(b"", raw), out)
            for mid in GPT_ALL:
                self.assertIn(b"\n  gpt:  " + mid.encode() + b"\n", raw)
            for mid in CODE:
                self.assertIn(b"\n  code: " + mid.encode() + b"\n", raw)
            self.assertIn(b"    gpt    high     -> gpt-6.2-sol    " + GRN + b"[ok]" + RST + b"\n", raw)
            self.assertIn(b"    coding max      -> fable          " + GRN + b"[ok]" + RST + b"\n", raw)
            self.assertIn(b"-> " + GRN + b"(refused)" + RST + b"\n", raw)
            self.assertIn(b"stub unittest: OK\n", raw)  # suite output untouched
            self.assertIn(b"\x1b[36m[agent-ops-kit]\x1b[0m route-smoke OK\n", raw)
        self.check_offs(bodies, 0)

    def test_missing_tier_fails_red(self):
        bodies = (models_json(GPT_NO_SOL), models_json(CODE))
        (rc, out, err), (rc_c, f_out, _), (rc_t, tty, _) = self.run_all(bodies)
        self.assertEqual((rc, rc_c, rc_t), (1, 1, 1))
        self.assertNotIn(b"\x1b", out + err)
        self.assertIn(b"[MISSING]", out)
        self.assertNotIn(b"stub unittest", out)  # set -e stops before the suite
        for raw in (f_out, tty):
            self.assertEqual(SGR.sub(b"", raw), out)
            self.assertIn(b"    gpt    high     -> (none)         " + RED + b"[MISSING]" + RST + b"\n", raw)
            self.assertIn(b"    gpt    routine  -> gpt-6.1-terra  " + GRN + b"[ok]" + RST + b"\n", raw)
        self.check_offs(bodies, 1)

    def test_unreachable_dies_on_stderr(self):
        bodies = (None, models_json(CODE))
        (rc, out, err), (rc_c, f_out, f_err), (rc_t, tty, t_err) = self.run_all(bodies)
        self.assertEqual((rc, rc_c, rc_t), (1, 1, 1))
        msg = b" CLIProxyAPI not reachable/authed (make auth-codex)\n"
        self.assertEqual(err, b"[agent-ops-kit][error]" + msg)
        self.assertEqual(f_err, b"\x1b[1;31m[agent-ops-kit][error]\x1b[0m" + msg)
        self.assertEqual(t_err, err)  # stderr is a pipe in the pty run: decided per stream
        self.assertEqual(SGR.sub(b"", tty), out)
        self.assertNotIn(b"stub unittest", out)

    def test_suite_failure_exit_kept(self):
        bodies = (models_json(GPT_ALL), models_json(CODE))
        (rc, out, _), (rc_c, _, _), (rc_t, tty, _) = self.run_all(bodies, STUB_UNITTEST_RC="3")
        self.assertEqual((rc, rc_c, rc_t), (3, 3, 3))
        self.assertNotIn(b"route-smoke OK", out)
        self.assertEqual(SGR.sub(b"", tty), out)


if __name__ == "__main__":
    unittest.main()
