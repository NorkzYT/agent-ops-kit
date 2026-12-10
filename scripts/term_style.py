"""term_style.py — the kit's terminal colour rule for Python scripts (display only).

One rule, decided per output stream (the same as `make help` and make-ui.py):
COLOR=1 forces colour, COLOR=0 turns it off; otherwise NO_COLOR (any non-empty
value, including "0" or whitespace) or TERM=dumb turns it off; otherwise it is
on only when the stream written to is a terminal.

Colour is only ever added around existing text, so removing the escapes gives
the plain text exactly. Machine output (JSON, values other tools parse) must
never go through a Style; callers paint only human lines.

Callers load this file by path (spec_from_file_location under the name
"term_style", reusing sys.modules), so it also works when the caller is itself
loaded by path from a test, with scripts/ not on sys.path.
"""
from __future__ import annotations

import os
from typing import IO, Mapping, Optional

RESET = "\x1b[0m"
BOLD, DIM, RED, GREEN, YELLOW, CYAN = "1", "2", "31", "32", "33", "36"

# Semantic tokens: one code per meaning, shared by every script.
TOKENS = {
    "step": BOLD + ";" + CYAN,
    "ok": GREEN,
    "warn": YELLOW,
    "fail": BOLD + ";" + RED,
    "hint": DIM,
    "head": BOLD,
}


def want_color(stream: IO, env: Mapping[str, str] = os.environ) -> bool:
    forced = env.get("COLOR", "")
    if forced in ("0", "1"):
        return forced == "1"
    if env.get("NO_COLOR") or env.get("TERM", "") == "dumb":
        return False
    try:
        return stream.isatty()
    except (AttributeError, ValueError):
        return False


def paint(text: str, code: str, on: bool) -> str:
    return f"\x1b[{code}m{text}{RESET}" if on and text else text


class Style:
    """Painter bound to one stream's colour decision: s.ok("text"), s.warn(...), ..."""

    def __init__(self, stream: Optional[IO] = None, env: Optional[Mapping[str, str]] = None, on: Optional[bool] = None):
        self.on = on if on is not None else want_color(stream, os.environ if env is None else env)

    def __getattr__(self, name: str):
        code = TOKENS.get(name)
        if code is None:
            raise AttributeError(name)
        return lambda text: paint(text, code, self.on)
