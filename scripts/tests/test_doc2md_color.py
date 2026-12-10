"""Colour tests for the standalone document converter (doc2md.py).

The human table (stdout) and error lines (stderr) are coloured per stream by
the kit rule: COLOR=1 forces, COLOR=0 disables, else NO_COLOR (any non-empty
value) or TERM=dumb disables, else only a terminal is coloured. `--json` and
converted Markdown files are never coloured. The script runs as a real
subprocess on pipes and on POSIX pseudo-terminals; every fixture is synthesised
(tiny EPUB zips, a junk .epub, a .txt) — no services, books or secrets.

Run: python3 -m unittest discover -s scripts/tests -p 'test_doc2md_color.py'
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import select
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from types import SimpleNamespace
from unittest import mock
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
APPLY = REPO / "scripts" / "knowledge-apply.py"
SCRIPT = REPO / "hermes" / "skills" / "document-converter" / "scripts" / "doc2md.py"
ANSI = re.compile(r"\x1b\[[0-9;]*m")
TIMEOUT = 60
# Dry runs never open sources, so the failed row is a missing path (exit 3).
DRY = ["missing.epub", "good.epub", "notes.txt"]

try:
    import pty  # noqa: F401  (POSIX only)
    HAVE_PTY = hasattr(os, "openpty")
except ImportError:  # pragma: no cover
    HAVE_PTY = False

CONTAINER = """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>"""

OPF = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>Colour Fixture</dc:title><dc:creator>Test Author</dc:creator>
  </metadata>
  <manifest><item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/></manifest>
  <spine><itemref idref="c1"/></spine>
</package>"""

CH1 = """<html xmlns="http://www.w3.org/1999/xhtml"><body>
<h1>Chapter</h1><p>Synthetic paragraph for the colour test.</p></body></html>"""


def make_epub(path: Path) -> None:
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        z.writestr("META-INF/container.xml", CONTAINER)
        z.writestr("OEBPS/content.opf", OPF)
        z.writestr("OEBPS/ch1.xhtml", CH1)


def base_env(**extra: str) -> dict:
    env = {k: v for k, v in os.environ.items()
           if k not in ("COLOR", "NO_COLOR", "TERM", "FORCE_COLOR", "CLICOLOR_FORCE")}
    env["TERM"] = "xterm-256color"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.update(extra)
    return env


def run_pipes(args: list, **env: str) -> tuple[int, bytes, bytes]:
    p = subprocess.run([sys.executable, "-B", str(SCRIPT), *args], capture_output=True,
                       env=base_env(**env), timeout=TIMEOUT)
    return p.returncode, p.stdout, p.stderr


def run_pty(args: list, tty: str, **env: str) -> tuple[int, bytes, bytes]:
    """Run with one stream ("stdout" or "stderr") on a pty, the other on a pipe.

    Both sides are read with select() under one deadline, so a hung child can
    never block the test: on timeout it is killed and reaped, every fd is
    closed, and the test fails. Returns (code, stdout, stderr); the pty side
    has CRLF folded back to LF.
    """
    master, slave = os.openpty()
    kw = {"stdout": slave, "stderr": subprocess.PIPE} if tty == "stdout" else \
         {"stdout": subprocess.PIPE, "stderr": slave}
    try:
        proc = subprocess.Popen([sys.executable, "-B", str(SCRIPT), *args], stdin=subprocess.DEVNULL,
                                env=base_env(**env), **kw)
    except BaseException:
        os.close(master)
        raise
    finally:
        os.close(slave)
    pipe = proc.stderr if tty == "stdout" else proc.stdout
    pipe_fd = pipe.fileno()
    bufs = {master: bytearray(), pipe_fd: bytearray()}
    open_fds = set(bufs)
    deadline = time.monotonic() + TIMEOUT
    try:
        while open_fds:
            left = deadline - time.monotonic()
            if left <= 0:
                raise AssertionError(f"doc2md did not finish within {TIMEOUT}s: {args}")
            ready, _, _ = select.select(list(open_fds), [], [], min(left, 0.5))
            for fd in ready:
                try:
                    chunk = os.read(fd, 65536)
                except OSError:  # EIO on the pty master once the child side is closed
                    chunk = b""
                if chunk:
                    bufs[fd] += chunk
                else:
                    open_fds.discard(fd)
        code = proc.wait(timeout=max(0.1, deadline - time.monotonic()))
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
        os.close(master)
        pipe.close()
    tty_bytes = bytes(bufs[master]).replace(b"\r\n", b"\n")
    other = bytes(bufs[pipe_fd])
    return (code, tty_bytes, other) if tty == "stdout" else (code, other, tty_bytes)


def strip(b: bytes) -> bytes:
    return ANSI.sub("", b.decode()).encode()


# Independent copy of the expected palette (not imported from the script).
SGR = {"converted": "32", "up-to-date": "32", "would-convert": "36", "partial": "33",
       "unsupported": "33", "symlink": "33", "too-large": "33", "encrypted": "31",
       "scanned": "31", "error": "31"}


def expected_painted(plain: bytes) -> bytes:
    """The exact coloured table for a plain one: only status words are wrapped.

    Table rows: the leading status word (before its padding) is wrapped and
    every other byte of the row is kept as is. Summary row: only each key is
    wrapped; "summary: ", "=", counts and ", " stay plain.
    """
    out = []
    for line in plain.decode().splitlines():
        if line.startswith("summary: "):
            pairs = [kv.split("=", 1) for kv in line[len("summary: "):].split(", ")]
            out.append("summary: " + ", ".join(f"\x1b[{SGR[k]}m{k}\x1b[0m={v}" for k, v in pairs))
        else:
            word = line.split(" ", 1)[0]
            out.append(f"\x1b[{SGR[word]}m{word}\x1b[0m" + line[len(word):])
    return ("\n".join(out) + "\n").encode()


def tree(root: Path) -> dict:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


class ColourTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="doc2md-colour-")
        self.tmp = Path(self._tmp.name)
        self.src = self.tmp / "books"
        self.src.mkdir()
        make_epub(self.src / "good.epub")
        (self.src / "broken.epub").write_bytes(b"not a zip")   # -> error (exit 3)
        (self.src / "notes.txt").write_text("synthetic\n")      # -> unsupported
        self.src_before = tree(self.src)

    def tearDown(self):
        self.assertEqual(tree(self.src), self.src_before, "source tree modified")
        self._tmp.cleanup()

    def dest(self, name: str) -> Path:
        return self.tmp / name

    # ------------------------------------------------------------- pipes ---

    def test_pipe_default_is_plain(self):
        code, out, err = run_pipes(["--source", str(self.src), "--dest", str(self.dest("o")), "--dry-run", *DRY])
        self.assertEqual(code, 3)
        self.assertNotIn(b"\x1b", out + err)
        lines = out.decode().splitlines()
        self.assertEqual(lines[0], "error         missing.epub  — no such file or folder under --source")
        self.assertEqual(lines[1], "would-convert good.epub")
        self.assertTrue(lines[2].startswith("unsupported   notes.txt  — "))
        self.assertEqual(lines[-1], "summary: error=1, unsupported=1, would-convert=1")

    def test_color0_no_color_and_dumb_stay_plain_on_pipe_and_pty(self):
        args = ["--source", str(self.src), "--dest", str(self.dest("o")), "--dry-run", *DRY]
        _, plain, _ = run_pipes(args)
        for env in ({"COLOR": "0"}, {"NO_COLOR": "1"}, {"NO_COLOR": "0"}, {"NO_COLOR": " "},
                    {"TERM": "dumb"}):
            with self.subTest(env=env):
                code, out, err = run_pipes(args, **env)
                self.assertEqual((code, out, err), (3, plain, b""))
                if HAVE_PTY:
                    code, out, _ = run_pty(args, "stdout", **env)
                    self.assertEqual((code, out), (3, plain))

    def test_color1_forces_on_pipe_and_strips_to_plain(self):
        args = ["--source", str(self.src), "--dest", str(self.dest("o")), "--dry-run", *DRY]
        _, plain, _ = run_pipes(args)
        code, out, err = run_pipes(args, COLOR="1", NO_COLOR="1", TERM="dumb")
        self.assertEqual(code, 3)
        self.assertEqual(err, b"")
        self.assertEqual(strip(out), plain)
        text = out.decode()
        # status painted after padding: codes wrap only the word, padding is outside
        self.assertIn("\x1b[31merror\x1b[0m         missing.epub", text)
        self.assertIn("\x1b[36mwould-convert\x1b[0m good.epub", text)
        self.assertIn("\x1b[33munsupported\x1b[0m   notes.txt", text)
        self.assertIn("summary: \x1b[31merror\x1b[0m=1, \x1b[33munsupported\x1b[0m=1, "
                      "\x1b[36mwould-convert\x1b[0m=1", text)
        # source paths, padding, details, separators and counts are never painted:
        # the whole output is byte-for-byte the plain table with only the words wrapped
        self.assertEqual(out, expected_painted(plain))
        self.assertEqual(len(ANSI.findall(text)), 2 * (len(plain.splitlines()) - 1 + 3))

    # -------------------------------------------------------------- json ---

    def test_json_byte_clean_even_forced_and_on_pty(self):
        args = ["--source", str(self.src), "--dest", str(self.dest("o")), "--dry-run", "--json", *DRY]
        code0, plain, err0 = run_pipes(args)
        self.assertEqual((code0, err0), (3, b""))
        report = json.loads(plain)
        self.assertEqual(report["counts"], {"error": 1, "unsupported": 1, "would-convert": 1})
        runs = [run_pipes(args, COLOR="1")]
        if HAVE_PTY:
            runs.append(run_pty(args, "stdout"))
            runs.append(run_pty(args, "stdout", COLOR="1"))
        for code, out, err in runs:
            self.assertEqual(code, 3)
            self.assertNotIn(b"\x1b", out)
            self.assertEqual(out, plain)
            self.assertEqual(json.loads(out), report)

    def test_json_mode_stderr_never_painted(self):
        # --json is a machine interface: callers capture stderr into their own
        # errors, so diagnostics stay plain even with COLOR=1 or a tty stderr.
        overlap = ["--source", str(self.src), "--dest", str(self.src / "out"), "--json"]
        code, out, plain_err = run_pipes(overlap)
        self.assertEqual((code, out), (2, b""))
        self.assertTrue(plain_err.startswith(b"doc2md: source ("))
        bad_lang = ["--source", str(self.src), "--dest", str(self.dest("o")), "--json", "--ocr-lang", "e;x"]
        runs = [(overlap, run_pipes(overlap, COLOR="1"), plain_err),
                (bad_lang, run_pipes(bad_lang, COLOR="1"), b"doc2md: invalid --ocr-lang 'e;x'\n")]
        if HAVE_PTY:
            runs.append((overlap, run_pty(overlap, "stderr", COLOR="1"), plain_err))
            runs.append((overlap, run_pty(overlap, "stderr"), plain_err))
        for args, (code, out, err), want in runs:
            with self.subTest(args=args):
                self.assertEqual((code, out, err), (2, b"", want))
        self.assertFalse((self.src / "out").exists())

    def test_knowledge_apply_converter_error_has_no_ansi_with_color1(self):
        # knowledge-apply runs the real converter with --json and captured
        # pipes, inheriting the environment; on a converter failure the
        # stderr tail becomes the StepError text, which must stay plain.
        spec = importlib.util.spec_from_file_location("ka_under_colour_test", APPLY)
        ka = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ka)
        books = self.tmp / "library"
        book = books / "edu" / "Book"
        book.mkdir(parents=True)
        make_epub(book / "good.epub")
        before = tree(book)
        # a canonical store inside the collection makes the converter refuse
        # (source/dest overlap, exit 2, no JSON) without touching the book
        canon = books / "edu" / ".canon"
        s = SimpleNamespace(books=books, canon=canon, convert=True, doc2md=SCRIPT)
        ident = ka.kp.SourceIdentity(source="edu/Book", source_id="colourtest", sha256="0" * 64)
        with mock.patch.dict(os.environ, {"COLOR": "1", "TERM": "xterm-256color"}):
            os.environ.pop("NO_COLOR", None)
            with self.assertRaises(ka.StepError) as cm:
                ka.canonicalize(s, ident)
        msg = str(cm.exception)
        self.assertIn("converter exit 2 without a report: doc2md: source (", msg)
        self.assertNotIn("\x1b", msg)
        self.assertEqual(tree(book), before)

    # --------------------------------------------------------- artifacts ---

    def test_converted_files_identical_with_colour_forced(self):
        a, b = self.dest("plain"), self.dest("forced")
        code_a, out_a, _ = run_pipes(["--source", str(self.src), "--dest", str(a)])
        code_b, out_b, _ = run_pipes(["--source", str(self.src), "--dest", str(b)], COLOR="1")
        self.assertEqual((code_a, code_b), (3, 3))
        self.assertIn(b"\x1b[32mconverted\x1b[0m", out_b)
        self.assertEqual(out_b, expected_painted(out_a.replace(str(a).encode(), str(b).encode())))
        self.assertEqual(tree(a), tree(b))
        md = (b / "good.md").read_bytes()
        self.assertNotIn(b"\x1b", md)
        self.assertTrue(md.startswith(b'---\nsource: "good.epub"\nconverter: "doc2md '))
        # re-run: up-to-date is green, file untouched
        code_c, out_c, _ = run_pipes(["--source", str(self.src), "--dest", str(b)], COLOR="1")
        self.assertEqual(code_c, 3)
        self.assertIn(b"\x1b[32mup-to-date\x1b[0m    good.epub", out_c)
        self.assertEqual((b / "good.md").read_bytes(), md)

    def test_clean_run_exit_zero(self):
        (self.src / "broken.epub").unlink()
        self.src_before = tree(self.src)
        for env in ({}, {"COLOR": "1"}):
            code, out, err = run_pipes(["--source", str(self.src), "--dest", str(self.dest("o")),
                                        "--dry-run", "good.epub"], **env)
            self.assertEqual((code, err), (0, b""))
            self.assertEqual(strip(out).decode().splitlines()[-1], "summary: would-convert=1")

    # ------------------------------------------------------ independence ---

    @unittest.skipUnless(HAVE_PTY, "POSIX pty required")
    def test_stdout_tty_colours_table_only(self):
        args = ["--source", str(self.src), "--dest", str(self.dest("o")), "--dry-run", *DRY]
        _, plain, _ = run_pipes(args)
        code, out, err = run_pty(args, "stdout")
        self.assertEqual(code, 3)
        self.assertIn(b"\x1b[31merror\x1b[0m", out)
        self.assertEqual(strip(out), plain)
        self.assertEqual(out, expected_painted(plain))
        self.assertEqual(err, b"")

    @unittest.skipUnless(HAVE_PTY, "POSIX pty required")
    def test_stderr_tty_colours_error_stdout_pipe_plain(self):
        overlap = ["--source", str(self.src), "--dest", str(self.src / "out")]
        _, _, plain_err = run_pipes(overlap)
        self.assertTrue(plain_err.startswith(b"doc2md: source ("))
        code, out, err = run_pty(overlap, "stderr")
        self.assertEqual((code, out), (2, b""))
        self.assertTrue(err.startswith(b"\x1b[1;31mdoc2md:\x1b[0m source ("))
        self.assertEqual(strip(err), plain_err)
        # and the reverse: table on a pipe stays plain while stderr is a tty
        args = ["--source", str(self.src), "--dest", str(self.dest("o")), "--dry-run", *DRY]
        _, plain, _ = run_pipes(args)
        code, out, err = run_pty(args, "stderr")
        self.assertEqual((code, out, err), (3, plain, b""))

    def test_usage_errors_keep_exit_2(self):
        bad_lang = ["--source", str(self.src), "--dest", str(self.dest("o")), "--ocr-lang", "e;x"]
        code, out, err = run_pipes(bad_lang)
        self.assertEqual((code, out), (2, b""))
        self.assertEqual(err, b"doc2md: invalid --ocr-lang 'e;x'\n")
        code, out, err2 = run_pipes(bad_lang, COLOR="1")
        self.assertEqual((code, out), (2, b""))
        self.assertEqual(err2, b"\x1b[1;31mdoc2md:\x1b[0m invalid --ocr-lang 'e;x'\n")
        code, out, err = run_pipes(["--source", str(self.tmp / "missing"), "--dest", str(self.dest("o"))],
                                   COLOR="1")
        self.assertEqual((code, out), (2, b""))
        self.assertEqual(strip(err).decode(), f"doc2md: source is not a directory: {self.tmp / 'missing'}\n")
        self.assertFalse(self.dest("o").exists())


if __name__ == "__main__":
    unittest.main()
