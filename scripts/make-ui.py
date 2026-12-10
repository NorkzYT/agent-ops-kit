#!/usr/bin/env python3
"""make-ui.py — consistent, optionally colored status lines for Makefile recipes.

    make-ui.py step|ok|warn|fail|hint TEXT...   one status line on stderr

Status lines are diagnostics: they go to stderr so a recipe's stdout (JSON=1,
model lists, gate results, log streams) stays plain and machine-readable.

Color (scripts/term_style.py, same rule as `make help`): COLOR=1 forces it,
COLOR=0 turns it off; otherwise NO_COLOR (any non-empty value, including "0")
or TERM=dumb turns it off; otherwise it is on only when stderr — the stream
written to — is a terminal. Color is only ever added around text: stripping
the escapes gives the plain line exactly.

Stream log targets deliberately do not use this script: the producer writes
straight to the terminal so its native colour, bytes, partial lines, exit
status and Ctrl-C handling are untouched (see the Makefile header). The
router/specialist log views colour their own selected records with
scripts/router-log-colour.py.
"""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path


def _term_style():
    mod = sys.modules.get("term_style")
    if mod is None:
        spec = importlib.util.spec_from_file_location("term_style", Path(__file__).resolve().parent / "term_style.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["term_style"] = mod
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


_ts = _term_style()
RESET = _ts.RESET
BOLD, DIM, RED, GREEN, YELLOW, CYAN = _ts.BOLD, _ts.DIM, _ts.RED, _ts.GREEN, _ts.YELLOW, _ts.CYAN
want_color, paint = _ts.want_color, _ts.paint

# kind -> (label, color); labels are plain ASCII so non-color output stays clean.
STATUS = {kind: (label, _ts.TOKENS[kind]) for kind, label in
          (("step", "==>"), ("ok", "[OK]"), ("warn", "[WARN]"), ("fail", "[FAIL]"), ("hint", "-->"))}


def status_line(kind: str, text: str, color: bool) -> str:
    label, code = STATUS[kind]
    body = paint(text, BOLD, color) if kind == "step" else text
    return f"{paint(label, code, color)} {body}".rstrip() + "\n"


def main(argv: list) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        sys.stderr.write(__doc__ or "")
        return 0 if argv else 2
    kind, rest = argv[0], argv[1:]
    if kind in STATUS:
        try:
            sys.stderr.write(status_line(kind, " ".join(rest), want_color(sys.stderr)))
            sys.stderr.flush()
        except BrokenPipeError:
            pass  # nobody is reading diagnostics; never turn that into a failure
        return 0
    sys.stderr.write(f"make-ui.py: unknown command {kind!r} (step|ok|warn|fail|hint)\n")
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        sys.exit(130)
