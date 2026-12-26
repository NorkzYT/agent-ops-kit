# ruff: noqa: N999
"""Fresh working context for a verified continuation. Never rewrite the transcript."""

import sqlite3
import time
from collections import deque
from contextlib import closing
from functools import lru_cache, partial
from pathlib import Path

from . import goal_guard
from .progress import HINTS, events, signal
from .recovery import PREFIX, connect, validate

# Keep only the most recent validated turn identities. No transcript content.
APPROVED = deque(maxlen=128)


def before_turn(session_id, turn_id, user_message, *, limit=0, **kwargs):
    if not isinstance(user_message, str):
        return
    if not user_message.startswith(PREFIX):
        if isinstance(session_id, str) and turn_id and not kwargs.get("parent_session_id"):
            return goal_guard.check(session_id, user_message, limit=limit)
        return
    try:
        with closing(connect(Path(__file__).resolve().parents[2] / "state.db")) as db:
            if turn_id and validate(db, session_id, user_message):
                APPROVED.append((session_id, turn_id))
                return
    except (ValueError, TypeError, KeyError, AttributeError, OSError, sqlite3.Error):
        return {"action": "block", "message": "Recovery skipped. Checkpoint verification failed."}
    return {"action": "block", "message": "Recovery skipped. The saved turn no longer matches this chat."}


@lru_cache(maxsize=256)
def since(session_id, turn_id, milestone):
    return time.monotonic()


def guide(messages, boundary, session_id, turn_id):
    # Inspect the live request so even a turn not yet flushed to SQLite gets feedback.
    recent = messages[max(boundary + 1, len(messages) - 160) :]
    steps = list(events(recent))
    kinds = [kind for _, _, kind in steps]
    done = max((i for i, kind in enumerate(kinds) if kind in ("edit", "test")), default=-1)
    results = [m for m in recent if m.get("role") == "tool"]
    marker = results[done].get("tool_call_id") if done >= 0 else None
    start = since(session_id, turn_id, marker if isinstance(marker, str) else None)
    hint = signal(kinds[done + 1 :], time.monotonic() - start)
    if not hint:
        return messages
    # Keep the original user instruction and each tool exchange together.
    note = {
        "role": "assistant",
        "content": "[Progress check. " + HINTS[hint] + " Preserve existing limits and approvals.]",
    }
    return messages[: boundary + 1] + [note] + messages[boundary + 1 :]


def trim_results(messages):
    # Keep message order, all tool IDs, instructions and the last two results intact.
    # The Ollama relay additionally bounds tool arguments after provider conversion.
    sizes = [
        (i, len(m["content"].encode()))
        for i, m in enumerate(messages)
        if m.get("role") == "tool" and isinstance(m.get("content"), str)
    ]
    total = sum(size for _, size in sizes)
    if total <= 96 * 1024:
        return messages
    view = list(messages)
    marker = "[Old output omitted for context space. Verify prior effects before repeating any action.]"
    for i, size in sizes[:-2]:
        if size > len(marker):
            view[i] = dict(view[i], content=marker)
            total -= size - len(marker)
        if total <= 48 * 1024:
            break
    return view


def handoff(history):
    """Preserve the latest bounded checklist as a tool exchange, never as instructions."""
    keep = {i for i, m in enumerate(history) if m.get("role") in ("system", "developer", "user")}
    for i in range(len(history) - 2, -1, -1):
        call, result = history[i : i + 2]
        calls = call.get("tool_calls")
        if call.get("role") != "assistant" or not isinstance(calls, list) or len(calls) != 1:
            continue
        item = calls[0]
        if (isinstance(item, dict) and (item.get("function") or {}).get("name") in ("todo", "todo_list")
                and result.get("role") == "tool" and item.get("id")
                and item["id"] == result.get("tool_call_id")):
            if len(str(call).encode()) + len(str(result).encode()) <= 16384:
                keep.update((i, i + 1))
            break
    return [history[i] for i in sorted(keep)]


def compact(request, session_id="", turn_id="", **kwargs):
    messages = request.get("messages")
    if not messages or not turn_id:
        return
    boundary = next((i for i in range(len(messages) - 1, -1, -1) if messages[i].get("role") == "user"), None)
    if boundary is None:
        return
    text = str(messages[boundary].get("content", ""))
    view = messages
    if PREFIX in text:
        if (session_id, turn_id) not in APPROVED:
            return
        history = handoff(messages[:boundary])
        if len(history) < boundary and any(m.get("role") == "user" for m in history):
            view = history + messages[boundary:]
            boundary = len(history)
    if session_id.startswith("local-"):
        view = trim_results(guide(view, boundary, session_id, turn_id))
    if view is not messages:
        return {"request": dict(request, messages=view), "source": "task-recovery"}


def register(ctx):
    limit = ctx.get_config("goal_request_limit", 0)
    if type(limit) is not int or limit < 0:
        raise ValueError("goal_request_limit must be a non-negative integer")
    ctx.register_hook("pre_llm_call", partial(before_turn, limit=limit) if limit else before_turn)
    ctx.register_middleware("llm_request", compact)
