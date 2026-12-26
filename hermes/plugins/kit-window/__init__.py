"""Bound private tool history at Hermes preflight, before provider middleware."""

import json
from copy import deepcopy

from agent.context_compressor import ContextCompressor, estimate_messages_tokens_rough

NOTICE = (
    "[Private working context rolled forward. Earlier tool exchanges are archived. "
    "Use the latest checklist and verify prior effects, pending jobs and ownership before acting. "
    "Check tests against the current revision. Continue only authorized unfinished work. "
    "If scope or an outcome is unclear, do not repeat side effects.]"
)


def groups(rows):
    """Keep a call and all its results together, including parallel and pending calls."""
    for i, row in enumerate(rows):
        if row.get("role") == "tool":
            continue
        end = i + 1
        while end < len(rows) and rows[end].get("role") == "tool":
            end += 1
        yield rows[i:end]


def window(rows):
    # Only archive assistant work. Preserve all instruction rows verbatim, in order.
    # Keep the newest exchange even if large. Never truncate a pending call.
    if not rows or rows[0].get("role") == "tool":
        return
    batches = list(groups(rows))
    keep = {len(batches) - 1}
    todo = False
    for index in reversed(range(len(batches))):
        batch = batches[index]
        first = batch[0]
        if first.get("role") != "assistant":
            keep.add(index)
        elif not todo and (
            any(r.get("tool_name") in ("todo", "todo_list") for r in batch)
            or any((c.get("function") or {}).get("name") in ("todo", "todo_list")
                   for c in first.get("tool_calls") or [] if isinstance(c, dict))
        ):
            keep.add(index)
            todo = True
    # Reserve space for the system prompt, tool schemas and the next result.
    room = 48000
    for index in reversed(range(len(batches))):
        batch = batches[index]
        if index in keep or batch[0].get("content") == NOTICE:
            continue
        size = len(json.dumps(batch, ensure_ascii=False, default=str).encode())
        if size > room:
            break
        keep.add(index)
        room -= size
    if len(keep) == len(batches):
        return
    result = []
    inserted = False
    for i, batch in enumerate(batches):
        if i in keep:
            result.extend(batch)
        elif not inserted:
            result.append({"role": "assistant", "content": NOTICE})
            inserted = True
    return result


class PrivateWindow(ContextCompressor):
    @property
    def name(self):
        return "kit-window"

    def compress(self, messages, current_tokens=None, focus_topic=None, force=False,
                 memory_context="", bypass_cooldown=False):
        # Hermes owns persistence and the session lock. Leave ordinary and
        # user-directed compaction on its native path when no rollover is needed.
        if not focus_topic and any(m.get("role") == "tool" for m in messages):
            candidate = window(messages)
            if candidate and estimate_messages_tokens_rough(candidate) < 0.85 * estimate_messages_tokens_rough(messages):
                from agent.conversation_compression import _raise_if_stale_attempt

                _raise_if_stale_attempt(self)
                self._begin_compress_attempt(current_tokens, force)
                return self._finalize_compressed(
                    deepcopy(candidate), messages, len(messages), bool(self._spared_pending_tool_round(messages))
                )
        return super().compress(messages, current_tokens, focus_topic, force, memory_context, bypass_cooldown)


def register(ctx):
    ctx.register_context_engine(PrivateWindow(
        model="ollama", config_context_length=65536, threshold_tokens_cap=40960,
        protect_last_n=6, proactive_prune_tokens=32768, proactive_prune_min_result_chars=2000,
        quiet_mode=True,
    ))
