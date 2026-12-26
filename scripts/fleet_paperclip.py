"""Project-local roadmap reconciliation. Board edits inform managers, never execute code."""
import argparse
from collections import Counter
import fcntl
import json
import os
from pathlib import Path
import time

import fleet
from paperclip_bridge import api, ROOT


def issue_state(row):
    if row["status"] == "verified":
        return "done"
    if row["status"] == "gated":
        return "backlog"
    states = set(row["tasks"].values())
    if states & fleet.ACTIVE - {"review"}:
        return "in_progress"
    if "blocked" in states:
        return "blocked"
    if "review" in states or row["status"] == "needs-evidence":
        return "in_review"
    return "todo"


def list_issues(base):
    items = {}
    while True:
        page = api(f"{base}/issues?limit=100&offset={len(items)}")
        if not page:
            return items
        for item in page:
            fleet.require(item["id"] not in items, "Unstable Paperclip pagination, retry sync")
            items[item["id"]] = item


def sync(folder, profiles, apply):
    report = fleet.run(folder, "roadmap")
    rows = report["outcomes"]
    roles = {row["owner"] for row in rows.values()}
    links = {role: json.loads((profiles / (role + ".json")).read_text()) for role in roles}
    scopes = {(link["company"], link["project"]) for link in links.values()}
    fleet.require(len(scopes) == 1, "Managers must share a single project")
    company, project = scopes.pop()
    base = "companies/" + company
    issues = list_issues(base)
    for link in links.values():
        parent = issues[link["parent"]]
        fleet.require(parent["projectId"] == project and parent["assigneeAgentId"] == link["agent"],
                      "Manager parent changed")
    path = folder / "paperclip-map.json"
    saved = json.loads(path.read_text()) if path.exists() else {}
    inbox = {role: {} for role in roles}
    changes = Counter()
    for key, row in rows.items():
        owner = row["owner"]
        link = links[owner]
        title = f"[{key}] {row['title']}"
        desired = issue_state(row)
        fields = dict(status=desired)
        if desired == "blocked":
            blocked = ", ".join(k for k, state in row["tasks"].items() if state == "blocked")
            fields["unblockDescriptor"] = dict(owner=dict(agentId=link["agent"]),
                                               action=("Review fleet blockers and verify prerequisites for " + blocked)[:2000])
        prev = saved.get(key)
        if prev:
            item = issues[prev["id"]]
        else:
            matches = [r for r in issues.values() if r["projectId"] == project
                       and r["title"].startswith(f"[{key}] ")]
            fleet.require(len(matches) <= 1, "Duplicate roadmap ID " + key)
            if not matches:
                changes["create"] += 1
                if not apply:
                    continue
                item = api(base + "/issues", dict(projectId=project, title=title, **fields,
                           description=row["condition"] or row["gate"] or row["title"],
                           parentId=link["parent"], assigneeAgentId=link["agent"]))
            else:
                item = matches[0]
        fleet.require(item["projectId"] == project and item["parentId"] == link["parent"]
                      and item["assigneeAgentId"] == link["agent"], "Ownership conflict " + key)
        evidence = dict(status=row["status"], tasks=row["tasks"], revision=report["revision"],
                        evidence=row["evidence"], gate=row["gate"])
        # Preserve human status changes until local evidence agrees.
        conflict = item["status"] != (prev or {}).get("written", desired) and item["status"] != desired
        if prev and not conflict and desired != item["status"]:
            changes["update"] += 1
            if apply:
                item = api("issues/" + item["id"], dict(**fields, comment=json.dumps(evidence)),
                           method="PATCH")
        inbox[owner][key] = dict(issue=item["identifier"], title=item["title"], priority=item["priority"],
                                 status=item["status"], conflict=conflict, fleet=evidence)
        record = dict(id=item["id"], written=prev["written"] if conflict and prev else desired)
        if apply and record != prev:
            saved[key] = record
            fleet.save(path, saved)
    if apply:
        fleet.save(folder / "paperclip-inbox.json", dict(at=int(time.time()), managers=inbox))
    return dict(counts=report["counts"], changes=dict(changes), linked=sum(map(len, inbox.values())),
                conflicts=[k for group in inbox.values() for k, item in group.items() if item["conflict"]])


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("project", type=fleet.slug)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    folder = ROOT.parent / "fleet" / args.project
    with (folder / ".paperclip.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        print(json.dumps(sync(folder, ROOT / args.project, args.apply)))
