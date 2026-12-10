"""HyperFrames marketing render/gate colour: scripts/term_style.mjs and the real render-campaign.mjs entry point.

Offline: no browser, no network, no installs. The gate paths run the real entry point on the sample and
the unlicensed fixture (--gates-only / denied before render). The render-log boundary runs the real entry
point from a temp copy of the repo layout with a stub `hyperframes` CLI in its node_modules, so nothing is
written into the checkout.

Checked: the Node rule matches scripts/term_style.py per stream (COLOR=1/0, NO_COLOR incl. whitespace,
TERM=dumb, TTY vs pipe); only headings, the ✓/✗ markers and the "!" warning label are painted; stripping
the escapes gives the plain output exactly; streams and exit codes are unchanged; written files (project,
fonts, tone, provenance/manifest JSON) and the renderer's own log bytes are identical with colour on or
off; the renderer child env (an allowlist, so inherited COLOR never reaches it) carries NO_COLOR=1 plus a
defensive COLOR=0 pin; the existing Node suite passes with COLOR=1 inherited; the run() helper is bounded
by one overall deadline even when a (grand)child hangs holding its output open.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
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
TOOL = REPO / "tools" / "hyperframes-marketing"
ENTRY = TOOL / "scripts" / "render-campaign.mjs"
TS_MJS = REPO / "scripts" / "term_style.mjs"
NODE = shutil.which("node")
ANSI = re.compile(r"\x1b\[([0-9;]*)m")


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ts = _load("term_style_reference_node", REPO / "scripts" / "term_style.py")
ALLOWED = set(ts.TOKENS.values()) | {"0"}


def node_major():
    if not NODE:
        return 0
    out = subprocess.run([NODE, "-p", "process.versions.node"], capture_output=True, text=True, timeout=30).stdout
    return int(out.split(".")[0] or 0)


# package.json engines: node >= 22.
NODE_OK = node_major() >= 22
FFMPEG = shutil.which("ffmpeg") is not None
# The run() deadline tests need only a POSIX shell and sleep(1); node/ffmpeg absence must not skip them.
SHELL_OK = shutil.which("sh") is not None and shutil.which("sleep") is not None


def env(**extra):
    e = {k: v for k, v in os.environ.items() if k not in ("COLOR", "NO_COLOR", "TERM", "NODE_OPTIONS")}
    e["TERM"] = "xterm"
    e.update(extra)
    return e


def strip(text):
    return ANSI.sub("", text)


REAP_GRACE = 5  # seconds allowed to reap the killed process group after the overall deadline


def run(argv, env, cwd=None, out_tty=False, err_tty=False, merged=False, timeout=120):
    """Run argv with stdout/stderr each on a pipe or its own pseudo-terminal; merged=True shares one sink
    (a pty when out_tty, else a pipe). Returns (rc, stdout text, stderr text).

    One monotonic deadline bounds the whole call (reads and wait together). The child runs in its own
    session; on the deadline its whole process group is killed (so a grandchild holding a pipe open cannot
    keep the read loop alive), reaped within REAP_GRACE, and subprocess.TimeoutExpired is raised."""
    deadline = time.monotonic() + timeout
    masters, sinks, p = {}, {}, None
    slaves = []  # every pty slave fd created here; closed exactly once on every path (incl. a failed openpty)
    bufs = {"out": [], "err": []}
    dec = lambda k: b"".join(bufs[k]).decode("utf-8", "replace").replace("\r\n", "\n")  # noqa: E731
    try:
        if merged:
            if out_tty:
                m, s = pty.openpty()
                masters["out"] = m
                slaves.append(s)
                sinks["out"], sinks["err"] = s, s
            else:
                sinks["out"], sinks["err"] = subprocess.PIPE, subprocess.STDOUT
        else:
            for key, tty in (("out", out_tty), ("err", err_tty)):
                if tty:
                    m, s = pty.openpty()
                    masters[key] = m
                    slaves.append(s)
                    sinks[key] = s
                else:
                    sinks[key] = subprocess.PIPE
        try:
            p = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=sinks["out"],
                                 stderr=sinks["err"], start_new_session=True)
        finally:
            while slaves:  # the parent never reads the slave side; close it so EOF/EIO reaches the master
                os.close(slaves.pop())
        pipes = {k: getattr(p, "stdout" if k == "out" else "stderr") for k in ("out", "err")}
        live = {m: k for k, m in masters.items()}
        live.update({pp.fileno(): k for k, pp in pipes.items() if pp is not None})
        while live:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            for fd in select.select(list(live), [], [], remaining)[0]:
                try:
                    data = os.read(fd, 65536)
                except OSError:
                    data = b""
                if not data:
                    del live[fd]
                else:
                    bufs[live[fd]].append(data)
        if not live:
            try:
                p.wait(timeout=max(0.0, deadline - time.monotonic()))
                return p.returncode, dec("out"), dec("err")
            except subprocess.TimeoutExpired:
                pass
        raise subprocess.TimeoutExpired(argv, timeout, output=dec("out"), stderr=dec("err"))
    finally:
        if p is not None and p.returncode is None:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                p.wait(timeout=REAP_GRACE)
            except subprocess.TimeoutExpired:
                pass
        while slaves:  # only non-empty when openpty/Popen setup raised before the post-Popen close
            os.close(slaves.pop())
        for m in masters.values():
            os.close(m)
        if p is not None:
            for pp in (p.stdout, p.stderr):
                if pp is not None:
                    pp.close()


def snapshot(root: Path):
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def seed_tone(work: Path):
    """Pre-place the sample tone so ffmpeg (third-party, its stderr inherited and run-specific) does not run."""
    wav = work / "assets" / "audio" / "sample-tone.wav"
    wav.parent.mkdir(parents=True)
    wav.write_bytes(b"RIFF-test")


def codes(text):
    return set(ANSI.findall(text))


@unittest.skipUnless(NODE_OK, "node >= 22 (package.json engines) not on PATH")
class RuleParityTest(unittest.TestCase):
    PROBE = ("import {wantColor} from %s;"
             "process.stdout.write(`${+wantColor(process.stdout)}${+wantColor(process.stderr)}`)")
    MATRIX = [{}, {"COLOR": "1"}, {"COLOR": "0"}, {"NO_COLOR": "1"}, {"NO_COLOR": "0"}, {"NO_COLOR": ""},
              {"NO_COLOR": " "}, {"NO_COLOR": "\t"}, {"TERM": "dumb"}, {"COLOR": "1", "NO_COLOR": "1"},
              {"COLOR": "0", "TERM": "xterm"}, {"COLOR": "yes"}, {"COLOR": ""}]

    class Stream:
        def __init__(self, tty):
            self.tty = tty

        def isatty(self):
            return self.tty

    def node(self, code, e, **kw):
        return run([NODE, "--input-type=module", "-e", code], e, **kw)

    def test_tokens_and_paint_match_python(self):
        url = json.dumps(TS_MJS.as_uri())
        code = (f"import {{TOKENS, style, paint}} from {url};"
                "const on = style(null, {}, true), off = style(null, {}, false);"
                "const r = {tokens: TOKENS, on: {}, off: {}, empty: on.ok(''), pipeDefault: style({isTTY: false}, {}).on};"
                "for (const k of Object.keys(TOKENS)) { r.on[k] = on[k]('x y'); r.off[k] = off[k]('x y'); }"
                "process.stdout.write(JSON.stringify(r))")
        rc, out, err = self.node(code, env())
        self.assertEqual(rc, 0, err)
        got = json.loads(out)
        self.assertEqual(got["tokens"], ts.TOKENS)
        for name, c in ts.TOKENS.items():
            self.assertEqual(got["on"][name], ts.paint("x y", c, True))
            self.assertEqual(got["off"][name], "x y")
        self.assertEqual(got["empty"], "")
        self.assertIs(got["pipeDefault"], False)

    def test_per_stream_matrix_matches_python_on_tty_and_pipe(self):
        probe = self.PROBE % json.dumps(TS_MJS.as_uri())
        base = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "/")}
        for e in self.MATRIX:
            for out_tty, err_tty in ((False, False), (True, True), (False, True), (True, False)):
                with self.subTest(env=e, out_tty=out_tty, err_tty=err_tty):
                    full = dict(base, **e)
                    rc, out, err = self.node(probe, full, out_tty=out_tty, err_tty=err_tty)
                    self.assertEqual(rc, 0, err)
                    want = "".join(str(int(ts.want_color(self.Stream(t), full))) for t in (out_tty, err_tty))
                    self.assertEqual(out, want)


@unittest.skipUnless(NODE_OK, "node >= 22 (package.json engines) not on PATH")
class GatesEntryPointTest(unittest.TestCase):
    """Real entry point, --gates-only on the sample (plus one unused provenance record → a warning)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hf-colour-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        prov = json.loads((TOOL / "props" / "sample.provenance.json").read_text())
        for a in prov["assets"]:
            if a.get("localSource"):
                a["localSource"] = str((TOOL / "props" / a["localSource"]).resolve())
        prov["assets"].append(dict(prov["assets"][0], id="aud_unused"))
        self.prov = self.tmp / "prov.json"
        self.prov.write_text(json.dumps(prov))
        self.work = self.tmp / "w"

    def argv(self, *extra):
        return [NODE, str(ENTRY), "--provenance", str(self.prov), "--assets", str(self.work / "assets"),
                "--out", str(self.work / "out"), "--gates-only", *extra]

    def fresh(self, **kw):
        shutil.rmtree(self.work, True)
        if kw.pop("tone", True):
            seed_tone(self.work)
        r = run(self.argv(*kw.pop("extra", ())), kw.pop("env"), cwd=str(self.tmp), **kw)
        return r, snapshot(self.work)

    def test_tty_paints_labels_only_and_strips_to_the_plain_output(self):
        (rc0, plain, _), files0 = self.fresh(env=env(), merged=True)
        self.assertEqual(rc0, 0, plain)
        self.assertNotIn("\x1b", plain)
        (rc1, coloured, _), files1 = self.fresh(env=env(), merged=True, out_tty=True)
        self.assertEqual(rc1, 0, coloured)
        self.assertEqual(strip(coloured), plain)
        self.assertLessEqual(codes(coloured), ALLOWED)
        step, ok, warn = (f"\x1b[{ts.TOKENS[k]}m" for k in ("step", "ok", "warn"))
        self.assertIn(f"{step}== Claims / evidence gate ==\x1b[0m\n", coloured)
        self.assertIn(f"{step}== Project asset gate 16:9 ==\x1b[0m\n  {ok}✓ passed\x1b[0m", coloured)
        self.assertIn(f'  {warn}!\x1b[0m provenance record "aud_unused" is unused by this video\n', coloured)
        self.assertIn(f"{ok}gates passed\x1b[0m; no render requested (--gates-only)\n", coloured)
        # Paths stay plain lines.
        self.assertIn(f"\n  {self.work / 'out' / 'project.16x9'}\n", coloured)
        # Written files: same set, same bytes, no escapes.
        self.assertEqual(files0, files1)
        self.assertIn("out/provenance.json", files1)
        self.assertIn("out/project.16x9/index.html", files1)
        for p in (self.work / "out").rglob("*.json"):
            self.assertNotIn(b"\x1b", p.read_bytes())

    @unittest.skipUnless(FFMPEG, "ffmpeg required for tone generation")
    def test_tone_generation_heading(self):
        # ffmpeg's own stderr passes through untouched; only our stdout heading is checked.
        (rc, out, _), files = self.fresh(env=env(), out_tty=True, tone=False)
        self.assertEqual(rc, 0)
        self.assertIn(f"\x1b[{ts.TOKENS['step']}m== Generating rights-clean tone (9s) ==\x1b[0m\n", out)
        self.assertIn("assets/audio/sample-tone.wav", files)
        (rc, out, _), _ = self.fresh(env=env(), tone=False)
        self.assertEqual(rc, 0)
        self.assertIn("\n== Generating rights-clean tone (9s) ==\n", out)

    def test_switches_and_forced_colour(self):
        (_, plain, _), files0 = self.fresh(env=env(), merged=True)
        for e in ({"COLOR": "0"}, {"NO_COLOR": "1"}, {"NO_COLOR": " "}, {"TERM": "dumb"}):
            with self.subTest(tty_off=e):
                (rc, out, _), files = self.fresh(env=env(**e), merged=True, out_tty=True)
                self.assertEqual((rc, out, files), (0, plain, files0))
        for e in ({"COLOR": "1"}, {"COLOR": "1", "NO_COLOR": "1"}):
            with self.subTest(pipe_forced=e):
                (rc, out, _), files = self.fresh(env=env(**e), merged=True)
                self.assertEqual(rc, 0)
                self.assertIn("\x1b[", out)
                self.assertEqual((strip(out), files), (plain, files0))

    def test_failure_fixture_keeps_streams_and_exit(self):
        argv = [NODE, str(ENTRY), "--props", str(TOOL / "tests/fixtures/unlicensed.props.json"),
                "--provenance", str(TOOL / "tests/fixtures/unlicensed.provenance.json"),
                "--assets", str(TOOL / "tests/fixtures/assets"), "--out", str(self.work / "out")]
        rc0, out0, err0 = run(argv, env())
        self.assertEqual(rc0, 1)
        self.assertIn("img_stock_photo\" is not cleared for commercial use", out0)
        self.assertEqual(err0, "\n✗ provenance gate failed: assets lack commercial-use rights\n")
        fail, step = f"\x1b[{ts.TOKENS['fail']}m", f"\x1b[{ts.TOKENS['step']}m"
        # Colour is decided per stream.
        rc, out, err = run(argv, env(), err_tty=True)
        self.assertEqual((rc, out), (1, out0))
        self.assertEqual(err, f"\n{fail}✗\x1b[0m provenance gate failed: assets lack commercial-use rights\n")
        rc, out, err = run(argv, env(), out_tty=True)
        self.assertEqual((rc, err, strip(out)), (1, err0, out0))
        self.assertIn(f"{step}== Provenance / rights gate ==\x1b[0m\n  {fail}✗\x1b[0m asset \"img_stock_photo\"", out)
        self.assertLessEqual(codes(out), ALLOWED)
        self.assertFalse((self.work / "out" / "project.16x9").exists())
        self.assertFalse((self.work / "out" / "render-manifest.json").exists())

    def test_usage_error_exit_2_on_stderr(self):
        rc0, out0, err0 = run(self.argv("--ratios", "4:3"), env())
        self.assertEqual((rc0, out0, err0), (2, "", '\n✗ unknown aspect ratio "4:3"\n'))
        rc, out, err = run(self.argv("--ratios", "4:3"), env(), out_tty=True, err_tty=True)
        self.assertEqual((rc, out, strip(err)), (2, "", err0))
        self.assertIn(f"\x1b[{ts.TOKENS['fail']}m✗\x1b[0m unknown", err)


STUB_CLI = r"""
import {writeSync} from 'node:fs';
writeSync(1, `child COLOR=${process.env.COLOR} NO_COLOR=${process.env.NO_COLOR}\n`);
writeSync(1, '\x1b[35mhyperframes\x1b[0m lint: ✗ 1 error \xff\n');
writeSync(2, '== not a kit heading ==\n  ! not a kit warning\npartial');
process.exit(3);
"""


@unittest.skipUnless(NODE_OK, "node >= 22 (package.json engines) not on PATH")
class RenderLogBoundaryTest(unittest.TestCase):
    """Render path with a stub pinned CLI (no browser): the log file holds exactly the child's bytes, the
    child env (an allowlist) carries COLOR=0 NO_COLOR=1 even when the caller has COLOR=1, and the tail
    echoed to stderr is not repainted."""

    def setUp(self):
        short = Path(tempfile.gettempdir())
        if len(str(short)) > 40:
            self.skipTest(f"temp root {short} too long for the Chrome socket bound in renderTmp")
        self.tmp = Path(tempfile.mkdtemp(prefix="hf-rlog-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        root = self.tmp / "repo"
        (root / "scripts").mkdir(parents=True)
        shutil.copy2(TS_MJS, root / "scripts" / "term_style.mjs")
        shutil.copytree(REPO / "tools/remotion-marketing/scripts", root / "tools/remotion-marketing/scripts")
        tool = root / "tools/hyperframes-marketing"
        for d in ("scripts", "props", "fonts"):
            shutil.copytree(TOOL / d, tool / d)
        pkg = tool / "node_modules/hyperframes"
        (pkg / "bin").mkdir(parents=True)
        (pkg / "package.json").write_text(json.dumps({"name": "hyperframes", "version": "0.9.80"}))
        (pkg / "bin/hyperframes.mjs").write_text(STUB_CLI)
        self.entry = tool / "scripts/render-campaign.mjs"
        self.work = self.tmp / "w"

    def render(self, **kw):
        shutil.rmtree(self.work, True)
        seed_tone(self.work)
        argv = [NODE, str(self.entry), "--assets", str(self.work / "assets"), "--out", str(self.work / "out"),
                "--chrome", "/nonexistent/chrome", "--timeout", "60"]
        return run(argv, kw.pop("env"), cwd=str(self.tmp), **kw)

    def test_log_bytes_manifest_and_tail_are_untouched(self):
        log = self.work / "out" / "render.16x9.log"
        expected_log = ("child COLOR=0 NO_COLOR=1\n\x1b[35mhyperframes\x1b[0m lint: ✗ 1 error \xff\n"
                        "== not a kit heading ==\n  ! not a kit warning\npartial").encode()
        fail = f"\x1b[{ts.TOKENS['fail']}m"
        results = {}
        for name, e, kw in (("plain", env(), {}), ("forced-pipe", env(COLOR="1"), {}),
                            ("tty", env(COLOR="1"), {"out_tty": True, "err_tty": True})):
            with self.subTest(name):
                rc, out, err = self.render(env=e, **kw)
                self.assertEqual(rc, 1, out + err)
                self.assertEqual(log.read_bytes(), expected_log)
                manifest_raw = (self.work / "out" / "render-manifest.json").read_bytes()
                self.assertNotIn(b"\x1b", manifest_raw)
                manifest = json.loads(manifest_raw)
                self.assertEqual(manifest["renders"][0]["exit"], 3)
                self.assertEqual(manifest["renders"][0]["log"], str(log))
                tail = expected_log.decode()
                self.assertTrue(err.startswith(tail + "\n"), err)
                rest = err[len(tail) + 1:]
                die = "\n✗ hyperframes render failed (exit 3); no fallback engine is used\n"
                self.assertEqual(strip(rest), die)
                if name == "plain":
                    self.assertEqual(rest, die)
                else:
                    self.assertTrue(rest.startswith(f"\n{fail}✗\x1b[0m "), rest)
                self.assertIn(f"(log: {log}) ==", out)
                manifest.pop("renders")[0].pop("seconds")
                results[name] = (strip(out), manifest)
        self.assertEqual(results["plain"], results["forced-pipe"])
        self.assertEqual(results["plain"], results["tty"])


@unittest.skipUnless(SHELL_OK, "POSIX sh and sleep required")
class RunHelperDeadlineTest(unittest.TestCase):
    """run() must return within its overall deadline when the child (or a grandchild that inherited the
    output fds) hangs, then kill and reap the whole process group."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="nmc-deadline-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def assert_bounded(self, script, **kw):
        pids = self.tmp / "pids"
        start = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired) as cm:
            run(["sh", "-c", script, "sh", str(pids)], env(), timeout=1, **kw)
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 1 + REAP_GRACE + 2, elapsed)
        self.assertIn("started", cm.exception.output)  # output read before the deadline is kept
        for pid in map(int, pids.read_text().split()):
            self.assertTrue(self.dead(pid), f"pid {pid} survived the deadline kill")

    @staticmethod
    def dead(pid, grace=REAP_GRACE):
        """Gone, or a zombie: a killed grandchild is reparented and reaped by init, not by run()."""
        stop = time.monotonic() + grace
        while True:
            try:
                state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
            except (FileNotFoundError, ProcessLookupError):
                return True
            if state in ("Z", "X") or time.monotonic() >= stop:
                return state in ("Z", "X")
            time.sleep(0.05)

    def test_hung_child(self):
        for kw in ({}, {"out_tty": True}, {"out_tty": True, "err_tty": True}, {"merged": True}):
            with self.subTest(**kw):
                self.assert_bounded('echo $$ > "$1"; echo started; exec sleep 60', **kw)

    def test_child_exits_but_grandchild_holds_output(self):
        for kw in ({}, {"out_tty": True}):
            with self.subTest(**kw):
                self.assert_bounded('echo started; sleep 60 & echo $! > "$1"; exit 0', **kw)


@unittest.skipUnless(NODE_OK and FFMPEG, "node >= 22 and ffmpeg required")
class ExistingNodeSuiteTest(unittest.TestCase):
    def test_node_suite_passes_with_inherited_colour(self):
        tests = sorted(str(p) for p in (TOOL / "tests").glob("*.test.mjs"))
        r = subprocess.run([NODE, "--test", *tests], cwd=TOOL, env=env(COLOR="1"), capture_output=True,
                           text=True, timeout=300)
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-2000:])


class RunHelperFdHygieneTest(unittest.TestCase):
    """A failing second openpty must not leak the first pty pair (master or slave)."""

    def test_second_openpty_failure_closes_first_pair(self):
        real, created, calls = pty.openpty, [], []

        def flaky():
            calls.append(1)
            if len(calls) == 2:
                raise OSError("simulated openpty failure")
            pair = real()
            created.extend(pair)
            return pair

        pty.openpty = flaky
        try:
            with self.assertRaises(OSError):
                run(["true"], env(), out_tty=True, err_tty=True, timeout=5)
        finally:
            pty.openpty = real
        self.assertEqual(len(created), 2)
        for fd in created:
            with self.assertRaises(OSError, msg=f"fd {fd} leaked"):
                os.fstat(fd)


class SkipGateSelectionTest(unittest.TestCase):
    """Re-import this module with node and/or ffmpeg hidden: the deadline tests must still be selected while
    every node/ffmpeg-dependent class (incl. the existing Node suite) is skipped."""

    def test_deadline_selected_without_node_or_ffmpeg(self):
        real_which = shutil.which
        for hidden in ({"node"}, {"ffmpeg"}, {"node", "ffmpeg"}):
            with self.subTest(hidden=sorted(hidden)):
                shutil.which = lambda name, *a, **k: None if name in hidden else real_which(name, *a, **k)
                try:
                    mod = _load(f"nmc_gate_probe_{'_'.join(sorted(hidden))}", Path(__file__))
                finally:
                    shutil.which = real_which
                self.assertFalse(mod.NODE_OK and mod.FFMPEG)
                self.assertTrue(mod.SHELL_OK)
                self.assertFalse(getattr(mod.RunHelperDeadlineTest, "__unittest_skip__", False))
                self.assertTrue(getattr(mod.ExistingNodeSuiteTest, "__unittest_skip__", False))
                if "node" in hidden:
                    for cls in (mod.RuleParityTest, mod.GatesEntryPointTest, mod.RenderLogBoundaryTest):
                        self.assertTrue(getattr(cls, "__unittest_skip__", False), cls.__name__)
                names = unittest.defaultTestLoader.getTestCaseNames(mod.RunHelperDeadlineTest)
                self.assertEqual(set(names), {"test_hung_child", "test_child_exits_but_grandchild_holds_output"})


if __name__ == "__main__":
    unittest.main()
