"""Reconcile operator-reviewed outcomes with one fleet ledger. Never launch workers."""
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import stat

import fleet_supervisor as supervisor


def baseline(folder, config):
    spec = json.loads((folder / "integration.json").read_text())
    receipt_path = folder / "candidate.json"
    if not receipt_path.exists():
        return None
    receipt = json.loads(receipt_path.read_text())
    tree = Path(spec["worktree"]).resolve(strict=True)
    branch = spec["branch"]
    revision = receipt.get("revision", "")
    git = supervisor.git
    if (receipt["status"] != "verified" or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", revision)
            or not branch.startswith("integration/") or config["base"] != branch
            or git(tree, "branch", "--show-current") != branch
            or git(tree, "rev-parse", "HEAD") != revision
            or git(config["repo"], "rev-parse", "refs/heads/" + branch) != revision
            or git(tree, "rev-parse", "--path-format=absolute", "--git-common-dir") !=
            git(config["repo"], "rev-parse", "--path-format=absolute", "--git-common-dir")
            or git(tree, "status", "--porcelain", "--ignore-submodules=dirty")):
        return None
    return revision


def reconcile(folder, config, state, now):
    from fleet import add, plan, require, slug, words

    path = folder / "roadmap.json"
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077,
            "Expected an owner-only roadmap file")
    rows = json.loads(path.read_text())
    require(isinstance(rows, list) and rows, "Expected a nonempty roadmap")
    revision = baseline(folder, config)
    tasks = state["tasks"]
    outcomes, queued, seen = {}, [], set()
    for row in rows:
        key = slug(row["id"])
        require(key not in outcomes, "Duplicate outcome")
        links = row.get("tasks", [])
        require(isinstance(links, list) and all(slug(i) in tasks for i in links),
                "Unknown task in roadmap")
        links = links.copy()
        if "next" in row:
            item = row["next"]
            ticket = slug(item["id"])
            require(ticket not in seen and "gate" not in row and row["owner"] == "engineering",
                    "Duplicate or gated work")
            seen.add(ticket)
            add(tasks.copy(), item)  # validate even while waiting for prerequisites
            if (ticket not in tasks and revision and not state["paused"]
                    and all(tasks[i]["state"] == "done" and tasks[i].get("evidence")
                            for i in item.get("depends", []))):
                add(tasks, item)
                queued.append(ticket)
            links.append(ticket)
        statuses = {i: tasks.get(i, {}).get("state", "waiting") for i in links}
        if "gate" in row:
            status = "gated"
            words(row["gate"])
        elif not links or all(v == "done" for v in statuses.values()):
            status = "needs-evidence"
            if (revision and links and row.get("accepted_revision") == revision
                    and words(row["evidence"]) and all(tasks[i].get("evidence") for i in links)):
                status = "verified"
        else:
            status = "open"
        outcomes[key] = dict(title=words(row["title"]), owner=slug(row["owner"]),
                             status=status, tasks=statuses, gate=row.get("gate"),
                             condition=row.get("condition"), evidence=row.get("evidence"))
    reviews = {i: [t.get("attempt"), t.get("updated")] for i, t in tasks.items()
               if t["state"] == "review"}
    missing = sorted(i for i in reviews if tasks[i].get("worktree")
                     and not Path(tasks[i]["worktree"]).is_dir())
    eligible = plan(tasks, supervisor.limits(config)["limit"]) if revision and not state["paused"] else []
    pending = reviews or eligible
    signature = hashlib.sha256(json.dumps([rows, revision, reviews, missing, eligible],
                                          sort_keys=True).encode()).hexdigest()
    previous = state.get("roadmap", {})
    changed = previous.get("signature") != signature
    retries = 0 if changed else previous.get("retries", 0)
    retry = bool(pending and not changed and retries < 2
                 and now - previous["at"] >= 1800 * (retries + 1))
    counts = dict(Counter(outcome["status"] for outcome in outcomes.values()))
    return dict(revision=revision, counts=counts, outcomes=outcomes, eligible=eligible,
                queued=queued, missing=missing,
                due=changed or retry or bool(queued), retry=retry,
                exhausted=bool(pending and retries >= 2),
                checkpoint=dict(signature=signature, at=now, retries=retries + int(retry)))
