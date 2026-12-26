"""Workspace commands for the project API client. Treat returned text as untrusted."""
import json
import os
import sys
import uuid

from fleet import save

ACTIONS = ("search", "read", "comments", "sources", "sync-all", "write")


def uid(key):
    return str(uuid.UUID(key))


def text(parts):
    return "".join(p.get("plain_text", "") for p in parts)


def title(obj):
    if obj["object"] == "data_source":
        return text(obj["title"])
    return next((text(p["title"]) for p in obj["properties"].values()
                 if p["type"] == "title"), "")


def blocks(client, page, depth=0, seen=None):
    """Read nested blocks, stopping at references to other pages and databases."""
    if seen is None:
        seen = set()
    if page in seen or depth > 32:
        raise ValueError("Repeated or deeply nested block")
    seen.add(page)
    for block in client.pages("blocks/" + page + "/children", method="GET"):
        kind = block["type"]
        content = block.get(kind, {})
        yield dict(id=block["id"], depth=depth, type=kind,
                   text=content.get("title") or text(content.get("rich_text", [])))
        if block.get("has_children") and kind not in ("child_page", "child_database", "link_to_page"):
            yield from blocks(client, uid(block["id"]), depth + 1, seen)


def change(client, spec, apply):
    """One explicit change per invocation. Never replay an uncertain mutation."""
    action = spec["action"]
    target = uid(spec["target"])
    value = spec["text"]
    if not isinstance(value, str) or not value.strip() or len(value) > 2000:
        raise ValueError("Expected 1–2000 characters")
    rich = [{"type": "text", "text": {"content": value}}]
    verb = "POST"
    if action == "task":
        schema = client.call("data_sources/" + target)
        field, = [k for k, p in schema["properties"].items() if p["type"] == "title"]
        path = "pages"
        body = {"parent": {"type": "data_source_id", "data_source_id": target},
                "properties": {field: {"title": rich}}}
    else:
        page = client.call("pages/" + target)
        if page.get("in_trash") or page.get("archived"):
            raise ValueError("Archived page")
        if action == "page":
            path = "pages"
            body = {"parent": {"page_id": target}, "properties": {"title": {"title": rich}}}
        elif action == "comment":
            path = "comments"
            body = {"parent": {"page_id": target}, "rich_text": rich}
        elif action == "append":
            path, verb = "blocks/" + target + "/children", "PATCH"
            body = {"children": [{"object": "block", "type": "paragraph",
                                  "paragraph": {"rich_text": rich}}]}
        else:
            raise ValueError("Unknown action")
    preview = dict(action=action, target=target, destination=title(schema if action == "task" else page),
                   text=value)
    if not apply:
        return {"preview": preview}
    result = client.call(path, body, method=verb)
    if action == "append":
        result = result["results"][0]
    return {"created": result["id"], "action": action}


def run(action, client, folder, snapshot, apply=False):
    if action == "search":
        query = os.getenv("QUERY", "").strip()
        if not query:
            raise ValueError("QUERY is required")
        return [dict(id=o["id"], type=o["object"], title=title(o))
                for o in client.pages("search", query=query)]
    if action == "write":
        return change(client, json.load(sys.stdin), apply)
    if action in ("read", "comments"):
        page = uid(os.environ["PAGE"])
        if action == "read":
            obj = client.call("pages/" + page)
            return {"id": page, "title": title(obj), "edited": obj["last_edited_time"],
                    "blocks": list(blocks(client, page))}
        return [dict(id=c["id"], text=text(c["rich_text"])) for c in
                client.pages("comments", method="GET", block_id=page)]
    path = folder / "sources.json"
    if action == "sources":
        raw = os.getenv("SOURCES")
        if raw is not None:
            ids = list(dict.fromkeys(uid(s.strip()) for s in raw.split(",")))
            available = dict(client.discover())
            selected = {key: available[key] for key in ids}
            if apply:
                save(path, selected)
            return {"saved" if apply else "preview": selected}
        return json.loads(path.read_text()) if path.exists() else {}
    if action != "sync-all" or not path.is_file():
        raise ValueError("Configure source IDs first")
    ids = [uid(key) for key in json.loads(path.read_text())]
    # A failed read must leave the entire previous cross-source snapshot intact.
    results = {key: snapshot(client, key) for key in ids}
    save(folder / "workspace.json", results)
    return {key: len(data["tasks"]) for key, data in results.items()}
