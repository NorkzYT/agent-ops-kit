"""Compose colour-off switch for the up, update and auth-codex recipes.

Offline. Each test copies the real Makefile, make-ui.py and term_style.py into a
throwaway fixture repo whose prerequisites are inert: scripts/stack-init.sh
(the `init` recipe) only writes a sentinel and exits 99, and the
claude-max-proxy scripts that `update` reaches via claude-proxy-update only
record that they ran. `make -o init` keeps the init recipe from running (the
sentinel proves it), COMPOSE is a stub that records its argv one argument per
line, so no Docker, .env, network or service is touched.

Checks: `--ansi never` sits immediately after $(COMPOSE) only when colour is off
(COLOR=0, NO_COLOR non-empty including whitespace, TERM=dumb; COLOR=1 wins
over both, and nothing forces colour on); stdout is the producer's bytes with
make-ui.py lines on stderr only; failure stops the recipe with Make's error;
auth-codex keeps `-it` and a terminal stdin; output is not buffered.

Every child runs in its own session (start_new_session) and is waited on with a
bound; on timeout or failure only that child's process group is killed and
reaped (OwnedGroupTest checks a hung stub and a bystander). The pty runner
waits for the child on the remaining deadline after EOF/EIO (PtyEofTest).
"""
import os
import pty
import select
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BASE_ENV = {k: v for k, v in os.environ.items()
            if k not in ("COLOR", "NO_COLOR", "MAKEFLAGS", "MFLAGS", "MAKELEVEL", "S")}
BASE_ENV["TERM"] = "xterm"
NATIVE_OUT = b"\x1b[32m[+] Running 3/3\x1b[0m \xff\npartial"
AUTH_RUN = ["run", "--rm", "--no-deps", "-it", "cliproxyapi", "./CLIProxyAPI",
            "-config", "/CLIProxyAPI/config.yaml", "-codex-device-login"]
# target -> compose argv (without the global flag) per call, in order
CALLS = {
    "up": [["up", "-d", "--remove-orphans"]],
    "update": [["pull"], ["up", "-d", "--remove-orphans"]],
    "auth-codex": [AUTH_RUN, ["restart", "cliproxyapi"]],
}
OFF_ENVS = [{"COLOR": "0"}, {"NO_COLOR": "1"}, {"NO_COLOR": " "}, {"NO_COLOR": "0"},
            {"TERM": "dumb"}, {"COLOR": "0", "TERM": "xterm-256color"}]
ON_ENVS = [{}, {"COLOR": "1"}, {"COLOR": "1", "NO_COLOR": "1"}, {"COLOR": "1", "TERM": "dumb"},
           {"COLOR": "1", "NO_COLOR": " ", "TERM": "dumb"}, {"NO_COLOR": ""}]


class Fixture(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="make-compose-ansi-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.repo = self.root / "repo"
        (self.repo / "scripts" / "claude-max-proxy").mkdir(parents=True)
        shutil.copy(REPO / "Makefile", self.repo / "Makefile")
        for f in ("make-ui.py", "term_style.py"):
            shutil.copy(REPO / "scripts" / f, self.repo / "scripts" / f)
        self.sentinel = self.root / "init-ran"
        self.log = self.root / "calls"
        self.out = self.root / "native-out"
        self.out.write_bytes(NATIVE_OUT)
        (self.repo / "scripts" / "stack-init.sh").write_text(f"touch '{self.sentinel}'; exit 99\n")
        for f in ("sync-upstream.sh", "install.sh"):
            (self.repo / "scripts" / "claude-max-proxy" / f).write_text(
                f"printf '%s\\n' '#{f}' >> '{self.log}'\n")
        self.compose = self.stub("compose")

    def tearDown(self):
        self.assertFalse(self.sentinel.exists(), "init recipe (stack-init.sh) must never run")

    def stub(self, name, body=""):
        path = self.root / name
        path.write_text("#!/usr/bin/env bash\n"
                        f"{{ printf '%s\\n' '--call--'; printf '%s\\n' \"$@\"; }} >> '{self.log}'\n"
                        f"cat '{self.out}'\n" + body)
        path.chmod(0o755)
        return path

    def calls(self):
        """[[argv...], ...] per stub invocation; '#name' entries for the claude-proxy scripts."""
        out = []
        for line in (self.log.read_text().splitlines() if self.log.exists() else []):
            if line == "--call--":
                out.append([])
            elif line.startswith("#"):
                out.append(line)
            else:
                out[-1].append(line)
        return out

    def argv(self, target, compose=None, extra=()):
        return ["make", "--no-print-directory", "-o", "init", target,
                f"COMPOSE={compose or self.compose}", *extra]

    def make(self, target, compose=None, stdin=b"", **env):
        return run_owned(self.argv(target, compose), cwd=self.repo, input=stdin,
                         env=dict(BASE_ENV, **env), timeout=60)

    def dry(self, target, **env):
        return subprocess.run(["make", "-n", "--no-print-directory", "-o", "init", target,
                               "COMPOSE=docker compose"], cwd=self.repo, capture_output=True,
                              text=True, env=dict(BASE_ENV, **env), timeout=30)

    def pty_run(self, argv, env, feed, timeout=30, on_spawn=None):
        """Run argv on a fresh pty; on timeout raise TimeoutExpired after killing its group."""
        master, slave = pty.openpty()
        p = None
        try:
            try:
                p = spawn(argv, cwd=self.repo, env=env, stdin=slave, stdout=slave, stderr=slave)
            finally:
                os.close(slave)
            if on_spawn:
                on_spawn(p)
            chunks, fed, deadline = [], False, time.monotonic() + timeout
            while time.monotonic() < deadline:
                r, _, _ = select.select([master], [], [], 0.1)
                if r:
                    try:
                        data = os.read(master, 65536)
                    except OSError:
                        break
                    if not data:
                        break
                    chunks.append(data)
                    if not fed and b"code?" in b"".join(chunks):
                        os.write(master, feed)
                        fed = True
                elif unreaped_exit(p):
                    break
            # EOF/EIO only means every slave fd is closed; the child may still be
            # exiting (or hung), so wait for it on the remaining overall deadline.
            if not wait_unreaped_exit(p, deadline):
                raise subprocess.TimeoutExpired(argv, timeout)
            return p.wait(timeout=GRACE), b"".join(chunks).decode("utf-8", "replace").replace("\r\n", "\n")
        finally:
            if p is not None:
                kill_group(p)
            os.close(master)


GRACE = 10      # seconds to reap a killed group


def spawn(argv, **kw):
    """Popen in a new session, so the child leads a process group the test owns."""
    p = subprocess.Popen(argv, start_new_session=True, **kw)
    assert os.getpgid(p.pid) == p.pid
    return p


def unreaped_exit(p):
    """True if p has exited but is not yet reaped (does not reap it)."""
    if p.returncode is not None:
        return True
    return os.waitid(os.P_PID, p.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None


def wait_unreaped_exit(p, deadline):
    """Poll (without reaping) until p exits or the monotonic deadline passes."""
    while not unreaped_exit(p):
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        time.sleep(min(0.02, left))
    return True


def kill_group(p):
    """SIGKILL and reap p's own process group, and nothing else.

    Acts only while p is unreaped: the leader (live or zombie) still holds its pid,
    so the group id cannot have been recycled for an unrelated process. Once
    Popen has reaped p (returncode set) it does nothing."""
    if p.returncode is None:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        p.wait(timeout=GRACE)


def run_owned(argv, *, input=b"", timeout, **kw):
    """subprocess.run(capture_output=True) whose timeout/failure kills the whole group."""
    p = spawn(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw)
    try:
        out, err = p.communicate(input, timeout=timeout)
    finally:
        kill_group(p)
        for f in (p.stdin, p.stdout, p.stderr):
            f.close()
    return subprocess.CompletedProcess(argv, p.returncode, out, err)


def expected(target, off):
    flag = ["--ansi", "never"] if off else []
    calls = [flag + c for c in CALLS[target]]
    if target == "update":
        calls += ["#sync-upstream.sh", "#install.sh"]
    return calls


class DryRunTest(Fixture):
    def test_flag_follows_compose_only_when_colour_is_off(self):
        for t in CALLS:
            for env, off in [(e, True) for e in OFF_ENVS] + [(e, False) for e in ON_ENVS]:
                with self.subTest(target=t, env=env):
                    r = self.dry(t, **env)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    lines = [l for l in r.stdout.splitlines() if l.startswith("docker compose")]
                    self.assertEqual(len(lines), len(CALLS[t]))
                    for line in lines:
                        if off:
                            self.assertTrue(line.startswith("docker compose --ansi never "), line)
                            self.assertEqual(line.count("--ansi"), 1)
                        else:
                            self.assertNotIn("--ansi", line)
                        self.assertNotRegex(line, r"(?<!\|)\|(?!\|)")       # no pipe added
                    self.assertNotIn("stack-init.sh", r.stdout)

    def test_make_variable_colour_counts_too(self):
        r = subprocess.run(["make", "-n", "--no-print-directory", "-o", "init", "up",
                            "COMPOSE=docker compose", "COLOR=0"], cwd=self.repo,
                           capture_output=True, text=True, env=BASE_ENV, timeout=30)
        self.assertIn("docker compose --ansi never up -d --remove-orphans", r.stdout)


class ExecuteTest(Fixture):
    def test_argv_stdout_and_stderr(self):
        heads = {
            "up": "==> Starting the Docker half\n[OK] Docker half is starting\n"
                  "--> Next: make auth-codex, make claude-proxy-install, make auth-claude-proxy, make doctor\n",
            "update": "==> Pulling images\n==> Recreating changed containers\n"
                      "==> Refreshing claude-max-proxy\n[OK] Update finished\n",
            "auth-codex": "==> Follow the URL shown, sign in with your ChatGPT account, then come back.\n"
                          "--> Verify with: make models\n",
        }
        for t in CALLS:
            for env, off in ((OFF_ENVS[0], True), (OFF_ENVS[2], True), (OFF_ENVS[4], True),
                             ({}, False), ({"COLOR": "1", "NO_COLOR": "1"}, False)):
                with self.subTest(target=t, env=env):
                    self.log.unlink(missing_ok=True)
                    r = self.make(t, **env)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    self.assertEqual(self.calls(), expected(t, off))
                    self.assertEqual(r.stdout, NATIVE_OUT * len(CALLS[t]))   # producer bytes untouched
                    err = r.stderr.decode()
                    if env.get("COLOR") == "1":
                        self.assertIn("\x1b[", err)            # Make's own lines forced; compose not
                    else:
                        self.assertEqual(err, heads[t])

    def test_failure_stops_recipe_with_status(self):
        fail = self.stub("compose-fail", "exit 7\n")
        for t in CALLS:
            for env, off in (({"COLOR": "0"}, True), ({}, False)):
                with self.subTest(target=t, env=env):
                    self.log.unlink(missing_ok=True)
                    r = self.make(t, compose=fail, **env)
                    self.assertEqual((r.returncode, r.stdout), (2, NATIVE_OUT))
                    err = r.stderr.decode()
                    self.assertIn("Error 7", err)
                    self.assertNotIn("[OK]", err)
                    self.assertNotIn("Verify with", err)
                    self.assertEqual(self.calls(), expected(t, off)[:1])   # later steps never run

    def test_output_is_not_buffered(self):
        go = self.root / "go"
        slow = self.stub("compose-slow", f"for i in $(seq 200); do [[ -e '{go}' ]] && break; sleep 0.05; done\n"
                                         "printf 'after\\n'\n")
        p = spawn(self.argv("up", slow), cwd=self.repo, stdout=subprocess.PIPE,
                  stderr=subprocess.DEVNULL, env=dict(BASE_ENV, COLOR="0"))
        try:
            got, deadline = b"", time.monotonic() + 10
            while not got.endswith(b"partial") and time.monotonic() < deadline:
                if select.select([p.stdout], [], [], 0.1)[0]:
                    chunk = os.read(p.stdout.fileno(), 65536)
                    if not chunk:
                        break
                    got += chunk
            self.assertEqual(got, NATIVE_OUT)                 # partial line seen while compose still runs
            self.assertFalse(unreaped_exit(p))
            go.touch()
            self.assertEqual(got + p.stdout.read(), NATIVE_OUT + b"after\n")
            self.assertEqual(p.wait(timeout=10), 0)
        finally:
            kill_group(p)
            p.stdout.close()
        self.assertEqual(self.calls(), [["--ansi", "never", "up", "-d", "--remove-orphans"]])


class InteractiveTest(Fixture):
    def test_auth_codex_keeps_terminal_stdin_and_it(self):
        reader = self.stub("compose-tty", '[[ " $* " == *" restart cliproxyapi "* ]] && exit 0\n'
                                          'if [[ -t 0 ]]; then echo "stdin=tty"; else echo "stdin=pipe"; fi\n'
                                          'read -r -p "code?" c; echo "got=$c"\n')
        for env, off in (({}, False), ({"COLOR": "0"}, True), ({"NO_COLOR": "\t"}, True)):
            with self.subTest(env=env):
                self.log.unlink(missing_ok=True)
                rc, text = self.pty_run(self.argv("auth-codex", reader), dict(BASE_ENV, **env), b"ABC-123\n")
                self.assertEqual(rc, 0, text)
                self.assertIn("stdin=tty", text)
                self.assertIn("got=ABC-123", text)
                self.assertIn("\x1b[32m[+] Running 3/3\x1b[0m", text)     # producer bytes, not stripped
                self.assertEqual(self.calls(), expected("auth-codex", off))
                if off:
                    self.assertNotIn("\x1b[1;36m", text)                  # Make's heading plain too
                else:
                    self.assertIn("\x1b[1;36m==>\x1b[0m", text)



def gone(pid):
    """True once pid no longer exists (or is only a zombie awaiting another reaper)."""
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (FileNotFoundError, ProcessLookupError):
        return True
    return state in ("Z", "X")


def pgid_of(pid):
    return int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[2])


class OwnedGroupTest(Fixture):
    """A hung compose stub (and its background grandchild) is killed on timeout; a bystander is not."""

    def hang_stub(self, pids):
        return self.stub("compose-hang", f"sleep 300 & echo \"$$ $!\" > '{pids}'\n"
                                         "echo hung; wait\n")

    def wait_pids(self, pids):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            text = pids.read_text().split() if pids.exists() else []
            if len(text) == 2:
                return [int(x) for x in text]
            time.sleep(0.05)
        self.fail("hang stub never recorded its pids")

    def assert_cleaned(self, owned, bystander):
        deadline = time.monotonic() + GRACE
        while not all(gone(pid) for pid in owned) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(all(gone(pid) for pid in owned), owned)
        self.assertIsNone(bystander.poll())                    # not ours: left alone
        self.assertFalse(gone(bystander.pid))

    def bystander(self):
        b = spawn(["sleep", "300"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                  stderr=subprocess.DEVNULL)
        self.addCleanup(kill_group, b)
        return b

    def test_pty_timeout_kills_and_reaps_only_owned_group(self):
        pids, by = self.root / "pids", self.bystander()
        seen = {}

        def record(p):
            seen["owned"] = self.wait_pids(pids)
            seen["leader"] = p
            for pid in seen["owned"]:
                self.assertEqual(pgid_of(pid), p.pid)          # stub + grandchild are in make's group

        with self.assertRaises(subprocess.TimeoutExpired):
            self.pty_run(self.argv("auth-codex", self.hang_stub(pids)), dict(BASE_ENV), b"",
                         timeout=1, on_spawn=record)
        self.assertEqual(seen["leader"].returncode, -signal.SIGKILL)   # make reaped by us
        self.assert_cleaned(seen["owned"], by)

    def test_pipe_timeout_kills_and_reaps_only_owned_group(self):
        pids, by = self.root / "pids", self.bystander()
        with self.assertRaises(subprocess.TimeoutExpired):
            run_owned(self.argv("up", self.hang_stub(pids)), cwd=self.repo, env=dict(BASE_ENV), timeout=2)
        self.assert_cleaned(self.wait_pids(pids), by)


class PtyEofTest(Fixture):
    """The pty reaches EOF/EIO before the child exits: wait out the deadline, don't raise early."""

    CLOSE = "exec </dev/null >/dev/null 2>/dev/null; "

    def test_child_exits_shortly_after_closing_pty(self):
        start = time.monotonic()
        rc, text = self.pty_run(["sh", "-c", "echo bye; " + self.CLOSE + "sleep 0.5; exit 3"],
                                dict(BASE_ENV), b"", timeout=10)
        self.assertEqual(rc, 3)
        self.assertIn("bye", text)
        self.assertLess(time.monotonic() - start, 10)

    def test_child_hangs_after_closing_pty_times_out_at_deadline(self):
        seen = {}
        start = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            self.pty_run(["sh", "-c", self.CLOSE + "sleep 300; :"], dict(BASE_ENV), b"",
                         timeout=1.5, on_spawn=lambda p: seen.setdefault("p", p))
        self.assertGreaterEqual(time.monotonic() - start, 1.5)   # not raised at EIO
        self.assertEqual(seen["p"].returncode, -signal.SIGKILL)  # leader killed and reaped


if __name__ == "__main__":
    unittest.main()
