"""Offline check of scripts/doctor.sh: summary colour, exit codes and private diagnostic files.

The real doctor.sh and lib.sh are copied into a temp repo with a synthetic HOME, TMPDIR, .env
and rendered files; PATH holds only stub `docker`/`node`/`claude`/`systemctl`/`loginctl`/`pgrep`/
`curl`/`hermes` (each logs its argv), "forbidden" stubs for privileged or network tools, and
links to the few coreutils the script needs. No real docker, curl, systemd or hermes is reachable,
so nothing touches a daemon, the network, ~/.hermes or the real .env.

Checked:
  - green / warn / fail runs: [OK]/[WARN]/[FAIL] labels and the summary line are green / yellow /
    bold red on a terminal or with COLOR=1, plain on a pipe and with COLOR=0 / NO_COLOR / TERM=dumb
    on a terminal; stripped of SGR the output is the plain bytes; exit 0/0/1 in every mode;
  - diagnostics never use a fixed /tmp path: a failing compose config reports only its first
    stderr line, a failing `hermes doctor` keeps its output in a fresh 0600 file under TMPDIR
    whose absolute path is printed; a planted symlink at the old name is not followed;
  - concurrent runs get separate files; a run that cannot create its temp file fails closed
    (FAIL, exit 1) without running the check; only files the run created are removed, also on
    SIGTERM.

Every doctor.sh launch goes through `_spawn`, which first runs `preflight` on the copied sources
that are about to execute and on the launch environment, and refuses (before Popen) when a source
names a host temp path (/tmp, /var/tmp, /dev/shm, /run/user, /run/shm) anywhere — quoted or
unquoted redirects, command arguments, assignments, comments, quote/backslash-split spellings —
other than the `${TMPDIR:-/tmp}` default, or touches TMPDIR itself; or when TMPDIR is unset or
resolves outside the fixture; or HOME, cwd, PATH or the script lie outside it. So a reintroduced
fixed /tmp write is never executed by any test, whatever the test order. Children run in their own
session; on a deadline only that still-running owned group is killed, then reaped.
"""
import ast
import json
import os
import pty
import re
import select
import shutil
import signal
import stat
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
SGR = re.compile(rb"\x1b\[[0-9;]*m")
TIMEOUT = 30
GRN, YEL, RED, RST = b"\x1b[32m", b"\x1b[33m", b"\x1b[1;31m", b"\x1b[0m"
BASH = shutil.which("bash")
TOOLS = ("sed", "head", "grep", "wc", "tr", "cut", "mktemp", "rm", "cat", "dirname", "sleep", "touch", "tail")

STUBS = {
    "docker": r"""
case "$*" in
  --version) echo "Docker version 99.0.0, build stub" ;;
  ps) ;;
  "compose version") echo "Docker Compose version stub" ;;
  "compose config -q")
    if [[ "${STUB_COMPOSE_INVALID:-0}" == 1 ]]; then
      echo "yaml: line 3: mapping values are not allowed" >&2; echo "second stderr line" >&2; exit 15
    fi ;;
  "compose ps --all --format "*)
    if [[ "${STUB_MISSING_DB:-0}" == 1 && "${!#}" == honcho-db ]]; then exit 0; fi
    echo "running healthy" ;;
  "exec ollama ollama list") echo "nomic-embed-text:latest  0a109f422b47" ;;
  *) echo "FORBIDDEN docker $*" >>"$STUB_DIR/calls"; exit 99 ;;
esac
""",
    "node": 'echo v24.1.0\n',
    "claude": 'echo "9.9.9 (Claude Code)"\n',
    "systemctl": r"""
case "$*" in
  "--user show-environment") ;;
  "--user is-active claude-max-proxy.service") echo active ;;
  "--user show claude-max-proxy.service"*) printf 'CPUQuotaPerSecUSec=1s\nMemoryMax=1G\n' ;;
  "--user is-enabled claude-max-proxy.service") ;;
  "--user is-active hermes-gateway") ;;
  *) echo "FORBIDDEN systemctl $*" >>"$STUB_DIR/calls"; exit 99 ;;
esac
""",
    "loginctl": 'echo Linger=yes\n',
    "pgrep": 'exit 1\n',
    "curl": r"""
case "$*" in
  *"/health") echo '{"status":"ok"}' ;;
  *"/v1/models") echo '{"data":[{"id":"m1"},{"id":"m2"}]}' ;;
  *) echo "FORBIDDEN curl $*" >>"$STUB_DIR/calls"; exit 99 ;;
esac
""",
    "hermes": r"""
case "$*" in
  --version) echo "Hermes Agent v0.0-stub" ;;
  doctor)
    echo "doctor stdout ${STUB_TAG:-}"; echo "doctor stderr ${STUB_TAG:-}" >&2
    : >"$STUB_DIR/hermes-doctor.started.${STUB_TAG:-x}"
    sleep "${STUB_HERMES_SLEEP:-0}"
    exit "${STUB_HERMES_RC:-0}" ;;
  *) echo "FORBIDDEN hermes $*" >>"$STUB_DIR/calls"; exit 99 ;;
esac
""",
}
FORBIDDEN = ("sudo", "ssh", "nc", "wget", "ollama", "pkill", "killall", "python3", "make", "ip", "tailscale")


def strip(b):
    return SGR.sub(b"", b)


class PreflightError(AssertionError):
    pass


# Host temp locations a script under test must never name; `${TMPDIR:-/tmp}` is the one allowed
# spelling (TMPDIR is always set to a fixture directory, so its default never applies).
HOST_TMP = re.compile(r"/(?:var/)?tmp(?![A-Za-z0-9_])|/dev/shm|/run/(?:user|shm)(?![A-Za-z0-9_])")
ALLOWED_DEFAULT = "${TMPDIR:-/tmp}"
TMPDIR_WRITE = re.compile(
    r"(?:^|[^A-Za-z0-9_$])TMPDIR\s*\+?=|\b(?:unset|export|declare|local|readonly|typeset)\b[^\n;]*\bTMPDIR\b"
    r"|\$\{TMPDIR(?![}]|:-/tmp\})")


def _inside(path, root):
    try:
        Path(path).resolve().relative_to(root)
        return True
    except ValueError:
        return False


def preflight(sources, argv, env, cwd, fixture, script_root):
    """Refuse (PreflightError) a doctor.sh launch that could reach a host temp path.

    `sources` are the copied files that will actually run (read from disk now, not the repo).
    Pure inspection: nothing is executed, created or deleted.
    """
    fixture = Path(fixture).resolve()
    problems = []
    for src in sources:
        text = Path(src).read_text(errors="replace")
        for variant in (text, re.sub(r"[\"'\\]", "", text)):
            rest = variant.replace(ALLOWED_DEFAULT, "")
            for m in HOST_TMP.finditer(rest):
                line = rest[:m.start()].count("\n") + 1
                problems.append(f"{src}: host temp path {m.group(0)!r} near line {line}")
            for m in TMPDIR_WRITE.finditer(rest):
                problems.append(f"{src}: TMPDIR changed/defaulted unsafely: {m.group(0).strip()!r}")
    tmpdir = env.get("TMPDIR")
    if not tmpdir:
        problems.append("TMPDIR unset or empty (mktemp would fall back to /tmp)")
    else:
        for base in (Path(script_root), Path(cwd)):
            if not _inside(base / tmpdir, fixture):
                problems.append(f"TMPDIR {tmpdir!r} resolves outside the fixture from {base}")
    for key in ("HOME", "STUB_DIR"):
        if not env.get(key) or not _inside(env[key], fixture):
            problems.append(f"{key} {env.get(key)!r} outside the fixture")
    for d in env.get("PATH", "").split(":"):
        if not d or not _inside(d, fixture):
            problems.append(f"PATH entry {d!r} outside the fixture")
    if not _inside(cwd, fixture):
        problems.append(f"cwd {cwd} outside the fixture")
    if any(k in env for k in ("TMP", "TEMP", "BASH_ENV", "ENV")):
        problems.append("TMP/TEMP/BASH_ENV/ENV must not be passed")
    if len(argv) != 2 or argv[0] != BASH or not _inside(argv[1], fixture) \
            or Path(argv[1]).resolve() not in {Path(s).resolve() for s in sources}:
        problems.append(f"argv {argv!r} is not bash + a checked fixture script")
    if problems:
        raise PreflightError("refusing to run doctor.sh:\n  " + "\n  ".join(dict.fromkeys(problems)))


class DoctorFixture(unittest.TestCase):
    """Synthetic repo/HOME/TMPDIR/PATH; helpers only, no tests."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="doctor-colour.")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        root = self.root = self.tmp / "repo"
        (root / "scripts").mkdir(parents=True)
        for f in ("doctor.sh", "lib.sh"):
            shutil.copy2(REPO / "scripts" / f, root / "scripts" / f)
        self.home = self.tmp / "home"
        hh = self.home / ".hermes"
        hh.mkdir(parents=True)
        (hh / "config.yaml").write_text("base_url: http://127.0.0.1:8317/v1\ndelegate: http://127.0.0.1:3456/v1\n")
        (hh / "honcho.json").write_text("{}\n")
        self.watch = self.home / ".config/agent-ops-kit/watch/state.json"
        self.watch.parent.mkdir(parents=True)
        self.watch.write_text(json.dumps({"look": int(time.time()) - 15 * 60, "cut": 0}))
        (self.tmp / "repos").mkdir()
        (root / ".env").write_text(
            "CLIPROXY_API_KEY=synthetic-key\nHONCHO_DB_PASSWORD=synthetic\nDISCORD_BOT_TOKEN=synthetic\n"
            f"DISCORD_ALLOWED_USERS=1\nREPOS_DIR={self.tmp / 'repos'}\nCLAUDE_CODE_OAUTH_TOKEN=synthetic\n"
            f"CLAUDE_MAX_PROXY_API_KEY=synthetic\nHERMES_HOME={hh}\n")
        (root / "data/cliproxyapi").mkdir(parents=True)
        (root / "data/cliproxyapi/config.yaml").write_text("x: 1\n")
        (root / "data/claude-max-proxy").mkdir(parents=True)
        (root / "data/claude-max-proxy/proxy.env").write_text("X=1\n")
        px = root / "vendor/claude-max-api-proxy"
        (px / "dist/server").mkdir(parents=True)
        (px / "dist/server/standalone.js").write_text("\n")
        (px / "UPSTREAM").write_text("commit=0123456789abcdef\n")
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        for name, body in STUBS.items():
            self._stub(name, f'echo "{name} $*" >>"$STUB_DIR/calls"\n{body}')
        for name in FORBIDDEN:
            self._stub(name, f'echo "FORBIDDEN {name} $*" >>"$STUB_DIR/calls"\nexit 99\n')
        for t in TOOLS:
            real = shutil.which(t)
            self.assertIsNotNone(real, t)
            os.symlink(real, self.bin / t)
        self.stub_dir = self.tmp / "stub"
        self.stub_dir.mkdir()
        self.tmpdir = self.tmp / "t"
        self.tmpdir.mkdir()

    def _stub(self, name, body):
        p = self.bin / name
        p.write_text(f"#!{BASH}\n{body}")
        p.chmod(0o755)

    def env(self, **kw):
        e = {"PATH": str(self.bin), "HOME": str(self.home), "USER": "tester", "LANG": "C",
             "TMPDIR": str(self.tmpdir), "TERM": "xterm", "STUB_DIR": str(self.stub_dir),
             "DOCKER_HOST": "unix:///nonexistent/docker.sock"}
        e.update(kw)
        return {k: v for k, v in e.items() if v is not None}

    def argv(self):
        return [BASH, str(self.root / "scripts" / "doctor.sh")]

    def sources(self):
        return sorted(str(p) for p in (self.root / "scripts").iterdir() if p.is_file())

    def preflight(self, env, argv=None, cwd=None):
        preflight(self.sources(), argv or self.argv(), env, cwd or self.tmp, self.tmp, self.root)

    def _spawn(self, env, **popen_kw):
        """The only way a test starts doctor.sh: preflight first, then Popen in a new session."""
        self.preflight(env)
        p = subprocess.Popen(self.argv(), cwd=self.tmp, env=env, start_new_session=True, **popen_kw)
        self.addCleanup(self._reap, p)
        return p

    @staticmethod
    def _reap(p):
        # Signal only our own still-running child's group: while the leader is unreaped its pid
        # (= pgid, new session) cannot belong to anyone else.
        if p.poll() is None:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            p.wait(timeout=TIMEOUT)
        for f in (p.stdout, p.stderr):
            if f:
                f.close()

    def pipe(self, **kw):
        p = self._spawn(self.env(**kw), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            out, err = p.communicate(timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            self._reap(p)
            raise
        return p.returncode, out, err

    def tty(self, **kw):
        master, slave = pty.openpty()
        try:
            try:
                p = self._spawn(self.env(**kw), stdout=slave, stderr=slave, stdin=subprocess.DEVNULL)
            finally:
                os.close(slave)
            chunks = []
            deadline = time.monotonic() + TIMEOUT
            while True:
                left = deadline - time.monotonic()
                if left <= 0:
                    self._reap(p)
                    self.fail(f"doctor.sh on a tty did not finish within {TIMEOUT}s")
                ready, _, _ = select.select([master], [], [], min(left, 1.0))
                if not ready:
                    continue
                try:
                    data = os.read(master, 65536)
                except OSError:
                    break
                if not data:
                    break
                chunks.append(data)
            try:
                p.wait(timeout=max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                self._reap(p)
                raise
            return p.returncode, b"".join(chunks).replace(b"\r\n", b"\n")
        finally:
            os.close(master)

    def calls(self):
        f = self.stub_dir / "calls"
        return f.read_text() if f.exists() else ""

    def leftovers(self):
        return sorted(p.name for p in self.tmpdir.iterdir())

    def assert_safe(self):
        self.assertNotIn("FORBIDDEN", self.calls())

    def check_modes(self, rc_want, summary, sgr, label, label_sgr, **kw):
        """Every colour mode: same exit, plain bytes = stripped coloured bytes, colour where due."""
        rc, plain, err = self.pipe(**kw)
        self.assertEqual(rc, rc_want, plain.decode())
        self.assertEqual(err, b"")
        self.assertNotIn(b"\x1b", plain)
        self.assertTrue(plain.endswith(b"\n" + summary + b"\n"), plain.decode())
        self.assertIn(label, plain)
        norm = (lambda b: re.sub(rb"hermes-doctor\.out\.[A-Za-z0-9]+", b"hermes-doctor.out.N", b))
        rc, forced, _ = self.pipe(COLOR="1", **kw)
        self.assertEqual(rc, rc_want)
        self.assertIn(sgr + summary + RST, forced)
        self.assertIn(label_sgr + label + RST, forced)
        self.assertEqual(norm(strip(forced)), norm(plain))
        rc, out = self.tty(**kw)
        self.assertEqual(rc, rc_want)
        self.assertIn(sgr + summary + RST, out)
        self.assertIn(label_sgr + label + RST, out)
        self.assertEqual(norm(strip(out)), norm(plain))
        for off in ({"COLOR": "0"}, {"NO_COLOR": "1"}, {"TERM": "dumb"}):
            with self.subTest(off=off):
                rc, out = self.tty(**off, **kw)
                self.assertEqual(rc, rc_want)
                self.assertNotIn(b"\x1b", out)
                self.assertEqual(norm(out), norm(plain))
        self.assert_safe()
        return plain


class DoctorSummaryTest(DoctorFixture):
    def test_no_fixed_tmp_redirect_in_source(self):
        src = (REPO / "scripts" / "doctor.sh").read_text()
        self.assertIsNone(re.search(r"[<>]\s*/tmp/", src))
        self.assertNotIn("/tmp/doctor-compose.err", src)
        self.assertNotIn("/tmp/hermes-doctor.out", src)

    def test_green_summary_and_no_leftovers(self):
        plain = self.check_modes(0, b"0 failure(s), 0 warning(s)", GRN, b"[OK]", GRN)
        self.assertIn(b"[OK]   docker-compose.yml valid", plain)
        self.assertIn(b"[OK]   hermes doctor clean", plain)
        self.assertNotIn(b"[FAIL]", plain)
        self.assertNotIn(b"[WARN]", plain)
        self.assertEqual(self.leftovers(), [])
        self.assertIn("docker compose config -q", self.calls())
        self.assertIn("hermes doctor", self.calls())

    def test_a_missing_or_late_watch_is_a_warning(self):
        late = int(time.time()) - 21 * 60
        for text, label in ((json.dumps({"look": late}), b"[WARN] kit watch last looked at "),
                            (json.dumps({"look": 0}), b"[WARN] kit watch not set up"), (None, b"[WARN] kit watch not set up")):
            with self.subTest(text):
                self.watch.write_text(text) if text else self.watch.unlink()
                rc, out, err = self.pipe()
                self.assertEqual((rc, err), (0, b""))
                self.assertIn(label, out)
                self.assertTrue(out.endswith(b"\n0 failure(s), 1 warning(s)\n"), out.decode())
        self.assert_safe()

    def test_missing_compose_service(self):
        plain = self.check_modes(1, b"1 failure(s), 0 warning(s)", RED, b"[FAIL]", RED,
                                 STUB_MISSING_DB="1")
        self.assertIn(b"[FAIL] honcho-db: not created (make up)", plain)

    def test_warn_keeps_private_hermes_output_and_prints_path(self):
        plain = self.check_modes(0, b"0 failure(s), 1 warning(s)", YEL, b"[WARN]", YEL,
                                 STUB_HERMES_RC="3", STUB_TAG="w")
        m = re.search(rb"\[WARN\] hermes doctor reported issues: see (\S+)\n", plain)
        self.assertIsNotNone(m, plain.decode())
        kept = Path(m.group(1).decode())
        self.assertTrue(kept.is_absolute())
        self.assertEqual(kept.parent, self.tmpdir)
        self.assertEqual(stat.S_IMODE(kept.stat().st_mode), 0o600)
        self.assertEqual(kept.read_text(), "doctor stdout w\ndoctor stderr w\n")
        # One kept file per warning run (pipe, COLOR=1, tty, three colour-off ttys); nothing else.
        left = self.leftovers()
        self.assertEqual(len(left), 6, left)
        self.assertTrue(all(n.startswith("hermes-doctor.out.") for n in left), left)

    def test_fail_reports_first_compose_stderr_line_only(self):
        plain = self.check_modes(1, b"1 failure(s), 0 warning(s)", RED, b"[FAIL]", RED,
                                 STUB_COMPOSE_INVALID="1")
        self.assertIn(b"[FAIL] docker-compose.yml invalid: yaml: line 3: mapping values are not allowed\n", plain)
        self.assertNotIn(b"second stderr line", plain)
        self.assertEqual(self.leftovers(), [])

    def test_fail_and_warn_summary_is_red(self):
        rc, out = self.tty(STUB_COMPOSE_INVALID="1", STUB_HERMES_RC="1")
        self.assertEqual(rc, 1)
        self.assertIn(RED + b"1 failure(s), 1 warning(s)" + RST, out)
        self.assert_safe()

    def test_planted_symlinks_are_not_followed(self):
        victim = self.tmp / "victim"
        victim.write_text("keep\n")
        for name in ("doctor-compose.err", "hermes-doctor.out"):
            os.symlink(victim, self.tmpdir / name)
        rc, out, _ = self.pipe(STUB_COMPOSE_INVALID="1", STUB_HERMES_RC="1")
        self.assertEqual(rc, 1)
        self.assertEqual(victim.read_text(), "keep\n")
        for name in ("doctor-compose.err", "hermes-doctor.out"):
            self.assertTrue((self.tmpdir / name).is_symlink())
        self.assertIn(b"invalid: yaml: line 3", out)

    def test_relative_tmpdir_prints_absolute_path(self):
        (self.root / "reltmp").mkdir()
        rc, out, _ = self.pipe(TMPDIR="reltmp", STUB_HERMES_RC="1")
        self.assertEqual(rc, 0)
        m = re.search(rb"see (\S+)\n", out)
        kept = Path(m.group(1).decode())
        self.assertEqual(kept.parent, self.root / "reltmp")
        self.assertTrue(kept.is_file())

    def test_concurrent_runs_use_separate_files(self):
        procs = []
        for tag in ("a", "b", "c"):
            procs.append((tag, self._spawn(
                self.env(STUB_HERMES_RC="1", STUB_TAG=tag, STUB_HERMES_SLEEP="0.3", STUB_COMPOSE_INVALID="1"),
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)))
        paths = {}
        for tag, p in procs:
            out, _ = p.communicate(timeout=TIMEOUT)
            self.assertEqual(p.returncode, 1)
            self.assertIn(b"invalid: yaml: line 3", out)
            paths[tag] = Path(re.search(rb"see (\S+)\n", out).group(1).decode())
        self.assertEqual(len(set(paths.values())), 3)
        for tag, path in paths.items():
            self.assertEqual(path.read_text(), f"doctor stdout {tag}\ndoctor stderr {tag}\n")
        self.assertEqual(len(self.leftovers()), 3)
        self.assert_safe()

    def _assert_fails_closed(self, **kw):
        before = self.leftovers()
        rc, out, err = self.pipe(**kw)
        self.assertEqual(rc, 1, out.decode())
        self.assertIn(b"[FAIL] docker-compose.yml not checked: cannot create a private temp file in ", out)
        self.assertIn(b"[FAIL] hermes doctor not run: cannot create a private temp file in ", out)
        self.assertTrue(out.endswith(b"\n2 failure(s), 0 warning(s)\n"), out.decode())
        self.assertNotIn("compose config", self.calls())
        self.assertNotIn("hermes doctor", self.calls())
        self.assertEqual(self.leftovers(), before)
        self.assert_safe()

    def test_missing_tmpdir_fails_closed(self):
        self._assert_fails_closed(TMPDIR=str(self.tmp / "does-not-exist"))
        self.assertFalse((self.tmp / "does-not-exist").exists())

    def test_mktemp_error_fails_closed(self):
        os.unlink(self.bin / "mktemp")
        self._stub("mktemp", 'echo "mktemp: stub failure" >&2\nexit 1\n')
        self._assert_fails_closed()

    def test_mktemp_empty_output_fails_closed(self):
        os.unlink(self.bin / "mktemp")
        self._stub("mktemp", 'exit 0\n')
        self._assert_fails_closed()

    @unittest.skipIf(os.geteuid() == 0, "root can write to a 0500 directory")
    def test_unwritable_tmpdir_fails_closed(self):
        self.tmpdir.chmod(0o500)
        self.addCleanup(self.tmpdir.chmod, 0o700)
        self._assert_fails_closed()

    def test_sigterm_removes_own_temp_file(self):
        keep = self.tmpdir / "hermes-doctor.out.unrelated"
        keep.write_text("not ours\n")
        p = self._spawn(self.env(STUB_HERMES_SLEEP="1", STUB_TAG="s"),
                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        started = self.stub_dir / "hermes-doctor.started.s"
        deadline = time.monotonic() + TIMEOUT
        while not started.exists():
            self.assertIsNone(p.poll(), "doctor exited before hermes doctor started")
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.02)
        ours = [n for n in self.leftovers() if n != keep.name]
        self.assertEqual(len(ours), 1, ours)
        p.send_signal(signal.SIGTERM)  # our own child, never another process
        p.communicate(timeout=TIMEOUT)
        self.assertEqual(p.returncode, 143)
        self.assertEqual(self.leftovers(), [keep.name])
        self.assertEqual(keep.read_text(), "not ours\n")


class PreflightGuardTest(DoctorFixture):
    """Adversarial sources/envs: the preflight must refuse them and Popen must never be called.

    These only write mutated copies inside the fixture and inspect them; nothing is executed.
    """
    BAD_SOURCES = {
        "redirect": 'echo x >/tmp/doctor-compose.err\n',
        "dq_redirect": 'echo x >"/tmp/doctor-compose.err"\n',
        "sq_redirect": "echo x 2>'/tmp/hermes-doctor.out'\n",
        "append_fd": 'hermes doctor &>>/tmp/x\n',
        "input": 'head -n1 </tmp/doctor-compose.err\n',
        "arg": 'cp -- "$f" /tmp/doctor-out\n',
        "tee_arg": 'hermes doctor | tee /tmp/hermes-doctor.out\n',
        "assign": 'cerr=/tmp/doctor-compose.err\n',
        "assign_dq": 'hout="/tmp/hermes-doctor.out"\n',
        "split_quotes": 'f="/t""mp/x"; echo >"$f"\n',
        "backslash": 'echo x >/t\\mp/x\n',
        "dir_only": 'cd /tmp && echo x >y\n',
        "var_tmp": 'echo x >/var/tmp/x\n',
        "dev_shm": 'echo x >/dev/shm/x\n',
        "run_user": 'echo x >/run/user/1000/x\n',
        "mktemp_tmpdir_flag": 'f=$(mktemp -p /tmp)\n',
        "unset_tmpdir": 'unset TMPDIR\n',
        "assign_tmpdir": 'TMPDIR=/srv; export TMPDIR\n',
        "other_default": 'f="${TMPDIR:-/var/tmp}/x"\n',
        "assign_default": ': "${TMPDIR:=/tmp}"\n',
    }

    def _assert_refused(self, env=None, **call):
        sentinel = mock.Mock(side_effect=AssertionError("Popen must not be called"))
        with mock.patch.object(subprocess, "Popen", sentinel), mock.patch.object(pty, "openpty") as op:
            op.return_value = os.pipe()
            for name, fn in (("pipe", self.pipe), ("tty", self.tty)):
                with self.subTest(via=name), self.assertRaises(PreflightError):
                    fn(**(env or {}))
        self.assertEqual(sentinel.call_count, 0)
        self.assertEqual(self.calls(), "")

    def test_spawn_is_the_only_launch_path(self):
        """Parsed, not grepped: the one process launch in this file is the Popen inside _spawn,
        and _spawn calls preflight before it."""
        tree = ast.parse(Path(__file__).read_text())
        launch = {"subprocess": {"Popen", "run", "call", "check_call", "check_output", "getoutput",
                                 "getstatusoutput"},
                  "os": {"system", "popen", "execv", "execve", "execvp", "execvpe", "execl", "execle",
                         "execlp", "execlpe", "spawnv", "spawnve", "spawnvp", "spawnvpe", "spawnl",
                         "spawnle", "spawnlp", "spawnlpe", "posix_spawn", "posix_spawnp", "fork",
                         "forkpty"},
                  "pty": {"spawn", "fork"}}
        where = []
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(fn):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                        and isinstance(node.func.value, ast.Name) \
                        and node.func.attr in launch.get(node.func.value.id, ()):
                    where.append((fn.name, f"{node.func.value.id}.{node.func.attr}", node.lineno))
        self.assertEqual([(f, c) for f, c, _ in where], [("_spawn", "subprocess.Popen")], where)
        spawn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_spawn")
        pre = [n.lineno for n in ast.walk(spawn) if isinstance(n, ast.Call)
               and isinstance(n.func, ast.Attribute) and n.func.attr == "preflight"]
        self.assertTrue(pre and min(pre) < where[0][2], (pre, where))

    def test_preflight_accepts_shipped_sources(self):
        self.preflight(self.env())
        self.preflight(self.env(TMPDIR=str(self.tmp / "does-not-exist")))
        self.preflight(self.env(TMPDIR="reltmp"))

    def test_preflight_refuses_unsafe_sources_without_running(self):
        for target in ("doctor.sh", "lib.sh"):
            path = self.root / "scripts" / target
            orig = path.read_text()
            for name, line in self.BAD_SOURCES.items():
                with self.subTest(file=target, case=name):
                    path.write_text(orig + line)
                    with self.assertRaises(PreflightError) as cm:
                        self.preflight(self.env())
                    self.assertIn(target, str(cm.exception))
                    self._assert_refused()
            path.write_text(orig)

    def test_preflight_refuses_extra_sourced_file(self):
        (self.root / "scripts" / "extra.sh").write_text('echo x >/tmp/x\n')
        self._assert_refused()

    def test_preflight_refuses_unsafe_env_without_running(self):
        cases = {
            "tmpdir_unset": {"TMPDIR": None},
            "tmpdir_empty": {"TMPDIR": ""},
            "tmpdir_host": {"TMPDIR": "/tmp"},
            "tmpdir_escape": {"TMPDIR": str(self.tmp / "..")},
            "tmpdir_rel_escape": {"TMPDIR": "../../.."},
            "home_host": {"HOME": "/home"},
            "path_host": {"PATH": f"{self.bin}:/usr/bin"},
            "tmp_var": {"TMP": "/tmp"},
            "bash_env": {"BASH_ENV": str(self.tmp / "x")},
        }
        for name, kw in cases.items():
            with self.subTest(case=name):
                with self.assertRaises(PreflightError):
                    self.preflight(self.env(**kw))
                self._assert_refused(env=kw)

    def test_preflight_refuses_symlinked_tmpdir_escape(self):
        os.symlink("/", self.tmp / "out")
        with self.assertRaises(PreflightError):
            self.preflight(self.env(TMPDIR=str(self.tmp / "out" / "tmp")))
        self._assert_refused(env={"TMPDIR": str(self.tmp / "out" / "tmp")})

    def test_preflight_refuses_script_outside_fixture(self):
        with self.assertRaises(PreflightError):
            self.preflight(self.env(), argv=[BASH, str(REPO / "scripts" / "doctor.sh")])
        with self.assertRaises(PreflightError):
            self.preflight(self.env(), cwd=Path("/"))


if __name__ == "__main__":
    unittest.main()
