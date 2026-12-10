"""lifecycle_term_style.py — display-only colour for the Hermes lifecycle helpers.

Used by apply-dev-workflow.py, model-floor-migrate.py and hermes-native-patch.py
for their human-readable lines only. JSON, patch bytes and anything else another
program consumes are never passed through it.

Rule, decided per output stream (the same as `make help`, make-ui.py and
lib.sh ui_color): COLOR=1 forces colour, COLOR=0 turns it off; otherwise
NO_COLOR (any non-empty value, "0" and whitespace included) or TERM=dumb turns
it off; otherwise it is on only when that stream is a terminal.

A painted span is always one whole token or one whole line, so stripping the
escapes gives the plain text byte for byte, and a substring a caller greps for
(even with COLOR=1 forcing codes into a capture) is never split by an escape.

Pure: reads the environment and isatty() only; no files, no subprocesses.
Callers load it by path (sys.dont_write_bytecode set), so it also works
under `python3 -I` and from path-loaded tests, and writes no __pycache__.
"""
from __future__ import annotations

import os
import re
from typing import IO, Mapping, Optional

RESET = "\x1b[0m"
# Semantic tokens: one SGR code per meaning.
CODES = {
    "ok": "32",        # done / verified / clean
    "change": "33",    # pending or planned change
    "fail": "1;31",    # refused / failed / not clean
    "hint": "2",       # skipped, unchanged, notes, follow-up commands
    "head": "1",       # summaries and values to copy (digest)
}
_SGR = re.compile(r"\x1b\[[0-9;]*m")


def want_color(stream: Optional[IO], env: Optional[Mapping[str, str]] = None) -> bool:
    env = os.environ if env is None else env
    forced = env.get("COLOR", "")
    if forced in ("0", "1"):
        return forced == "1"
    if env.get("NO_COLOR") or env.get("TERM", "") == "dumb":
        return False
    try:
        return bool(stream is not None and stream.isatty())
    except (AttributeError, ValueError, OSError):
        return False


def strip(text: str) -> str:
    return _SGR.sub("", text)


class Style:
    """Painter bound to one stream's decision: Style(sys.stdout).ok("done")."""

    def __init__(self, stream: Optional[IO] = None, env: Optional[Mapping[str, str]] = None,
                 on: Optional[bool] = None):
        self.on = want_color(stream, env) if on is None else on

    def paint(self, token: str, text: str) -> str:
        code = CODES[token]
        return f"\x1b[{code}m{text}{RESET}" if self.on and text else text

    def ok(self, text: str) -> str:
        return self.paint("ok", text)

    def change(self, text: str) -> str:
        return self.paint("change", text)

    def fail(self, text: str) -> str:
        return self.paint("fail", text)

    def hint(self, text: str) -> str:
        return self.paint("hint", text)

    def head(self, text: str) -> str:
        return self.paint("head", text)

    def field(self, token: str, text: str, width: int) -> str:
        """Left-justified column: paints the text, pads outside the escape (same width as f"{text:<width}")."""
        return self.paint(token, text) + " " * max(0, width - len(text))
