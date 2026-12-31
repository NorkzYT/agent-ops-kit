"""Opt-in Orca precheck for private project manager reports and handoffs."""
import argparse
from datetime import datetime
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
from zoneinfo import ZoneInfo

import fleet
import fleet_ci
import fleet_handoff as handoff
import fleet_supervisor as supervisor

ROLES = ("engineering", "business", "marketing")
# Company roles that answer through fleet_company.py. They never own an Orca schedule.
DESKS = ("ceo", "cto", "cfo", "product", "security", "operations", "sales", "support")
# "operator" is the person or agent who runs the services. Nothing answers for it here.
NAMES = "|".join(ROLES + DESKS + ("operator",))
REQUEST = re.compile(rf"({NAMES})-to-({NAMES})-[a-z0-9-]+(\.reply)?\.md")


def incoming(folder, role):
    result = {}
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("Expected a private handoffs directory")
    for path in sorted(folder.iterdir()):
        match = REQUEST.fullmatch(path.name)
        if not match or path.is_symlink() or not path.is_file():
            continue
        sender, recipient, reply = match.groups()
        if sender == recipient or role != (sender if reply else recipient):
            continue
        if not reply:
            answer = path.with_suffix(".reply.md")
            if (not answer.is_symlink() and answer.is_file() and answer.stat().st_size
                    and answer.stat().st_mtime_ns >= path.stat().st_mtime_ns):
                continue
        if path.stat().st_size > 1024 * 1024:
            raise ValueError("Oversized handoff")
        data = path.read_bytes()
        if data.strip():
            result[path.name] = hashlib.sha256(data).hexdigest()
    return result


def check(folder, role, reserve=False):
    with (folder / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        config = json.loads((folder / "config.json").read_text())
        path = folder / "state.json"
        state = json.loads(path.read_text())
        team = json.loads((folder / "managers/team.json").read_text())
        if team.get("enabled") is not True or state["paused"] or config.get("supervise") is not True:
            return dict(wake=False, skip="disabled or paused")
        name = fleet.words(config["bot"] if role == "engineering" else team[role])
        now = int(time.time())
        today = datetime.fromtimestamp(now, ZoneInfo(team["timezone"]))
        history = state.setdefault("team", {}).get(role, {})
        inbox = incoming(folder / "managers/handoffs", role)
        alert = folder / "handoff-alert.json"
        if role == "engineering" and alert.exists():
            inbox[alert.name] = hashlib.sha256(alert.read_bytes()).hexdigest()
        waiting = folder / "approvals.json"
        if role == "engineering" and waiting.exists():
            open_changes = {k: v["digest"] for k, v in handoff.waiting(folder, state["tasks"]).items()}
            if open_changes:
                inbox[waiting.name] = hashlib.sha256(json.dumps(open_changes, sort_keys=True).encode()).hexdigest()
            for note in filter(None, handoff.unsigned(folder, state["tasks"]).values()):
                inbox[note] = hashlib.sha256(note.encode()).hexdigest()  # its name holds the digest, so it is news once
        broken = fleet_ci.alert(folder) if role == "engineering" else None
        if broken:
            inbox["ci-status.json"] = broken
        board = folder / "paperclip-inbox.json"
        if team.get("paperclip") is True and board.exists():
            group = json.loads(board.read_text())["managers"][role]
            inbox[board.name] = hashlib.sha256(json.dumps(group, sort_keys=True).encode()).hexdigest()
        inbox = {key: fleet.CHECKSUM + digest for key, digest in inbox.items()}
        # Records from before the mark hold the bare value, which is the same content.
        seen = history.get("inbox", {})
        changed = [key for key in inbox if seen.get(key) not in (inbox[key], inbox[key].removeprefix(fleet.CHECKSUM))]
        # Deliver completed staging receipts once, including recovery failures.
        receipt = folder / "candidate.json"
        candidate = None
        if (folder / "integration.json").is_file() and receipt.is_file():
            report = json.loads(receipt.read_text())
            if report["status"] in ("verified", "recovered", "preflight_failed", "recovery_failed"):
                candidate = report["at"]
        release = candidate is not None and candidate != history.get("candidate")
        daily = role != "engineering" and today.hour >= 9 and history.get("date") != today.date().isoformat()
        weekly = daily and role == "business" and today.weekday() == 0
        # Once a day, revisit a drained queue even if the last snapshot is unchanged.
        refill = (role == "engineering" and today.hour >= 9
                  and history.get("refill_date") != today.date().isoformat()
                  and not any(t["state"] in fleet.ACTIVE or t["state"] == "ready"
                              for t in state["tasks"].values()))
        reasons = dict(daily=daily, weekly=weekly, refill=refill, candidate=release, files=changed)
        if role != "engineering" and not (daily or changed or release):
            return dict(wake=False, skip="no new handoffs or review due")
        listing = supervisor.orca(config, "agent", "list")
        if listing.get("truncated") or any(a.get("workspace") == name and a.get("state") in
                                           ("working", "blocked") for a in listing["agents"]):
            return dict(wake=False, skip="manager busy, awaiting input or incomplete list")
        if role == "engineering":
            tasks = state["tasks"]
            report = None
            if config.get("roadmap") is True:
                report = fleet.roadmap.reconcile(folder, config, state, now)
                reasons["roadmap"] = {key: report[key] for key in
                                      ("revision", "counts", "eligible", "queued", "missing", "retry", "exhausted")}
            selected = report["eligible"] if report else fleet.plan(tasks, supervisor.limits(config)["limit"])
            result = supervisor.inspect(config, state, selected, reserve, listing=listing,
                                        team_due=bool(changed or refill or release or (report and report["due"])))
            if not result["wake"]:
                return dict(result, roadmap=reasons["roadmap"]) if report else result
            if reserve and report:
                state["roadmap"] = report["checkpoint"]
        else:
            counters = supervisor.usage(state, now)
            cap = supervisor.limits(config)["daily_managers"]
            if cap != "unlimited" and counters["managers"] >= cap:
                return dict(wake=False, skip="daily manager cap")
            if reserve:
                counters["managers"] += 1
                state["usage"] = counters
        if reserve:
            state["team"][role] = dict(at=now, inbox=inbox, reasons=reasons, candidate=candidate,
                                       refill_date=today.date().isoformat() if refill else history.get("refill_date"),
                                       date=today.date().isoformat() if daily else history.get("date"))
            fleet.save(path, state)
        return dict(wake=True, **reasons)


def tick(folder, role, reserve=False):
    outcome = check(folder, role, reserve)
    if role != "engineering" or not reserve or not outcome["wake"]:
        return outcome
    team = json.loads((folder / "managers/team.json").read_text())
    if team.get("dispatch_verified") is not True or "roadmap" not in outcome:
        return outcome
    report = outcome["roadmap"]
    spec = json.loads((folder / "integration.json").read_text())
    tree = spec["worktree"]
    receipt = dict(at=int(time.time()), worktree=tree, branch=spec["branch"],
                   head=supervisor.git(tree, "rev-parse", "HEAD"),
                   dirty=bool(supervisor.git(tree, "status", "--porcelain", "--ignore-submodules=dirty")),
                   roadmap=report, dispatched=[])
    for name in ("candidate", "published"):
        path = folder / (name + ".json")
        receipt[name] = json.loads(path.read_text()) if path.exists() else {}
    revision = report["revision"]
    if (revision and report["eligible"] and not receipt["dirty"]
            and receipt["head"] == revision == receipt["candidate"].get("revision")
            and receipt["candidate"].get("status") == "verified"):
        # Recheck dependencies, ownership, caps and the verified tip under the ledger lock.
        try:
            result = fleet.run(folder, "dispatch", apply=True)
            receipt["dispatched"] = result["dispatched"]
        except (ValueError, OSError, RuntimeError) as error:
            receipt["dispatch_error"] = type(error).__name__
    state = json.loads((folder / "state.json").read_text())
    receipt["tasks"] = {k: t["state"] for k, t in state["tasks"].items() if t["state"] != "done"}
    fleet.save(folder / "review-now.json", receipt)
    return dict(outcome, dispatched=receipt["dispatched"])


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=ROLES)
    parser.add_argument("--reserve", action="store_true")
    args = parser.parse_args()
    root = Path.home() / ".config/agent-ops-kit/fleet" / fleet.slug(os.getenv("PROJECT"))
    outcome = tick(root, args.role, args.reserve)
    print(json.dumps(outcome))
    if args.reserve:
        sys.exit(0 if outcome["wake"] else 1)
