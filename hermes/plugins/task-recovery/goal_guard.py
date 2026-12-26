"""Break repeated automatic status replies without treating chat text as permission."""

import hashlib
import json
import logging
import tempfile
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from .recovery import connect

HEADER = "[Continuing toward your standing goal]"
PAUSE = "Repeated goal replies without a tool action"
WAIT = "Waiting for work already running in this session"
REDIRECT = (
    "The last automatic turns repeated a status without a tool action. Do not repeat "
    "the report or ask again for unchanged permission. Check actual tool results and "
    "existing approvals. Take a different authorized step now. If an owner is working, "
    "identify that job for the goal judge to wait on. If only a human decision remains, "
    "identify the exact missing decision and why independent work is exhausted."
)


def automatic(db, sid, text):
    # More wakes can already be queued behind the one that actually owns the turn.
    rows = db.execute(
        "SELECT principal_id,payload_json FROM session_admissions "
        "WHERE target_session_id=? AND status='started' LIMIT 2", (sid,)
    ).fetchall()
    if len(rows) != 1:
        return False
    principal, raw = rows[0]
    payload = json.loads(raw)
    meta = payload.get("local_automation_v1") or {}
    route = meta.get("route")
    identity = json.loads(meta.get("identity", "null"))
    return (
        isinstance(route, str) and principal == "automation:" + route
        and meta.get("owner") == meta.get("target") == sid
        and isinstance(identity, list) and identity[:2] == ["goal-continuation", route]
        and payload.get("text") == text
    )


def repeats(db, sid, text):
    """Only consecutive auto-turn pairs. An intervening user, tool or result resets the run."""
    rows = list(db.execute(
        "SELECT role,display_kind,CASE WHEN role='user' THEN content=? "
        "WHEN role='assistant' THEN substr(content,1,8192) END,tool_calls IS NOT NULL "
        "FROM messages WHERE session_id=? AND active=1 ORDER BY id DESC LIMIT 7", (text, sid)
    ))
    expected = ("user", "internal_notification", 1, 0)
    if rows and tuple(rows[0]) == expected:  # inbound row may already be stored
        rows.pop(0)
    previous = None
    count = 0
    for response, prompt in zip(rows[::2], rows[1::2]):
        role, kind, content, calls = response
        if (tuple(prompt) != expected or role != "assistant" or kind or calls
                or not isinstance(content, str) or len(content) == 8192):
            break
        words = set(re.findall(r"\w+", content.casefold()))
        if not words or (previous and len(previous & words) < 0.8 * len(previous | words)):
            break
        # A changed test count, build number or ticket can be new evidence.
        if previous and any(re.search(r"\d", word) for word in previous ^ words):
            break
        previous = words
        count += 1
    return count


def usage(path, sid):
    """Count persisted main session calls since the first turn of this goal round."""
    with closing(connect(path)) as db:
        row = db.execute(
            "SELECT json_extract(value,'$.created_at'), coalesce(json_extract(value,'$.round'),0), "
            "s.api_call_count FROM state_meta JOIN sessions s ON s.id=? "
            "WHERE key=? AND json_extract(value,'$.status')='active'", (sid, "goal:" + sid)
        ).fetchone()
    if row is None:
        return None
    created, number, calls = row
    if not created or type(calls) is not int or calls < 0:
        raise ValueError("missing call counter")
    # One small checkpoint per session. Never write to Hermes' own database.
    root = path.parent / "goal-usage"
    root.mkdir(mode=0o700, exist_ok=True)
    name = hashlib.sha256(sid.encode()).hexdigest()
    checkpoint = root / name
    identity = [created, number]
    try:
        saved, base = json.loads(checkpoint.read_text())
    except FileNotFoundError:
        saved = base = None
    if saved != identity:
        base = calls
        with tempfile.NamedTemporaryFile(mode="w", dir=root, delete=False) as tmp:
            json.dump([identity, base], tmp)
        Path(tmp.name).replace(checkpoint)
    if type(base) is not int or not 0 <= base <= calls:
        raise ValueError("call counter regressed")
    return identity, calls - base


def check(sid, text, path=None, limit=0):
    if not sid.startswith("local-"):
        return
    path = path or Path(__file__).resolve().parents[2] / "state.db"
    measured = None
    if limit:
        try:
            measured = usage(path, sid)
        except (ValueError, TypeError, OSError, sqlite3.Error):
            logging.getLogger(__name__).warning("goal usage checkpoint unavailable")
    if not limit and not text.startswith(HEADER):
        return
    try:
        with closing(connect(path)) as db:
            if not automatic(db, sid, text):
                return
            count = repeats(db, sid, text)
        from hermes_cli.goals import GoalManager, count_active_delegations, gather_background_processes

        manager = GoalManager(session_id=sid)
        state = manager.state
        if not state:
            return
        # The owner can enqueue several wakes before a pause takes effect.
        # The authenticated admission above excludes human input and worker
        # completion notices regardless of what their text looks like.
        if state.status in ("paused", "done"):
            return {"action": "block", "message": "Skipped queued continuation of a paused or finished goal."}
        if not manager.is_active():
            return
        with manager.unless_replaced():
            if limit:
                if measured is None or measured[0] != [state.created_at, state.round]:
                    return {"action": "block", "message": "Goal usage unavailable. Check /goal status."}
                used = measured[1]
                logging.getLogger("hermes.plugin.model_router").info(
                    "model_router: goal sid=%s requests=%d limit=%d",
                    hashlib.sha256(sid.encode()).hexdigest()[:8], used, limit)
                if used >= limit:
                    reason = f"Request budget reached ({used}/{limit}). Use /goal continue for a new round."
                    manager.pause(reason)
                    if not manager.superseded:
                        return {"action": "block", "message": reason}
                    return {"action": "block", "message": "Goal changed while checking usage."}
            # A failed quality gate has its own continuation text. It still
            # spends the request budget, but is not a repeated status reply.
            if manager.next_continuation_prompt() != text:
                return
            if state.waiting_reason == WAIT:
                if manager.is_waiting():
                    return {"action": "block", "message": "Goal is already waiting for its scheduled check."}
            elif state.waiting_until or state.waiting_on_session or state.waiting_on_pid:
                return  # leave other native wait barriers alone
            count = min(count, state.turns_used)  # a new round gets a fresh start
            if count < 2:
                return
            if count == 2:
                return {"context": REDIRECT}
            children = count_active_delegations(sid)
            if children or gather_background_processes(owner_task_id=sid):
                manager.wait_for_seconds(180, WAIT, on_delegations=children)
                message = WAIT + ". The goal is parked for up to three minutes."
            else:
                manager.pause(PAUSE)
                message = PAUSE + ". Goal paused. Check /goal status and resolve the blocker before /goal resume."
            if not manager.superseded:
                return {"action": "block", "message": message}
    except (ImportError, AttributeError, KeyError, TypeError, ValueError, OSError, sqlite3.Error):
        # Unknown admission formats or unavailable goal APIs must not block a user turn.
        return
