"""Read-only Hermes receipts shared by the supervisor and the turn guard."""

import json
import re
import sqlite3

PREFIX = "[kit-recovery "
MARKER = re.compile(r"^\[kit-recovery (\d+)/(\d+) attempt ([12])\]")
TRANSIENT = {"timeout", "overloaded", "server_error", "empty_response", "gateway_connection"}


def connect(path):
    conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA trusted_schema=OFF")
    conn.execute("BEGIN")
    return conn


def latest(db, sid, before=None):
    return db.execute(
        "SELECT seq, status, outcome, payload_json FROM session_admissions "
        "WHERE target_session_id=? AND seq<? ORDER BY seq DESC LIMIT 1",
        (sid, before or 2**63 - 1),
    ).fetchone()


def owned(db, sid):
    """Do not compete with the goal scheduler, a paused goal, or a child with a result due."""
    goal = db.execute("SELECT value FROM state_meta WHERE key=?", ("goal:" + sid,)).fetchone()
    if goal and json.loads(goal[0]).get("status") not in ("completed", "cancelled", "cleared"):
        return True
    return bool(db.execute(
        "SELECT 1 FROM async_delegations WHERE parent_session_id=? "
        "AND (state IN ('running','pending','unknown') OR delivery_state NOT IN ('delivered','dropped')) LIMIT 1",
        (sid,),
    ).fetchone())


def failure(db, sid, admission):
    """Only structured terminal failures qualify. Never interpret prose as a retry signal."""
    if not admission or (admission["status"], admission["outcome"]) != ("terminal", "failed"):
        return
    row = db.execute(
        "SELECT id,display_kind,display_metadata,timestamp FROM messages "
        "WHERE session_id=? ORDER BY id DESC LIMIT 1",
        (sid,),
    ).fetchone()
    if not row or row["display_kind"] != "failed_turn":
        return
    if owned(db, sid) or db.execute(
        "SELECT 1 FROM session_turn_leases WHERE conversation_id=? AND expires_at>unixepoch()", (sid,)
    ).fetchone():
        return
    return classify(row["display_metadata"])


def classify(metadata):
    meta = json.loads(metadata or "{}")
    surface = meta.get("error_surface", {})
    code = surface.get("code")
    if code in ("context_compression_timeout", "context_overflow") and re.fullmatch(
        r"Context compression could not bring this session under the model's context window "
        r"\(~[\d,]+ tokens vs [\d,]+\)\. The provider call was not sent\. Start a new session with /new; "
        r"this session is too large to compress further\.",
        meta.get("error") or "",
    ):
        return "preflight"
    if code == "context_overflow" or (
        code == "truncated"
        and re.fullmatch(
            r"Prompt used [\d,]+ of [\d,]+ context tokens; no room to answer", meta.get("error", "")
        )
    ):
        return "context"
    if code in TRANSIENT and surface.get("retryable") is True:
        return "transient"


def continuation(seq, last, attempt):
    return (
        f"[kit-recovery {seq}/{last} attempt {attempt}] "
        "Resume only the unfinished request in this chat. Keep its original scope, time budget, "
        "model route and approvals. Check the saved todo list, relevant Honcho decisions, workspace, "
        "running processes and prior effects first. Never repeat an uncertain external action or "
        "take over an active writer. Use small reads. Verify remaining work. No new permission is granted."
    )


def validate(db, sid, text):
    """Recheck inside Hermes so an intervening user turn invalidates a queued recovery."""
    match = MARKER.match(text)
    if not match or owned(db, sid):
        return False
    seq, last, attempt = map(int, match.groups())
    if text != continuation(seq, last, attempt):
        return False
    current = latest(db, sid)
    if (
        not current
        or current["status"] != "started"
        or json.loads(current["payload_json"]).get("text") != text
    ):
        return False
    prior = latest(db, sid, current["seq"])
    if not prior or prior["seq"] != seq or prior["outcome"] != "failed":
        return False
    # Some adapters have already stored the inbound user row when the hook runs.
    rows = db.execute(
        "SELECT id,role,content,display_kind,display_metadata FROM messages WHERE session_id=? "
        "AND id>=? ORDER BY id LIMIT 3",
        (sid, last),
    ).fetchall()
    return (
        bool(rows)
        and rows[0]["id"] == last
        and rows[0]["display_kind"] == "failed_turn"
        and bool(classify(rows[0]["display_metadata"]))
        and (len(rows) == 1 or len(rows) == 2 and rows[1]["role"] == "user" and rows[1]["content"] == text)
    )
