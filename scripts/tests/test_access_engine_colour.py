"""Colour of two safety/error labels, through their real entry points:

- `scripts/browseros-neo.sh access` (`make browseros-neo-access`): the `LOGIN:` label (yellow) and
  `NO-GO` (red) of the sign-in warning, decided on stdout with the lib.sh Make status rule
  (terminal, or COLOR=1 anywhere). The SSH command and URLs stay outside any colour span.
- `scripts/marketing-video.sh` with an unknown ENGINE: the `[agent-ops-kit][error]` prefix painted
  like lib.sh `die`, decided on stderr, still exit 2 with nothing on stdout and nothing run.

With colour off every byte equals the text pinned here (the pre-colour output). Each run gets an
environment built from scratch: PATH is a stub directory (docker, node, npm, curl, tailscale, hermes,
ssh, all logging and failing) plus /usr/bin:/bin, HOME/TMPDIR/profile folder in a temp dir. No
Docker, network, service, Hermes home or secret is touched. Every child starts in its own session
and has a deadline; on any exit only that child's own process group is killed and its leader reaped
(RunnerSafety proves the timeout and failed-startup paths, with no other pid or group signalled).
"""
import os
import pty
import re
import select
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SGR = re.compile(rb"\x1b\[[0-9;]*m")
DEADLINE = 30
PORT = 23456

ACCESS_PLAIN = f"""The viewer has no password; it is published on this host's 127.0.0.1 only.
From your own machine, tunnel it over SSH (SSH is the authentication):

  ssh -N -L {PORT}:127.0.0.1:{PORT} <you>@<this-host>

then open http://127.0.0.1:{PORT}/ locally: the same local port, and
127.0.0.1, not localhost. The viewer accepts a WebSocket only with Origin
http://127.0.0.1:{PORT}; any other local port or host name is refused.

LOGIN: real accounts are NO-GO (docs/browseros-neo.md, "Login status"). Host
processes, including an agent's terminal, can reach Neo's MCP port on its
bridge address and drive this viewer with a forged Origin, paused or not.
Disposable test accounts only, after 'pause' (full drain) and 'handoff'
reports HANDOFF-READY. Neo's own 6080 refuses every WebSocket and pages cannot
reach Neo's loopback ports (managed policy); that does not stop host processes.

Same-host development exception: in a single-operator development VM whose
operator accepts the trusted-host assumption, 'handoff --trusted-host-dev'
acknowledges that for that one invocation; nothing is recorded and 'status'
never shows it. Every check still runs and no isolation is added; only what
that handoff's own output says you may sign in to changes.
""".encode()
LOGIN_PLAIN = b'LOGIN: real accounts are NO-GO (docs/browseros-neo.md, "Login status"). Host\n'
LOGIN_PAINTED = (b'\x1b[1;33mLOGIN:\x1b[0m real accounts are \x1b[1;31mNO-GO\x1b[0m'
                 b' (docs/browseros-neo.md, "Login status"). Host\n')
ERR_PREFIX = b"[agent-ops-kit][error]"
ERR_PAINTED = b"\x1b[1;31m[agent-ops-kit][error]\x1b[0m"


def engine_error(value: bytes) -> bytes:
    return ERR_PREFIX + b" unknown ENGINE=" + value + b" (use hyperframes or remotion; no fallback)\n"


def _kill_group(p):
    """SIGKILL the child's own process group (pgid == its pid: start_new_session) while the leader
    is still unreaped, so that pid cannot have been reused; then reap the leader. Never signals
    any other pid or group."""
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    p.wait(timeout=DEADLINE)


def run(argv, env, tty_out=False, tty_err=False, deadline=DEADLINE):
    """Run argv in a new session with stdout/stderr each on its own pipe or pseudo-terminal.
    Returns (rc, stdout bytes, stderr bytes); terminal CRLF is folded back to LF. Every descriptor
    opened here is closed on every path (including a failed openpty or Popen); on any exit the
    child's own group is killed and the leader reaped."""
    opened, fds, child_fds = [], {}, {}
    p = None
    try:
        for name, use_tty in (("out", tty_out), ("err", tty_err)):
            master, slave = pty.openpty() if use_tty else os.pipe()
            opened += (master, slave)
            fds[name], child_fds[name] = master, slave
        p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=child_fds["out"], stderr=child_fds["err"],
                             env=env, cwd=REPO, start_new_session=True)
        for fd in child_fds.values():
            opened.remove(fd)
            os.close(fd)
        data = {"out": b"", "err": b""}
        open_fds = dict(fds)
        end = time.monotonic() + deadline
        while open_fds:
            left = end - time.monotonic()
            if left <= 0:
                raise AssertionError(f"{argv} exceeded {deadline}s")
            ready, _, _ = select.select(list(open_fds.values()), [], [], left)
            for name, fd in list(open_fds.items()):
                if fd not in ready:
                    continue
                try:
                    chunk = os.read(fd, 65536)
                except OSError:  # EIO: the child closed its terminal
                    chunk = b""
                if chunk:
                    data[name] += chunk
                else:
                    del open_fds[name]
        # Wait for the leader to exit without reaping it, so its pgid stays ours for _kill_group.
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise AssertionError(f"{argv} exceeded {deadline}s")
            if os.waitid(os.P_PID, p.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None:
                break
            time.sleep(min(0.01, left))
    finally:
        try:
            if p is not None:
                _kill_group(p)
        finally:
            for fd in opened:
                os.close(fd)
    rc = p.returncode
    if tty_out:
        data["out"] = data["out"].replace(b"\r\n", b"\n")
    if tty_err:
        data["err"] = data["err"].replace(b"\r\n", b"\n")
    return rc, data["out"], data["err"]


FORCED_OVER_OFF = ({"COLOR": "1", "NO_COLOR": "1"}, {"COLOR": "1", "TERM": "dumb"},
                   {"COLOR": "1", "NO_COLOR": "1", "TERM": "dumb"})
OFF_SWITCHES = ({"COLOR": "0"}, {"NO_COLOR": "1"}, {"NO_COLOR": " "}, {"TERM": "dumb"},
                {"COLOR": "0", "FORCE_COLOR": "1", "CLICOLOR_FORCE": "1"})


class Hermetic(unittest.TestCase):
    STUBS = ("docker", "node", "npm", "npx", "curl", "tailscale", "hermes", "ssh", "python3")

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="acc-eng-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.log = self.tmp / "stub.log"
        self.log.write_text("")
        for name in self.STUBS:
            f = self.bin / name
            f.write_text(f'#!/bin/sh\nprintf "%s %s\\n" {name} "$*" >>"$STUB_LOG"\nexit 97\n')
            f.chmod(0o755)
        (self.tmp / "home").mkdir()
        self.env = {"PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(self.tmp / "home"), "TMPDIR": str(self.tmp),
                    "TERM": "xterm", "LANG": "C.UTF-8", "STUB_LOG": str(self.log)}
        self.bash = shutil.which("bash", path="/usr/bin:/bin")

    def tearDown(self):
        self.assertEqual(self.log.read_text(), "", "no external program may run")


class AccessColour(Hermetic):
    def setUp(self):
        super().setUp()
        self.data = self.tmp / "neo" / "data"
        self.env.update(BROWSEROS_NEO_DATA=str(self.data), BROWSEROS_NEO_VNC_PORT=str(PORT),
                        BROWSEROS_NEO_MCP_PORT="23457", BROWSEROS_NEO_DOCKER=str(self.bin / "docker"))
        self.argv = [self.bash, str(REPO / "scripts" / "browseros-neo.sh"), "access"]

    def access(self, extra=None, **kw):
        rc, out, err = run(self.argv, dict(self.env, **(extra or {})), **kw)
        self.assertEqual((rc, err), (0, b""))
        self.assertFalse((self.tmp / "neo").exists(), "access must not create the profile or state folder")
        return out

    def test_pipe_is_the_exact_plain_text(self):
        self.assertEqual(self.access(), ACCESS_PLAIN)

    def test_color_1_paints_only_the_two_labels_into_a_pipe(self):
        out = self.access({"COLOR": "1"})
        self.assertIn(LOGIN_PAINTED, out)
        self.assertEqual(len(SGR.findall(out)), 4, "exactly two colour spans")
        self.assertEqual(SGR.sub(b"", out), ACCESS_PLAIN)

    def test_terminal_paints_and_strips_to_plain(self):
        out = self.access(tty_out=True)
        self.assertIn(LOGIN_PAINTED, out)
        self.assertEqual(SGR.sub(b"", out), ACCESS_PLAIN)
        for line in out.splitlines():
            if b"ssh -N" in line or b"http://" in line:
                self.assertNotIn(b"\x1b", line, "copyable command/URL lines stay plain")

    def test_stdout_decides_not_stderr(self):
        self.assertEqual(self.access(tty_err=True), ACCESS_PLAIN)

    def test_off_switches_on_a_terminal(self):
        for off in OFF_SWITCHES:
            with self.subTest(off=off):
                self.assertEqual(self.access(off, tty_out=True), ACCESS_PLAIN)

    def test_color_1_wins_over_no_color_and_dumb_terminal(self):
        for forced in FORCED_OVER_OFF:
            for kw in ({}, {"tty_out": True}):
                with self.subTest(forced=forced, **kw):
                    out = self.access(forced, **kw)
                    self.assertIn(LOGIN_PAINTED, out)
                    self.assertEqual(len(SGR.findall(out)), 4)
                    self.assertEqual(SGR.sub(b"", out), ACCESS_PLAIN)

    def test_invalid_settings_still_refused_before_access(self):
        rc, out, err = run(self.argv, dict(self.env, BROWSEROS_NEO_VNC_PORT="80"))
        self.assertEqual((rc, out), (1, b""))
        self.assertEqual(err, b"[agent-ops-kit][error] ports must be 1024-65535 (got 80)\n")


class EngineErrorColour(Hermetic):
    def argv(self, *args):
        return [self.bash, str(REPO / "scripts" / "marketing-video.sh"), *args]

    def refuse(self, engine, extra=None, args=("render", "--out", "x"), **kw):
        rc, out, err = run(self.argv(*args), dict(self.env, ENGINE=engine, **(extra or {})), **kw)
        self.assertEqual((rc, out), (2, b""), "exit 2, nothing on stdout")
        return err

    def test_pipe_is_the_exact_plain_text(self):
        for cmd in (("render", "--out", "x"), ("gates",), ("install",), ("test",), ("bogus",), ()):
            with self.subTest(cmd=cmd):
                self.assertEqual(self.refuse("ffmpeg", args=cmd), engine_error(b"ffmpeg"))

    def test_engine_value_passes_byte_for_byte(self):
        for value in ("x y", "%s%d\\n", "\x1b[32mgreen\x1b[0m", "remotion "):
            with self.subTest(value=value):
                self.assertEqual(self.refuse(value), engine_error(value.encode()))

    def test_color_1_paints_the_prefix_into_a_pipe(self):
        err = self.refuse("ffmpeg", {"COLOR": "1"})
        self.assertEqual(err, ERR_PAINTED + engine_error(b"ffmpeg")[len(ERR_PREFIX):])

    def test_terminal_stderr_paints_the_prefix(self):
        err = self.refuse("ffmpeg", tty_err=True)
        self.assertTrue(err.startswith(ERR_PAINTED))
        self.assertEqual(SGR.sub(b"", err), engine_error(b"ffmpeg"))

    def test_stderr_decides_not_stdout(self):
        self.assertEqual(self.refuse("ffmpeg", tty_out=True), engine_error(b"ffmpeg"))

    def test_off_switches_on_a_terminal(self):
        for off in OFF_SWITCHES:
            with self.subTest(off=off):
                self.assertEqual(self.refuse("ffmpeg", off, tty_err=True), engine_error(b"ffmpeg"))

    def test_color_1_wins_over_no_color_and_dumb_terminal(self):
        for forced in FORCED_OVER_OFF:
            for kw in ({}, {"tty_err": True}):
                with self.subTest(forced=forced, **kw):
                    err = self.refuse("ffmpeg", forced, **kw)
                    self.assertEqual(err, ERR_PAINTED + engine_error(b"ffmpeg")[len(ERR_PREFIX):])

    def test_bash_harness_still_passes_under_inherited_colour(self):
        """The existing dispatcher harness (test_marketing_video.sh) with COLOR=1 exported; its own
        stub node is used, so nothing is installed or rendered."""
        for extra in ({}, {"COLOR": "1"}):
            with self.subTest(extra=extra):
                rc, out, err = run([self.bash, str(REPO / "scripts" / "test_marketing_video.sh")],
                                   dict(self.env, PATH="/usr/bin:/bin", **extra))
                self.assertEqual(rc, 0, (out + err).decode(errors="replace"))
                self.assertIn(b"0 failed", out)


def _open_fds():
    return sorted(int(n) for n in os.listdir("/proc/self/fd"))


class RunnerSafety(unittest.TestCase):
    """The runner itself: timeout and failed startup clean up only what it created."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="acc-eng-run-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = {"PATH": "/usr/bin:/bin", "HOME": str(self.tmp), "TMPDIR": str(self.tmp), "LANG": "C.UTF-8"}
        self.bash = shutil.which("bash", path="/usr/bin:/bin")
        self.signals = []
        real_killpg = os.killpg

        def killpg(pgid, sig):
            self.signals.append(("killpg", pgid, sig))
            return real_killpg(pgid, sig)

        def kill(pid, sig):
            self.signals.append(("kill", pid, sig))
            raise AssertionError("the runner must not signal single pids")

        for name, fake in (("killpg", killpg), ("kill", kill)):
            patcher = mock.patch.object(os, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def _stat(pid):
        """(state, pgid, sid) of pid from /proc, or None once it is gone."""
        try:
            raw = Path(f"/proc/{pid}/stat").read_text()
        except FileNotFoundError:
            return None
        fields = raw[raw.rindex(")") + 2:].split()
        return fields[0], int(fields[2]), int(fields[3])

    def _gone(self, pid, within=5.0):
        end = time.monotonic() + within
        while time.monotonic() < end:
            st = self._stat(pid)
            if st is None or st[0] in ("Z", "X"):
                return True
            time.sleep(0.02)
        return False

    def test_timeout_kills_only_the_childs_own_group_and_closes_descriptors(self):
        cases = ({}, {"tty_out": True}, {"tty_err": True}, {"tty_out": True, "tty_err": True})
        for n, kw in enumerate(cases):
            with self.subTest(**kw):
                # A fresh pids path per subtest, published by rename only once complete: a slow
                # start fails with FileNotFoundError instead of reading an earlier subtest's pids
                # (whose groups are already gone) or a half-written line.
                pids = self.tmp / f"pids-{n}"
                self.assertFalse(pids.exists())
                script = f'sleep 300 & echo "$$ $!" >{pids}.tmp && mv {pids}.tmp {pids}; echo started; wait'
                self.signals.clear()
                before = _open_fds()
                t0 = time.monotonic()
                with self.assertRaisesRegex(AssertionError, "exceeded 1s"):
                    run([self.bash, "-c", script], self.env, deadline=1, **kw)
                self.assertLess(time.monotonic() - t0, 10)
                self.assertEqual(_open_fds(), before, "every pipe/PTY descriptor closed")
                leader, sleeper = map(int, pids.read_text().split())
                self.assertEqual(self.signals, [("killpg", leader, signal.SIGKILL)],
                                 "one SIGKILL, to the child's own group only")
                self.assertNotEqual(leader, os.getpgrp())
                self.assertTrue(self._gone(sleeper), "the background grandchild died with its group")
                with self.assertRaises(ChildProcessError):
                    os.waitpid(leader, os.WNOHANG)  # leader already reaped by the runner

    def test_child_runs_in_its_own_session_and_group(self):
        rc, out, _ = run([self.bash, "-c", 'cut -d" " -f5,6 /proc/$$/stat; echo $$'], self.env)
        self.assertEqual(rc, 0)
        (pgid_sid, pid) = out.decode().split("\n")[:2]
        self.assertEqual(pgid_sid, f"{pid} {pid}")
        self.assertNotEqual(int(pid), os.getpgrp())
        self.assertEqual(self.signals, [("killpg", int(pid), signal.SIGKILL)])

    def test_failed_startup_closes_every_descriptor_and_signals_nothing(self):
        missing = str(self.tmp / "no-such-program")
        for kw in ({}, {"tty_out": True}, {"tty_err": True}, {"tty_out": True, "tty_err": True}):
            with self.subTest(**kw):
                self.signals.clear()
                before = _open_fds()
                with self.assertRaises(FileNotFoundError):
                    run([missing], self.env, **kw)
                self.assertEqual(_open_fds(), before)
                self.assertEqual(self.signals, [])

    def test_failed_second_terminal_closes_the_first(self):
        real_openpty = pty.openpty
        calls = []

        def openpty():
            calls.append(1)
            if len(calls) == 2:
                raise OSError("no more terminals")
            return real_openpty()

        before = _open_fds()
        with mock.patch.object(pty, "openpty", openpty), self.assertRaisesRegex(OSError, "no more terminals"):
            run([self.bash, "-c", "true"], self.env, tty_out=True, tty_err=True)
        self.assertEqual(len(calls), 2)
        self.assertEqual(_open_fds(), before)
        self.assertEqual(self.signals, [])


if __name__ == "__main__":
    unittest.main()
