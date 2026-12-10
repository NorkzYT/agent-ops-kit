"""Offline check of the TTY-only status colour in knowledge-refresh.sh, install-hermes-devtest.sh
and hermes-runtime-patch.sh: on a pseudo-terminal the human status labels carry SGR codes; through
a pipe (COLOR=1 included) the bytes are plain, and stripping the codes from the terminal output
gives exactly the piped text. Exit codes match. Temp dirs only: no ~/.hermes, no sudo, no network.

tool-pilots.sh and ui-audit-project.sh (PilotColour): the MISSING: label is terminal-only like the
labels above; the [agent-ops-kit] / [agent-ops-kit][error] prefixes follow the lib.sh Make status
rule, so COLOR=1 paints them into a pipe too. node, npm, Chrome and FFmpeg are stubs; no npm, no
browser, no network.
"""
import os
import pty
import re
import select
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SGR = re.compile(rb"\x1b\[[0-9;]*m")


def run_pipe(argv, env):
    p = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=120, cwd=REPO)
    return p.returncode, p.stdout, p.stderr


def run_pty(argv, env):
    """stdout and stderr both on one pseudo-terminal; returns (rc, bytes with CRLF folded to LF)."""
    master, slave = pty.openpty()
    p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=slave, stderr=slave, env=env, cwd=REPO)
    os.close(slave)
    out = b""
    while True:
        r, _, _ = select.select([master], [], [], 120)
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
    os.close(master)
    return p.wait(timeout=120), out.replace(b"\r\n", b"\n")


class StatusColour(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="status-colour-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.env = {k: v for k, v in os.environ.items() if k not in ("COLOR", "NO_COLOR", "GIT_DIR")}
        self.env.update(TERM="xterm", HOME=str(self.tmp / "home"), TMPDIR=str(self.tmp))
        (self.tmp / "home").mkdir()

    def check(self, argv, env_extra, painted, order_free=False):
        env = dict(self.env, **env_extra)
        rc_p, out, err = run_pipe(argv, env)
        rc_c, f_out, f_err = run_pipe(argv, dict(env, COLOR="1"))
        rc_t, tty = run_pty(argv, env)
        self.assertNotIn(b"\x1b", out + err, "pipe output must stay plain")
        self.assertEqual(rc_p, rc_t)
        self.assertEqual(rc_p, rc_c)
        self.assertNotIn(b"\x1b", f_out + f_err, "COLOR=1 must not colour a pipe")
        for seq in painted:
            self.assertIn(seq, tty)
        plain = SGR.sub(b"", tty)
        if order_free:  # stdout and stderr interleave on one terminal
            self.assertEqual(sorted(plain.splitlines()), sorted((out + err).splitlines()))
        else:
            self.assertEqual(plain, out + err)
        for off in ({"COLOR": "0"}, {"NO_COLOR": "1"}, {"TERM": "dumb"}):
            rc_o, tty_off = run_pty(argv, dict(env, **off))
            self.assertNotIn(b"\x1b", tty_off, off)
            self.assertEqual(rc_o, rc_p)
        return rc_p, out, err

    def test_devtest_status_labels(self):
        rc, out, _ = self.check(
            ["bash", "scripts/install-hermes-devtest.sh", "status"],
            {"HERMES_DEVTEST_DEST_RUNNER": str(self.tmp / "runner"), "HERMES_DEVTEST_DEST_DIR": str(self.tmp / "etc")},
            [b"installed runner:  \x1b[1;31mmissing\x1b[0m\n", b"\x1b[1;31mNOT INSTALLED / not trusted\x1b[0m"])
        self.assertEqual(rc, 1)
        self.assertIn(b"state:             NOT INSTALLED / not trusted (dev_test_run unavailable)\n", out)

    def test_devtest_plan_refusal_on_stderr(self):
        rc, _, err = self.check(
            ["bash", "scripts/install-hermes-devtest.sh", "plan"],
            {"HERMES_DEVTEST_DEST_RUNNER": str(self.tmp / "runner"), "HERMES_DEVTEST_DEST_DIR": str(self.tmp / "etc"),
             "SUDO": "/bin/false"},
            [b"\x1b[1;31mREJECTED:\x1b[0m ", b"\x1b[1mNothing is installed.\x1b[0m "], order_free=True)
        self.assertEqual(rc, 1)
        self.assertIn(b"REJECTED: ", err)

    def test_runtime_patch_error_label(self):
        rc, out, err = self.check(
            ["bash", "scripts/hermes-runtime-patch.sh", "status", "--src", str(self.tmp / "absent")], {},
            [b"\x1b[1;31m"])
        self.assertEqual(rc, 2)
        self.assertEqual(out, b"")

    def _library(self):
        books, seeds, hh = self.tmp / "books", self.tmp / "profiles", self.tmp / "hermes"
        (books / "edu" / "Listed").mkdir(parents=True)
        (books / "edu" / "Listed" / "a.md").write_text("listed\n")
        (books / "edu" / "Loose").mkdir(parents=True)
        (books / "edu" / "Loose" / "b.md").write_text("loose\n")
        (seeds / "alpha").mkdir(parents=True)
        (seeds / "alpha" / "knowledge-sources.txt").write_text("edu/Listed\nedu/Gone\n")
        (hh / "profiles" / "alpha").mkdir(parents=True)
        (self.tmp / "ignore.txt").write_text("")
        return {"BOOKS_ROOT": str(books), "KNOWLEDGE_ROOT": str(self.tmp / "knowledge"), "PROFILES_DIR": str(seeds),
                "HERMES_HOME": str(hh), "KNOWLEDGE_IGNORE": str(self.tmp / "ignore.txt"),
                "KNOWLEDGE_CONVERT": "0"}

    def test_knowledge_inventory_headings(self):
        rc, out, _ = self.check(
            ["bash", "scripts/knowledge-refresh.sh", "--inventory"], self._library(),
            [b"\x1b[1m== knowledge refresh report ==\x1b[0m\n",
             b"\x1b[33mMissing manifest sources (1):\x1b[0m listed",
             b"\x1b[32mStaged without a manifest source (0):\x1b[0m files",
             b"\x1b[33mUncategorized (1):\x1b[0m books"], order_free=True)
        self.assertEqual(rc, 0)
        self.assertIn(b"Uncategorized (1): books in the library", out)

    def test_knowledge_refresh_status_column(self):
        env = self._library()
        rc_p, out, _ = run_pipe(["bash", "scripts/knowledge-refresh.sh", "alpha"], dict(self.env, **env))
        self.assertNotIn(b"\x1b", out)
        self.assertRegex(out, rb"\nalpha {24}updated {8}\S")  # plain, column-aligned row
        # reset the staged and installed copies so the terminal run sees the same state
        shutil.rmtree(self.tmp / "knowledge")
        shutil.rmtree(self.tmp / "hermes" / "profiles" / "alpha")
        (self.tmp / "hermes" / "profiles" / "alpha").mkdir()
        rc_t, tty = run_pty(["bash", "scripts/knowledge-refresh.sh", "alpha"], dict(self.env, **env))
        self.assertEqual(rc_p, rc_t)
        # the fixture lists a missing book (edu/Gone), so staging is partial (exit 3):
        # the STATUS cell is yellow, not green; words and alignment unchanged
        self.assertIn(b"\x1b[1;33mupdated       \x1b[0m ", tty)
        self.assertNotIn(b"\x1b[1;32mupdated", tty)
        self.assertIn(b"\x1b[1;36mNext:\x1b[0m /learn is NOT run automatically.", tty)


PFX = b"\x1b[36m[agent-ops-kit]\x1b[0m "
ERR = b"\x1b[1;31m[agent-ops-kit][error]\x1b[0m "
MISS = b"\x1b[1;31mMISSING:\x1b[0m "
RUN_ID = re.compile(rb"\d{8}T\d{6}Z-\d+")


class PilotColour(unittest.TestCase):
    """tool-pilots.sh / ui-audit-project.sh with every external command stubbed."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pilot-colour-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        bin_ = self.tmp / "bin"
        bin_.mkdir()
        stubs = {
            "node": '[ "$1" = --version ] && { echo "${STUB_NODE_VERSION:-v24.1.0}"; exit 0; }\n'
                    'echo "node $*" >>"$STUB_LOG"\n'
                    '[ "$1" = -e ] && { echo "${STUB_PINS:-ok}"; exit 0; }\n'
                    # ui-audit runners: native output with its own colour, passed through untouched
                    'printf \'runner %s \\033[32mnative\\033[0m\\n\' "$1"\n'
                    'r="${1#scripts/run-}"; r="${r%.mjs}"; eval "exit \\${STUB_EXIT_$r:-0}"\n',
            "npm": '[ "$1" = --version ] && { echo 11.0.0; exit 0; }\necho "npm $*" >>"$STUB_LOG"\nexit 0\n',
            "chrome": 'echo "Google Chrome 137.0.0.0"\n',
            "ffmpeg": "exit 0\n",
        }
        for name, body in stubs.items():
            f = bin_ / name
            f.write_text("#!/bin/sh\n" + body)
            f.chmod(0o755)
        # Copies of the scripts so tools/<tool>/ is a temp tree (node_modules marker for ui-audit).
        kit = self.tmp / "kit"
        (kit / "scripts").mkdir(parents=True)
        for f in ("tool-pilots.sh", "ui-audit-project.sh", "lib.sh"):
            shutil.copy(REPO / "scripts" / f, kit / "scripts" / f)
        (kit / "tools" / "ui-audit-pilot" / "node_modules").mkdir(parents=True)
        (kit / "tools" / "hyperframes-marketing").mkdir(parents=True)
        self.kit = kit
        self.log = self.tmp / "stub.log"
        self.log.write_text("")
        (self.tmp / "home").mkdir()
        drop = ("COLOR", "NO_COLOR", "TOOLS", "TOOL_PILOTS_ALLOW_DOWNLOADS", "PROJECT", "PAGES", "OUT")
        self.env = {k: v for k, v in os.environ.items() if k not in drop}
        self.env.update(TERM="xterm", HOME=str(self.tmp / "home"), TMPDIR=str(self.tmp),
                        PATH=f"{bin_}:/usr/bin:/bin", STUB_LOG=str(self.log),
                        UI_AUDIT_CHROME=str(bin_ / "chrome"), MARKETING_CHROME=str(bin_ / "chrome"))

    def matrix(self, script, args, env_extra, rc):
        """Pipe, COLOR=1 pipe, PTY and PTY with colour off: same exit code everywhere; the PTY text
        minus SGR equals the piped text (run ids normalised). Returns (out, err, forced_out, forced_err, tty)."""
        argv = ["bash", str(self.kit / "scripts" / script), *args]
        env = dict(self.env, **env_extra)
        norm = lambda b: RUN_ID.sub(b"RID", b)
        rc_p, out, err = run_pipe(argv, env)
        rc_c, f_out, f_err = run_pipe(argv, dict(env, COLOR="1"))
        rc_t, tty = run_pty(argv, env)
        self.assertEqual((rc_p, rc_c, rc_t), (rc, rc, rc))
        self.assertNotIn(b"\x1b[1;31m", out + err, "colour labels/prefixes must stay off a pipe")
        self.assertNotIn(b"\x1b[36m", out + err)
        self.assertNotIn(MISS, f_out, "COLOR=1 must not force the MISSING: label into a pipe")
        self.assertEqual(norm(SGR.sub(b"", f_out + f_err)), norm(SGR.sub(b"", out + err)))
        plain = norm(SGR.sub(b"", tty))
        # SGR is stripped on both sides: the ui-audit runner stub draws its own (native) colour
        self.assertEqual(sorted(plain.splitlines()), sorted(norm(SGR.sub(b"", out + err)).splitlines()))
        for off in ({"COLOR": "0"}, {"NO_COLOR": "1"}, {"TERM": "dumb"}):
            rc_o, tty_off = run_pty(argv, dict(env, **off))
            self.assertEqual(rc_o, rc, off)
            self.assertNotIn(b"\x1b[1;31m", tty_off, off)
            self.assertNotIn(b"\x1b[36m", tty_off, off)
            self.assertEqual(sorted(norm(SGR.sub(b"", tty_off)).splitlines()), sorted(plain.splitlines()), off)
        return out, err, f_out, f_err, tty

    def test_tool_pilots_missing_label(self):
        out, err, f_out, _, tty = self.matrix(
            "tool-pilots.sh", ["check"],
            {"STUB_NODE_VERSION": "v20.11.0", "STUB_PINS": "mismatch axe-core 4.0.0 != 4.14.1"}, 1)
        self.assertEqual(err, b"")
        # plain bytes pinned: padding, version, path and copyable command untouched
        self.assertIn(b"  node         MISSING: found v20.11.0, need Node 22+ on PATH\n", out)
        stale = (b"MISSING: mismatch axe-core 4.0.0 != 4.14.1 (stale: TOOL_PILOTS_ALLOW_DOWNLOADS=1 make "
                 b"tool-pilots-install; npm ci replaces node_modules from the lockfile)\n")
        self.assertIn(b"  ui-audit     " + stale, out)
        self.assertIn(b"  hyperframes  " + stale, out)
        self.assertIn(b"  node         " + MISS + b"found v20.11.0, need Node 22+ on PATH\n", tty)
        self.assertIn(b"  ui-audit     " + MISS + b"mismatch axe-core", tty)
        self.assertIn(PFX + b"prerequisites\n", tty)
        self.assertIn(b"  npm          11.0.0\n", tty)  # ok rows unpainted
        self.assertIn(PFX + b"prerequisites\n", f_out)  # lib.sh prefix: COLOR=1 forces
        self.assertIn(b"  node         MISSING: found", f_out)

    def test_tool_pilots_ok_has_no_label(self):
        out, _, _, _, tty = self.matrix("tool-pilots.sh", ["check"], {}, 0)
        self.assertNotIn(b"MISSING", out)
        self.assertIn(b"  ui-audit     installed, pins match (" + str(self.kit).encode()
                      + b"/tools/ui-audit-pilot/node_modules)\n", out)
        self.assertIn(PFX + b"project-local deps\n", tty)
        self.assertEqual(self.log.read_text().count("npm "), 0)

    def test_tool_pilots_unknown_tool_exit_2(self):
        out, err, _, f_err, tty = self.matrix("tool-pilots.sh", ["check"], {"TOOLS": "bad tool"}, 2)
        self.assertEqual(out, b"")
        self.assertEqual(err, b"[agent-ops-kit][error] unknown tool bad\\ tool (supported: ui-audit, hyperframes)\n")
        self.assertIn(ERR + b"unknown tool bad\\ tool (supported", tty)
        self.assertTrue(f_err.startswith(ERR), f_err)

    def test_tool_pilots_install_without_opt_in_exit_2(self):
        out, err, _, f_err, tty = self.matrix("tool-pilots.sh", ["install"], {}, 2)
        self.assertEqual(out, b"")
        self.assertTrue(err.startswith(b"[agent-ops-kit][error] install downloads the pinned packages from "
                                       b"https://registry.npmjs.org/\n  into tools/<tool>/node_modules"), err)
        self.assertIn(b"  Re-run with the explicit opt-in:  TOOL_PILOTS_ALLOW_DOWNLOADS=1 make tool-pilots-install\n", err)
        self.assertIn(ERR + b"install downloads", tty)
        self.assertIn(b"\n  Re-run with the explicit opt-in:  TOOL_PILOTS_ALLOW_DOWNLOADS=1 make tool-pilots-install\n", tty)
        self.assertTrue(f_err.startswith(ERR), f_err)
        self.assertNotIn("npm ", self.log.read_text())

    def test_tool_pilots_install_prereq_failure_exit_1(self):
        out, err, _, _, tty = self.matrix(
            "tool-pilots.sh", ["install"], {"TOOL_PILOTS_ALLOW_DOWNLOADS": "1", "STUB_NODE_VERSION": "v18.0.0"}, 1)
        self.assertIn(b"  node         MISSING: found v18.0.0", out)
        self.assertEqual(err, b"[agent-ops-kit][error] prerequisites missing; nothing installed\n")
        self.assertIn(MISS, tty)
        self.assertIn(ERR + b"prerequisites missing", tty)
        self.assertNotIn("npm ", self.log.read_text())

    def test_ui_audit_project_requires_project_exit_2(self):
        out, err, _, f_err, tty = self.matrix("ui-audit-project.sh", [], {}, 2)
        self.assertEqual((out, err), (b"", b"[agent-ops-kit][error] PROJECT=/absolute/path/to/static/site is required\n"))
        self.assertEqual(tty, ERR + b"PROJECT=/absolute/path/to/static/site is required\n")
        self.assertEqual(f_err, ERR + b"PROJECT=/absolute/path/to/static/site is required\n")
        self.assertEqual(self.log.read_text(), "")

    def test_ui_audit_project_run_id_and_exit_codes(self):
        native = b"runner scripts/run-%s.mjs \x1b[32mnative\x1b[0m\n"
        for extra, rc in (({}, 0), ({"STUB_EXIT_axe": "2"}, 2), ({"STUB_EXIT_lhci": "1", "STUB_EXIT_impeccable": "2"}, 1)):
            with self.subTest(rc=rc):
                out, err, f_out, _, tty = self.matrix("ui-audit-project.sh", [], dict(extra, PROJECT="/srv/site"), rc)
                self.assertEqual(err, b"")
                # runner output is passed through byte for byte, colour off included
                self.assertEqual(out.count(b"\x1b[32mnative\x1b[0m"), 3)
                self.assertIn(native % b"axe", out)
                last = out.splitlines(keepends=True)[-1]
                self.assertRegex(last, rb"^\[agent-ops-kit\] run id (\d{8}T\d{6}Z-\d+) \(reports in <OUT>/\1/\)\n$")
                self.assertRegex(tty, rb"\x1b\[36m\[agent-ops-kit\]\x1b\[0m run id (\S+) \(reports in <OUT>/\1/\)\n$")
                self.assertTrue(f_out.splitlines(keepends=True)[-1].startswith(PFX + b"run id "))
                _, tty_off = run_pty(["bash", str(self.kit / "scripts" / "ui-audit-project.sh")],
                                     dict(self.env, PROJECT="/srv/site", COLOR="0", **extra))
                self.assertIn(native % b"lhci", tty_off)


if __name__ == "__main__":
    unittest.main()
