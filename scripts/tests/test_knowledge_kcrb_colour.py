"""Colour in knowledge-classify, knowledge-reconcile and knowledge-benchmark human output.

Offline. The real entry points run as subprocesses with stdout/stderr on a
pseudo-terminal or a pipe, on the synthetic library + stub classifier of
test_knowledge_match and the synthetic rubric/catalog/stub of
test_knowledge_benchmark. Nothing touches /mnt/books, ~/.hermes, the real
profiles, .env or the network.

Checked: colour appears only on a terminal (or COLOR=1) and only with
scripts/term_style.py tokens; stripping it gives the pipe output exactly; every
written artifact (JSON report, plan, Markdown, HTML, approvals, book lists,
scores, results, report.md) is free of escapes and identical with forced colour;
copy-paste commands stay plain; exit statuses are unchanged; captured children
get COLOR=0 so a forced colour never reaches parsed or reported text; the
scripts load term_style by path under python -I.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
import test_knowledge_benchmark as tkb  # noqa: E402  (fixtures only; module import keeps its tests uncollected)
import test_knowledge_match as tkm  # noqa: E402
import test_make_ui as tmu  # noqa: E402  (pty helpers)

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "scripts"
CLASSIFY, RECONCILE, BENCH = SCRIPTS / "knowledge-classify.py", SCRIPTS / "knowledge-reconcile.py", \
    SCRIPTS / "knowledge-benchmark.py"
ANSI = re.compile(r"\x1b\[([0-9;]*)m")
ts = tkm.load(SCRIPTS / "term_style.py", "term_style_for_knowledge_test")
ALLOWED = set(ts.TOKENS.values()) | {"0"}
VOLATILE = {"generated", "scored_at", "started", "finished", "requested_at", "run_id"}
kc = tkm.load(CLASSIFY, "knowledge_classify_for_term_style")


def strip(text):
    return ANSI.sub("", text)


def no_color_env(env):
    e = {k: v for k, v in env.items() if k not in ("COLOR", "NO_COLOR", "MAKEFLAGS", "MFLAGS")}
    e["KNOWLEDGE_LIBRARY_EXEMPT_ROOT"] = "off"   # never stat the operator's /mnt/books (may be a dead mount)
    return e


def snapshot(root: Path):
    """Every file below root -> text (escape check + equality across runs)."""
    return {str(p.relative_to(root)): p.read_text(encoding="utf-8", errors="replace")
            for p in sorted(root.rglob("*")) if p.is_file()}


def scrub(obj):
    if isinstance(obj, dict):
        return {k: scrub(v) for k, v in obj.items() if k not in VOLATILE and not k.startswith("latency")}
    if isinstance(obj, list):
        return [scrub(v) for v in obj]
    return obj


def replace_roots(text, pairs):
    """Rewrite each absolute root ``x`` to ``y`` wherever it occurs as a whole path (or path prefix) in text.

    Only whole paths match: a root is never rewritten inside a longer name, so a folder ``k-a`` does not
    turn ``.../aok-access`` into ``.../aok-bccess``. One regex pass, longest root first, so overlapping or
    nested roots each map exactly once and a replacement is never itself rewritten.
    """
    pairs = [(str(x), str(y)) for x, y in pairs]
    for x, _ in pairs:
        if not os.path.isabs(x):
            raise ValueError(f"root must be an absolute path: {x!r}")
    if not pairs:
        return text
    table = dict(pairs)
    if len(table) != len(pairs):
        raise ValueError(f"duplicate root in {pairs!r}")
    alt = "|".join(re.escape(x) for x in sorted(table, key=len, reverse=True))
    return re.sub(rf"(?<![\w.\-])(?:{alt})(?![\w.\-])", lambda m: table[m.group(0)], text)


class Mixin:
    def assert_codes_allowed(self, text):
        codes = set(ANSI.findall(text))
        self.assertTrue(codes, "expected colour")
        self.assertLessEqual(codes, ALLOWED, f"non-token codes: {codes - ALLOWED}")

    def assert_plain_artifacts(self, a, b, same=()):
        """Artifacts of a forced-colour run (a) and a plain run (b): no escapes, same content.

        ``same``: (a-root, b-root) absolute per-run folders; a's are rewritten to b's (whole paths only)
        before comparing.
        """
        def norm(text):
            return replace_roots(text, same)
        self.assertEqual(sorted(a), sorted(b))
        for name in a:
            self.assertNotIn("\x1b", a[name], name)
            if name.endswith(".json"):
                self.assertEqual(scrub(json.loads(norm(a[name]))), scrub(json.loads(b[name])), name)
            elif not name.endswith((".md", ".html")):  # md/html carry a generation time
                self.assertEqual(norm(a[name]), b[name], name)


class Library(Mixin, unittest.TestCase):
    """Classify and reconcile on test_knowledge_match's synthetic library and stub classifier."""

    setUp = tkm.ContentAwareE2E.setUp
    tearDown = tkm.ContentAwareE2E.tearDown
    _chmod = tkm.ContentAwareE2E._chmod
    manifests = tkm.ContentAwareE2E.manifests
    assert_untouched = tkm.ContentAwareE2E.assert_untouched

    def run_both(self, script, *args, out_dir: str):
        """Same command on a PTY with COLOR=1 and on pipes with colour unset; returns both + artifacts."""
        res = {}
        for mode in ("tty", "pipe"):
            d = self.tmp / f"{out_dir}-{mode}"
            argv = [sys.executable, "-I", str(script), *args, "--report", str(d / "report.json")]
            env = no_color_env(self.env)
            if mode == "tty":
                rc, out = tmu.run_on_tty(argv, dict(env, COLOR="1", TERM="xterm"), timeout=180)
                res[mode] = (rc, out, snapshot(d))
            else:
                p = subprocess.run(argv, capture_output=True, text=True, env=env, timeout=180)
                res[mode] = (p.returncode, p.stdout, p.stderr, snapshot(d))
        return res

    def norm(self, text, out_dir):
        text = re.sub(r"chars, [0-9.]+s", "chars, Ns", text)          # classifier latency varies per run
        return text.replace(f"{out_dir}-tty", "OUT").replace(f"{out_dir}-pipe", "OUT")

    def test_classify_terminal_colour_and_plain_pipe(self):
        r = self.run_both(CLASSIFY, out_dir="cls")
        rc, tty, art = r["tty"]
        prc, pout, perr, part = r["pipe"]
        self.assertEqual(rc, prc)
        self.assertIn(prc, (0, 3))
        self.assert_codes_allowed(tty)
        self.assertNotIn("\x1b", pout + perr)
        # PTY merges both streams in order; the plain streams contain the same lines.
        self.assertEqual(sorted(self.norm(strip(tty), "cls").splitlines()),
                         sorted(self.norm(pout + perr, "cls").splitlines()))
        self.assertIn("\x1b[1m== knowledge classification report ==\x1b[0m", tty)
        self.assertIn("\x1b[32mDRY-RUN\x1b[0m", tty)
        self.assertIn("\x1b[2m[knowledge-classify]\x1b[0m checking", tty)
        # copy-paste commands stay uncoloured on the terminal
        cmd = [ln for ln in tty.splitlines() if "make knowledge-apply PLAN=" in ln]
        self.assertTrue(cmd)
        self.assertTrue(all("\x1b" not in ln for ln in cmd), cmd)
        self.assert_plain_artifacts(art, part, [(self.tmp / "cls-tty", self.tmp / "cls-pipe")])
        self.assertIn("report.json", art)
        self.assert_untouched()

    def test_reconcile_terminal_colour_and_plain_pipe(self):
        r = self.run_both(RECONCILE, out_dir="rec")
        rc, tty, art = r["tty"]
        prc, pout, perr, part = r["pipe"]
        self.assertEqual((rc, prc), (0, 0))
        self.assert_codes_allowed(tty)
        self.assertNotIn("\x1b", pout + perr)
        self.assertEqual(sorted(self.norm(strip(tty), "rec").splitlines()),
                         sorted(self.norm(pout + perr, "rec").splitlines()))
        self.assertIn("\x1b[1m== knowledge reconcile report ==\x1b[0m", tty)
        self.assertIn("\x1b[32mPROPOSAL\x1b[0m", tty)
        approve = "make knowledge-reconcile APPLY=1 APPROVE='strategy=text/Legacy/C.md'"
        line = next(ln for ln in tty.splitlines() if approve in ln)
        self.assertTrue(line.endswith(approve), repr(line))          # the command itself is uncoloured
        self.assert_plain_artifacts(art, part, [(self.tmp / "rec-tty", self.tmp / "rec-pipe")])
        self.assert_untouched()

    def test_reconcile_refusal_keeps_status_and_stderr_label(self):
        argv = [sys.executable, "-I", str(RECONCILE), "--apply"]
        rc, out = tmu.run_on_tty(argv, dict(no_color_env(self.env), TERM="xterm"), timeout=120)
        p = subprocess.run(argv, capture_output=True, text=True, env=no_color_env(self.env), timeout=120)
        self.assertEqual((rc, p.returncode), (1, 1))
        self.assertIn("\x1b[2m[knowledge-reconcile]\x1b[0m\x1b[1;31m[error]\x1b[0m --apply links only", out)
        self.assertEqual(strip(out).strip(), p.stderr.strip())
        self.assertEqual(p.stdout, "")
        self.assertTrue(p.stderr.startswith("[knowledge-reconcile][error] --apply links only"))

    def test_classify_apply_with_forced_colour_writes_plain_book_lists(self):
        for mode, extra in (("a", {"COLOR": "1"}), ("b", {})):
            # fresh copies of the seeds per mode so both apply runs start from the same state
            seeds = self.tmp / f"seeds-{mode}"
            shutil.copytree(self.seeds, seeds)
            env = dict(no_color_env(self.env), PROFILES_DIR=str(seeds), KNOWLEDGE_ROOT=str(self.tmp / f"k-{mode}"),
                       KNOWLEDGE_STAGING=str(self.tmp / f"st-{mode}"), **extra)
            shutil.copytree(self.kroot, self.tmp / f"k-{mode}")
            argv = [sys.executable, "-I", str(CLASSIFY), "--apply", "--report", str(self.tmp / f"ap-{mode}" / "r.json")]
            if extra:
                rc, out = tmu.run_on_tty(argv, dict(env, TERM="xterm"), timeout=180)
                self.assert_codes_allowed(out)
            else:
                rc = subprocess.run(argv, capture_output=True, text=True, env=env, timeout=180).returncode
            setattr(self, f"rc_{mode}", rc)
        self.assertEqual(self.rc_a, self.rc_b)
        for sub in ("seeds", "k", "ap"):
            a, b = snapshot(self.tmp / f"{sub}-a"), snapshot(self.tmp / f"{sub}-b")
            self.assert_plain_artifacts(a, b, [(self.tmp / f"{x}-a", self.tmp / f"{x}-b")
                                                for x in ("seeds", "k", "st", "ap")])


    def test_classify_failed_action_is_red_and_content_unchanged(self):
        """An apply whose book-list append fails (read-only list) reports action "failed" in the error colour on a terminal;
        stripped, the line is exactly the pipe line, and the report JSON keeps the plain token."""
        if os.geteuid() == 0:
            self.skipTest("root ignores the read-only book list this fixture relies on")
        lines, reports = {}, {}
        for mode in ("tty", "pipe"):
            seeds = self.tmp / f"fseeds-{mode}"
            shutil.copytree(self.seeds, seeds)
            for m in seeds.glob("*/knowledge-sources.txt"):   # read-only book list: the append raises -> "failed"
                m.chmod(0o444)
            shutil.copytree(self.kroot, self.tmp / f"fk-{mode}")
            env = dict(no_color_env(self.env), PROFILES_DIR=str(seeds), KNOWLEDGE_ROOT=str(self.tmp / f"fk-{mode}"),
                       KNOWLEDGE_STAGING=str(self.tmp / f"fst-{mode}"))
            rpath = self.tmp / f"fap-{mode}" / "r.json"
            argv = [sys.executable, "-I", str(CLASSIFY), "--apply", "--report", str(rpath)]
            if mode == "tty":
                rc, out = tmu.run_on_tty(argv, dict(env, COLOR="1", TERM="xterm"), timeout=180)
                self.assert_codes_allowed(out)
            else:
                p = subprocess.run(argv, capture_output=True, text=True, env=env, timeout=180)
                rc, out = p.returncode, p.stdout
            lines[mode] = (rc, [ln for ln in out.splitlines() if "action: " in strip(ln)])
            reports[mode] = json.loads(rpath.read_text())
        (rc_t, tty), (rc_p, pipe) = lines["tty"], lines["pipe"]
        self.assertEqual(rc_t, rc_p)
        failed = [ln for ln in tty if strip(ln).endswith("action: failed")]
        self.assertTrue(failed, "fixture must produce at least one failed apply:\n" + "\n".join(map(strip, tty)))
        red = ts.paint("failed", ts.TOKENS["fail"], True)
        for ln in failed:
            self.assertTrue(ln.endswith("action: " + red), repr(ln))
        self.assertEqual([self.norm(strip(ln), "fap") for ln in tty], [self.norm(ln, "fap") for ln in pipe])
        acts = [i.get("action") for i in reports["pipe"]["items"]]
        self.assertIn("failed", acts)
        self.assertEqual(acts, [i.get("action") for i in reports["tty"]["items"]])
        self.assertNotIn("\x1b", json.dumps(reports["tty"]))

class Children(unittest.TestCase):
    """Captured children never inherit a forced COLOR=1 (their text is parsed or lands in reports)."""

    def test_every_captured_child_gets_color_0(self):
        seen = []

        def fake_run(argv, **kw):
            seen.append((Path(str(argv[1])).name, kw.get("env")))
            if Path(str(argv[1])).name == "doc2md.py":
                return subprocess.CompletedProcess(argv, 0, '{"results": []}', "")
            return subprocess.CompletedProcess(argv, 0, "" if kw.get("text") else b"", "" if kw.get("text") else b"")

        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        s = mock.Mock(books=tmp, profiles_dir=tmp, ignore_file=tmp / "i", kroot=tmp, doc2md=tmp / "doc2md.py",
                      convert=True, staging=tmp / "st")
        with mock.patch.dict(os.environ, {"COLOR": "1", "KNOWLEDGE_CLASSIFY_NO_DOTENV": ""}), \
                mock.patch.object(kc.subprocess, "run", side_effect=fake_run):
            os.environ.pop("CLIPROXY_PORT", None)
            kc.env_value("CLIPROXY_PORT", "x")
            kc.uncategorized(s)
            kc.stage_one(s, "p", "c/r.txt")
            (tmp / "c").mkdir()
            (tmp / "c" / "b.epub").write_bytes(b"x")
            kc.stage(s, "c/b.epub", tmp / "c" / "b.epub")
        names = {n for n, _ in seen}
        self.assertEqual({"envval.sh", "knowledge-refresh.sh", "knowledge-stage.sh", "doc2md.py"}, names)
        for name, env in seen:
            with self.subTest(child=name):
                self.assertIsNotNone(env)
                self.assertEqual(env["COLOR"], "0")


class Benchmark(Mixin, unittest.TestCase):
    setUp = tkb.Runner.setUp
    tearDown = tkb.Runner.tearDown

    def env_plain(self):
        return no_color_env(self.env)

    def test_score_terminal_colour_and_byte_identical_files(self):
        results = self.tmp / "results.json"
        results.write_text(json.dumps({"results": [
            tkb.result("edu/SQL", model="gpt-6.1-terra", profile="software-engineering"),
            tkb.result("edu/Jung", model="gpt-6.1-terra", status="error", error="HTTP 503")]}))
        argv = lambda out: [sys.executable, "-I", str(BENCH), "score", "--rubric", str(self.rubric),  # noqa: E731
                            "--results", str(results), "--out", str(out)]
        rc, tty = tmu.run_on_tty(argv(self.tmp / "s-tty"), dict(self.env_plain(), COLOR="1", TERM="xterm"))
        p = subprocess.run(argv(self.tmp / "s-pipe"), capture_output=True, text=True, env=self.env_plain(), timeout=60)
        self.assertEqual((rc, p.returncode), (0, 0))
        self.assert_codes_allowed(tty)
        self.assertNotIn("\x1b", p.stdout + p.stderr)
        self.assertEqual(strip(tty).replace("s-tty", "s-pipe"), p.stdout)
        self.assertIn("\x1b[1mrecommendation:\x1b[0m", tty)
        a, b = snapshot(self.tmp / "s-tty"), snapshot(self.tmp / "s-pipe")
        self.assert_plain_artifacts(a, b)
        self.assertEqual(a["report.md"], b["report.md"])

    def test_run_progress_on_stderr_tty_and_plain_artifacts(self):
        self.stub.fail_model = "gpt-6.2-sol"
        argv = lambda out: [sys.executable, "-I", str(BENCH), "run", "--rubric", str(self.rubric),  # noqa: E731
                            "--catalog", str(self.catalog), "--out", str(out), "--models", "gpt-6.1-terra,gpt-6.2-sol",
                            "--efforts", "medium", "--repeats", "1", "--concurrency", "2", "--timeout", "30"]
        rc, out, err = tmu.run_stderr_on_tty(argv(self.tmp / "r-tty"), dict(self.env_plain(), TERM="xterm"),
                                            timeout=120)
        p = subprocess.run(argv(self.tmp / "r-pipe"), capture_output=True, text=True, env=self.env_plain(), timeout=120)
        self.assertEqual((rc, p.returncode), (0, 0))
        out = out.decode() if isinstance(out, bytes) else out
        self.assertNotIn("\x1b", out, "stdout is a pipe: no colour even with stderr on a terminal")
        self.assert_codes_allowed(err)
        self.assertIn("\x1b[1;31merror: ", err)
        def lines(text, d):   # completion order and latency vary between runs
            return sorted(re.sub(r" [0-9.]+s$", "", re.sub(r"\] \d+/(\d+) ", r"] n/\1 ", ln))
                          for ln in text.replace(d, "X").splitlines())
        self.assertEqual(lines(strip(err), "r-tty"), lines(p.stderr, "r-pipe"))
        def table(text, d):
            return re.sub(r"p50 \S+", "p50 X", text.replace(d, "X"))
        self.assertEqual(table(out, "r-tty"), table(p.stdout, "r-pipe"))
        self.assert_plain_artifacts(snapshot(self.tmp / "r-tty"), snapshot(self.tmp / "r-pipe"),
                                    [(self.tmp / "r-tty", self.tmp / "r-pipe")])


class RootNormalisation(Mixin, unittest.TestCase):
    """replace_roots: whole-path rewrites only (regression: k-a once turned aok-access into aok-bccess)."""

    def test_folder_name_inside_a_longer_worktree_name_is_not_rewritten(self):
        base = "/s/aok-kcrb-access-engine/tmpq"
        pairs = [(f"{base}/{x}-a", f"{base}/{x}-b") for x in ("seeds", "k", "st", "ap")]
        text = json.dumps({"plan": f"{base}/ap-a/plan-r.json", "root": f"{base}/k-a", "repo": "/s/aok-access",
                           "lib": f"{base}/k-a/lib/x.md", "other": f"{base}/k-ab", "rel": "k-a/x", "dot": f"{base}/k-a.bak"})
        got = json.loads(replace_roots(text, pairs))
        self.assertEqual(got, {"plan": f"{base}/ap-b/plan-r.json", "root": f"{base}/k-b", "repo": "/s/aok-access",
                               "lib": f"{base}/k-b/lib/x.md", "other": f"{base}/k-ab", "rel": "k-a/x",
                               "dot": f"{base}/k-a.bak"})

    def test_root_containing_a_pair_name_is_left_whole(self):
        # the temp root itself ends in a name that equals a pair's bare folder: only the full roots move
        base = "/s/k-a"
        out = replace_roots(f"{base}/k-a/f {base}/x", [(f"{base}/k-a", f"{base}/k-b")])
        self.assertEqual(out, f"{base}/k-b/f {base}/x")

    def test_nested_and_overlapping_roots_map_once_longest_first(self):
        pairs = [("/t/r", "/t/R"), ("/t/r/sub", "/t/S"), ("/t/R", "/t/never")]
        self.assertEqual(replace_roots("/t/r/sub/f /t/r/f /t/r", pairs), "/t/S/f /t/R/f /t/R")

    def test_rejects_relative_or_duplicate_roots(self):
        with self.assertRaises(ValueError):
            replace_roots("x", [("k-a", "k-b")])
        with self.assertRaises(ValueError):
            replace_roots("x", [("/a", "/b"), ("/a", "/c")])
        self.assertEqual(replace_roots("/a", ()), "/a")

    def test_unnormalised_difference_still_fails(self):
        a = {"r.json": json.dumps({"p": "/t/a/x", "n": 1})}
        b = {"r.json": json.dumps({"p": "/t/b/x", "n": 1})}
        self.assert_plain_artifacts(a, b, [("/t/a", "/t/b")])
        with self.assertRaises(AssertionError):
            self.assert_plain_artifacts(a, {"r.json": json.dumps({"p": "/t/b/x", "n": 2})}, [("/t/a", "/t/b")])
        with self.assertRaises(AssertionError):   # a substring of a longer name is not a root occurrence
            self.assert_plain_artifacts({"r": "/t/ab/x"}, {"r": "/t/bb/x"}, [("/t/a", "/t/b")])
        with self.assertRaises(AssertionError):
            self.assert_plain_artifacts({"r": "\x1b[1m/t/a"}, {"r": "/t/b"}, [("/t/a", "/t/b")])


class ByPath(unittest.TestCase):
    def test_isolated_load_shares_one_term_style(self):
        code = ("import importlib.util,sys\n"
                "assert not any(p.rstrip('/').endswith('scripts') for p in sys.path[:1])\n"
                "for n,f in (('kc','knowledge-classify.py'),('kb','knowledge-benchmark.py')):\n"
                "    s=importlib.util.spec_from_file_location(n,sys.argv[1]+'/'+f)\n"
                "    m=importlib.util.module_from_spec(s); sys.modules[n]=m; s.loader.exec_module(m)\n"
                "    assert m.style().on is False\n"
                "print(sys.modules['term_style'].__file__)\n")
        r = subprocess.run([sys.executable, "-I", "-c", code, str(SCRIPTS)], cwd="/", capture_output=True, text=True,
                           env=no_color_env(dict(os.environ)), timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), str(SCRIPTS / "term_style.py"))


class StyleLoader(unittest.TestCase):
    """Classify's and benchmark's lazy term_style loaders publish only an executed module (offline, in-process)."""

    MODULES = (("classify", CLASSIFY), ("benchmark", BENCH))

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="kcrb-style-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        saved = sys.modules.pop("term_style", None)
        self.addCleanup(lambda: sys.modules.pop("term_style", None) if saved is None
                        else sys.modules.__setitem__("term_style", saved))

    def loaded(self, name, path, body):
        mod = tkm.load(path, f"kcrb_loader_{name}")
        self.addCleanup(sys.modules.pop, f"kcrb_loader_{name}", None)
        fx = self.dir / f"{name}-term_style.py"
        fx.write_text(body)
        mod._TERM_STYLE_PATH = fx
        return mod, fx

    def test_failed_load_leaves_no_partial_module_and_retry_publishes(self):
        for name, path in self.MODULES:
            with self.subTest(name):
                sys.modules.pop("term_style", None)
                mod, fx = self.loaded(name, path, 'raise RuntimeError("boom")\n')
                with self.assertRaisesRegex(RuntimeError, "boom"):
                    mod._term_style()
                self.assertNotIn("term_style", sys.modules)
                with self.assertRaisesRegex(RuntimeError, "boom"):   # still visible on the next call, not masked
                    mod._term_style()
                self.assertNotIn("term_style", sys.modules)
                fx.write_text("import sys\nSEEN_DURING_EXEC = 'term_style' in sys.modules\nOK = 1\n")
                first = mod._term_style()
                self.assertEqual(first.OK, 1)
                self.assertFalse(first.SEEN_DURING_EXEC, "module must not be published before it executes")
                self.assertIs(sys.modules["term_style"], first)
                fx.write_text('raise RuntimeError("must not re-execute")\n')
                self.assertIs(mod._term_style(), first)   # published module reused, file not re-run

    def test_existing_module_is_reused_without_loading(self):
        for name, path in self.MODULES:
            with self.subTest(name):
                mod, _ = self.loaded(name, path, 'raise RuntimeError("must not load")\n')
                sentinel = type(sys)("term_style")
                sys.modules["term_style"] = sentinel
                self.assertIs(mod._term_style(), sentinel)

    def test_concurrent_first_use_executes_once_and_shares_one_module(self):
        import threading
        for name, path in self.MODULES:
            with self.subTest(name):
                sys.modules.pop("term_style", None)
                counter = self.dir / f"{name}-count"
                body = ("import sys, time\n"
                        f"with open({str(counter)!r}, 'a') as fh: fh.write('x')\n"
                        "SEEN_DURING_EXEC = 'term_style' in sys.modules\n"
                        "time.sleep(0.2)\n")
                mod, _ = self.loaded(name, path, body)
                n = 6
                barrier, got, errs = threading.Barrier(n), [], []

                def worker():
                    barrier.wait()
                    try:
                        got.append(mod._term_style())
                    except Exception as exc:  # pragma: no cover - reported below
                        errs.append(exc)
                threads = [threading.Thread(target=worker) for _ in range(n)]
                for th in threads:
                    th.start()
                for th in threads:
                    th.join(30)
                self.assertEqual(errs, [])
                self.assertEqual(len(got), n)
                self.assertEqual(len({id(m) for m in got}), 1)
                self.assertEqual(counter.read_text(), "x", "term_style executed more than once")
                self.assertFalse(got[0].SEEN_DURING_EXEC)


class PaintAction(unittest.TestCase):
    def test_failed_and_refused_actions_use_the_error_token_and_keep_text(self):
        on, off = ts.Style(on=True), ts.Style(on=False)
        for action in ("failed", "refused"):
            self.assertEqual(kc._paint_action(on, action), ts.paint(action, ts.TOKENS["fail"], True))
            self.assertEqual(kc._paint_action(off, action), action)
            self.assertEqual(strip(kc._paint_action(on, action)), action)


if __name__ == "__main__":
    unittest.main()
