"""Offline check of the semantic colour in scripts/claude-max-proxy/sync-upstream.sh
(make claude-proxy-update, make update, and `--check` from install.sh / make claude-proxy-install).

Only kit-owned words are painted, with lib.sh `ui_paint` on stdout (a terminal or COLOR=1): the
`[sync-proxy]` prefix cyan, `current` / `updated` green, `has moved on` / `unreachable or gone` /
`git not found` yellow. URLs, hashes and the `make` / `git` commands stay plain and contiguous. A
pipe, a $(...) capture (CI greps `using the vendored copy`), COLOR=0, NO_COLOR, TERM=dumb and the
FORCE_COLOR / CLICOLOR_FORCE variables (not part of the lib.sh rule) give exactly the old bytes.
stderr (lib.sh warn/die) is decided per stream, and exit codes are unchanged. Every run is compared
with a "baseline" copy whose say/say_mark helpers are put back to the old plain `echo`.

Hermetic: the real script and lib.sh run from a throwaway copied kit tree against a throwaway
vendored proxy dir. PATH holds only a stub `git` (ls-remote / status / clone / rev-parse / log /
archive answered from env, no network) and symlinks to the few coreutils the script needs; the
environment is built from scratch. Each child runs in its own session; every stream is read
under one deadline and a size cap, and on a timeout or overflow only that child's process group is
killed and reaped, with the PTY master and pipes closed on every path (see RunnerBounds).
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
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "claude-max-proxy" / "sync-upstream.sh"
SGR = re.compile(rb"\x1b\[[0-9;]*m")
DEADLINE = 30
CUR = "1111111111111111111111111111111111111111"
NEW = "2222222222222222222222222222222222222222"
URL = "https://upstream.invalid/proxy.git"
TOOLS = ("bash", "dirname", "grep", "tail", "awk", "mktemp", "rm", "find", "tar", "date", "cat",
         "mkdir", "timeout", "printf", "head")
NEW_HELPERS = (
    "say() { ui_paint 1 36 \"[$TAG]\"; printf ' %s\\n' \"$*\"; }\n",
    "say_mark() { ui_paint 1 36 \"[$TAG]\"; printf ' %s' \"$1\"; ui_paint 1 \"$2\" \"$3\"; printf '%s\\n' \"$4\"; }\n",
)
OLD_HELPERS = (
    'say() { echo "[$TAG] $*"; }\n',
    'say_mark() { echo "[$TAG] $1$3$4"; }\n',
)

GIT_STUB = r'''#!/bin/bash
echo "git $*" >>"$STUB_LOG"
[ "$1" = -C ] && { dir=$2; shift 2; }
case "$1" in
  ls-remote) # exactly: ls-remote --heads <url> <ref>
             [ "$#" -eq 4 ] && [ "$2" = --heads ] && [ -n "$4" ] || exit 2
             [ -n "${STUB_REMOTE:-}" ] || exit 128
             printf '%s\trefs/heads/%s\n' "$STUB_REMOTE" "$4" ;;
  status) [ -n "${STUB_DIRTY:-}" ] && echo ' M vendor/claude-max-api-proxy/src/x.ts'; exit 0 ;;
  clone) [ -n "${STUB_CLONE_FAIL:-}" ] && exit 128
         d="${@: -1}"; mkdir -p "$d/src" "$d/.github"
         echo '{"name":"proxy","v":2}' >"$d/package.json"; echo new >"$d/src/index.ts"
         echo ci >"$d/.github/ci.yml" ;;
  rev-parse) echo "$STUB_REMOTE" ;;
  log) case "$3" in
         --format=%cI) echo 2026-12-01T00:00:00Z ;;
         --format=%s) echo 'stub subject' ;;
         *) echo "${STUB_REMOTE:0:7} stub subject" ;;
       esac ;;
  archive) tar -C "$dir" -cf - . ;;
  *) exit 2 ;;
esac
'''

C = b"\x1b[36m[sync-proxy]\x1b[0m"


def paint(sgr, word):
    return b"\x1b[" + sgr + b"m" + word + b"\x1b[0m"


MAX_BYTES = 1 << 20  # per stream; more than any real run prints


def _kill_group(pid):
    """SIGKILL only this child's own session/process group (it was started with setsid)."""
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _exited(pid):
    """True once the child has exited, without reaping it: the zombie keeps its pid (and so its
    process-group id) reserved until the final wait, so the group kill can never hit a reused id."""
    return os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None


def _run(argv, env, cwd, stdout_tty, stderr_tty, deadline=DEADLINE, spawned=None):
    """Run argv with each stream on a pipe or a shared PTY; read every stream with select under one
    deadline and a size cap. On a timeout or overflow the child's group is killed and reaped; the
    PTY master and both pipes are closed on every path. stderr is b"" when it shares stdout's PTY."""
    master = slave = None
    if stdout_tty or stderr_tty:
        master, slave = pty.openpty()
    p = None
    try:
        p = subprocess.Popen(argv, stdin=subprocess.DEVNULL,
                             stdout=slave if stdout_tty else subprocess.PIPE,
                             stderr=slave if stderr_tty else subprocess.PIPE,
                             env=env, cwd=cwd, start_new_session=True)
        if spawned is not None:
            spawned.append(p.pid)
        if slave is not None:
            os.close(slave)
            slave = None
        names = {}
        if master is not None:
            names[master] = "out" if stdout_tty else "err"
        if p.stdout is not None:
            names[p.stdout.fileno()] = "out"
        if p.stderr is not None:
            names[p.stderr.fileno()] = "err"
        bufs = {"out": b"", "err": b""}
        end = time.monotonic() + deadline
        failed = None
        while names:
            left = end - time.monotonic()
            if left <= 0:
                failed = "timed out"
                break
            r, _, _ = select.select(list(names), [], [], min(left, 0.5))
            if not r:
                # child gone and the PTY idle: nothing left to come (a pipe still open is waited for)
                if master in names and _exited(p.pid):
                    del names[master]
                continue
            for fd in r:
                try:
                    chunk = os.read(fd, 65536)
                except OSError:  # EIO: PTY master after the last slave closed
                    chunk = b""
                if not chunk:
                    del names[fd]
                    continue
                bufs[names[fd]] += chunk
                if len(bufs[names[fd]]) > MAX_BYTES:
                    failed = f"wrote more than {MAX_BYTES} bytes"
                    names.clear()
                    break
        if failed:
            raise AssertionError(f"{argv} {failed}; got {bufs!r:.400}")
        while not _exited(p.pid):
            if time.monotonic() >= end:
                raise AssertionError(f"{argv} timed out waiting for exit; got {bufs!r:.400}")
            time.sleep(0.05)
        rc = None  # set by the reaping wait below, after the group kill
        if stdout_tty:
            bufs["out"] = bufs["out"].replace(b"\r\n", b"\n")
        _kill_group(p.pid)  # leftovers of the child's own group (leader is an unreaped zombie)
        rc = p.wait(timeout=10)
        return rc, bufs["out"], bufs["err"]
    finally:
        if p is not None:
            if p.returncode is None:
                _kill_group(p.pid)
                try:
                    p.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
            for f in (p.stdout, p.stderr):
                if f is not None:
                    f.close()
        for fd in (slave, master):
            if fd is not None:
                os.close(fd)


def run_pipe(argv, env, cwd, stderr_tty=False, **kw):
    """stdout on a pipe; stderr on a pipe or (stderr_tty) a pseudo-terminal."""
    return _run(argv, env, cwd, False, stderr_tty, **kw)


def run_tty(argv, env, cwd, stderr_pipe=False, **kw):
    """stdout (and stderr unless split onto a pipe) on a pseudo-terminal."""
    rc, out, err = _run(argv, env, cwd, True, not stderr_pipe, **kw)
    return rc, out, err if stderr_pipe else b""


class RunnerBounds(unittest.TestCase):
    """The runners themselves: a stuck or flooding owned child is killed (its own group only), and no
    PTY master or pipe descriptor is left open, whichever streams were PTYs."""
    MODES = (("pipe", run_pipe, {}), ("pipe+stderr_tty", run_pipe, {"stderr_tty": True}),
             ("tty", run_tty, {}), ("tty+stderr_pipe", run_tty, {"stderr_pipe": True}))

    def setUp(self):
        self.sh = shutil.which("sh", path="/usr/bin:/bin")
        if not self.sh or not shutil.which("sleep", path="/usr/bin:/bin"):
            self.skipTest("sh/sleep not in /usr/bin or /bin")
        self.env = {"PATH": "/usr/bin:/bin", "LANG": "C"}

    def assert_group_gone(self, pgid):
        """Killed members are zombies until init (or a subreaper) reaps them; allow a bounded wait."""
        end = time.monotonic() + 5
        while time.monotonic() < end:
            try:
                os.killpg(pgid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
        self.fail(f"process group {pgid} still has members")

    @staticmethod
    def fds():
        return set(os.listdir("/proc/self/fd"))

    def assert_bounded_failure(self, script, runner, kw, want):
        before, pids, t0 = self.fds(), [], time.monotonic()
        with self.assertRaisesRegex(AssertionError, want):
            runner([self.sh, "-c", script], self.env, "/", deadline=1.5, spawned=pids, **kw)
        self.assertLess(time.monotonic() - t0, 12)
        self.assertEqual(self.fds(), before)  # PTY master, slave and pipes all closed
        self.assertEqual(len(pids), 1)
        self.assert_group_gone(pids[0])  # whole owned group gone, grandchildren too

    def test_stuck_child_times_out_and_is_cleaned_up(self):
        for name, runner, kw in self.MODES:
            with self.subTest(name):
                self.assert_bounded_failure("echo started; exec sleep 30", runner, kw, "timed out")

    def test_grandchild_holding_stderr_pipe_is_bounded(self):
        # leader exits at once but a grandchild keeps the streams open: an unbounded pipe read (the
        # old p.stderr.read()) would hang; with only a PTY the run ends and the grandchild is killed
        for name, runner, kw in self.MODES:
            with self.subTest(name):
                if name == "tty":
                    before, pids = self.fds(), []
                    rc, out, _ = runner([self.sh, "-c", "sleep 30 & echo hi"], self.env, "/",
                                        deadline=5, spawned=pids)
                    self.assertEqual((rc, out), (0, b"hi\n"))
                    self.assertEqual(self.fds(), before)
                    self.assert_group_gone(pids[0])
                else:
                    self.assert_bounded_failure("sleep 30 & echo hi", runner, kw, "timed out")

    def test_flooding_child_is_capped(self):
        for name, runner, kw in self.MODES:
            with self.subTest(name):
                self.assert_bounded_failure(
                    "while :; do echo xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx; done",
                    runner, kw, "more than")

    def test_clean_exit_closes_descriptors(self):
        for name, runner, kw in self.MODES:
            with self.subTest(name):
                before = self.fds()
                rc, out, err = runner([self.sh, "-c", "echo o; echo e >&2; exit 3"], self.env, "/", **kw)
                self.assertEqual(self.fds(), before)
                self.assertEqual(rc, 3)
                if runner is run_tty and not kw:
                    self.assertEqual((out, err), (b"o\ne\n", b""))
                else:
                    self.assertEqual(out.replace(b"\r\n", b"\n"), b"o\n")
                    self.assertEqual(err.replace(b"\r\n", b"\n"), b"e\n")


class SyncUpstreamColour(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sync-up-colour-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.real_bin = self.tmp / "realbin"  # same coreutils, no git (the "git not found" case)
        self.real_bin.mkdir()
        (self.bin / "git").write_text(GIT_STUB)
        (self.bin / "git").chmod(0o755)
        for tool in TOOLS:
            real = next((Path(d) / tool for d in ("/usr/bin", "/bin") if (Path(d) / tool).is_file()), None)
            if real is None:
                self.skipTest(f"{tool} not found in /usr/bin or /bin")
            (self.bin / tool).symlink_to(real)
            (self.real_bin / tool).symlink_to(real)
        self.n = 0

    def kit(self, baseline=False, package=True):
        self.n += 1
        root = self.tmp / f"run{self.n}"
        kit = root / "kit"
        sdir = kit / "scripts" / "claude-max-proxy"
        sdir.mkdir(parents=True)
        shutil.copy(REPO / "scripts" / "lib.sh", kit / "scripts" / "lib.sh")
        text = SCRIPT.read_text()
        for new, old in zip(NEW_HELPERS, OLD_HELPERS):
            self.assertEqual(text.count(new), 1, "sync-upstream.sh helper changed; update the test")
            if baseline:
                text = text.replace(new, old)
        (sdir / "sync-upstream.sh").write_text(text)
        proxy = root / "vendor"
        (proxy / "src").mkdir(parents=True)
        (proxy / "dist").mkdir()
        (proxy / "dist" / "keep.js").write_text("built\n")
        (proxy / "src" / "old.ts").write_text("old\n")
        if package:
            (proxy / "package.json").write_text('{"name":"proxy","v":1}\n')
        (proxy / "UPSTREAM").write_text(f"url={URL}\nref=main\ncommit={CUR}\n")
        log = root / "stub.log"
        log.write_text("")
        env = {"PATH": str(self.bin), "HOME": str(root / "home"), "TMPDIR": str(root), "LANG": "C",
               "TERM": "xterm", "STUB_LOG": str(log)}
        return root, kit, proxy, env

    def argv(self, kit, proxy, check):
        return [str(self.bin / "bash"), str(kit / "scripts" / "claude-max-proxy" / "sync-upstream.sh"),
                *(["--check"] if check else []), str(proxy)]

    def norm(self, root, res):
        key = str(root).encode()
        return tuple(x.replace(key, b"<ROOT>") if isinstance(x, bytes) else x for x in res)

    # Each outcome: (name, check, extra env, expected plain stdout, expected painted stdout)
    def outcomes(self):
        s = CUR[:7].encode()
        tail_unreach = b"; using the vendored copy (" + s + b")\n"
        return (
            ("current", True, {"STUB_REMOTE": CUR},
             b"[sync-proxy] vendored copy is current with upstream 'main' (" + s + b")\n",
             C + b" vendored copy is " + paint(b"32", b"current") + b" with upstream 'main' (" + s + b")\n"),
            ("moved-on", True, {"STUB_REMOTE": NEW},
             b"[sync-proxy] upstream 'main' has moved on (vendored " + s + b", upstream 2222222). "
             b"Update: make claude-proxy-update\n",
             C + b" upstream 'main' " + paint(b"33", b"has moved on") + b" (vendored " + s +
             b", upstream 2222222). Update: make claude-proxy-update\n"),
            ("unreachable-check", True, {},
             b"[sync-proxy] upstream " + URL.encode() + b" unreachable or gone" + tail_unreach,
             C + b" upstream " + URL.encode() + b" " + paint(b"33", b"unreachable or gone") + tail_unreach),
            ("unreachable-update", False, {},
             b"[sync-proxy] upstream " + URL.encode() + b" unreachable or gone" + tail_unreach,
             C + b" upstream " + URL.encode() + b" " + paint(b"33", b"unreachable or gone") + tail_unreach),
            ("current-update", False, {"STUB_REMOTE": CUR},
             b"[sync-proxy] vendored copy is current with upstream 'main' (" + s + b")\n",
             C + b" vendored copy is " + paint(b"32", b"current") + b" with upstream 'main' (" + s + b")\n"),
            ("no-git", True, {"PATH": str(self.real_bin)},
             b"[sync-proxy] git not found" + tail_unreach,
             C + b" " + paint(b"33", b"git not found") + tail_unreach),
        )

    def pair(self, check, env_extra, runner=run_pipe, **kw):
        r_n, k_n, p_n, e_n = self.kit()
        r_o, k_o, p_o, e_o = self.kit(baseline=True)
        new = self.norm(r_n, runner(self.argv(k_n, p_n, check), dict(e_n, **env_extra), k_n, **kw))
        old = self.norm(r_o, runner(self.argv(k_o, p_o, check), dict(e_o, **env_extra), k_o, **kw))
        return new, old, (r_n, p_n)

    def assert_tree_untouched(self, proxy):
        self.assertEqual((proxy / "package.json").read_text(), '{"name":"proxy","v":1}\n')
        self.assertTrue((proxy / "src" / "old.ts").is_file())
        self.assertEqual((proxy / "UPSTREAM").read_text(), f"url={URL}\nref=main\ncommit={CUR}\n")

    # ---------------------------------------------------------------- pipes ---
    def test_pipe_and_off_switches_exact_old_bytes(self):
        offs = ({}, {"COLOR": "0"}, {"NO_COLOR": "1"}, {"TERM": "dumb"}, {"COLOR": "yes"},
                {"FORCE_COLOR": "1"}, {"CLICOLOR_FORCE": "1"}, {"COLOR": "0", "FORCE_COLOR": "3"})
        for name, check, extra, plain, _ in self.outcomes():
            for off in offs:
                with self.subTest(name, **off):
                    (rc, out, err), old, (_, proxy) = self.pair(check, dict(extra, **off))
                    self.assertEqual((rc, out, err), old)
                    self.assertEqual((rc, out, err), (0, plain, b""))
                    self.assert_tree_untouched(proxy)

    def test_color1_pipe_paints_owned_words_only(self):
        for name, check, extra, plain, painted in self.outcomes():
            with self.subTest(name):
                (rc, out, err), (rc_o, out_o, err_o), (_, proxy) = self.pair(check, dict(extra, COLOR="1"))
                self.assertEqual((rc, err, rc_o, err_o), (0, b"", 0, b""))
                self.assertEqual(out, painted)
                self.assertEqual(SGR.sub(b"", out), out_o)
                self.assertEqual(out_o, plain)
                self.assert_tree_untouched(proxy)
                # copyable commands, URLs and the phrase CI greps stay contiguous plain text
                for keep in (b"make claude-proxy-update", URL.encode(), b"using the vendored copy"):
                    if keep in plain:
                        self.assertIn(keep, out)

    def test_ci_capture_greps_vendored_copy(self):
        """The ci.yml step shape: out="$(... sync-upstream.sh [--check])"; grep -q phrase."""
        for check in (True, False):
            for extra in ({}, {"COLOR": "1"}, {"FORCE_COLOR": "1"}):
                with self.subTest(check=check, **extra):
                    root, kit, proxy, env = self.kit()
                    argv = " ".join(f"'{a}'" for a in self.argv(kit, proxy, check))
                    sh = f'out="$({argv})"; printf "%s\\n" "$out"; grep -q "using the vendored copy" <<<"$out"'
                    rc, out, err = run_pipe([str(self.bin / "bash"), "-c", sh], dict(env, **extra), kit)
                    self.assertEqual((rc, err), (0, b""))
                    self.assertEqual(b"\x1b" in out, extra.get("COLOR") == "1")
                    self.assert_tree_untouched(proxy)

    def test_update_success_paints_word_keeps_commands_plain(self):
        for colour in ({}, {"COLOR": "1"}):
            with self.subTest(**colour):
                (rc, out, err), (rc_o, out_o, err_o), (root, proxy) = self.pair(
                    False, dict(colour, STUB_REMOTE=NEW))
                self.assertEqual((rc, err, rc_o, err_o), (0, b"", 0, b""))
                self.assertEqual(SGR.sub(b"", out), out_o)
                lines = out_o.decode().splitlines()
                self.assertEqual(lines, [
                    "[sync-proxy] vendored copy updated: 1111111 -> 2222222 stub subject",
                    "[sync-proxy] review:  git diff --stat -- vendor/",
                    "[sync-proxy] commit:  git add vendor && git commit -m "
                    "'chore(proxy): sync claude-max-api-proxy to 2222222'"])
                if colour:
                    self.assertEqual(out.splitlines()[0],
                                     C + b" vendored copy " + paint(b"32", b"updated") +
                                     b": 1111111 -> 2222222 stub subject")
                    for line in out.splitlines()[1:]:
                        self.assertTrue(line.startswith(C + b" "), line)
                        self.assertNotIn(b"\x1b", line[len(C):])
                # tree really replaced, KEEP entries survived, .github excluded, pin rewritten
                self.assertEqual((proxy / "package.json").read_text(), '{"name":"proxy","v":2}\n')
                self.assertFalse((proxy / "src" / "old.ts").exists())
                self.assertTrue((proxy / "dist" / "keep.js").is_file())
                self.assertFalse((proxy / ".github").exists())
                self.assertIn(f"commit={NEW}\n", (proxy / "UPSTREAM").read_text())

    def test_warn_and_die_paths_unchanged(self):
        cases = (("dirty", False, {"STUB_REMOTE": NEW, "STUB_DIRTY": "1"}, 0,
                  b"[agent-ops-kit][warn] uncommitted changes under <ROOT>/vendor; commit or discard them "
                  b"before updating. Using the vendored copy (1111111)\n"),
                 ("clone-fail", False, {"STUB_REMOTE": NEW, "STUB_CLONE_FAIL": "1"}, 0,
                  b"[agent-ops-kit][warn] clone of " + URL.encode() +
                  b" failed; using the vendored copy (1111111)\n"))
        for name, check, extra, want_rc, want_err in cases:
            for colour in ({}, {"COLOR": "1"}):
                with self.subTest(name, **colour):
                    (rc, out, err), old, (_, proxy) = self.pair(check, dict(extra, **colour))
                    self.assertEqual((rc, out, err), old)
                    self.assertEqual((rc, out), (want_rc, b""))
                    self.assertEqual(SGR.sub(b"", err), want_err)
                    self.assert_tree_untouched(proxy)
        # missing sources: die exit 1, nothing on stdout, identical to the baseline
        for colour in ({}, {"COLOR": "1"}):
            with self.subTest("no-sources", **colour):
                r_n, k_n, p_n, e_n = self.kit(package=False)
                r_o, k_o, p_o, e_o = self.kit(baseline=True, package=False)
                new = self.norm(r_n, run_pipe(self.argv(k_n, p_n, True), dict(e_n, **colour), k_n))
                old = self.norm(r_o, run_pipe(self.argv(k_o, p_o, True), dict(e_o, **colour), k_o))
                self.assertEqual(new, old)
                self.assertEqual(new[:2], (1, b""))
                self.assertIn(b"[agent-ops-kit][error]", SGR.sub(b"", new[2]))

    # ------------------------------------------------------------------ PTY ---
    def test_tty_paints_and_strips_to_baseline(self):
        for name, check, extra, plain, painted in self.outcomes():
            with self.subTest(name):
                (rc, tty, _), (rc_o, tty_o, _), _ = self.pair(check, extra, runner=run_tty)
                self.assertEqual((rc, rc_o), (0, 0))
                self.assertEqual(tty, painted)
                self.assertEqual(SGR.sub(b"", tty), tty_o)
                self.assertEqual(tty_o, plain)

    def test_tty_off_switches_plain(self):
        name, check, extra, plain, _ = self.outcomes()[1]
        for off in ({"COLOR": "0"}, {"NO_COLOR": "1"}, {"TERM": "dumb"}):
            with self.subTest(**off):
                (rc, tty, _), old, _ = self.pair(check, dict(extra, **off), runner=run_tty)
                self.assertEqual((rc, tty), old[:2])
                self.assertEqual((rc, tty), (0, plain))

    def test_each_stream_decides_for_itself(self):
        _, check, extra, plain, painted = self.outcomes()[0]
        # stdout on a terminal, stderr piped: stdout painted
        (rc, tty, err), _, _ = self.pair(check, extra, runner=run_tty, stderr_pipe=True)
        self.assertEqual((rc, tty, err), (0, painted, b""))
        # stdout piped, stderr on a terminal: stdout plain
        (rc, out, _), _, _ = self.pair(check, extra, runner=run_pipe, stderr_tty=True)
        self.assertEqual((rc, out), (0, plain))
        # warn on a terminal stderr is painted by lib.sh while the (empty) stdout pipe stays plain
        (rc, out, err), _, _ = self.pair(False, {"STUB_REMOTE": NEW, "STUB_CLONE_FAIL": "1"},
                                         runner=run_pipe, stderr_tty=True)
        self.assertEqual((rc, out), (0, b""))
        self.assertTrue(err.startswith(b"\x1b[33m[agent-ops-kit][warn]\x1b[0m clone of "), err)

    def test_hermetic_stub_calls_only(self):
        (rc, _, _), _, (root, _) = self.pair(False, {"STUB_REMOTE": NEW})
        self.assertEqual(rc, 0)
        log = (root / "stub.log").read_text().splitlines()
        self.assertTrue(log)
        for line in log:
            self.assertRegex(line, r"^git (ls-remote|clone|-C) ")
        self.assertIn(f"git ls-remote --heads {URL} main", log)

    def test_stub_ls_remote_answers_the_requested_ref(self):
        root, kit, proxy, env = self.kit()
        git = str(self.bin / "git")
        rc, out, err = run_pipe([git, "ls-remote", "--heads", URL, "dev"], dict(env, STUB_REMOTE=NEW), kit)
        self.assertEqual((rc, out, err), (0, f"{NEW}\trefs/heads/dev\n".encode(), b""))
        for bad in (["ls-remote", URL, "dev"], ["ls-remote", "--heads", URL]):
            with self.subTest(bad=bad):
                self.assertEqual(run_pipe([git, *bad], dict(env, STUB_REMOTE=NEW), kit)[0], 2)
        # the script passes the configured ref through
        rc, out, _ = run_pipe(self.argv(kit, proxy, True),
                              dict(env, STUB_REMOTE=CUR, CLAUDE_MAX_PROXY_REF="dev"), kit)
        self.assertEqual(rc, 0)
        self.assertIn(b"current with upstream 'dev'", out)
        self.assertIn(f"git ls-remote --heads {URL} dev", (root / "stub.log").read_text().splitlines())


if __name__ == "__main__":
    unittest.main()
