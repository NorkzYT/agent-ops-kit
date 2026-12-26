"""Poll local Orca chats. Never send a prompt, tool result or file name from one chat to another."""

import argparse
import fcntl
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import closing
from pathlib import Path

HOME = Path.home()
LOCAL = HOME / ".local/share/agent-ops-kit/orca-local"
STORE = HOME / ".local/state/agent-ops-kit/recovery"
ORCA = HOME / ".config/orca/agent-session-domain.db"
CLI = HOME / ".local/bin/orca-ide"
HERE = Path(__file__).resolve().parent
sys.path.insert(
    0, str(HERE if (HERE / "recovery.py").exists() else HERE.parents[1] / "hermes/plugins/task-recovery")
)
from progress import checkpoint_progress
from recovery import MARKER, PREFIX, connect, continuation, failure, latest


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
        json.dump(data, f, sort_keys=True)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def cli(*args):
    result = subprocess.run(
        [CLI, "agent", *args, "--environment", "local", "--json"], capture_output=True, timeout=20, check=True
    )
    reply = json.loads(result.stdout)
    if reply.get("ok") is not True:
        raise ValueError("Orca refused request")
    return reply["result"]


def route(record):
    handle = record["providerHandleChain"][-1]["handle"]
    outer = handle["nativeId"]
    if (
        handle["agent"] != "hermes"
        or handle["transport"] != "acp"
        or not re.fullmatch(r"local-[0-9a-f]{64}", outer)
    ):
        raise ValueError("Not a local Hermes chat")
    model = record.get("options", {}).get("model") or ""
    marker = LOCAL / "routes" / outer
    if marker.is_symlink():
        raise ValueError("Unexpected linked route")
    if marker.exists():
        inner = marker.read_text().strip()
        tag = model.removeprefix("custom:ollama:")
        if (
            not model.startswith("custom:ollama:")
            or tag not in json.loads((LOCAL / "models.json").read_text())
            or not re.fullmatch(r"local-[0-9a-f]{64}", inner)
        ):
            raise ValueError("Private route mismatch")
        return "private", inner
    if "ollama" in model.lower() or "qwen" in model.lower():
        raise ValueError("Missing private route")
    return "regular", outer


def checkpoint(db, sid, floor, record, account):
    receipt = latest(db, sid)
    if not receipt or receipt["seq"] <= floor:
        return
    payload = json.loads(receipt["payload_json"])
    text = payload.get("text")
    turn = record["lastTurn"]
    if (
        not text
        or not turn.get("prompt")
        or not text.startswith(turn["prompt"])
        or text.lstrip().startswith("/")
        or "local_automation_v1" in payload
    ):
        return
    session = db.execute("SELECT cwd,model FROM sessions WHERE id=? AND source='local' AND ended_at IS NULL", (sid,)).fetchone()
    if (
        not session
        or not session["cwd"]
        or record["location"]["workspaceId"].partition("::")[2] != session["cwd"]
    ):
        return
    if account == "private":
        if record["options"]["model"] != "custom:ollama:" + session["model"]:
            return
    elif re.search("ollama|qwen", session["model"] or "", re.IGNORECASE):
        return
    original = receipt["seq"]
    count = 0
    if text.startswith(PREFIX):
        match = MARKER.match(text)
        if not match or text != continuation(*map(int, match.groups())):
            return
        count = int(match[3])
        original = int(match[1])
        if count == 2:
            prev = latest(db, sid, receipt["seq"])
            if not prev or prev["seq"] != original:
                return
            parent = MARKER.match(json.loads(prev["payload_json"]).get("text", ""))
            if not parent:
                return
            original = int(parent[1])
    if original <= floor:
        return
    boundary = db.execute(
        "SELECT id FROM messages WHERE session_id=? AND role='user' AND NOT _compressed_summary "
        "AND instr(content,?)>0 ORDER BY id DESC LIMIT 1",
        (sid, text[:200]),
    ).fetchone()
    if not boundary:
        return
    # Preserve pointers into Hermes' own durable history. No copies of user or tool text.
    stats = db.execute(
        """SELECT max(id) AS last, max(timestamp) AS updated,
        count(CASE WHEN role='tool' THEN 1 END) AS tools,
        max(CASE WHEN tool_name IN ('todo_list','todo') THEN id END) AS checklist,
        max(CASE WHEN tool_name IN ('write_file','patch','edit_file') THEN id END) AS edit,
        max(CASE WHEN tool_name='terminal' THEN id END) AS terminal,
        max(CASE WHEN tool_name='delegate_task' THEN id END) AS delegation
        FROM messages WHERE session_id=? AND id>=?""",
        (sid, boundary[0]),
    ).fetchone()
    if not stats["tools"] and not count:
        return
    point = dict(
        stats,
        **checkpoint_progress(db, sid, boundary[0]),
        session=sid,
        seq=receipt["seq"],
        original=original,
        attempt=count,
        status=receipt["outcome"] or receipt["status"],
        user_row=boundary[0],
    )
    problem = failure(db, sid, receipt)
    if problem:
        point["failure"] = problem
    return point


def snapshot(record, floors):
    account, sid = route(record)
    if account not in floors:
        return
    home = LOCAL / "state/.hermes" if account == "private" else HOME / ".hermes"
    with closing(connect(home / "state.db")) as db:
        point = checkpoint(db, sid, floors[account], record, account)
        if point:
            return account, point


def monitor(record, floors, activate):
    chat = record["sessionId"]
    if str(uuid.UUID(chat)) != chat:
        return
    item = snapshot(record, floors)
    if not item:
        return
    account, point = item
    path = STORE / account / chat / (str(point["seq"]) + ".json")
    prior = json.loads(path.read_text()) if path.exists() else {}
    if prior.get("claimed"):
        return
    # Preserve earlier milestones when the current model window has moved on.
    milestones = dict(prior.get("milestones", []))
    milestones.update(point["milestones"])
    durable = dict(point, milestones=[list(pair) for pair in sorted(milestones.items())[-12:]])
    if durable != prior and activate:
        save(path, durable)
    turn = record["lastTurn"]
    age = time.time() - point["updated"]
    if (
        not point.get("failure")
        or point["attempt"] >= 2
        or turn["state"] != "settled"
        or turn.get("outcome") not in ("failure", "error", "failed", "success")
        or not 60 * (point["attempt"] + 1) <= age < 3600
        or not activate
    ):
        return
    places = cli("show", chat)["places"]
    if len(places) != 1 or places[0]["state"] != "done" or places[0]["orcaSessionId"] != chat:
        return
    with closing(connect(ORCA)) as db:
        row = db.execute(
            "SELECT record_json FROM agent_session_records WHERE session_id=?", (chat,)
        ).fetchone()
    if not row:
        return
    current = json.loads(row[0])
    if any(
        current.get(k) != record.get(k)
        for k in ("provider", "lastTurn", "providerHandleChain", "location", "options", "permissionMode")
    ):
        return
    if snapshot(current, floors) != item:
        return
    # Write ahead of delivery. A lost RPC acknowledgement must never start another writer.
    durable["claimed"] = True
    save(path, durable)
    cli("send", chat, continuation(point["seq"], point["last"], point["attempt"] + 1))
    save(path, dict(durable, accepted=True))


def private_status():
    """Only consume fixed fields from the local metadata store. Never open a chat DB."""
    counts = dict(checkpoints=0, checklists=0, edits=0, tests=0, context_failures=0,
                  transient_failures=0, requested=0, unconfirmed=0, exhausted=0)
    latest_at = 0
    root = STORE / "private"
    if root.is_symlink():
        raise SystemExit("Refusing linked checkpoint directory")
    for path in root.glob("*/*.json"):
        if path.resolve() != path or not path.stem.isdecimal():
            continue
        point = json.loads(path.read_bytes())
        latest_at = max(latest_at, float(point["updated"]))
        counts["checkpoints"] += 1
        counts["checklists"] += bool(point.get("checklist"))
        kinds = {kind for _, kind in point.get("milestones", [])}
        counts["edits"] += "edit" in kinds
        counts["tests"] += "test" in kinds
        counts["context_failures"] += point.get("failure") in ("context", "preflight")
        counts["transient_failures"] += point.get("failure") == "transient"
        counts["requested"] += bool(point.get("accepted"))
        counts["unconfirmed"] += bool(point.get("claimed") and not point.get("accepted"))
        counts["exhausted"] += bool(point.get("failure") and point.get("attempt", 0) >= 2)
    if latest_at:
        counts["latest_age_seconds"] = max(0, int(time.time() - latest_at))
    print("Private recovery (all recorded turns)")
    print(" ".join(f"{name}={value}" for name, value in counts.items()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--initialize", action="store_true")
    action.add_argument("--run", action="store_true")
    action.add_argument("--private-status", action="store_true")
    opts = parser.parse_args()
    if opts.private_status:
        return private_status()
    os.umask(0o077)
    STORE.mkdir(parents=True, exist_ok=True, mode=0o700)
    if STORE.resolve() != STORE or STORE.stat().st_uid != os.getuid() or STORE.stat().st_mode & 0o077:
        raise SystemExit("Expected private recovery directory")
    with (STORE / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        baseline = STORE / "enabled.json"
        floors = json.loads(baseline.read_text()) if baseline.exists() else {}
        if opts.initialize:
            for account, folder in (("regular", HOME / ".hermes"), ("private", LOCAL / "state/.hermes")):
                if (folder / "state.db").is_file() and (account not in floors or floors.get("version", 1) < 2):
                    with closing(connect(folder / "state.db")) as db:
                        floors[account] = db.execute(
                            "SELECT coalesce(max(seq),0) FROM session_admissions"
                        ).fetchone()[0]
            floors["version"] = 2
            save(baseline, floors)
        if not floors:
            raise SystemExit("Run --initialize first")
        with closing(connect(ORCA)) as db:
            rows = db.execute(
                """SELECT record_json FROM agent_session_records
                WHERE json_extract(record_json,'$.provider')='hermes'
                AND json_type(record_json,'$.lastTurn')='object'
                AND (json_extract(record_json,'$.lastTurn.state')='open'
                OR json_extract(record_json,'$.lastTurn.at')>?)""",
                (int((time.time() - 7200) * 1000),),
            ).fetchall()
        for row in rows:
            try:
                monitor(json.loads(row[0]), floors, opts.run)
            except (
                ValueError,
                IndexError,
                KeyError,
                TypeError,
                OSError,
                sqlite3.Error,
                subprocess.SubprocessError,
            ) as exc:
                print("Skipped Hermes session:", type(exc).__name__, file=sys.stderr)


if __name__ == "__main__":
    main()
