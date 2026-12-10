"""make hermes-logs: Hermes gateway records coloured on a terminal, tail's plain stream elsewhere.

Offline. Every case uses a temp HERMES_HOME with a synthetic gateway.log (and,
where tail's exit must be controlled, a PATH stub for tail); nothing reads
~/.hermes or talks to a service. Colour off (pipe, redirect, COLOR=0, NO_COLOR,
TERM=dumb) must be tail itself writing to stdout, byte for byte; colour on (a
terminal, or COLOR=1) paints recognised record headers only, so removing the
SGR codes gives tail's bytes back exactly, including partial lines and lines
appended while following.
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
COLOUR = REPO / "scripts" / "router-log-colour.py"
ANSI_B = re.compile(rb"\x1b\[[0-9;]*m")
BASE_ENV = {k: v for k, v in os.environ.items()
            if k not in ("COLOR", "NO_COLOR", "MAKEFLAGS", "MFLAGS", "LINES", "HERMES_HOME")}
BASE_ENV["TERM"] = "xterm"

spec = importlib.util.spec_from_file_location("router_log_colour", COLOUR)
rlc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rlc)

# Shapes Hermes writes to gateway.log (hermes_logging._LOG_FORMAT:
# "%(asctime)s %(levelname)s%(session_tag)s %(name)s: %(message)s").
RECORDS = [
    b"2026-12-06 10:00:00,001 INFO gateway.run: Gateway starting (pid=4242)\n",
    b"2026-12-06 10:00:00,120 DEBUG hermes_cli.plugins: loaded 7 plugins\n",
    b"2026-12-06 10:00:01,002 INFO [sess-9f2c] gateway.platforms.discord: connected as hermes#0001\n",
    b"2026-12-06 10:00:02,003 WARNING model_router: degraded tier=fast\n",
    b"2026-12-06 10:00:03,004 ERROR [sess-9f2c] agent.tools: tool failed: timeout after 30s\n",
    b"2026-12-06 10:00:04,005 CRITICAL gateway.run: shutting down: \xc3\xa9t\xc3\xa9 r=1\n",
    b"2026-12-06 10:00:05,006 INFO hermes.plugin.model_router: model_router: route outcome=ok model=a->b\n",
]
UNTOUCHED = [
    b"Traceback (most recent call last):\n",
    b'  File "/x/gateway/run.py", line 12, in <module>\n',
    b"RuntimeError: boom\n",
    b"\x1b[33m2026-12-06 10:00:06,000 WARNING\x1b[0m gateway.run: pre-coloured\n",
    b"2026-12-06 10:00:07,000 INFO gateway.run: bad bytes \xff\xfe\n",
    b"2026-12-06 10:00:08,000 INFO no logger name here\n",
    b"plain text, no header\n",
    b"\n",
]
FIXTURE = b"".join(r + u for r, u in zip(RECORDS, UNTOUCHED + [b""] * len(RECORDS)))
STRIPPED = ANSI_B.sub(b"", FIXTURE)    # what a terminal shows once codes are removed
PARTIAL_TAIL = b"2026-12-06 10:00:09,000 INFO gateway.run: still conn"


def _pty_spawn(argv, env):
    """argv with stdout+stderr on a raw pseudo-terminal (no \\n -> \\r\\n), in its own session."""
    master, slave = pty.openpty()
    tty.setraw(slave)
    p = subprocess.Popen(argv, cwd=REPO, env=env, stdout=slave, stderr=slave, stdin=subprocess.DEVNULL,
                         start_new_session=True)
    os.close(slave)
    return p, master


def _read_until(fd, pred, timeout=10):
    got = b""
    deadline = time.monotonic() + timeout
    while not pred(got) and time.monotonic() < deadline:
        if select.select([fd], [], [], 0.2)[0]:
            try:
                data = os.read(fd, 65536)
            except OSError:
                break
            if not data:
                break
            got += data
    return got


def _stop(p, master=None):
    if p.poll() is None:
        os.killpg(p.pid, signal.SIGTERM)
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait(timeout=10)
    if master is not None:
        os.close(master)


class HermesPaintTest(unittest.TestCase):
    """router-log-colour.py --hermes painting, one record at a time."""

    def test_headers_are_painted_and_strip_to_the_record(self):
        for rec in RECORDS:
            with self.subTest(rec=rec[:40]):
                out = rlc.paint_hermes_line(rec)
                self.assertNotEqual(out, rec)
                self.assertEqual(ANSI_B.sub(b"", out), rec)
                self.assertTrue(out.endswith(b"\n"))

    def test_meaningful_parts(self):
        out = rlc.paint_hermes_line(RECORDS[2]).decode()
        self.assertIn("\x1b[2m2026-12-06 10:00:01,002\x1b[0m", out)
        self.assertIn("\x1b[32mINFO\x1b[0m", out)
        self.assertIn("\x1b[2m[sess-9f2c]\x1b[0m", out)
        self.assertIn("\x1b[34mgateway.platforms.discord\x1b[0m:", out)
        self.assertTrue(out.endswith(" connected as hermes#0001\n"))    # message untouched
        self.assertIn("\x1b[1;31mERROR\x1b[0m", rlc.paint_hermes_line(RECORDS[4]).decode())
        self.assertIn("\x1b[33mWARNING\x1b[0m", rlc.paint_hermes_line(RECORDS[3]).decode())
        self.assertIn("\x1b[2mDEBUG\x1b[0m", rlc.paint_hermes_line(RECORDS[1]).decode())
        self.assertIn("\x1b[1;31mCRITICAL\x1b[0m", rlc.paint_hermes_line(RECORDS[5]).decode())
        # ordinary messages keep key=value text as is; model_router records get their fields painted
        self.assertTrue(rlc.paint_hermes_line(RECORDS[0]).endswith(b" Gateway starting (pid=4242)\n"))
        self.assertIn(b"\x1b[34mfast\x1b[0m", rlc.paint_hermes_line(RECORDS[3]))
        self.assertIn(b"\x1b[1;32mok\x1b[0m", rlc.paint_hermes_line(RECORDS[6]))

    def test_unknown_styled_and_undecodable_lines_pass_through(self):
        for rec in UNTOUCHED:
            with self.subTest(rec=rec[:40]):
                self.assertEqual(rlc.paint_hermes_line(rec), rec)

    def test_crlf_and_unterminated_records(self):
        rec = RECORDS[0].rstrip(b"\n")
        for raw in (rec, rec + b"\r\n"):
            out = rlc.paint_hermes_line(raw)
            self.assertNotEqual(out, raw)
            self.assertEqual(ANSI_B.sub(b"", out), raw)

    def test_router_mode_is_unchanged_and_args_are_checked(self):
        r = subprocess.run([sys.executable, str(COLOUR)], input=FIXTURE, capture_output=True, timeout=10)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout, b"".join(rlc.paint_line(l) for l in FIXTURE.splitlines(keepends=True)))
        r = subprocess.run([sys.executable, str(COLOUR), "--bogus"], input=b"", capture_output=True, timeout=10)
        self.assertEqual((r.returncode, r.stdout), (2, b""))
        self.assertIn(b"usage", r.stderr)


class HermesStreamTest(unittest.TestCase):
    """The --hermes stream stage: immediate complete lines, bounded hold for partial ones."""

    def spawn(self):
        p = subprocess.Popen([sys.executable, str(COLOUR), "--hermes"], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        def cleanup():
            if p.poll() is None:
                p.kill()
            p.wait()
            for f in (p.stdin, p.stdout, p.stderr):
                try:
                    f.close()
                except BrokenPipeError:
                    pass
        self.addCleanup(cleanup)
        return p

    def send(self, p, data):
        p.stdin.write(data)
        p.stdin.flush()

    def test_whole_stream_strips_to_input(self):
        r = subprocess.run([sys.executable, str(COLOUR), "--hermes"], input=FIXTURE + PARTIAL_TAIL,
                           capture_output=True, timeout=10)
        self.assertEqual((r.returncode, r.stderr), (0, b""))
        self.assertEqual(ANSI_B.sub(b"", r.stdout), ANSI_B.sub(b"", FIXTURE + PARTIAL_TAIL))
        for u in UNTOUCHED:
            self.assertIn(u, r.stdout)
        self.assertEqual(r.stdout.count(b"\x1b[34mgateway.run\x1b[0m"), 3)    # incl. the unterminated end

    def test_complete_line_is_written_at_once(self):
        p = self.spawn()
        self.send(p, RECORDS[0])
        got = _read_until(p.stdout.fileno(), lambda b: b.endswith(b"\n"), timeout=5)
        self.assertEqual(ANSI_B.sub(b"", got), RECORDS[0])
        self.assertIn(b"\x1b[", got)

    def test_partial_line_is_written_after_a_short_hold_and_the_rest_follows(self):
        p = self.spawn()
        t0 = time.monotonic()
        self.send(p, PARTIAL_TAIL)
        got = _read_until(p.stdout.fileno(), lambda b: b == PARTIAL_TAIL, timeout=5)
        self.assertEqual(got, PARTIAL_TAIL)    # unpainted, nothing withheld
        self.assertLess(time.monotonic() - t0, 2)
        self.send(p, b"ected\n" + RECORDS[1])
        more = _read_until(p.stdout.fileno(), lambda b: b.count(b"\n") >= 2, timeout=5)
        self.assertTrue(more.startswith(b"ected\n"), more)    # rest of the line, raw
        self.assertEqual(ANSI_B.sub(b"", more), b"ected\n" + RECORDS[1])
        self.assertIn(b"\x1b[", more[len(b"ected\n"):])    # next record painted again

    def test_trickled_partial_line_is_released_by_the_deadline_not_reset_by_reads(self):
        # chunks arrive every ~hold/5, for far longer than the hold: the hold must count from the
        # line's first byte, so the partial line shows while the producer is still writing
        p = self.spawn()
        fd, out = p.stdin.fileno(), p.stdout.fileno()
        hold, gap, span = rlc.HOLD_SECONDS, rlc.HOLD_SECONDS / 5, rlc.HOLD_SECONDS * 15
        line = b"2026-12-06 10:00:10,000 WARNING gateway.run: slow writer "
        pieces = [line[i:i + 8] for i in range(0, len(line), 8)]
        sent, got, first_out = b"", b"", None
        t0 = time.monotonic()
        i = 0
        while time.monotonic() - t0 < span:
            piece = pieces[i] if i < len(pieces) else b"."
            os.write(fd, piece)
            sent += piece
            i += 1
            end = time.monotonic() + gap
            while (left := end - time.monotonic()) > 0:
                if select.select([out], [], [], left)[0]:
                    got += os.read(out, 65536)
                    if first_out is None:
                        first_out = time.monotonic() - t0
        self.assertIsNotNone(first_out, "partial line withheld for the whole trickle")
        self.assertLess(first_out, span / 2)    # well before the producer stops (hold is span/15)
        self.assertGreaterEqual(first_out, hold * 0.5)
        self.assertLess(len(sent), rlc.HOLD_BYTES)    # the size cap played no part
        got += _read_until(out, lambda b: got + b == sent, timeout=5)
        self.assertEqual(got, sent)    # held and post-timeout bytes, exact and unpainted
        self.send(p, b"\n" + RECORDS[1])
        more = _read_until(out, lambda b: b.count(b"\n") >= 2, timeout=5)
        self.assertTrue(more.startswith(b"\n"), more)
        self.assertEqual(ANSI_B.sub(b"", more), b"\n" + RECORDS[1])
        self.assertIn(b"\x1b[", more[1:])    # the next record is painted again

    def test_split_record_arriving_quickly_is_painted_whole(self):
        p = self.spawn()
        rec = RECORDS[4]
        os.write(p.stdin.fileno(), rec[:20])
        os.write(p.stdin.fileno(), rec[20:])
        got = _read_until(p.stdout.fileno(), lambda b: b.endswith(b"\n"), timeout=5)
        self.assertEqual(ANSI_B.sub(b"", got), rec)

    def test_long_unterminated_input_is_not_accumulated(self):
        p = self.spawn()
        blob = b"2026-12-06 10:00:00,000 INFO gateway.run: " + b"x" * (rlc.HOLD_BYTES * 3)
        # written continuously faster than the hold, so only the size cap can release it
        fd = p.stdin.fileno()
        got = b""
        for i in range(0, len(blob), 4096):
            os.write(fd, blob[i:i + 4096])
            while select.select([p.stdout], [], [], 0)[0]:
                got += os.read(p.stdout.fileno(), 65536)
        got += _read_until(p.stdout.fileno(), lambda b: len(got) + len(b) >= len(blob), timeout=5)
        self.assertEqual(got, blob)    # all of it, unpainted, before any newline
        self.assertIsNone(p.poll())

    def test_sigint_is_ignored_and_eof_ends_cleanly(self):
        p = self.spawn()
        self.send(p, RECORDS[0])
        _read_until(p.stdout.fileno(), lambda b: b.endswith(b"\n"), timeout=5)
        p.send_signal(signal.SIGINT)
        self.send(p, RECORDS[1])
        p.stdin.close()
        rest = p.stdout.read()
        self.assertEqual(p.wait(timeout=5), 0)
        self.assertEqual(ANSI_B.sub(b"", rest), RECORDS[1])
        self.assertEqual(p.stderr.read(), b"")


@unittest.skipUnless(shutil.which("make") and shutil.which("tail"), "make/tail not installed")
class MakeHermesLogsTest(unittest.TestCase):
    """The real `make hermes-logs` target against a temp HERMES_HOME."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.home, ignore_errors=True)
        self.log = self.home / "logs" / "gateway.log"
        self.log.parent.mkdir()
        self.log.write_bytes(FIXTURE)
        self.env = dict(BASE_ENV, HERMES_HOME=str(self.home))

    def stub_tail(self, body):
        """PATH stub for tail running body (args recorded); returns the PATH."""
        bindir = self.home / "bin"
        bindir.mkdir(exist_ok=True)
        stub = bindir / "tail"
        stub.write_text(f'#!/usr/bin/env bash\nprintf "%s\\n" "$*" > {self.home / "args"}\n{body}')
        stub.chmod(0o755)
        return f"{bindir}:{BASE_ENV['PATH']}"

    def snapshot(self):
        return sorted((str(p), p.stat().st_size, p.stat().st_mtime_ns, p.read_bytes())
                      for p in (self.home / "logs").iterdir())

    def follow_pty(self, **env):
        p, master = _pty_spawn(["make", "--no-print-directory", "hermes-logs"], dict(self.env, **env))
        return p, master

    def test_terminal_records_are_coloured_and_live_appends_stream(self):
        before = self.snapshot()
        p, master = self.follow_pty()
        try:
            out = _read_until(master, lambda b: ANSI_B.sub(b"", b) == STRIPPED)
            self.assertEqual(ANSI_B.sub(b"", out), STRIPPED)
            self.assertIn(b"\x1b[34mgateway.platforms.discord\x1b[0m", out)
            for u in UNTOUCHED:
                self.assertIn(u, out)
            time.sleep(0.3)
            with self.log.open("ab") as f:
                f.write(RECORDS[4])
            live = _read_until(master, lambda b: b.endswith(b"\n"))
            self.assertEqual(ANSI_B.sub(b"", live), RECORDS[4])
            self.assertIn(b"\x1b[1;31mERROR\x1b[0m", live)
            with self.log.open("ab") as f:     # a writer that has not finished its line
                f.write(PARTIAL_TAIL)
            part = _read_until(master, lambda b: b == PARTIAL_TAIL, timeout=10)
            self.assertEqual(part, PARTIAL_TAIL)
            self.assertIsNone(p.poll())
            with self.log.open("ab") as f:
                f.write(b"ected\n" + RECORDS[2])
            rest = _read_until(master, lambda b: b.count(b"\n") >= 2)
            self.assertEqual(ANSI_B.sub(b"", rest), b"ected\n" + RECORDS[2])
            self.assertIn(b"\x1b[2m[sess-9f2c]\x1b[0m", rest)
        finally:
            _stop(p, master)
        appended = FIXTURE + RECORDS[4] + PARTIAL_TAIL + b"ected\n" + RECORDS[2]
        self.assertEqual(self.log.read_bytes(), appended)
        self.assertEqual(len(self.snapshot()), len(before))

    def test_colour_off_on_a_terminal_is_tail_writing_directly(self):
        path = self.stub_tail(f'readlink /proc/$$/fd/1 > {self.home / "fd1"}\n'
                              f'exec {shutil.which("tail")} "$@"\n')
        for env in ({"NO_COLOR": "1"}, {"NO_COLOR": " "}, {"COLOR": "0"}, {"TERM": "dumb"}):
            with self.subTest(env=env):
                p, master = self.follow_pty(PATH=path, **env)
                try:
                    out = _read_until(master, lambda b: b == FIXTURE)
                    self.assertEqual(out, FIXTURE)
                    with self.log.open("ab") as f:
                        f.write(PARTIAL_TAIL)
                    self.assertEqual(_read_until(master, lambda b: b == PARTIAL_TAIL), PARTIAL_TAIL)
                    self.assertTrue((self.home / "fd1").read_text().startswith("/dev/pts/"),
                                    "tail's stdout is not the terminal")
                    self.assertEqual((self.home / "args").read_text(), f"-n 200 -f {self.log}\n")
                finally:
                    _stop(p, master)
                self.log.write_bytes(FIXTURE)

    def test_pipe_is_tail_bytes_with_partial_lines_streamed(self):
        p = subprocess.Popen(["make", "--no-print-directory", "hermes-logs"], cwd=REPO, env=self.env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        try:
            out = _read_until(p.stdout.fileno(), lambda b: len(b) >= len(FIXTURE))
            self.assertEqual(out, FIXTURE)
            time.sleep(0.3)
            with self.log.open("ab") as f:
                f.write(PARTIAL_TAIL)
            self.assertEqual(_read_until(p.stdout.fileno(), lambda b: b == PARTIAL_TAIL), PARTIAL_TAIL)
        finally:
            _stop(p)
            p.stdout.close()
            p.stderr.close()

    def test_color_1_forces_paint_into_a_pipe_and_strips_back(self):
        path = self.stub_tail(f"cat {self.log}\n")
        r = subprocess.run(["make", "--no-print-directory", "hermes-logs", "COLOR=1"], cwd=REPO,
                           env=dict(self.env, PATH=path), capture_output=True, timeout=60)
        self.assertEqual((r.returncode, r.stderr), (0, b""))
        self.assertNotEqual(r.stdout, FIXTURE)
        self.assertEqual(ANSI_B.sub(b"", r.stdout), ANSI_B.sub(b"", FIXTURE))

    def test_upstream_failure_keeps_output_and_status(self):
        path = self.stub_tail(f"cat {self.log}\nprintf '%s' 'last words'\necho 'tail: read error' >&2\nexit 3\n")
        r = subprocess.run(["make", "--no-print-directory", "hermes-logs"], cwd=REPO,
                           env=dict(self.env, PATH=path), capture_output=True, timeout=60)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(r.stdout, FIXTURE + b"last words")
        self.assertIn(b"Error 3", r.stderr)
        p, master = self.follow_pty(PATH=path)
        try:
            out = _read_until(master, lambda _: p.poll() is not None, timeout=30)
            p.wait(timeout=10)
            out += _read_until(master, lambda _: False, timeout=1)
        finally:
            _stop(p, master)
        self.assertNotEqual(p.returncode, 0)
        plain = ANSI_B.sub(b"", out)
        self.assertIn(b"tail: read error\n", plain)    # stderr: its place among stdout lines may vary
        self.assertIn(STRIPPED + b"last words", plain.replace(b"tail: read error\n", b"", 1))
        self.assertIn(b"Error 3", plain)
        self.assertIn(b"\x1b[", out)

    def test_missing_log_fails_coloured_and_plain(self):
        env = dict(self.env, HERMES_HOME=str(self.home / "absent"))
        r = subprocess.run(["make", "--no-print-directory", "hermes-logs"], cwd=REPO, env=env,
                           capture_output=True, timeout=60)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(b"gateway.log", r.stderr)
        p, master = _pty_spawn(["make", "--no-print-directory", "hermes-logs"], env)
        try:
            out = _read_until(master, lambda _: p.poll() is not None, timeout=30)
            p.wait(timeout=10)
            out += _read_until(master, lambda _: False, timeout=1)
        finally:
            _stop(p, master)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn(b"gateway.log", out)
        self.assertFalse((self.home / "absent").exists())

    def test_home_fallback_and_unset_home(self):
        # HERMES_HOME unset: $HOME/.hermes is used; both unset/empty: a clear error, no tail run
        fake_home = self.home / "h"
        (fake_home / ".hermes").mkdir(parents=True)
        (fake_home / ".hermes" / "logs").symlink_to(self.home / "logs")
        path = self.stub_tail('exit 0')
        env = {k: v for k, v in self.env.items() if k != "HERMES_HOME"}
        r = subprocess.run(["make", "--no-print-directory", "hermes-logs"], cwd=REPO,
                           env=dict(env, HOME=str(fake_home), PATH=path), capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.home / "args").read_text(),
                         f"-n 200 -f {fake_home}/.hermes/logs/gateway.log\n")
        (self.home / "args").unlink()
        for extra in ({}, {"HOME": ""}, {"HERMES_HOME": ""}):
            e = {k: v for k, v in env.items() if k != "HOME"}
            e.update(PATH=path, **extra)
            for colour in ("0", "1"):
                r = subprocess.run(["make", "--no-print-directory", "hermes-logs"], cwd=REPO,
                                   env=dict(e, COLOR=colour), capture_output=True, timeout=60)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn(b"neither HERMES_HOME nor HOME is set", r.stderr)
                self.assertEqual(r.stdout, b"")
                self.assertFalse((self.home / "args").exists())    # tail never ran
        self.assertFalse(Path("/.hermes").exists())

    def test_ctrl_c_stops_the_coloured_follow(self):
        before = self.snapshot()
        p, master = self.follow_pty()
        try:
            out = _read_until(master, lambda b: ANSI_B.sub(b"", b) == STRIPPED)
            os.killpg(p.pid, signal.SIGINT)    # what the terminal does on Ctrl-C
            p.wait(timeout=10)
            out += _read_until(master, lambda _: False, timeout=1)
        finally:
            _stop(p, master)
        self.assertNotEqual(p.returncode, 0)
        self.assertNotIn(b"router-log-colour.py", out)
        self.assertNotIn(b"KeyboardInterrupt", out)
        self.assertTrue(ANSI_B.sub(b"", out).startswith(STRIPPED))
        self.assertEqual(self.snapshot(), before)
        # nothing left running in the target's process group
        time.sleep(0.2)
        with self.assertRaises(ProcessLookupError):
            os.killpg(p.pid, 0)


if __name__ == "__main__":
    unittest.main()
