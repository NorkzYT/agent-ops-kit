"""Make-owned progress headings and the `clean` confirmation prompt.

Offline. Runs the real Makefile recipes for down, restart, pull, ps/status,
clean, claude-proxy-restart, ui-audit-install and ui-audit against stub
producers (COMPOSE=<stub>, stub systemctl / npm first on PATH); nothing touches
Docker, systemd, npm or the network. Checks that the producer's stdout bytes and
exit status are the target's, Make adds only make-ui.py lines on stderr, the
clean prompt keeps its text, `read -p` terminal gating and confirmation, and the
native colour-off switches appear only when colour is off.
"""
import os
import pty
import re
import select
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
ANSI = re.compile(r"\x1b\[[0-9;]*m")
BASE_ENV = {k: v for k, v in os.environ.items()
            if k not in ("COLOR", "NO_COLOR", "MAKEFLAGS", "MFLAGS", "S")}
BASE_ENV["TERM"] = "xterm"
PROMPT = "This deletes Honcho memory and the Ollama model. Type 'yes' to continue: "
NATIVE_OUT = b"NAME  STATUS\n\x1b[32mhoncho-api-1\x1b[0m  running \xff\npartial"

# target -> (heading, native command line in the dry run)
COMPOSE_TARGETS = {
    "down": ("==> Stopping the Docker half (data volumes are kept)", "down"),
    "restart": ("==> Restarting all containers", "restart"),
    "pull": ("==> Pulling images", "pull"),
    "ps": ("==> Container status", "ps"),
    "status": ("==> Container status", "ps"),
}
OK_LINES = {"down": "[OK] Docker half stopped", "restart": "[OK] Restart finished", "pull": "[OK] Images pulled"}


def pty_run(argv, env, stdin_tty=False, feed=b"", timeout=30):
    """Run argv with stdout+stderr (and optionally stdin) on a pty; return (rc, text)."""
    master, slave = pty.openpty()
    try:
        p = subprocess.Popen(argv, cwd=REPO, env=env, stdout=slave, stderr=slave,
                             stdin=slave if stdin_tty else subprocess.DEVNULL)
        os.close(slave)
        chunks, fed, deadline = [], not feed, time.monotonic() + timeout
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
                if not fed and b"continue:" in b"".join(chunks):
                    os.write(master, feed)
                    fed = True
            elif p.poll() is not None and not r:
                break
        p.wait(timeout=timeout)
        return p.returncode, b"".join(chunks).decode("utf-8", "replace").replace("\r\n", "\n")
    finally:
        os.close(master)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="make-native-progress-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.calls = self.tmp / "calls"
        self.out = self.tmp / "native-out"
        self.out.write_bytes(NATIVE_OUT)

    def stub(self, name, body=""):
        path = self.tmp / name
        path.write_text("#!/usr/bin/env bash\n"
                        f"printf '%s|%s|%s\\n' \"$PWD\" \"${{SYSTEMD_COLORS-unset}}\" \"$*\" >> '{self.calls}'\n"
                        f"cat '{self.out}'\n" + body)
        path.chmod(0o755)
        return path

    def recorded(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def make(self, *args, stdin=b"", **env):
        return subprocess.run(["make", "--no-print-directory", *args], cwd=REPO, input=stdin,
                              capture_output=True, env=dict(BASE_ENV, **env), timeout=60)

    def dry(self, *args, **env):
        return subprocess.run(["make", "-n", "--no-print-directory", *args], cwd=REPO, capture_output=True,
                              text=True, env=dict(BASE_ENV, **env), timeout=30).stdout


class ComposeTargetsTest(Base):
    def test_dry_run_keeps_the_native_command_and_adds_no_pipe(self):
        for t, (_, sub) in COMPOSE_TARGETS.items():
            with self.subTest(target=t):
                out = self.dry(t, "COMPOSE=docker compose")
                self.assertIn(f"docker compose {sub}", [l.rstrip() for l in out.splitlines()])
                self.assertNotRegex(out, r"(?<!\|)\|(?!\|)")
                self.assertNotIn("--ansi", out)
                self.assertIn("--ansi never", self.dry(t, "COMPOSE=docker compose", COLOR="0"))
                self.assertIn("--ansi never", self.dry(t, "COMPOSE=docker compose", NO_COLOR="1"))
                self.assertNotIn("--ansi", self.dry(t, "COMPOSE=docker compose", COLOR="1", NO_COLOR="1"))

    def test_captured_stdout_is_the_producers_and_headings_are_on_stderr(self):
        compose = self.stub("compose")
        for t, (heading, sub) in COMPOSE_TARGETS.items():
            with self.subTest(target=t):
                self.calls.unlink(missing_ok=True)
                r = self.make(t, f"COMPOSE={compose}")
                self.assertEqual((r.returncode, r.stdout), (0, NATIVE_OUT))
                want = heading + "\n" + (OK_LINES[t] + "\n" if t in OK_LINES else "")
                self.assertEqual(r.stderr.decode(), want)
                self.assertEqual(self.recorded(), [f"{REPO}|unset|{sub}"])

    def test_restart_service_heading_and_argument(self):
        compose = self.stub("compose")
        r = self.make("restart", f"COMPOSE={compose}", "S=honcho-api")
        self.assertEqual(r.returncode, 0)
        self.assertIn("==> Restarting honcho-api\n", r.stderr.decode())
        self.assertEqual(self.recorded(), [f"{REPO}|unset|restart honcho-api"])
        self.assertEqual(self.dry("restart", "S=it's").splitlines()[0],     # heading quoting survives a quote in S
                         "python3 scripts/make-ui.py step 'Restarting it'\\''s'")

    def test_failure_keeps_exit_status_stdout_and_skips_ok(self):
        compose = self.stub("compose", "exit 7\n")
        for t in COMPOSE_TARGETS:
            with self.subTest(target=t):
                r = self.make(t, f"COMPOSE={compose}")
                self.assertEqual((r.returncode, r.stdout), (2, NATIVE_OUT))
                err = r.stderr.decode()
                self.assertIn("Error 7", err)
                self.assertNotIn("[OK]", err)

    def test_colour_off_passes_ansi_never(self):
        compose = self.stub("compose")
        self.make("down", f"COMPOSE={compose}", COLOR="0")
        self.assertEqual(self.recorded(), [f"{REPO}|unset|--ansi never down"])

    def test_tty_heading_coloured_native_bytes_untouched(self):
        compose = self.stub("compose")
        rc, text = pty_run(["make", "--no-print-directory", "pull", f"COMPOSE={compose}"], BASE_ENV)
        self.assertEqual(rc, 0)
        self.assertIn("\x1b[1;36m==>\x1b[0m \x1b[1mPulling images\x1b[0m\n", text)
        self.assertIn("\x1b[32mhoncho-api-1\x1b[0m  running", text)     # producer's own colour
        self.assertIn("\x1b[32m[OK]\x1b[0m Images pulled", text)
        self.assertEqual(self.recorded(), [f"{REPO}|unset|pull"])     # no --ansi on a colour terminal


class CleanPromptTest(Base):
    def setUp(self):
        super().setUp()
        self.compose = self.stub("compose")

    def test_tty_decline_coloured_prompt_same_text_no_action(self):
        rc, text = pty_run(["make", "--no-print-directory", "clean", f"COMPOSE={self.compose}"], BASE_ENV,
                           stdin_tty=True, feed=b"no\n")
        self.assertEqual(rc, 0)
        self.assertIn("\x1b[1;33m" + PROMPT.rstrip() + "\x1b[0m ", text)
        self.assertIn(PROMPT + "no\n", ANSI.sub("", text))
        self.assertIn("[WARN]\x1b[0m aborted", text)
        self.assertEqual(self.recorded(), [])

    def test_tty_colour_off_prompt_is_plain(self):
        for env in ({"COLOR": "0"}, {"NO_COLOR": "1"}, {"TERM": "dumb"}):
            with self.subTest(env=env):
                rc, text = pty_run(["make", "--no-print-directory", "clean", f"COMPOSE={self.compose}"],
                                   dict(BASE_ENV, **env), stdin_tty=True, feed=b"nope\n")
                self.assertEqual(rc, 0)
                self.assertNotRegex(text, r"\x1b\[")
                self.assertIn(PROMPT + "nope\n[WARN] aborted\n", text)
        self.assertEqual(self.recorded(), [])

    def test_piped_decline_shows_no_prompt_and_runs_nothing(self):
        for env in ({}, {"COLOR": "1"}):
            with self.subTest(env=env):
                r = self.make("clean", f"COMPOSE={self.compose}", stdin=b"no\n", **env)
                self.assertEqual((r.returncode, r.stdout), (0, b""))
                self.assertEqual(ANSI.sub("", r.stderr.decode()), "[WARN] aborted\n")
        self.assertEqual(self.recorded(), [])

    def test_piped_eof_still_fails_before_any_action(self):
        r = self.make("clean", f"COMPOSE={self.compose}", stdin=b"")
        self.assertEqual(r.returncode, 2)
        self.assertIn("Error 1", r.stderr.decode())
        self.assertNotIn("aborted", r.stderr.decode())
        self.assertEqual(self.recorded(), [])

    def test_piped_yes_runs_only_the_stub_down_v_with_native_stdout(self):
        r = self.make("clean", f"COMPOSE={self.compose}", stdin=b"yes\n")
        self.assertEqual((r.returncode, r.stdout), (0, NATIVE_OUT))
        self.assertEqual(r.stderr.decode(), "==> Stopping the Docker half and deleting its volumes\n")
        self.assertEqual(self.recorded(), [f"{REPO}|unset|down -v"])
        fail = self.stub("compose-fail", "exit 5\n")
        r = self.make("clean", f"COMPOSE={fail}", stdin=b"yes\n")
        self.assertEqual(r.returncode, 2)
        self.assertIn("Error 5", r.stderr.decode())

    def test_dry_run_keeps_prompt_and_destructive_command(self):
        out = self.dry("clean", "COMPOSE=docker compose")
        self.assertIn('p="' + PROMPT.rstrip() + '"', out)
        self.assertIn('read -r -p "$p " a;', out)
        self.assertIn('if [[ "$a" == "yes" ]]; then', out)
        self.assertIn("; docker compose down -v; else", out)


class SystemdAndNpmTest(Base):
    def path_env(self, **env):
        return dict(env, PATH=f"{self.tmp}:{BASE_ENV['PATH']}")

    def test_claude_proxy_restart(self):
        self.stub("systemctl")
        r = self.make("claude-proxy-restart", **self.path_env())
        self.assertEqual((r.returncode, r.stdout), (0, NATIVE_OUT + NATIVE_OUT))
        self.assertEqual(r.stderr.decode(), "==> Restarting claude-max-proxy.service\n")
        self.assertEqual(self.recorded(), [
            f"{REPO}|unset|--user restart claude-max-proxy.service claude-hermes-bridge.service",
            f"{REPO}|unset|--user --no-pager --lines=0 status claude-max-proxy.service claude-hermes-bridge.service"])

    def test_claude_proxy_restart_colour_off_and_failure(self):
        self.stub("systemctl", 'case "$*" in *restart*) exit 4;; esac\n')
        r = self.make("claude-proxy-restart", **self.path_env(COLOR="0"))
        self.assertEqual(r.returncode, 2)
        self.assertIn("Error 4", r.stderr.decode())
        self.assertEqual(self.recorded(), [f"{REPO}|0|--user restart claude-max-proxy.service claude-hermes-bridge.service"])   # status not run

    def test_ui_audit_install(self):
        self.stub("npm")
        pilot = REPO / "tools" / "ui-audit-pilot"
        r = self.make("ui-audit-install", **self.path_env())
        self.assertEqual((r.returncode, r.stdout), (0, NATIVE_OUT))
        self.assertEqual(r.stderr.decode(), "==> Installing the UI-audit pilot deps (npm ci --ignore-scripts)\n"
                                            "[OK] UI-audit pilot deps installed\n")
        self.assertEqual(self.recorded(), [f"{pilot}|unset|ci --ignore-scripts --no-audit --no-fund"])
        self.calls.unlink()
        self.stub("npm", "exit 9\n")
        r = self.make("ui-audit-install", **self.path_env(NO_COLOR="1"))
        self.assertEqual(r.returncode, 2)
        self.assertIn("Error 9", r.stderr.decode())
        self.assertNotIn("[OK]", r.stderr.decode())
        self.assertEqual(self.recorded(), [f"{pilot}|unset|ci --ignore-scripts --no-audit --no-fund --color=false"])

    def test_ui_audit_runs_every_step_and_keeps_last_failure(self):
        self.stub("npm", 'case "$*" in *audit:lhci) exit 3;; *audit:impeccable) exit 2;; esac\n')
        pilot = REPO / "tools" / "ui-audit-pilot"
        r = self.make("ui-audit", **self.path_env())
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stdout, NATIVE_OUT * 3)
        err = r.stderr.decode()
        self.assertTrue(err.startswith("==> ui-audit: axe\n==> ui-audit: lhci\n==> ui-audit: impeccable\n"
                                       "[WARN] ui-audit finished with exit 2 (2 = seeded findings)\n"), err)
        self.assertIn("Error 2", err)
        self.assertEqual(self.recorded(), [f"{pilot}|unset|run --silent audit:{s}" for s in ("axe", "lhci", "impeccable")])

    def test_ui_audit_success_and_lhci_only_failure(self):
        self.stub("npm")
        r = self.make("ui-audit", **self.path_env())
        self.assertEqual((r.returncode, r.stdout), (0, NATIVE_OUT * 3))
        self.assertTrue(r.stderr.decode().endswith("[OK] ui-audit finished\n"))
        self.stub("npm", 'case "$*" in *audit:lhci) exit 3;; esac\n')
        r = self.make("ui-audit", **self.path_env())
        self.assertEqual(r.returncode, 2)
        self.assertIn("exit 3", r.stderr.decode())
        self.assertIn("Error 3", r.stderr.decode())

    def test_dry_runs(self):
        self.assertIn("\ncd tools/ui-audit-pilot && npm ci --ignore-scripts --no-audit --no-fund\n",
                      self.dry("ui-audit-install"))
        self.assertIn("npm ci --ignore-scripts --no-audit --no-fund --color=false", self.dry("ui-audit-install", COLOR="0"))
        out = self.dry("ui-audit")
        self.assertIn("cd tools/ui-audit-pilot && rc=0; for s in axe lhci impeccable; do ", out)
        self.assertIn("npm run --silent audit:$s || rc=$?; done;", out)
        self.assertTrue(out.rstrip().endswith("exit $rc"))
        self.assertNotIn("--color", self.dry("ui-audit", COLOR="0"))
        out = self.dry("claude-proxy-restart", COLOR="0")
        self.assertIn("SYSTEMD_COLORS=0 systemctl --user restart claude-max-proxy.service claude-hermes-bridge.service && "
                      "SYSTEMD_COLORS=0 systemctl --user --no-pager --lines=0 status claude-max-proxy.service claude-hermes-bridge.service", out)
        self.assertNotIn("SYSTEMD_COLORS", self.dry("claude-proxy-restart"))


if __name__ == "__main__":
    unittest.main()
