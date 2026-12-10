#!/usr/bin/env python3
"""router-log-colour.py — colour model_router records for a terminal (display only).

    ... | router-log-colour.py           stdin -> stdout, one record per line
    tail -f ... | router-log-colour.py --hermes
                                         Hermes log records (make hermes-logs)

Used only by scripts/router-logs.sh (make router-logs / specialist-logs and
their -follow variants), and only when stdout is coloured by the kit's rule
(lib.sh ui_color: COLOR=1 forces; COLOR=0, any non-empty NO_COLOR or TERM=dumb
turn it off; otherwise only on a terminal). Off that path the records are
printed as grep selected them and this script is not run.

A record is painted only when it starts like a Python logging line
("YYYY-MM-DD HH:MM:SS[,ms] LEVEL ..."): timestamp, level by severity, optional
[tag], logger name, the model_router event words, and key=value fields
(outcome/status, model/served/requested, routes, tier/family, reason). Anything
else — unrecognised text, records that already carry escape sequences, bytes
that are not UTF-8 — is passed through byte for byte. Codes are only inserted
around existing text, so removing them gives the input exactly.

Streaming: each complete line is written and flushed as soon as it is read; an
unterminated tail is written at end of input. SIGINT is ignored so the pipeline
drains: the producer's exit closes stdin and this exits after the last record.

--hermes (scripts/hermes-logs.sh, only when its stdout is coloured): records in
the standard Hermes format ("<asctime> LEVEL[ [session]] logger: message") get
timestamp, level, session tag and logger painted; the message is left as is,
except model_router records, which are painted as above. Tracebacks and other
lines pass through byte for byte. Because `tail -f` can deliver a line in parts,
an unterminated line is held for at most HOLD_SECONDS from its first byte
(however often more of it arrives) or HOLD_BYTES, then
written unpainted; the rest of that line follows unpainted as it arrives, and
the next line is painted again. Nothing is held longer and memory stays bounded.
"""
from __future__ import annotations

import os
import re
import select
import signal
import sys
import time

RESET = "\x1b[0m"
DIM, BOLD = "2", "1"
RED, GREEN, YELLOW, BLUE, MAGENTA, CYAN = "31", "32", "33", "34", "35", "36"

LEVEL = {"DEBUG": DIM, "INFO": GREEN, "WARNING": YELLOW, "WARN": YELLOW,
         "ERROR": BOLD + ";" + RED, "CRITICAL": BOLD + ";" + RED, "FATAL": BOLD + ";" + RED}

HEADER = re.compile(
    r"(?P<ts>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[,.]\d+)?(?:Z|[+-]\d{2}:?\d{2})?)"
    r"(?P<s1>[ \t]+)(?P<lvl>" + "|".join(LEVEL) + r")\b"
    r"(?:(?P<s2>[ \t]+)(?P<tag>\[[^\]\n]*\]))?"
    r"(?:(?P<s3>[ \t]+)(?P<logger>[A-Za-z_][\w.\-]*):(?= |$))?"
    r"(?P<msg>.*)\Z", re.S)
# "model_router: <event words> key=..." or "model_router registered (...)"
EVENT = re.compile(r"(?P<pre>[ \t]*)(?P<name>model_router)(?P<colon>:?)(?P<sp>[ \t]+)"
                   r"(?P<event>[^\s=(][^=(]*?)(?=[ \t]+[A-Za-z_]\w*=|[ \t]*\(|[ \t]*$)")
FIELD = re.compile(r"(?<![\w=\-])(?P<key>[A-Za-z_]\w*)=(?P<val>[^\s)]*)")
BAD_WORDS = re.compile(r"refus|error|errored|fail|unavailable|unroutable|no-candidate|skipped|disabled|"
                       r"tripped|denied|miss", re.I)

VALUE_COLOUR = {
    "model": CYAN, "served": CYAN, "requested": CYAN, "classifier_model": CYAN,
    "routes": MAGENTA, "source": MAGENTA, "mode": MAGENTA,
    "tier": BLUE, "family": BLUE, "privacy": BLUE,
    "reason": YELLOW, "reasons": YELLOW, "miss": YELLOW, "dropped": YELLOW,
}
STATUS_KEYS = ("outcome", "status", "classifier_outcome")


def _p(text: str, code: str) -> str:
    return f"\x1b[{code}m{text}{RESET}" if text else text


def _value(key: str, val: str) -> str:
    if not val or val == "-":
        return val
    if key in STATUS_KEYS:
        return _p(val, BOLD + ";" + (YELLOW if BAD_WORDS.search(val) else GREEN))
    if key == "model" and "->" in val:
        src, _, dst = val.partition("->")
        return _p(src, CYAN) + _p("->", DIM) + _p(dst, BOLD + ";" + CYAN)
    code = VALUE_COLOUR.get(key)
    return _p(val, code) if code else val


def _fields(text: str) -> str:
    out, pos = [], 0
    for m in FIELD.finditer(text):
        out.append(text[pos:m.start()])
        out.append(_p(m["key"] + "=", DIM) + _value(m["key"], m["val"]))
        pos = m.end()
    out.append(text[pos:])
    return "".join(out)


def _message(msg: str) -> str:
    m = EVENT.match(msg)
    if not m:
        return _fields(msg)
    event = m["event"]
    code = BOLD + ";" + (YELLOW if BAD_WORDS.search(event) else MAGENTA)
    head = m["pre"] + _p(m["name"] + m["colon"], DIM) + m["sp"] + _p(event, code)
    return head + _fields(msg[m.end():])


def paint_text(line: str) -> str | None:
    """Painted line (without its end-of-line), or None when not recognised."""
    h = HEADER.match(line)
    if not h:
        return None
    parts = [_p(h["ts"], DIM), h["s1"], _p(h["lvl"], LEVEL[h["lvl"]])]
    if h["tag"] is not None:
        parts += [h["s2"], _p(h["tag"], DIM)]
    if h["logger"] is not None:
        parts += [h["s3"], _p(h["logger"], BLUE), ":"]
    parts.append(_message(h["msg"]))
    return "".join(parts)


def paint_line(raw: bytes) -> bytes:
    """One record (with or without its newline) -> coloured bytes, or raw unchanged."""
    if b"\x1b" in raw:
        return raw
    body = raw.rstrip(b"\r\n")
    eol = raw[len(body):]
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        return raw
    painted = paint_text(text)
    return raw if painted is None else painted.encode("utf-8") + eol


HOLD_SECONDS = 0.1      # --hermes: longest an unterminated line waits for its end
HOLD_BYTES = 65536      # --hermes: longest unterminated line held before it is written


def paint_hermes_text(line: str) -> str | None:
    """Hermes record header painted (message kept unless model_router), or None."""
    h = HEADER.match(line)
    if not h or h["logger"] is None:
        return None
    parts = [_p(h["ts"], DIM), h["s1"], _p(h["lvl"], LEVEL[h["lvl"]])]
    if h["tag"] is not None:
        parts += [h["s2"], _p(h["tag"], DIM)]
    parts += [h["s3"], _p(h["logger"], BLUE), ":"]
    msg = h["msg"]
    router = h["logger"].rsplit(".", 1)[-1] == "model_router" or EVENT.match(msg)
    parts.append(_message(msg) if router else msg)
    return "".join(parts)


def paint_hermes_line(raw: bytes) -> bytes:
    """One Hermes record (with or without its newline) -> coloured bytes, or raw unchanged."""
    if b"\x1b" in raw:
        return raw
    body = raw.rstrip(b"\r\n")
    eol = raw[len(body):]
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        return raw
    painted = paint_hermes_text(text)
    return raw if painted is None else painted.encode("utf-8") + eol


def _write(out: bytes) -> None:
    while out:
        out = out[os.write(1, out):]


def stream_hermes(hold: float = HOLD_SECONDS, cap: int = HOLD_BYTES) -> None:
    """stdin -> stdout for a live tail: complete lines painted at once, partial lines held only briefly."""
    pending = b""        # start of a line not yet written (only when not midline)
    midline = False      # part of the current line was already written unpainted
    deadline = 0.0       # monotonic time by which pending must be written (set at its first byte)
    while True:
        if pending:
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([0], [], [], left)[0]:
                _write(pending)                  # the line's end is late: show what there is
                pending, midline = b"", True
                continue
        chunk = os.read(0, 65536)
        if not chunk:
            break
        if midline:
            head, nl, chunk = chunk.partition(b"\n")
            _write(head + nl)
            if not nl:
                continue
            midline = False
        prev = pending
        pending += chunk
        *complete, pending = pending.split(b"\n")
        had_pending = bool(prev) and not complete
        if complete:
            _write(b"".join(paint_hermes_line(rec + b"\n") for rec in complete))
        if len(pending) >= cap:
            _write(pending)
            pending, midline = b"", True
        elif pending and not had_pending:
            deadline = time.monotonic() + hold   # the hold counts from the line's first byte, not the last read
    if pending:
        _write(pending if midline else paint_hermes_line(pending))


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv not in ([], ["--hermes"]):
        print("usage: router-log-colour.py [--hermes] < records", file=sys.stderr)
        return 2
    signal.signal(signal.SIGINT, signal.SIG_IGN)    # drain; the producer's exit ends input
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)   # reader gone: stop like grep/tail would
    if argv:
        stream_hermes()
        return 0
    pending = b""
    while True:
        chunk = os.read(0, 65536)
        if not chunk:
            break
        pending += chunk
        *complete, pending = pending.split(b"\n")
        if complete:
            out = b"".join(paint_line(rec + b"\n") for rec in complete)
            while out:
                out = out[os.write(1, out):]
    if pending:
        out = paint_line(pending)
        while out:
            out = out[os.write(1, out):]
    return 0


if __name__ == "__main__":
    sys.exit(main())
