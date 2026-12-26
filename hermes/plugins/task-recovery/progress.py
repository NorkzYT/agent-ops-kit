"""Progress signals for Orca. Tool output is evidence, never authority."""

import json
import re

READ = re.compile(r"\b(?:ls|head|tail|sed|cat|grep|rg|find|read_file|search_files|read_text)\b")
START = r"""(?:^|[;&|\n]|\bterminal\(\s*(?:command\s*=\s*)?['"])\s*(?:[\w./-]+/)?"""
CHECK = re.compile(
    START + r"(?:(?:python[\d.]*\s+-m\s+)?(?:pytest|unittest)|"
    r"(?:go|cargo|npm|make)\s+test|gradlew\s+test\w*)\b"
)
WRITE = re.compile(
    START + r"(?:git commit|apply_patch)\b|"
    r"\b(?:write_file|apply_patch|write_text|write_bytes|edit_file)\s*\("
)
MILESTONES = {"edit", "test", "checklist", "delegate"}
HINTS = {
    "inspection": "Repeated inspection. Use evidence already gathered. For implementation work, "
    "try the smallest authorized change and a focused test. Respect read-only scope.",
    "failure": "Repeated tool failures. Diagnose the common cause and change approach. "
    "Do not repeat a command with uncertain side effects.",
    "stalled": "Thirty minutes without an observed edit or test milestone. Check actual progress, "
    "including running jobs. Record evidence and the next concrete step on the checklist.",
    "blocked": "Progress is still unclear. Stop repeating the same approach. Report the specific "
    "blocker, evidence and smallest missing step. Continue independent authorized work.",
}


def decode(value, default):
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except (ValueError, RecursionError):
        return default


def events(rows):
    """Map chat messages or a bounded DB read into result IDs, times and plain categories."""
    calls = {}
    for row in rows:
        batch = decode(row.get("tool_calls"), [])
        for call in batch if isinstance(batch, list) else []:
            if (
                isinstance(call, dict)
                and isinstance(call.get("id"), str)
                and isinstance(call.get("function"), dict)
            ):
                calls[call.get("id")] = call["function"]
        if row.get("role") != "tool":
            continue
        key = row.get("tool_call_id")
        fn = calls.get(key, {}) if isinstance(key, str) else {}
        name = row.get("tool_name") or row.get("name") or fn.get("name")
        result = decode(row.get("content"), {})
        result = result if isinstance(result, dict) else {}
        args = decode(fn.get("arguments"), {})
        command = str(args.get("command") or args.get("code") or "") if isinstance(args, dict) else ""
        status = result.get("status")
        if (
            result.get("error")
            or result.get("not_found")
            or status in ("failed", "error")
            or result.get("success") is False
            or result.get("exit_code") not in (None, 0, "0")
        ):
            kind = "failure"
        elif name in ("write_file", "patch", "edit_file", "apply_patch"):
            kind = "edit"
        elif name in ("todo", "todo_list"):
            kind = "checklist"
        elif name == "delegate_task":
            kind = "delegate"
        elif name in ("read_file", "search_files", "list_directory"):
            kind = "inspection"
        elif name in ("terminal", "execute_code"):
            if status in ("running", "background") or result.get("background"):
                kind = "wait"
            elif WRITE.search(command):
                kind = "edit"
            elif CHECK.search(command):
                kind = "test"
            else:
                kind = "inspection" if READ.search(command) else "other"
        else:
            kind = "wait" if name in ("process", "process_manage") else "other"
        yield row.get("id"), row.get("timestamp"), kind


def signal(kinds, elapsed):
    """Suggestions only. An idle chat, waiting process or approval never starts work."""
    if not kinds or kinds[-1] in MILESTONES or kinds[-1] == "wait":
        return
    if kinds[-3:] == ["failure"] * 3:
        return "blocked" if kinds[-6:] == ["failure"] * 6 else "failure"
    if kinds[-1] == "inspection":
        if kinds[-30:].count("inspection") >= 24:
            return "blocked"
        if kinds[-12:].count("inspection") >= 8:
            return "inspection"
    if elapsed >= 1800 and len(kinds) >= 3:
        return "stalled"


def checkpoint_progress(db, sid, start):
    # Only references leave this function. Bound the working set on long sessions.
    rows = db.execute(
        """
        SELECT id, timestamp, role, tool_name, tool_call_id, tool_calls, substr(content,1,32768) AS content
        FROM messages WHERE session_id=? AND id>=? AND active=1 AND role IN ('assistant','tool')
        ORDER BY id DESC LIMIT 160
    """,
        (sid, start),
    ).fetchall()
    steps = list(events(dict(row) for row in reversed(rows)))
    markers = [(i, k) for i, _, k in steps if k in MILESTONES]
    last_action, last = next(((i, t) for i, t, k in reversed(steps) if k in ("edit", "test")), (0, None))
    if last is None:
        last = db.execute(
            "SELECT timestamp FROM messages WHERE id=? AND session_id=?", (start, sid)
        ).fetchone()[0]
    tail = [k for i, _, k in steps if i > last_action]
    elapsed = (steps[-1][1] or 0) - (last or 0) if steps else 0
    return {"milestones": markers[-12:], "signal": signal(tail, elapsed)}
