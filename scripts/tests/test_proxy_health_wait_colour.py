"""Offline check of the claude-max-proxy health-wait progress prefix in
scripts/claude-max-proxy/install.sh (make claude-proxy-install).

The `[agent-ops-kit]` prefix of the `waiting for .../health ` partial line is painted with lib.sh
`ui_paint 1 36` (the log() rule on stdout): a terminal or COLOR=1 paints it; a pipe, COLOR=0,
NO_COLOR and TERM=dumb leave it plain. The rest of the line, the streamed dots, stderr and the exit
code are unchanged: every run is compared with a "baseline" copy of the same script whose prefix
line is put back to the old hand-written printf.

Hermetic: the real install.sh and lib.sh run from a throwaway copied kit tree with a dummy .env,
a stub sync-upstream.sh and a stub proxy source tree. PATH holds only stub node/npm/claude/curl/
systemctl/loginctl/sleep/git plus symlinks to the few coreutils the script needs, so no real
network, npm, systemd or login session is reachable; the environment is built from scratch (temp
HOME, XDG_CONFIG_HOME, TMPDIR), never inherited. Each child runs in its own session; on a timeout
only that child's process group is killed and reaped with a bounded wait.
"""
import os
import pty
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
INSTALL = REPO / "scripts" / "claude-max-proxy" / "install.sh"
SGR = re.compile(rb"\x1b\[[0-9;]*m")
PORT = "39561"
CYAN = b"\x1b[36m[agent-ops-kit]\x1b[0m"
WAIT = b" waiting for http://127.0.0.1:" + PORT.encode() + b"/health "
PAINTED = CYAN + WAIT
PLAIN = b"[agent-ops-kit]" + WAIT
NEW_LINE = ("  ui_paint 1 36 '[agent-ops-kit]'; "
            "printf ' waiting for http://127.0.0.1:%s/health ' \"$PORT\"\n")
OLD_LINE = "  printf '[agent-ops-kit] waiting for http://127.0.0.1:%s/health ' \"$PORT\"\n"
DEADLINE = 60
TOOLS = ("bash", "sed", "awk", "grep", "cat", "find", "sort", "xargs", "sha256sum", "cut", "mkdir",
         "install", "mktemp", "rm", "seq", "head", "tail", "tr", "dirname", "env", "chmod", "touch", "python3")

STUBS = {
    # Every stub records its argv; none reaches the network or the host.
    "node": 'echo "node $*" >>"$STUB_LOG"\n[ "$1" = -v ] && { echo "${STUB_NODE:-v24.1.0}"; exit 0; }\nexit 0\n',
    "npm": 'echo "npm $*" >>"$STUB_LOG"\nexit 0\n',
    "claude": 'echo "claude $*" >>"$STUB_LOG"\necho "9.9.9 (stub)"\n',
    "git": 'echo "git $*" >>"$STUB_LOG"\nexit 1\n',
    "sleep": 'echo "sleep $*" >>"$STUB_LOG"\nexit 0\n',
    "loginctl": 'echo "loginctl $*" >>"$STUB_LOG"\necho Linger=yes\n',
    "systemctl": 'echo "systemctl $*" >>"$STUB_LOG"\n'
                 'if [ "$2" = show-environment ] && [ -n "${STUB_NO_SESSION:-}" ]; then exit 1; fi\nexit 0\n',
    # /health: fail STUB_FAILS times, then succeed (never when STUB_FAILS=never). With STUB_GATE
    # set, each of the first two calls waits (bounded) for one line from that FIFO first.
    "curl": 'echo "curl $*" >>"$STUB_LOG"\n'
            'n=$(( $(cat "$STUB_COUNT" 2>/dev/null || echo 0) + 1 )); echo "$n" >"$STUB_COUNT"\n'
            'if [ -n "${STUB_GATE:-}" ] && [ "$n" -le 2 ]; then\n'
            '  exec 3<>"$STUB_GATE"; read -r -t 20 -u 3 _ || exit 99; exec 3>&-\n'
            'fi\n'
            '[ "${STUB_FAILS:-0}" = never ] && exit 7\n'
            '[ "$n" -gt "${STUB_FAILS:-0}" ] || exit 7\n'
            'echo \'{"status":"ok"}\'\n',
}


def _reap(p):
    """Kill only the child's own process group, then wait a bounded time."""
    if p.poll() is None:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    p.wait(timeout=10)


def norm(root, result):
    """Replace the per-run throwaway root in output bytes so two runs compare byte for byte."""
    key = str(root).encode()
    return tuple(x.replace(key, b"<ROOT>") if isinstance(x, bytes) else x for x in result)


def run_pipe(argv, env, cwd):
    p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         env=env, cwd=cwd, start_new_session=True)
    try:
        out, err = p.communicate(timeout=DEADLINE)
    except subprocess.TimeoutExpired:
        _reap(p)
        p.communicate(timeout=10)
        raise AssertionError(f"{argv} timed out")
    return p.returncode, out, err


class Pty:
    """stdout (and stderr unless split) on one pseudo-terminal, read incrementally."""

    def __init__(self, argv, env, cwd, stderr_pipe=False):
        self.master, slave = pty.openpty()
        self.p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=slave,
                                  stderr=subprocess.PIPE if stderr_pipe else slave,
                                  env=env, cwd=cwd, start_new_session=True)
        os.close(slave)
        self.buf = b""
        self.end = time.monotonic() + DEADLINE

    def _read_once(self, limit):
        r, _, _ = select.select([self.master], [], [], max(0.0, min(limit, self.end - time.monotonic())))
        if not r:
            return None
        try:
            chunk = os.read(self.master, 65536)
        except OSError:  # EIO: every writer closed the terminal
            return b""
        self.buf += chunk
        return chunk

    def read_until(self, pred):
        while not pred(self.buf):
            if time.monotonic() >= self.end:
                self.close()
                raise AssertionError(f"pty wait timed out; got {self.buf!r}")
            if self._read_once(1.0) == b"":
                break
        return self.buf

    def idle(self, seconds):
        """Collect whatever arrives within `seconds` (used to prove nothing more was written)."""
        stop = time.monotonic() + seconds
        while time.monotonic() < stop:
            if self._read_once(stop - time.monotonic()) == b"":
                break
        return self.buf

    def finish(self):
        self.read_until(lambda _b: False)
        err = self.p.stderr.read() if self.p.stderr else b""
        rc = self.p.wait(timeout=10)
        self.close()
        return rc, self.buf.replace(b"\r\n", b"\n"), err

    def close(self):
        """Idempotent (finish() closes, then a caller's finally closes again): ownership of the
        master fd is dropped before os.close, so a repeat call never closes the same fd number
        after the OS has handed it to an unrelated open."""
        _reap(self.p)
        if self.p.stderr:
            self.p.stderr.close()
        fd, self.master = self.master, None
        if fd is None:
            return
        try:
            os.close(fd)
        except OSError:
            pass


class ProxyHealthWaitColour(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="proxy-wait-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        for name, body in STUBS.items():
            f = self.bin / name
            # curl's FIFO gate needs bash `read -t -u`; the rest are plain sh
            f.write_text(("#!/bin/bash\n" if name == "curl" else "#!/bin/sh\n") + body)
            f.chmod(0o755)
        for tool in TOOLS:
            real = next((Path(d) / tool for d in ("/usr/bin", "/bin") if (Path(d) / tool).is_file()), None)
            if real is None:
                self.skipTest(f"{tool} not found in /usr/bin or /bin")
            (self.bin / tool).symlink_to(real)
        self.n = 0

    def kit(self, baseline=False, token="tok-dummy", mode_env=None):
        """A fresh throwaway kit tree; baseline=True puts the old printf back."""
        self.n += 1
        root = self.tmp / f"run{self.n}"
        home = root / "home"
        kit = root / "kit"
        proxy_dir = kit / "scripts" / "claude-max-proxy"
        proxy_dir.mkdir(parents=True)
        (home / ".local" / "bin").mkdir(parents=True)
        for name in ("lib.sh", "git_sign_in.py"):
            shutil.copy(REPO / "scripts" / name, kit / "scripts" / name)
        for unit in ("claude-max-proxy.service.tmpl", "claude-hermes-bridge.service.tmpl"):
            shutil.copy(REPO / "scripts" / "claude-max-proxy" / unit, proxy_dir)
        text = INSTALL.read_text()
        self.assertEqual(text.count(NEW_LINE), 1, "install.sh progress line changed; update the test")
        if baseline:
            text = text.replace(NEW_LINE, OLD_LINE)
        (proxy_dir / "install.sh").write_text(text)
        (proxy_dir / "sync-upstream.sh").write_text(
            '#!/usr/bin/env bash\necho "sync-upstream $*" >>"$STUB_LOG"\necho "[sync-upstream stub] current"\n')
        src = root / "proxy"
        (src / "src").mkdir(parents=True)
        (src / "src" / "index.ts").write_text("export {}\n")
        for f in ("package.json", "package-lock.json", "tsconfig.json"):
            (src / f).write_text("{}\n")
        (src / "UPSTREAM").write_text("commit=0123456789abcdef\n")
        (root / "repos").mkdir()
        (kit / ".env").write_text(
            "# dummy fixture .env (no real secrets)\n"
            f"CLAUDE_MAX_PROXY_DIR={src}\nCLAUDE_MAX_PROXY_PORT={PORT}\nREPOS_DIR={root / 'repos'}\n"
            f"CLAUDE_MAX_PROXY_API_KEY=dummy-key\nCLAUDE_CODE_OAUTH_TOKEN={token}\n"
            "CLAUDE_MAX_PROXY_REPO=https://invalid.example/none.git\n")
        log = root / "stub.log"
        log.write_text("")
        env = {"PATH": str(self.bin), "HOME": str(home), "XDG_CONFIG_HOME": str(root / "xdg"),
               "TMPDIR": str(root), "USER": "fixture", "LANG": "C", "TERM": "xterm",
               "STUB_LOG": str(log), "STUB_COUNT": str(root / "curl.count")}
        env.update(mode_env or {})
        return root, kit, env

    def argv(self, kit, *args):
        return [str(self.bin / "bash"), str(kit / "scripts" / "claude-max-proxy" / "install.sh"), *args]

    def assert_hermetic(self, root):
        log = (root / "stub.log").read_text()
        for line in log.splitlines():
            self.assertRegex(line, r"^(node|npm|claude|git|sleep|loginctl|systemctl|curl|sync-upstream) ")
        for line in (l for l in log.splitlines() if l.startswith("curl ")):
            self.assertIn(f"http://127.0.0.1:{PORT}/health", line)
        # everything written stays inside the throwaway root
        self.assertTrue((root / "xdg" / "systemd" / "user" / "claude-max-proxy.service").is_file())
        return log

    # ---------------------------------------------------------------- pipes ---
    def pipe_pair(self, extra=None, token="tok-dummy", args=()):
        r_new, k_new, e_new = self.kit(token=token)
        r_old, k_old, e_old = self.kit(baseline=True, token=token)
        new = norm(r_new, run_pipe(self.argv(k_new, *args), dict(e_new, **(extra or {})), k_new))
        old = norm(r_old, run_pipe(self.argv(k_old, *args), dict(e_old, **(extra or {})), k_old))
        return new, old, r_new

    def test_pipe_plain_and_byte_identical(self):
        for extra in ({}, {"COLOR": "0"}, {"NO_COLOR": "1"}, {"TERM": "dumb"}, {"COLOR": "yes"}):
            with self.subTest(**extra):
                (rc, out, err), old, root = self.pipe_pair(dict(extra, STUB_FAILS="2"))
                self.assertEqual((rc, out, err), old)
                self.assertEqual(rc, 0)
                self.assertNotIn(b"\x1b", out + err)
                self.assertIn(b"\n" + PLAIN + b"..\n[agent-ops-kit] claude-max-proxy is up.", out)
                log = self.assert_hermetic(root)
                self.assertEqual(log.count("curl "), 3)
                self.assertEqual(log.count("sleep 3"), 2)

    def test_color1_pipe_paints_prefix_only(self):
        (rc, out, err), (rc_o, out_o, err_o), _ = self.pipe_pair({"COLOR": "1", "STUB_FAILS": "1"})
        self.assertEqual((rc, err), (rc_o, err_o))
        self.assertIn(b"\n" + PAINTED + b".\n" + CYAN + b" claude-max-proxy is up.", out)
        self.assertEqual(out, out_o.replace(PLAIN, PAINTED))
        self.assertEqual(SGR.sub(b"", out), SGR.sub(b"", out_o))
        self.assertEqual(out.count(PAINTED), 1)

    def test_never_healthy_forty_dots_warn_exit_0(self):
        (rc, out, err), old, root = self.pipe_pair({"STUB_FAILS": "never"})
        self.assertEqual((rc, out, err), old)
        self.assertEqual(rc, 0)
        self.assertTrue(out.endswith(PLAIN + b"." * 40 + b"\n"), out[-120:])
        self.assertTrue(err.endswith(b"[agent-ops-kit][warn] not healthy yet (first start probes every model, "
                                     b"~1 min). Check: make claude-proxy-logs\n"), err)
        log = self.assert_hermetic(root)
        self.assertEqual((log.count("curl "), log.count("sleep 3")), (40, 40))
        (rc_c, out_c, err_c), (_, out_co, err_co), _ = self.pipe_pair({"STUB_FAILS": "never", "COLOR": "1"})
        self.assertEqual(rc_c, 0)
        self.assertTrue(out_c.endswith(PAINTED + b"." * 40 + b"\n"))
        self.assertEqual((out_c, err_c), (out_co.replace(PLAIN, PAINTED), err_co))

    def test_no_token_and_no_session_print_no_progress(self):
        for name, extra, token in (("no-token", {}, ""), ("no-session", {"STUB_NO_SESSION": "1"}, "tok-dummy")):
            for colour in ({}, {"COLOR": "1"}):
                with self.subTest(name, **colour):
                    (rc, out, err), old, root = self.pipe_pair(dict(extra, **colour), token=token)
                    self.assertEqual((rc, out, err), old)
                    self.assertEqual(rc, 0)
                    self.assertNotIn(b"waiting for", out + err)
                    log = self.assert_hermetic(root)
                    self.assertNotIn("curl ", log)
                    self.assertNotIn("sleep ", log)

    def test_refusals_unchanged(self):
        cases = (("bad-mode", {}, ("--bogus",)), ("old-node", {"STUB_NODE": "v20.0.0"}, ()))
        for name, extra, args in cases:
            for colour in ({}, {"COLOR": "1"}):
                with self.subTest(name, **colour):
                    (rc, out, err), old, root = self.pipe_pair(dict(extra, **colour), args=args)
                    self.assertEqual((rc, out, err), old)
                    self.assertEqual(rc, 1)
                    self.assertNotIn(b"waiting for", out + err)
                    self.assertIn(b"[agent-ops-kit][error]", SGR.sub(b"", err))
                    log = (root / "stub.log").read_text()
                    self.assertNotIn("npm ", log)
                    self.assertNotIn("systemctl ", log)
                    self.assertFalse((root / "xdg").exists())

    def test_render_only_no_progress(self):
        (rc, out, err), old, root = self.pipe_pair({"COLOR": "1"}, args=("--render-only",))
        self.assertEqual((rc, out, err), old)
        self.assertEqual(rc, 0)
        self.assertNotIn(b"waiting for", out)
        self.assertEqual(self.assert_hermetic(root), "")

    # ------------------------------------------------------------------ PTY ---
    def test_tty_paints_prefix_and_strips_to_baseline(self):
        for extra in ({}, {"COLOR": "1"}):
            with self.subTest(**extra):
                root, kit, env = self.kit()
                rc, tty, _ = norm(root, Pty(self.argv(kit), dict(env, STUB_FAILS="3", **extra), kit).finish())
                r_old, k_old, e_old = self.kit(baseline=True)
                rc_o, tty_o, _ = norm(r_old, Pty(self.argv(k_old), dict(e_old, STUB_FAILS="3", **extra),
                                                 k_old).finish())
                self.assertEqual((rc, rc_o), (0, 0))
                self.assertIn(b"\n" + PAINTED + b"...\n" + CYAN + b" claude-max-proxy is up.", tty)
                self.assertEqual(tty, tty_o.replace(PLAIN, PAINTED))
                self.assertEqual(SGR.sub(b"", tty), SGR.sub(b"", tty_o))
                self.assert_hermetic(root)

    def test_tty_off_switches_plain_and_identical(self):
        for extra in ({"COLOR": "0"}, {"NO_COLOR": "1"}, {"TERM": "dumb"}, {"COLOR": "0", "NO_COLOR": "1"}):
            with self.subTest(**extra):
                root, kit, env = self.kit()
                rc, tty, _ = norm(root, Pty(self.argv(kit), dict(env, STUB_FAILS="1", **extra), kit).finish())
                r_old, k_old, e_old = self.kit(baseline=True)
                rc_o, tty_o, _ = norm(r_old, Pty(self.argv(k_old), dict(e_old, STUB_FAILS="1", **extra),
                                                 k_old).finish())
                self.assertEqual((rc, tty), (rc_o, tty_o))
                self.assertNotIn(b"\x1b", tty)
                self.assertIn(b"\n" + PLAIN + b".\n", tty)

    def test_stdout_decides_not_stderr(self):
        # stdout on a terminal, stderr piped: painted; stderr bytes unchanged
        root, kit, env = self.kit()
        rc, tty, err = Pty(self.argv(kit), dict(env, STUB_FAILS="0"), kit, stderr_pipe=True).finish()
        self.assertEqual(rc, 0)
        self.assertIn(b"\n" + PAINTED + b"\n", tty)
        self.assertNotIn(b"waiting", err)
        # stdout piped, stderr on a terminal: plain prefix
        root, kit, env = self.kit()
        master, slave = pty.openpty()
        try:
            p = subprocess.Popen(self.argv(kit), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=slave,
                                 env=env, cwd=kit, start_new_session=True)
        finally:
            os.close(slave)
        try:
            out, _ = p.communicate(timeout=DEADLINE)
        except subprocess.TimeoutExpired:
            _reap(p)
            raise
        finally:
            os.close(master)
        self.assertEqual(p.returncode, 0)
        self.assertIn(b"\n" + PLAIN + b"\n", out)
        self.assertNotIn(b"\x1b", out)

    def test_partial_line_streams_before_health_answers(self):
        """The painted prefix and each dot reach the terminal while curl is still pending."""
        root, kit, env = self.kit()
        gate = root / "gate"
        os.mkfifo(gate)
        # Held open read-write for the whole run so released lines are never lost and no open blocks.
        gfd = os.open(gate, os.O_RDWR | os.O_NONBLOCK)
        self.addCleanup(os.close, gfd)
        term = Pty(self.argv(kit), dict(env, STUB_FAILS="1", STUB_GATE=str(gate)), kit)
        try:
            buf = term.read_until(lambda b: b.endswith(PAINTED))
            self.assertNotIn(b"claude-max-proxy is up", buf)
            buf = term.idle(0.3)
            self.assertTrue(buf.endswith(PAINTED), buf[-80:])  # no dot, no newline yet: curl is gated
            os.write(gfd, b"go\n")  # first probe fails -> one dot, then the second probe is gated
            buf = term.read_until(lambda b: b.endswith(PAINTED + b"."))
            buf = term.idle(0.3)
            self.assertTrue(buf.endswith(PAINTED + b"."), buf[-80:])
            os.write(gfd, b"go\n")  # second probe succeeds
            rc, tty, _ = term.finish()
        finally:
            term.close()
        self.assertEqual(rc, 0)
        self.assertIn(b"\n" + PAINTED + b".\n" + CYAN + b" claude-max-proxy is up.", tty)
        log = self.assert_hermetic(root)
        self.assertEqual((log.count("curl "), log.count("sleep 3")), (2, 1))


class PtyCloseIdempotent(unittest.TestCase):
    def test_repeat_close_leaves_reused_fd_open(self):
        # A trivial child (no kit, network or host config) is enough to exercise Pty's own cleanup.
        term = Pty([sys.executable, "-I", "-c", "pass"], {}, REPO)
        old_fd = term.master
        # Allocate the unrelated pipe while the master is still open, so neither end can take
        # old_fd and the dup2 below cannot clobber one of them.
        r, w = os.pipe()
        self.addCleanup(os.close, w)
        self.addCleanup(os.close, r)
        self.assertNotIn(old_fd, (r, w))
        rc, _, _ = term.finish()
        self.assertEqual(rc, 0)
        self.assertIsNone(term.master)
        # Put the unrelated read end on the exact fd number the master used to hold.
        os.dup2(r, old_fd)
        self.addCleanup(os.close, old_fd)
        term.close()
        term.close()
        os.fstat(old_fd)  # still open: the repeat close did not touch it
        os.write(w, b"x")
        self.assertEqual(os.read(old_fd, 1), b"x")


if __name__ == "__main__":
    unittest.main()
