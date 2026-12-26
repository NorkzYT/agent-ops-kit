"""Only this service has an outbound route. Never forward headers or follow redirects."""
import base64
import http.client
import ipaddress
import json
import os
import re
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

NETWORKS = [ipaddress.ip_network(x) for x in
            ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10")]


def target(url):
    host = ipaddress.IPv4Address(urlsplit(url).hostname)
    if url.rstrip("/") != f"http://{host}:11434/v1" or not any(host in n for n in NETWORKS):
        raise ValueError("Expected a private IPv4 Ollama endpoint on port 11434")
    return str(host)


def check_model(name, metadata):
    if (not re.fullmatch(r"[a-zA-Z0-9_./:-]+", name) or "cloud" in name.lower()
            or metadata.get("remote_model") or metadata.get("remote_host")
            or metadata.get("details", {}).get("format") != "gguf"):
        raise ValueError("Expected an installed local GGUF model")


def supports_chat(metadata):
    caps = metadata.get("capabilities")
    return isinstance(caps, list) and "completion" in caps


def chat_catalog(host):
    """Inspect installed tags only. Never pull a model or run inference."""
    conn = http.client.HTTPConnection(host, 11434, timeout=2)
    try:
        conn.request("GET", "/api/tags")
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("Cannot list installed models")
        rows = json.load(response)["models"]
        if not isinstance(rows, list):
            raise ValueError("Invalid model inventory")
        found = set()
        for row in rows:
            name = row.get("name")
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_./-]+:[A-Za-z0-9_.-]+", name):
                continue
            try:
                check_model(name, row)
            except ValueError:
                continue
            conn.request("POST", "/api/show", json.dumps({"model": name}),
                         {"Content-Type": "application/json"})
            response = conn.getresponse()
            if response.status != 200:
                response.read()
                continue
            metadata = json.load(response)
            try:
                check_model(name, metadata)
            except ValueError:
                continue
            if supports_chat(metadata):
                found.add(name)
        return sorted(found)
    finally:
        conn.close()


def payload(path, data, chat, embedding):
    if path == "/v1/embeddings":
        allowed = [embedding]
        data["dimensions"] = 1536
    elif path == "/v1/chat/completions":
        allowed = chat
    else:
        raise ValueError("Unknown endpoint")
    if data.get("model") not in allowed:
        raise ValueError("Unknown model")
    return json.dumps(data).encode()


def browser_tools(tools, messages):
    """Advertise one browser per turn. Do not change Neo-only installations or worker profiles."""
    def name(tool):
        return tool.get("function", {}).get("name", "")

    pane = "mcp__orca_pane__pane"
    neo = "mcp__browseros_neo__"
    if not any(name(t) == pane for t in tools) or not any(name(t).startswith(neo) for t in tools):
        return tools
    current = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
    # This is a tool preference, never an authorization or an access control.
    explicit = re.search(
        r"(?im)(?:^\s*|\b(?:use|using|via|in|with|through|open|on)\s+(?:the\s+)?)"
        r"(?:browseros[ _-]?)?neo\b", current)
    if explicit and not re.search(r"\borca\s+(?:browser|pane)\b", current, re.I):
        return [t for t in tools if name(t) != pane]
    return [t for t in tools if not name(t).startswith(neo)]


def compact_calls(messages):
    """Bound generated tool arguments too. Drop only complete exchanges in the model view."""
    groups = []
    total = 0
    current = 0
    for start, message in enumerate(messages):
        if message["role"] == "user":
            current = len(groups)
        calls = message.get("tool_calls")
        if message["role"] != "assistant" or not calls:
            continue
        end = start + 1
        while end < len(messages) and messages[end]["role"] == "tool":
            end += 1
        results = messages[start + 1:end]
        if (len(results) != len(calls)
                or {m.get("tool_call_id") for m in results} != {c["id"] for c in calls}):
            continue
        size = len(json.dumps(calls, ensure_ascii=False).encode())
        groups.append((start, end, size))
        total += size

    if len(groups) <= 32 and total <= 24 * 1024:
        return messages

    # A hint, never a permission check. Commands can combine reads and writes.
    inspections = sum(all(is_inspection(c["function"]) for c in messages[start]["tool_calls"])
                      for start, _, _ in groups[max(current, len(groups) - 12):])
    # Reclaim in batches. Keep the latest complete exchange even if it alone is oversized.
    view = []
    cursor = 0
    for i, (start, end, size) in enumerate(groups[:-1]):
        if len(groups) - i <= 16 and total <= 12 * 1024:
            break
        view.extend(messages[cursor:start])
        if not cursor:
            hint = (" Repeated inspection detected. Update the checklist and take the next "
                    "authorized, verifiable step or identify the specific blocker."
                    if inspections >= 8 else "")
            view.append(dict(role="assistant", content=(
                "[Older tool exchanges omitted for context space. Check actual progress and "
                f"prior effects before repeating any action.{hint}]")))
        if messages[start]["content"] or messages[start].get("images"):
            view.append({k: v for k, v in messages[start].items() if k != "tool_calls"})
        cursor = end
        total -= size
    return view + messages[cursor:]


def is_inspection(fn):
    if fn["name"] in ("read_file", "search_files"):
        return True
    if fn["name"] not in ("execute_code", "terminal"):
        return False
    return re.search(r"\b(?:ls|head|tail|sed|cat|grep|rg|find|read_file|search_files)\b",
                     str(fn["arguments"])) is not None


def bound_tool_history(messages):
    """Backstop for empty summaries and restored sessions. Only change the outbound model view."""
    marker = "\n[Tool output omitted for context space. Request a narrower range if needed.]\n"
    limit = 16 * 1024
    side = (limit - len(marker)) // 2
    results = []
    total = 0
    for message in messages:
        if message["role"] != "tool":
            continue
        raw = message["content"].encode()
        if len(raw) > limit:
            message["content"] = raw[:side].decode(errors="ignore") + marker + raw[-side:].decode(errors="ignore")
        size = len(message["content"].encode())
        results.append((message, size))
        total += size

    # Reclaim in batches to avoid invalidating the prefix cache on every call.
    # Always retain the newest result and every call/result pairing.
    if total > 40 * 1024:
        for message, size in results[:-1]:
            if size > len(marker):
                message["content"] = marker
                total -= size - len(marker)
            if total <= 24 * 1024:
                break


def native(data, capabilities=()):
    """Ollama's /v1 path ignores options.num_ctx on this server. Request a real 64k window."""
    options = {key: data[key] for key in ("temperature", "top_p", "seed", "stop")
               if data.get(key) is not None}
    options["num_ctx"] = 65536
    limit = data.get("max_completion_tokens") or data.get("max_tokens")
    if limit:
        options["num_predict"] = limit
    messages = data["messages"]
    names = {}
    for message in messages:
        if isinstance(message.get("content"), list):
            parts = message["content"]
            text, images = [], []
            for part in parts:
                if part["type"] == "text":
                    text.append(part["text"])
                elif part["type"] == "image_url" and "vision" in capabilities:
                    url = part["image_url"]["url"]
                    header, _, encoded = url.partition(",")
                    if not re.fullmatch(r"data:image/(png|jpeg|webp|gif);base64", header) or not encoded:
                        raise ValueError("Expected an inline image")
                    base64.b64decode(encoded, validate=True)
                    images.append(encoded)
                else:
                    raise ValueError("Unsupported content for this model")
            message["content"] = "\n".join(text)
            if images:
                message["images"] = images
        message["content"] = message.get("content") or ""
        if message["role"] == "developer":
            message["role"] = "system"
        for call in message.get("tool_calls") or []:
            fn = call["function"]
            names[call["id"]] = fn["name"]
            if isinstance(fn["arguments"], str):
                fn["arguments"] = json.loads(fn["arguments"] or "{}")
        if message.get("tool_call_id") in names:
            message["tool_name"] = names[message["tool_call_id"]]
    messages = compact_calls(messages)
    bound_tool_history(messages)
    request = dict(model=data["model"], messages=messages, options=options,
                   think=data.get("reasoning_effort", "none") not in (None, "none", "minimal"),
                   stream=data.get("stream", False))
    if data.get("tools") and data.get("tool_choice") != "none":
        request["tools"] = browser_tools(data["tools"], messages)
    fmt = data.get("response_format") or {}
    if fmt.get("type") == "json_object":
        request["format"] = "json"
    elif fmt.get("type") == "json_schema":
        request["format"] = fmt["json_schema"]["schema"]
    return request


def completions(reply, stream):
    ident = "chatcmpl-" + uuid.uuid4().hex
    tool_index = 0
    for line in reply:
        part = json.loads(line)
        message = part["message"]
        if "thinking" in message:
            message["reasoning_content"] = message.pop("thinking")
        for call in message.get("tool_calls") or []:
            call.update(id=f"call_{ident}_{tool_index}", type="function", index=tool_index)
            call["function"]["arguments"] = json.dumps(call["function"]["arguments"])
            tool_index += 1
        choice = {"index": 0, "finish_reason": None, "delta" if stream else "message": message}
        chunk = dict(id=ident, created=int(time.time()), model=part["model"], choices=[choice],
                     object="chat.completion.chunk" if stream else "chat.completion")
        if part["done"]:
            choice["finish_reason"] = "tool_calls" if tool_index else part.get("done_reason", "stop")
            n, m = part.get("prompt_eval_count", 0), part.get("eval_count", 0)
            chunk["usage"] = dict(prompt_tokens=n, completion_tokens=m, total_tokens=n + m)
            print("Ollama", part["model"], "tokens", n, m, "ms load/prompt/output",
                  *(int(part.get(k, 0) / 1e6) for k in ("load_duration", "prompt_eval_duration",
                                                      "eval_duration")), flush=True)
        encoded = json.dumps(chunk).encode()
        yield b"data: " + encoded + b"\n\n" if stream else encoded
        if part["done"]:
            if stream:
                yield b"data: [DONE]\n\n"
            return
    raise ValueError("Incomplete inference")


class Relay(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        # Only the host launcher's docker exec can refresh this private catalog.
        if self.client_address[0] != "127.0.0.1" or self.path != "/catalog":
            self.send_error(404)
            return
        try:
            models = chat_catalog(self.server.host)
        except (OSError, http.client.HTTPException, ValueError, KeyError, AttributeError, TypeError):
            self.send_error(503)
            return
        self.server.discovered = frozenset(models)
        body = json.dumps(models).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        conn = http.client.HTTPConnection(self.server.host, 11434, timeout=30)
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 16 * 1024 ** 2:
                raise ValueError()
            data = json.loads(self.rfile.read(size))
            allowed = self.server.chat
            if data.get("model") not in allowed:
                allowed = self.server.discovered
            body = payload(self.path, data, allowed, self.server.embedding)
            # Recheck tag locality on each call, including after an Ollama model update.
            headers = {"Content-Type": "application/json"}
            conn.request("POST", "/api/show", json.dumps({"model": data["model"]}), headers)
            show = conn.getresponse()
            if show.status != 200:
                raise ValueError()
            metadata = json.load(show)
            check_model(data["model"], metadata)
            chat = self.path == "/v1/chat/completions"
            if chat:
                if not supports_chat(metadata):
                    raise ValueError("Model no longer supports chat")
                body = json.dumps(native(data, metadata["capabilities"])).encode()
            # Bound connection setup, then allow long model loads and generation.
            if conn.sock is None:
                conn.connect()
            conn.sock.settimeout(None)
            conn.request("POST", "/api/chat" if chat else self.path, body, headers)
            reply = conn.getresponse()
            if reply.status != 200:
                raise ValueError()
        except Exception:
            conn.close()
            self.send_error(502, "Local inference unavailable or refused")
            return
        try:
            self.send_response(200)
            stream = chat and data.get("stream", False)
            self.send_header("Content-Type", "text/event-stream" if stream else "application/json")
            self.end_headers()
            for chunk in completions(reply, stream) if chat else iter(lambda: reply.read1(65536), b""):
                self.wfile.write(chunk)
        finally:
            conn.close()


if __name__ == "__main__":
    with ThreadingHTTPServer(("", 11434), Relay) as server:
        server.host = target(os.environ["OLLAMA_BASE_URL"])
        server.chat = json.loads(os.environ["CHAT_MODELS"])
        server.discovered = frozenset()
        server.embedding = os.environ["EMBED_MODEL"]
        server.serve_forever()
