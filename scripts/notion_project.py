"""Project-scoped Notion API access. No MCP session or model required."""
import argparse
import getpass
import http.client
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
import urllib.parse
import uuid
import warnings

import notion_workspace
from fleet import save, slug


class Problem(Exception):
    pass


def check(ok, message):
    if not ok:
        raise Problem(message)


def identifier(value):
    return str(uuid.UUID(value))


def rich_text(parts):
    return "".join(p.get("plain_text", "") for p in parts)


class Notion:
    def __init__(self, token):
        check(re.fullmatch(r"[A-Za-z0-9._-]{15,512}", token), "Invalid token format")
        self.token = token

    def call(self, path, body=None, method=None):
        verb = method or ("POST" if body is not None else "GET")
        for attempt in range(3):
            conn = http.client.HTTPSConnection("api.notion.com", timeout=25)
            try:
                conn.request(verb, "/v1/" + path, json.dumps(body) if body is not None else None,
                             {"Authorization": "Bearer " + self.token, "Notion-Version": "2025-09-03",
                              "Content-Type": "application/json"})
                res = conn.getresponse()
                if res.status == 429 and attempt < 2 and (verb == "GET" or path == "search" or path.endswith("/query")):
                    time.sleep(min(30, max(1, int(res.getheader("Retry-After", "2")))))
                    continue
                check(res.status == 200, f"Notion HTTP {res.status}. Check token, capabilities and source access.")
                return json.load(res)
            finally:
                conn.close()

    def pages(self, path, method="POST", **args):
        seen = set()
        while True:
            params = dict(page_size=100, **args)
            if method == "GET":
                result = self.call(path + "?" + urllib.parse.urlencode(params))
            else:
                result = self.call(path, params)
            yield from result["results"]
            if not result["has_more"]:
                break
            cursor = result["next_cursor"]
            check(cursor and cursor not in seen, "Incomplete Notion pagination")
            seen.add(cursor)
            args["start_cursor"] = cursor

    def discover(self):
        return [(identifier(s["id"]), rich_text(s["title"])) for s in
                self.pages("search", filter={"property": "object", "value": "data_source"})]


def read_token(path):
    info = path.lstat()
    check(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077,
          "Expected an owner-only regular credential file (chmod 600)")
    return path.read_text().strip()


def summarize(page):
    row = {"id": identifier(page["id"]), "edited": page["last_edited_time"], "properties": {}}
    for name, prop in page["properties"].items():
        kind = prop["type"]
        value = prop.get(kind)
        if kind == "title":
            row["title"] = rich_text(value)
        elif kind in ("status", "select"):
            row["properties"][name] = (value or {}).get("name")
        elif kind == "date":
            row["properties"][name] = value
        elif kind == "relation":
            row["properties"][name] = {"ids": [item["id"] for item in value],
                                       "partial": prop.get("has_more", False)}
    return row


def snapshot(client, source):
    schema = client.call("data_sources/" + source)
    check(identifier(schema["id"]) == source, "Unexpected source")
    rows = [summarize(p) for p in client.pages("data_sources/" + source + "/query")]
    return {"source": source, "synced": int(time.time()), "tasks": rows}


def update(client, data, page_id, field, target, apply):
    page_id = identifier(page_id)
    row = next((t for t in data["tasks"] if t["id"] == page_id), None)
    check(row and field in row["properties"], "Task or property missing from snapshot")
    schema = client.call("data_sources/" + data["source"])
    prop = schema["properties"].get(field, {})
    kind = prop.get("type")
    check(kind in ("status", "select") and target in [o["name"] for o in prop[kind]["options"]],
          "Use an existing option from a status or select field")
    path = "pages/" + page_id
    current = client.call(path)
    check(identifier(current["parent"]["data_source_id"]) == data["source"] and
          current["last_edited_time"] == row["edited"] and not current.get("in_trash"),
          "Task changed or moved. Sync and review before retrying.")
    before = row["properties"][field]
    check(summarize(current)["properties"][field] == before, "Status changed. Sync first.")
    print(json.dumps({"page": page_id, "field": field, "from": before, "to": target}))
    if not apply or before == target:
        return
    client.call(path, {"properties": {field: {kind: {"name": target}}}}, method="PATCH")
    check(summarize(client.call(path))["properties"][field] == target,
          "Write not confirmed. Check the row before retrying.")
    print("Verified status. Refresh the corresponding snapshot before another edit.")


def main(action, root, project):
    folder = root / slug(project)
    if action == "connect":
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    token_path = folder / "token"
    cache = folder / "tasks.json"
    if not folder.exists():
        print("Not configured. Run make notion-connect PROJECT=" + project)
        return 0 if action == "status" else 1
    info = folder.lstat()
    check(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077,
          "Use a private project folder (chmod 700)")
    if action == "status":
        print("Credential:", "present" if token_path.exists() else "missing")
        if cache.exists():
            data = json.loads(cache.read_text())
            print("Tasks:", len(data["tasks"]), "Last sync:", time.ctime(data["synced"]))
        return 0
    fresh = action == "connect" and not token_path.exists()
    if fresh:
        check(sys.stdin.isatty(), "Run setup in an interactive terminal")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            token = getpass.getpass("Internal connection token (hidden): ").strip()
    else:
        check(token_path.exists(), "Run notion-connect first")
        token = read_token(token_path)
    client = Notion(token)
    if action in notion_workspace.ACTIONS:
        result = notion_workspace.run(action, client, folder, snapshot, os.getenv("APPLY") == "1")
        print(json.dumps(result, indent=2))
        return 0
    if action in ("connect", "discover", "test"):
        identity = client.call("users/me")
        print("Workspace:", json.dumps(identity.get("bot", {}).get("workspace_name")))
    if action in ("connect", "discover"):
        choices = client.discover()
        for i, (source, title) in enumerate(choices, 1):
            print(i, source, json.dumps(title, ensure_ascii=False))
        check(choices, "No sources visible. Share the original Tasks database and retry after indexing.")
        if action == "discover":
            return 0
        index = int(input("Number of the Tasks source to sync: "))
        check(1 <= index <= len(choices), "Invalid source number")
        source = choices[index - 1][0]
    else:
        check(cache.exists(), "Run notion-connect to select a source")
        if action == "update" and os.getenv("SOURCE_ID"):
            key = identifier(os.environ["SOURCE_ID"])
            selected = json.loads((folder / "sources.json").read_text())
            check(key in selected, "Select this source and run notion-sync-all first")
            data = json.loads((folder / "workspace.json").read_text())[key]
            check(data["source"] == key, "Source mismatch. Run notion-sync-all first")
        else:
            data = json.loads(cache.read_text())
        source = identifier(data["source"])
        data["source"] = source
    if action == "test":
        schema = client.call("data_sources/" + source)
        client.call("data_sources/" + source + "/query", {"page_size": 1})
        print(json.dumps({k: v["type"] for k, v in schema["properties"].items()}))
    elif action == "update":
        update(client, data, os.getenv("PAGE", ""), os.getenv("FIELD", "Status"),
               os.getenv("STATUS"), os.getenv("APPLY") == "1")
    else:
        data = snapshot(client, source)
        if fresh:
            with token_path.open("x") as f:
                f.write(token + "\n")
        save(cache, data)
        print("Synced", len(data["tasks"]), "tasks to", cache)
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    cli = argparse.ArgumentParser()
    cli.add_argument("action", choices=["connect", "discover", "status", "test", "sync", "update", *notion_workspace.ACTIONS])
    args = cli.parse_args()
    try:
        sys.exit(main(args.action, Path.home() / ".config/agent-ops-kit/notion", os.getenv("PROJECT")))
    except Problem as exc:
        cli.error(str(exc))
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, EOFError,
            http.client.HTTPException, getpass.GetPassWarning):
        cli.error("Check PROJECT, input, connection and response. Verify any attempted write before retrying.")
