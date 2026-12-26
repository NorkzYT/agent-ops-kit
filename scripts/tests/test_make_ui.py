"""Readable, colored Makefile output: make-ui.py status lines, lib.sh, doctor.sh, log targets.

Offline. Log targets run against a stub compose binary and temp HERMES_HOME
log files; nothing touches Docker, systemd, ~/.hermes or .env. Color is checked
on a pseudo-terminal and with COLOR / NO_COLOR / TERM=dumb; captured output must
stay byte-identical to what the producer wrote, and the producer's exit status
must still be the target's. router-logs / specialist-logs records are coloured on a
terminal (or COLOR=1) by scripts/router-log-colour.py; stripping the codes gives the
selected lines, and off a terminal they are the selected lines exactly.
"""
import importlib.util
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
import tty
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
UI = REPO / "scripts" / "make-ui.py"
ANSI = re.compile(r"\x1b\[[0-9;]*m")
ANSI_B = re.compile(rb"\x1b\[[0-9;]*m")
BASE_ENV = {k: v for k, v in os.environ.items()
            if k not in ("COLOR", "NO_COLOR", "MAKEFLAGS", "MFLAGS", "LINES", "HERMES_HOME")}
BASE_ENV["TERM"] = "xterm"

spec = importlib.util.spec_from_file_location("make_ui", UI)
make_ui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(make_ui)

# Realistic producer output: docker compose colours its service prefixes itself
# on a terminal, Python loggers do not, and logs may carry non-UTF-8 bytes and
# end mid-line (a progress dot, a prompt).
COMPOSE_FIXTURE = (b"\x1b[36mcliproxyapi-1  | \x1b[0m2026-12-06T10:00:01Z [info] listening on :8317\n"
                   b"\x1b[33mhoncho-api-1   | \x1b[0mINFO:     Uvicorn running on http://0.0.0.0:8000\n"
                   b"\x1b[36mcliproxyapi-1  | \x1b[0m2026-12-06T10:00:02Z [warn] upstream 429 \xff\xfe\n"
                   b"\x1b[35mollama-1       | \x1b[0mpulling manifest ...")
GATEWAY_FIXTURE = (b"2026-12-06 10:00:00,001 INFO gateway.discord: connected as hermes#0001\n"
                   b"2026-12-06 10:00:02,003 WARNING model_router: degraded tier=fast\n")
# Native log targets: the recipe is the third-party producer itself (docker compose, journalctl), never piped.
NATIVE_LOG_TARGETS = ("logs", "cliproxyapi-logs", "cliproxyapi-logs-follow", "claude-proxy-logs")
# Script-backed log targets: Make runs only the producer script. Any display stage (router-log-colour.py) is
# chosen inside the script from its own stdout; with colour off the plain selection (router-logs.sh) or an
# exec'd tail (hermes-logs.sh) reaches stdout. Runtime coverage: MakeRouterLogsTest, RouterLogColourTest
# and test_hermes_logs.py.
SCRIPT_LOG_TARGETS = {
    "hermes-logs": "bash scripts/hermes-logs.sh",
    "router-logs": "bash scripts/router-logs.sh snapshot",
    "router-logs-follow": "bash scripts/router-logs.sh follow",
    "specialist-logs": "bash scripts/router-logs.sh snapshot specialists",
    "specialist-logs-follow": "bash scripts/router-logs.sh follow specialists",
}


def run_on_tty(argv, env, cwd=REPO, timeout=30):
    """Run argv with stdout and stderr on a pseudo-terminal; return (rc, text)."""
    master, slave = pty.openpty()
    try:
        p = subprocess.Popen(argv, cwd=cwd, env=env, stdout=slave, stderr=slave, stdin=subprocess.DEVNULL)
        os.close(slave)
        chunks = []
        while True:
            try:
                data = os.read(master, 65536)
            except OSError:
                break
            if not data:
                break
            chunks.append(data)
        p.wait(timeout=timeout)
        return p.returncode, b"".join(chunks).decode("utf-8", "replace").replace("\r\n", "\n")
    finally:
        os.close(master)


def run_stderr_on_tty(argv, env, cwd=REPO, timeout=30):
    """stdout is a pipe, stderr a pseudo-terminal: return (rc, stdout bytes, stderr text)."""
    master, slave = pty.openpty()
    try:
        p = subprocess.Popen(argv, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=slave,
                             stdin=subprocess.DEVNULL)
        os.close(slave)
        out = p.stdout.read()
        p.stdout.close()
        p.wait(timeout=timeout)
        chunks = []
        while select.select([master], [], [], 0.2)[0]:
            try:
                data = os.read(master, 65536)
            except OSError:
                break
            if not data:
                break
            chunks.append(data)
        return p.returncode, out, b"".join(chunks).decode("utf-8", "replace").replace("\r\n", "\n")
    finally:
        os.close(master)


class ColorRuleTest(unittest.TestCase):
    class Tty:
        def __init__(self, tty):
            self.tty = tty

        def isatty(self):
            return self.tty

    def test_matrix(self):
        tty, pipe = self.Tty(True), self.Tty(False)
        cases = [({}, tty, True), ({}, pipe, False), ({"COLOR": "1"}, pipe, True),
                 ({"COLOR": "0"}, tty, False), ({"NO_COLOR": "1"}, tty, False),
                 ({"NO_COLOR": "0"}, tty, False), ({"NO_COLOR": ""}, tty, True), ({"TERM": "dumb"}, tty, False),
                 ({"NO_COLOR": " "}, tty, False), ({"NO_COLOR": "\t"}, tty, False),
                 ({"COLOR": "1", "NO_COLOR": "1"}, pipe, True)]
        for env, stream, want in cases:
            with self.subTest(env=env, tty=stream.tty):
                self.assertIs(make_ui.want_color(stream, env), want)


class StatusLineTest(unittest.TestCase):
    def test_plain_labels(self):
        self.assertEqual(make_ui.status_line("ok", "done", False), "[OK] done\n")
        self.assertEqual(make_ui.status_line("fail", "nope", False), "[FAIL] nope\n")
        self.assertEqual(make_ui.status_line("step", "Pulling", False), "==> Pulling\n")

    def test_colored_strips_to_plain(self):
        for kind in make_ui.STATUS:
            colored = make_ui.status_line(kind, "some text", True)
            self.assertIn("\x1b[", colored)
            self.assertEqual(ANSI.sub("", colored), make_ui.status_line(kind, "some text", False))

    def test_status_goes_to_stderr_only(self):
        r = subprocess.run([sys.executable, str(UI), "fail", "bad", "thing"], capture_output=True,
                           env=BASE_ENV, timeout=10)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, b"", b"[FAIL] bad thing\n"))

    def test_unknown_command_is_a_usage_error(self):
        r = subprocess.run([sys.executable, str(UI), "shout", "x"], capture_output=True, env=BASE_ENV, timeout=10)
        self.assertEqual(r.returncode, 2)


@unittest.skipUnless(shutil.which("make"), "make not installed")
class MakeLogTargetTest(unittest.TestCase):
    """Log targets hand the terminal to the producer: no filter, native colour, exact bytes."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.stub = self.tmp / "compose"
        self.args = self.tmp / "args"
        self.fixture = self.tmp / "fixture"
        self.fixture.write_bytes(COMPOSE_FIXTURE)

    def write_stub(self, body, path=None):
        path = path or self.stub
        path.write_text(f"#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" > {self.args}\n" + body)
        path.chmod(0o755)

    def make(self, *args, **env):
        return subprocess.run(["make", "--no-print-directory", *args], cwd=REPO, capture_output=True,
                              env=dict(BASE_ENV, **env), timeout=60)

    def dry_run(self, target):
        return subprocess.run(["make", "-n", "--no-print-directory", target, "S=svc"], cwd=REPO, env=BASE_ENV,
                              capture_output=True, text=True, timeout=30).stdout

    def test_native_log_targets_do_not_pipe_their_producer(self):
        for t in NATIVE_LOG_TARGETS:
            with self.subTest(target=t):
                out = self.dry_run(t)
                self.assertNotIn("make-ui.py logs", out)
                self.assertNotRegex(out, r"(?<!\|)\|(?!\|)")    # no pipe; `||` fallbacks are fine

    def test_script_log_targets_run_only_their_producer_script(self):
        for t, recipe in SCRIPT_LOG_TARGETS.items():
            with self.subTest(target=t):
                self.assertEqual(self.dry_run(t), recipe + "\n")

    def test_captured_bytes_are_the_producers(self):
        self.write_stub(f"cat {self.fixture}\n")
        for target in ("cliproxyapi-logs", "cliproxyapi-logs-follow", "logs"):
            with self.subTest(target=target):
                r = self.make(target, f"COMPOSE={self.stub}")
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, COMPOSE_FIXTURE, b""))

    def test_producer_colour_reaches_the_terminal_untouched(self):
        self.write_stub(f"cat {self.fixture}\n")
        rc, out = run_on_tty(["make", "--no-print-directory", "cliproxyapi-logs", f"COMPOSE={self.stub}"], BASE_ENV)
        self.assertEqual(rc, 0)
        self.assertIn("\x1b[36mcliproxyapi-1  | \x1b[0m2026-12-06T10:00:01Z [info]", out)
        self.assertTrue(out.endswith("pulling manifest ..."), repr(out[-40:]))
        self.assertEqual(self.args.read_text(), "logs --tail=200 cliproxyapi\n")

    def test_colour_off_passes_the_producers_native_switch(self):
        self.write_stub("echo ok\n")
        cases = [({}, (), False), ({"NO_COLOR": "1"}, (), True), ({"NO_COLOR": "0"}, (), True),
                 ({"TERM": "dumb"}, (), True), ({"COLOR": "0"}, (), True), ({}, ("COLOR=0",), True),
                 ({"NO_COLOR": "1", "COLOR": "1"}, (), False), ({"NO_COLOR": ""}, (), False),
                 ({"NO_COLOR": " "}, (), True), ({"NO_COLOR": "\t"}, (), True), ({"NO_COLOR": "  \t "}, (), True),
                 ({"NO_COLOR": " ", "COLOR": "1"}, (), False)]
        for env, args, off in cases:
            with self.subTest(env=env, args=args):
                r = self.make("cliproxyapi-logs-follow", f"COMPOSE={self.stub}", *args, **env)
                self.assertEqual(r.returncode, 0, r.stderr)
                want = "logs --no-color -f --tail=200 cliproxyapi\n" if off else "logs -f --tail=200 cliproxyapi\n"
                self.assertEqual(self.args.read_text(), want)

    def test_journalctl_gets_systemd_colors_only_when_colour_is_off(self):
        bindir = self.tmp / "bin"
        bindir.mkdir()
        self.write_stub('echo "SYSTEMD_COLORS=${SYSTEMD_COLORS-unset}"\n', bindir / "journalctl")
        path = f"{bindir}:{BASE_ENV['PATH']}"
        r = self.make("claude-proxy-logs", PATH=path)
        self.assertEqual((r.returncode, r.stdout), (0, b"SYSTEMD_COLORS=unset\n"))
        self.assertEqual(self.args.read_text(), "--user -u claude-max-proxy.service -u claude-hermes-bridge.service -n 200 -f\n")
        for value in ("0", " ", "\t"):
            with self.subTest(NO_COLOR=value):
                r = self.make("claude-proxy-logs", PATH=path, NO_COLOR=value)
                self.assertEqual((r.returncode, r.stdout), (0, b"SYSTEMD_COLORS=0\n"))

    def test_partial_line_streams_before_the_producer_exits(self):
        self.write_stub("printf 'svc  | pulling manifest ...'; sleep 20; echo never\n")
        p = subprocess.Popen(["make", "--no-print-directory", "cliproxyapi-logs-follow", f"COMPOSE={self.stub}"],
                             cwd=REPO, env=BASE_ENV, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        try:
            ready, _, _ = select.select([p.stdout], [], [], 10)
            self.assertTrue(ready, "partial line held back while the producer is still running")
            self.assertEqual(os.read(p.stdout.fileno(), 4096), b"svc  | pulling manifest ...")
            self.assertIsNone(p.poll())
        finally:
            os.killpg(p.pid, signal.SIGTERM)
            p.wait(timeout=10)
            p.stdout.close()

    def test_tail_follow_streams_appended_partial_lines(self):
        logs = self.tmp / "logs"
        logs.mkdir()
        log = logs / "gateway.log"
        log.write_bytes(GATEWAY_FIXTURE)
        p = subprocess.Popen(["make", "--no-print-directory", "hermes-logs"], cwd=REPO, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, env=dict(BASE_ENV, HERMES_HOME=str(self.tmp)),
                             start_new_session=True)
        try:
            got = b""
            deadline = time.monotonic() + 10
            while len(got) < len(GATEWAY_FIXTURE) and time.monotonic() < deadline:
                if select.select([p.stdout], [], [], 1)[0]:
                    got += os.read(p.stdout.fileno(), 4096)
            self.assertEqual(got, GATEWAY_FIXTURE)
            with log.open("ab") as f:
                f.write(b"2026-12-06 10:00:05,000 INFO reconnecting")
            self.assertTrue(select.select([p.stdout], [], [], 10)[0], "appended partial line not streamed")
            self.assertEqual(os.read(p.stdout.fileno(), 4096), b"2026-12-06 10:00:05,000 INFO reconnecting")
        finally:
            os.killpg(p.pid, signal.SIGTERM)
            p.wait(timeout=10)
            p.stdout.close()

    def test_producer_failure_fails_the_target_after_its_output(self):
        self.write_stub(f"cat {self.fixture}; echo 'Cannot connect to the Docker daemon' >&2; exit 3\n")
        for env in ({}, {"COLOR": "1"}, {"NO_COLOR": "1"}):
            with self.subTest(env=env):
                r = self.make("cliproxyapi-logs", f"COMPOSE={self.stub}", **env)
                self.assertNotEqual(r.returncode, 0)
                self.assertEqual(r.stdout, COMPOSE_FIXTURE)
                self.assertIn(b"Cannot connect to the Docker daemon", r.stderr)
                self.assertIn(b"Error 3", r.stderr)

    def test_ctrl_c_reaches_the_producer_and_stops_make(self):
        marker = self.tmp / "interrupted"
        self.write_stub(f"trap 'echo got-int > {marker}; exit 130' INT\necho 'svc  | ready'\n"
                        "while :; do sleep 0.1; done\n")
        p = subprocess.Popen(["make", "--no-print-directory", "cliproxyapi-logs-follow", f"COMPOSE={self.stub}"],
                             cwd=REPO, env=BASE_ENV, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             start_new_session=True)
        try:
            self.assertTrue(select.select([p.stdout], [], [], 10)[0])
            self.assertEqual(os.read(p.stdout.fileno(), 4096), b"svc  | ready\n")
            os.killpg(p.pid, signal.SIGINT)    # what the terminal does on Ctrl-C
            p.wait(timeout=10)
        finally:
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait(timeout=10)
            p.stdout.close()
            p.stderr.close()
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(marker.read_text(), "got-int\n")

    def test_missing_gateway_log_fails_hermes_logs(self):
        r = self.make("hermes-logs", HERMES_HOME=str(self.tmp / "absent"))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(b"gateway.log", r.stderr)


@unittest.skipUnless(shutil.which("make"), "make not installed")
class MakeStatusLineTest(unittest.TestCase):
    """Status lines are stderr diagnostics, coloured by whether stderr itself is a terminal."""

    def test_invalid_lines_is_a_fail_line_on_stderr_only(self):
        r = subprocess.run(["make", "--no-print-directory", "cliproxyapi-logs", "COMPOSE=false", "LINES=abc"],
                           cwd=REPO, capture_output=True, env=BASE_ENV, timeout=60)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stdout, b"")
        self.assertIn(b"[FAIL] LINES must be a positive integer (got 'abc')\n", r.stderr)
        self.assertNotIn(b"\x1b[", r.stderr)

    def test_tty_is_decided_per_stream(self):
        argv = ["make", "--no-print-directory", "cliproxyapi-logs", "COMPOSE=false", "LINES=abc"]
        rc, out, err = run_stderr_on_tty(argv, BASE_ENV)
        self.assertEqual((rc, out), (2, b""))
        self.assertIn("\x1b[1;31m[FAIL]\x1b[0m LINES must be", err)
        for env in ({"NO_COLOR": "1"}, {"NO_COLOR": "0"}, {"NO_COLOR": " "}, {"COLOR": "0"}, {"TERM": "dumb"}):
            with self.subTest(env=env):
                rc, out, err = run_stderr_on_tty(argv, dict(BASE_ENV, **env))
                self.assertEqual((rc, out), (2, b""))
                self.assertIn("[FAIL] LINES must be", err)
                self.assertNotIn("\x1b[", err)

    def test_machine_readable_targets_are_not_wrapped(self):
        for args in (("local-models", "JSON=1"), ("knowledge-learn-status", "JSON=1"), ("workflow-gate", "ID=t_1"),
                     ("models",), ("doctor",)):
            with self.subTest(args=args):
                out = subprocess.run(["make", "-n", "--no-print-directory", *args], cwd=REPO, env=BASE_ENV,
                                     capture_output=True, text=True, timeout=30).stdout
                self.assertNotIn("make-ui.py", out)


ROUTER_LINE = (b"2026-12-06 10:00:00,001 INFO hermes.plugin.model_router: model_router: specialists task=ab12 "
               b"source=ai routes=coder reason=match\n")
OTHER_LINE = b"2026-12-06 10:00:00,002 INFO gateway.discord: connected\n"


@unittest.skipUnless(shutil.which("make"), "make not installed")
class MakeRouterLogsTest(unittest.TestCase):
    """router-logs / specialist-logs select lines with grep (a filter by design) and print them
    unchanged on stdout; their notes are make-ui.py status lines on stderr."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        self.log = self.home / "logs" / "agent.log"
        self.env = dict(BASE_ENV, HERMES_HOME=str(self.home))

    def make(self, *args, **env):
        return subprocess.run(["make", "--no-print-directory", *args], cwd=REPO, capture_output=True,
                              env=dict(self.env, **env), timeout=60)

    def test_matching_lines_are_selected_and_unchanged(self):
        self.log.parent.mkdir()
        self.log.write_bytes(OTHER_LINE + ROUTER_LINE + OTHER_LINE)
        for target in ("router-logs", "specialist-logs"):
            for env in ({}, {"NO_COLOR": "0"}, {"COLOR": "0"}):
                with self.subTest(target=target, env=env):
                    r = self.make(target, **env)
                    self.assertEqual((r.returncode, r.stdout, r.stderr), (0, ROUTER_LINE, b""))
            with self.subTest(target=target, env={"COLOR": "1"}):    # COLOR=1 forces it, as for status lines
                r = self.make(target, COLOR="1")
                self.assertEqual((r.returncode, r.stderr), (0, b""))
                self.assertIn(b"\x1b[", r.stdout)
                self.assertEqual(ANSI_B.sub(b"", r.stdout), ROUTER_LINE)

    def test_notes_are_status_lines_on_stderr(self):
        r = self.make("router-logs")
        self.assertEqual((r.returncode, r.stdout), (0, b""))
        self.assertEqual(r.stderr, f"[WARN] No Hermes agent log at {self.log} — is Hermes installed and has it run?\n"
                         .encode())
        self.log.parent.mkdir()
        self.log.write_bytes(OTHER_LINE)
        r = self.make("specialist-logs")
        self.assertEqual((r.returncode, r.stdout, r.stderr),
                         (0, b"", f"[WARN] No specialist routing lines in {self.log} yet.\n".encode()))
        r = self.make("router-logs", LINES="abc")
        self.assertEqual((r.returncode, r.stdout), (2, b""))
        self.assertIn(b"[FAIL] LINES must be a positive integer (got 'abc')\n", r.stderr)

    def test_note_colour_follows_stderr_and_whitespace_no_color(self):
        argv = ["make", "--no-print-directory", "router-logs"]
        rc, out, err = run_stderr_on_tty(argv, self.env)
        self.assertEqual((rc, out), (0, b""))
        self.assertIn("\x1b[33m[WARN]\x1b[0m No Hermes agent log", err)
        for value in ("1", " ", "\t"):
            with self.subTest(NO_COLOR=value):
                rc, out, err = run_stderr_on_tty(argv, dict(self.env, NO_COLOR=value))
                self.assertEqual((rc, out), (0, b""))
                self.assertIn("[WARN] No Hermes agent log", err)
                self.assertNotIn("\x1b[", err)

    def test_follow_streams_new_matching_lines_only(self):
        self.log.parent.mkdir()
        self.log.write_bytes(ROUTER_LINE)
        p = subprocess.Popen(["make", "--no-print-directory", "specialist-logs-follow"], cwd=REPO, env=self.env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        try:
            self.assertTrue(select.select([p.stdout], [], [], 10)[0])
            self.assertEqual(os.read(p.stdout.fileno(), 4096), ROUTER_LINE)
            time.sleep(0.5)    # let tail -F open the file before appending
            with self.log.open("ab") as f:
                f.write(OTHER_LINE + ROUTER_LINE)
            self.assertTrue(select.select([p.stdout], [], [], 10)[0], "new matching line not streamed")
            self.assertEqual(os.read(p.stdout.fileno(), 4096), ROUTER_LINE)
        finally:
            os.killpg(p.pid, signal.SIGTERM)
            p.wait(timeout=10)
            err = p.stderr.read()
            p.stdout.close()
            p.stderr.close()
        self.assertIn(f"==> Following {self.log} for new specialist routing lines".encode(), err)


COLOUR_SCRIPT = REPO / "scripts" / "router-log-colour.py"
_cspec = importlib.util.spec_from_file_location("router_log_colour", COLOUR_SCRIPT)
router_log_colour = importlib.util.module_from_spec(_cspec)
if COLOUR_SCRIPT.exists():
    _cspec.loader.exec_module(router_log_colour)

# Varied records in the shapes the router plugin logs (hermes/plugins/model-router):
# plain Python logging text, optional [session] tag, every level, `key=value` fields.
PREFIX = b"hermes.plugin.model_router: model_router:"
ROUTER_RECORDS = [
    b"2026-01-01 01:02:03,456 INFO [synthetic] " + PREFIX + b" route rid=synthetic model=example->alternate "
    b"outcome=rewritten\n",
    b"2026-12-06 09:59:59,000 INFO hermes.plugin.model_router: model_router registered (complexity=on "
    b"local=on specialists=on mode=ai) local_models=routine:a,fallback:b,agent:c classifier=local gpt_catalog=ok\n",
    b"2026-12-06 10:00:01,100 INFO " + PREFIX + b" route rid=r1 sid=ab12cd34 task=1a2b3c4d family=coding "
    b"tier=force auth=0 model=m-a->m-a effort=- reasons=force:x outcome=no-candidate\n",
    b"2026-12-06 10:00:02,200 WARNING " + PREFIX + b" refuse rid=r2 sid=ab12cd34 reason=model-floor miss=gpt-x\n",
    b"2026-12-06 10:00:03,300 INFO " + PREFIX + b" outcome rid=r1 sid=ab12cd34 task=1a2b3c4d status=ok "
    b"requested=m-a served=m-b usage=12/34\n",
    b"2026-12-06 10:00:04,400 ERROR " + PREFIX + b" aux privacy guard unavailable (x not importable)\n",
    b"2026-12-06 10:00:05,500 DEBUG " + PREFIX + b" gpt catalog ok ids=7\n",
]
SPECIALIST_RECORDS = [
    b"2026-12-06 10:01:00,001 INFO " + PREFIX + b" specialists task=95c684dd mode=ai tier=medium "
    b"source=attachment routes=marketing:short:ready dropped=- classifier=off reason=-\n",
    b"2026-12-06 10:01:01,002 WARNING " + PREFIX + b" specialist routing skipped (RuntimeError)\n",
]
# Records the painter does not recognise, or must not touch, pass through byte for byte.
UNTOUCHED_RECORDS = [
    b"Traceback (most recent call last): model_router frame\n",
    b"\x1b[32m2026-12-06 10:02:00,000 INFO " + PREFIX + b" route rid=c outcome=kept\x1b[0m\n",
    b"2026-12-06 10:02:01,000 INFO " + PREFIX + b" route rid=\xff\xfe outcome=kept\n",
    b"model_router: no header here outcome=kept\n",
]
NOISE = b"2026-12-06 10:03:00,000 INFO gateway.discord: connected\n"


class RouterLogPainterTest(unittest.TestCase):
    """scripts/router-log-colour.py only adds SGR codes around recognised fields."""

    def setUp(self):
        self.assertTrue(COLOUR_SCRIPT.exists(), "scripts/router-log-colour.py missing")

    def test_recognised_records_are_coloured_and_strip_to_the_original(self):
        for rec in ROUTER_RECORDS + SPECIALIST_RECORDS:
            with self.subTest(rec=rec[:60]):
                out = router_log_colour.paint_line(rec)
                self.assertIn(b"\x1b[", out)
                self.assertEqual(ANSI_B.sub(b"", out), rec)
                self.assertTrue(out.endswith(b"\n"))

    def test_meaningful_fields_are_highlighted(self):
        out = router_log_colour.paint_line(ROUTER_RECORDS[0]).decode()
        for plain in ("2026-01-01 01:02:03,456", "INFO", "route", "rewritten", "example", "alternate"):
            self.assertRegex(out, r"\x1b\[[0-9;]+m" + re.escape(plain) + r"\x1b\[0m", plain)
        warn = router_log_colour.paint_line(ROUTER_RECORDS[3]).decode()
        self.assertRegex(warn, r"\x1b\[[0-9;]*33m(WARNING)\x1b\[0m")
        err = router_log_colour.paint_line(ROUTER_RECORDS[5]).decode()
        self.assertRegex(err, r"\x1b\[[0-9;]*31m(ERROR)\x1b\[0m")
        spec = router_log_colour.paint_line(SPECIALIST_RECORDS[0]).decode()
        self.assertRegex(spec, r"\x1b\[[0-9;]+mspecialists\x1b\[0m")
        self.assertRegex(spec, r"\x1b\[[0-9;]+mmarketing:short:ready\x1b\[0m")

    def test_unknown_and_already_coloured_records_pass_through(self):
        for rec in UNTOUCHED_RECORDS + [b"", b"\n", b"partial without newline"]:
            with self.subTest(rec=rec[:40]):
                self.assertEqual(router_log_colour.paint_line(rec), rec)

    def test_stream_output_strips_to_input(self):
        data = b"".join(ROUTER_RECORDS + UNTOUCHED_RECORDS) + b"2026-12-06 10:04:00,000 INFO tail-no-newline"
        r = subprocess.run([sys.executable, str(COLOUR_SCRIPT)], input=data, capture_output=True, timeout=10)
        self.assertEqual((r.returncode, r.stderr), (0, b""))
        self.assertEqual(ANSI_B.sub(b"", r.stdout), ANSI_B.sub(b"", data))
        for rec in UNTOUCHED_RECORDS:    # pre-coloured / unknown / non-UTF-8 records verbatim
            self.assertIn(rec, r.stdout)
        self.assertNotEqual(r.stdout, data)


def _pty_spawn(argv, env):
    """Start argv with stdout+stderr on a raw pseudo-terminal (no \\n -> \\r\\n), own session."""
    master, slave = pty.openpty()
    tty.setraw(slave)
    p = subprocess.Popen(argv, cwd=REPO, env=env, stdout=slave, stderr=slave, stdin=subprocess.DEVNULL,
                         start_new_session=True)
    os.close(slave)
    return p, master


def _pty_read_until(master, pred, timeout=10):
    got = b""
    deadline = time.monotonic() + timeout
    while not pred(got) and time.monotonic() < deadline:
        if select.select([master], [], [], 0.2)[0]:
            try:
                data = os.read(master, 65536)
            except OSError:
                break
            if not data:
                break
            got += data
    return got


def _pty_drain(master):
    return _pty_read_until(master, lambda _: False, timeout=1)


# grep (the selection, unchanged) reports non-UTF-8 input as "binary file matches", so the
# make-level fixture keeps to text records; the painter itself is checked on raw bytes above.
TEXT_UNTOUCHED = [r for r in UNTOUCHED_RECORDS if b"\xff" not in r]
ROUTER_TARGETS = {"router-logs": ROUTER_RECORDS + SPECIALIST_RECORDS + TEXT_UNTOUCHED,
                  "specialist-logs": SPECIALIST_RECORDS}


@unittest.skipUnless(shutil.which("make"), "make not installed")
class RouterLogColourTest(unittest.TestCase):
    """router-logs / specialist-logs (snapshot and follow) colour the selected records on a terminal;
    anywhere else (or colour off) the records are the grep selection, byte for byte."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        self.log = self.home / "logs" / "agent.log"
        self.log.parent.mkdir()
        self.log.write_bytes(b"".join(r + NOISE for r in ROUTER_RECORDS + SPECIALIST_RECORDS + TEXT_UNTOUCHED))
        self.env = dict(BASE_ENV, HERMES_HOME=str(self.home), LINES="50")

    def pty_run(self, target, **env):
        p, master = _pty_spawn(["make", "--no-print-directory", target], dict(self.env, **env))
        try:
            out = _pty_read_until(master, lambda _: p.poll() is not None, timeout=30) + _pty_drain(master)
            p.wait(timeout=10)
            return p.returncode, out
        finally:
            os.close(master)

    def test_snapshot_records_are_coloured_on_a_terminal(self):
        for target, want in ROUTER_TARGETS.items():
            with self.subTest(target=target):
                rc, out = self.pty_run(target)
                self.assertEqual(rc, 0)
                self.assertIn(b"\x1b[", out)
                self.assertEqual(ANSI_B.sub(b"", out), ANSI_B.sub(b"", b"".join(want)))
                self.assertEqual(len(out.splitlines()), len(want))
                lines = out.splitlines(keepends=True)
                for rec, got in zip(want, lines):
                    if rec in UNTOUCHED_RECORDS:
                        self.assertEqual(got, rec)
                    else:
                        self.assertNotEqual(got, rec, rec[:50])

    def test_terminal_colour_off_is_byte_clean(self):
        for env in ({"NO_COLOR": "1"}, {"NO_COLOR": "0"}, {"NO_COLOR": " "}, {"NO_COLOR": "\t"},
                    {"COLOR": "0"}, {"TERM": "dumb"}):
            for target, want in ROUTER_TARGETS.items():
                with self.subTest(target=target, env=env):
                    rc, out = self.pty_run(target, **env)
                    self.assertEqual((rc, out), (0, b"".join(want)))

    def test_pipes_and_redirects_are_byte_clean(self):
        env_no_term = {k: v for k, v in self.env.items() if k != "TERM"}
        for target, want in ROUTER_TARGETS.items():
            for env in (self.env, env_no_term, dict(self.env, TERM="xterm-256color")):
                with self.subTest(target=target, term=env.get("TERM")):
                    r = subprocess.run(["make", "--no-print-directory", target], cwd=REPO, env=env,
                                       capture_output=True, timeout=60)
                    self.assertEqual((r.returncode, r.stdout, r.stderr), (0, b"".join(want), b""))
            with self.subTest(target=target, redirect=True):
                dest = self.home / "out"
                with dest.open("wb") as fh:
                    r = subprocess.run(["make", "--no-print-directory", target], cwd=REPO, env=self.env,
                                       stdout=fh, stderr=subprocess.PIPE, timeout=60)
                self.assertEqual((r.returncode, dest.read_bytes()), (0, b"".join(want)))

    def test_follow_colours_live_records_and_survives_rotation(self):
        for target in ("router-logs-follow", "specialist-logs-follow"):
            with self.subTest(target=target):
                self.log.write_bytes(SPECIALIST_RECORDS[0])
                p, master = _pty_spawn(["make", "--no-print-directory", target], self.env)
                try:
                    out = _pty_read_until(master, lambda b: b"Ctrl-C to stop" in b and b.endswith(b"\n"))
                    first = out.split(b"\n", 1)[0] + b"\n"
                    self.assertIn(b"\x1b[", first)
                    self.assertEqual(ANSI_B.sub(b"", first), SPECIALIST_RECORDS[0])
                    time.sleep(0.5)    # let tail -F open the file
                    with self.log.open("ab") as f:
                        f.write(NOISE + SPECIALIST_RECORDS[1])
                    live = _pty_read_until(master, lambda b: b.endswith(b"\n") and b"skipped" in b)
                    self.assertIn(b"\x1b[", live)
                    self.assertEqual(ANSI_B.sub(b"", live), SPECIALIST_RECORDS[1])
                    self.log.rename(self.log.with_suffix(".log.1"))
                    self.log.write_bytes(b"")
                    time.sleep(1.5)    # tail -F notices the new file
                    with self.log.open("ab") as f:
                        f.write(SPECIALIST_RECORDS[0])
                    rotated = _pty_read_until(master, lambda b: b"task=95c684dd" in ANSI_B.sub(b"", b)
                                              and b.endswith(b"\n"), timeout=15)
                    self.assertIn(SPECIALIST_RECORDS[0], ANSI_B.sub(b"", rotated).splitlines(keepends=True))
                    self.assertIsNone(p.poll())
                finally:
                    os.killpg(p.pid, signal.SIGTERM)
                    p.wait(timeout=10)
                    os.close(master)
                    rot = self.log.with_suffix(".log.1")
                    if rot.exists():
                        rot.unlink()

    def _stub_tail(self, body):
        """PATH stub: `tail -F` (follow) runs body; anything else is the real tail."""
        bindir = self.home / "bin"
        bindir.mkdir(exist_ok=True)
        real = shutil.which("tail")
        stub = bindir / "tail"
        stub.write_text(f'#!/usr/bin/env bash\ncase " $* " in *" -F "*) ;; *) exec {real} "$@" ;; esac\n{body}')
        stub.chmod(0o755)
        return f"{bindir}:{BASE_ENV['PATH']}"

    def test_follow_record_just_before_producer_exit_is_kept_with_its_status(self):
        last = ROUTER_RECORDS[4]
        (self.home / "last").write_bytes(last)
        path = self._stub_tail(f"cat {self.home / 'last'}\nexit 3\n")
        self.log.write_bytes(ROUTER_RECORDS[0])
        # piped: plain bytes, non-zero status
        r = subprocess.run(["make", "--no-print-directory", "router-logs-follow"], cwd=REPO,
                           env=dict(self.env, PATH=path), capture_output=True, timeout=60)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(r.stdout, ROUTER_RECORDS[0] + last)
        # terminal: coloured, same records, same failure
        p, master = _pty_spawn(["make", "--no-print-directory", "router-logs-follow"], dict(self.env, PATH=path))
        try:
            out = _pty_read_until(master, lambda _: p.poll() is not None, timeout=30) + _pty_drain(master)
            p.wait(timeout=10)
        finally:
            os.close(master)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn(b"Error 3", out)
        plain = ANSI_B.sub(b"", out)
        self.assertIn(ROUTER_RECORDS[0] + b"==>", plain)    # first record, then the ==> step line
        self.assertIn(last, plain)
        self.assertRegex(out, rb"\x1b\[[0-9;]+mok\x1b\[0m")    # last record painted (status=ok)

    def test_ctrl_c_stops_coloured_follow_cleanly(self):
        self.log.write_bytes(ROUTER_RECORDS[0])
        p, master = _pty_spawn(["make", "--no-print-directory", "router-logs-follow"], self.env)
        try:
            out = _pty_read_until(master, lambda b: b"Ctrl-C to stop" in b and b.endswith(b"\n"))
            time.sleep(0.5)
            with self.log.open("ab") as f:
                f.write(ROUTER_RECORDS[2])
            out += _pty_read_until(master, lambda b: b"no-candidate" in b)
            os.killpg(p.pid, signal.SIGINT)    # what the terminal does on Ctrl-C
            p.wait(timeout=10)
            out += _pty_drain(master)
        finally:
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait(timeout=10)
            os.close(master)
        self.assertNotEqual(p.returncode, 0)
        self.assertNotIn(b"Traceback", out)
        self.assertNotIn(b"KeyboardInterrupt", out)
        plain = ANSI_B.sub(b"", out)
        self.assertTrue(plain.startswith(ROUTER_RECORDS[0]), plain[:80])
        self.assertIn(ROUTER_RECORDS[2], plain)

    def test_log_file_is_not_modified(self):
        before = self.log.read_bytes()
        self.pty_run("router-logs")
        self.assertEqual(self.log.read_bytes(), before)

class ShellLabelsTest(unittest.TestCase):
    """lib.sh log/warn/die and doctor.sh ok/bad/warn_/hdr, sourced in isolation."""

    def bash(self, script, tty=False, **env):
        doctor_funcs = "\n".join(line for line in (REPO / "scripts" / "doctor.sh").read_text().splitlines()
                                 if re.match(r"^(ok|bad|warn_|hdr)\(\)", line))
        full = f". {REPO}/scripts/lib.sh\nERR=0; WARN=0\n{doctor_funcs}\n{script}"
        e = dict(BASE_ENV, **env)
        if tty:
            return run_on_tty(["bash", "-c", full], e)
        r = subprocess.run(["bash", "-c", full], capture_output=True, text=True, env=e, timeout=10)
        return r.returncode, r.stdout, r.stderr

    def test_captured_text_is_unchanged(self):
        rc, out, err = self.bash("log hello; warn careful; ok fine; bad broken; warn_ meh; hdr Files; "
                                 "echo \"$ERR $WARN\"; die stop")
        self.assertEqual(rc, 1)
        self.assertEqual(out, "[agent-ops-kit] hello\n  [OK]   fine\n  [FAIL] broken\n  [WARN] meh\n\n== Files ==\n1 1\n")
        self.assertEqual(err, "[agent-ops-kit][warn] careful\n[agent-ops-kit][error] stop\n")

    def test_color_1_and_terminal(self):
        rc, out, err = self.bash("log hi; warn w; ok y", COLOR="1")
        self.assertIn("\x1b[36m[agent-ops-kit]\x1b[0m hi", out)
        self.assertIn("\x1b[32m[OK]\x1b[0m   y", out)
        self.assertIn("\x1b[33m[agent-ops-kit][warn]\x1b[0m w", err)
        rc, out = self.bash("bad x", tty=True)
        self.assertIn("\x1b[1;31m[FAIL]\x1b[0m x", out)
        for env in ({"NO_COLOR": "1"}, {"NO_COLOR": "0"}, {"NO_COLOR": " "}, {"COLOR": "0"}, {"TERM": "dumb"}):
            with self.subTest(env=env):
                rc, out = self.bash("bad x; log y", tty=True, **env)
                self.assertEqual(out, "  [FAIL] x\n[agent-ops-kit] y\n")

    def test_each_stream_decides_for_itself(self):
        script = f". {REPO}/scripts/lib.sh\nlog out; warn err"
        rc, out, err = run_stderr_on_tty(["bash", "-c", script], BASE_ENV)
        self.assertEqual((rc, out), (0, b"[agent-ops-kit] out\n"))
        self.assertIn("\x1b[33m[agent-ops-kit][warn]\x1b[0m err", err)
        rc, out, err = run_stderr_on_tty(["bash", "-c", script], dict(BASE_ENV, NO_COLOR="0"))
        self.assertEqual(err, "[agent-ops-kit][warn] err\n")

    def test_captured_inside_command_substitution_is_plain(self):
        rc, out = self.bash('v="$(log inner)"; printf "%s\\n" "$v"', tty=True)
        self.assertEqual(out, "[agent-ops-kit] inner\n")


class CoverageInventoryTest(unittest.TestCase):
    """docs/make-output-coverage.md names every Makefile target exactly once, by exact name."""

    @staticmethod
    def makefile_targets():
        names = []
        for line in (REPO / "Makefile").read_text().splitlines():
            if re.match(r"[A-Za-z0-9_.-]+:\s*(?:override\s+|export\s+)*[A-Z_]+\s*:=", line):
                continue  # sets a variable for a target, does not define it
            m = re.match(r"([A-Za-z0-9][A-Za-z0-9_. -]*):(?!=)", line)
            if m:
                names += m.group(1).split()
        return names

    @staticmethod
    def documented_targets():
        text = (REPO / "docs" / "make-output-coverage.md").read_text()
        section = text.split("\n## Per-target inventory\n", 1)[1].split("\n## ", 1)[0]
        names = []
        for line in section.splitlines():
            cells = [c.strip() for c in line.split("|")]
            if len(cells) < 3 or not line.startswith("| ") or cells[1] == "Target" or set(cells[1]) <= set("-"):
                continue
            names += [n.strip().strip("`") for n in cells[1].split(",")]
        return names

    def test_inventory_names_match_the_makefile_targets(self):
        actual, documented = self.makefile_targets(), self.documented_targets()
        self.assertEqual(len(actual), len(set(actual)), "a Makefile target is defined twice")
        repeated = sorted({n for n in documented if documented.count(n) > 1})
        self.assertEqual(repeated, [], "inventory rows repeat a target")
        self.assertEqual(sorted(set(actual) - set(documented)), [], "targets missing from the inventory")
        self.assertEqual(sorted(set(documented) - set(actual)), [], "inventory names that are not targets")


if __name__ == "__main__":
    unittest.main()
