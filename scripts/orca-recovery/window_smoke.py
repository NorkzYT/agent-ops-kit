"""Synthetic check inside the pinned agent with a disposable HERMES_HOME."""
from copy import deepcopy

from agent.agent_init import _select_context_engine
from agent.context_compressor import estimate_messages_tokens_rough

engine = _select_context_engine({"context": {"engine": "kit-window"}})
assert engine and engine.name == "kit-window"
engine.update_model(model="test-local", context_length=65536, provider="custom",
                    base_url="http://127.0.0.1:1/v1", api_key="test", api_mode="chat_completions")
print("trigger", engine.threshold_tokens)
assert engine.should_compress(42000)
rows = [{"role": "user", "content": "Test only. No publishing."}]
for i in range(80):
    if i == 52:
        rows.append({"role": "user", "content": "Also verify rollback."})
    name = "todo_list" if i == 20 else "terminal"
    call = {"id": str(i), "type": "function",
            "function": {"name": name, "arguments": "{}" if i == 20 else '{"code":"' + "test " * 700 + '"}'}}
    rows += [{"role": "assistant", "tool_calls": [call], "content": ""},
             {"role": "tool", "tool_call_id": str(i),
              "content": "checklist" if i == 20 else "synthetic test result\n" * 600}]
original = deepcopy(rows)
before = estimate_messages_tokens_rough(rows)
after = engine.compress(rows, current_tokens=before)
size = estimate_messages_tokens_rough(after)
print("estimated message tokens", before, "->", size)
assert before > 155473 and size < 20000 and original == rows
assert [r["content"] for r in rows if r["role"] == "user"] == [r["content"] for r in after if r["role"] == "user"]
assert after[-1]["tool_call_id"] == "79" and any(r.get("content") == "checklist" for r in after)
# A second pass must preserve checklist state without accumulating rollover notes.
next_rows = after + rows[110:]
next_window = engine.compress(next_rows, current_tokens=estimate_messages_tokens_rough(next_rows))
assert sum(str(r.get("content")).startswith("[Private working context") for r in next_window) == 1
assert sum(r.get("content") == "checklist" for r in next_window) == 1
assert engine.compression_count == 2
