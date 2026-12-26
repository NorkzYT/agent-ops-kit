"""Local coordinator for allowlisted, pull-only validation jobs."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_runner import APPS, MAX_SIZE, digest, require

ROOT = Path.home() / ".local/state/agent-ops-kit/builds"
REGISTRY = ROOT / "projects.json"
TRANSPORT = "build-runner"
LEASE_SECONDS = 3 * 3600


def mac_recipes(path):
    recipes = json.loads(path.read_text())
    require(isinstance(recipes, dict) and recipes, "Expected a Mac recipe map")
    for key, entry in recipes.items():
        require(
            re.fullmatch(r"[a-z0-9][a-z0-9_-]*", key) and key != "dotnet",
            "Invalid recipe key",
        )
        require(
            isinstance(entry, dict)
            and set(entry) in ({"path", "apps"}, {"path", "apps", "exclude"})
            and Path(entry["path"]).is_absolute(),
            "Expected an absolute clone path and apps",
        )
        apps = entry["apps"]
        require(
            isinstance(apps, list) and 1 <= len(apps) <= 2, "Expected one or two apps"
        )
        families = set()
        for app in apps:
            require(isinstance(app, list) and len(app) == 5, "Invalid app")
            directory, scheme, family, bundle, generate = app
            require(
                re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", directory)
                and re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_. -]*", scheme)
                and family in ("iphone", "ipad")
                and family not in families
                and re.fullmatch(r"[a-zA-Z0-9-]+(?:[.][a-zA-Z0-9-]+)+", bundle)
                and type(generate) is bool,
                "Invalid app settings",
            )
            families.add(family)
        excludes = entry.get("exclude", [])
        require(
            isinstance(excludes, list)
            and all(
                rel.split("/")[0] in {a[0] for a in apps}
                and re.fullmatch(
                    r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)+", rel
                )
                for rel in excludes
            ),
            "Invalid archive exclusion",
        )
    return recipes


def apps_for(project):
    if project == "dotnet":
        return []
    if APPS:
        return APPS[project]
    return mac_recipes(ROOT / "recipes.json")[project]["apps"]


def canonical(repo):
    m = re.fullmatch(
        r"(?:https://github.com/|git@github.com:|ssh://git@github.com/)([\w.-]+/[\w.-]+?)(?:\.git)?/?",
        repo,
    )
    require(
        m and all(x not in (".", "..") for x in m[1].split("/")),
        "Expected GitHub project URL",
    )
    return m[1].lower()


def registry():
    return json.loads(REGISTRY.read_text())


def project_for(repo, lane, preferred=""):
    choices = registry()
    for name, item in choices.items():
        if (
            item["lane"] == lane
            and item["repo"] == canonical(repo)
            and (not preferred or name == preferred)
        ):
            return name
    raise ValueError(f"No approved {lane} recipe for this project")


def git(path, *args):
    return subprocess.check_output(
        ["git", "--no-replace-objects", "-C", str(path), *args],
        env=dict(os.environ, GIT_TERMINAL_PROMPT="0"),
        timeout=120,
    )


def snapshot(item, project, branch, sha):
    require(
        re.fullmatch("[a-f0-9]{40}", sha)
        and re.fullmatch("[A-Za-z0-9][A-Za-z0-9_./-]{0,119}", branch),
        "Invalid branch or SHA",
    )
    root = Path(item["path"])
    require(
        canonical(git(root, "remote", "get-url", "origin").decode().strip())
        == item["repo"],
        "Origin changed",
    )
    ref = "refs/heads/" + branch
    git(root, "check-ref-format", ref)
    remote = git(root, "ls-remote", "--exit-code", "origin", ref).decode().strip()
    require(
        remote == sha + "\t" + ref,
        "Branch head changed. Validate the new pushed commit",
    )
    # Use the local object database only. No checkout or index writes.
    paths = ["apps/" + app[0] for app in apps_for(project)]
    if paths:
        recipe = mac_recipes(ROOT / "recipes.json")[project]
        require(
            recipe["apps"] == [list(app) for app in apps_for(project)]
            and Path(recipe["path"]).resolve() == root.resolve(),
            "Recipe changed",
        )
        paths.extend(":(exclude)apps/" + rel for rel in recipe.get("exclude", []))
    # A writer can have pushed from another clone. Fetch only in an isolated bare repository.
    try:
        data = git(root, "archive", "--format=zip", sha, "--", *paths)
    except subprocess.CalledProcessError:
        with tempfile.TemporaryDirectory() as tmp:
            git(tmp, "init", "--bare", "--quiet")
            git(
                tmp,
                "fetch",
                "--quiet",
                "--depth=1",
                "--no-tags",
                "https://github.com/" + item["repo"] + ".git",
                ref,
            )
            require(
                git(tmp, "rev-parse", "FETCH_HEAD").decode().strip() == sha,
                "Branch moved during fetch",
            )
            data = git(tmp, "archive", "--format=zip", sha, "--", *paths)
    require(len(data) <= MAX_SIZE, "Source snapshot exceeds the transfer limit")
    return data


@contextmanager
def database():
    with closing(sqlite3.connect(ROOT / "jobs.sqlite", timeout=15)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS jobs(
          id TEXT PRIMARY KEY, lane TEXT, project TEXT, branch TEXT, sha TEXT,
          digest TEXT, state TEXT, lease TEXT, expires INTEGER, result TEXT, attempts INTEGER)""")
        db.execute("BEGIN IMMEDIATE")
        yield db


def submit(project, branch, sha, key):
    item = registry()[project]
    jid = digest(json.dumps([key, project, item["repo"], branch, sha]).encode())
    with database() as db:
        if db.execute("SELECT 1 FROM jobs WHERE id=?", (jid,)).fetchone():
            return {"run_id": jid, "replayed": True}
    data = snapshot(item, project, branch, sha)
    path = ROOT / (jid + ".zip")
    with database() as db:
        if db.execute("SELECT 1 FROM jobs WHERE id=?", (jid,)).fetchone():
            return {"run_id": jid, "replayed": True}
        path.write_bytes(data)
        db.execute(
            "INSERT INTO jobs VALUES(?,?,?,?,?,?,'queued','',0,NULL,0)",
            (jid, item["lane"], project, branch, sha, digest(data)),
        )
    return {"run_id": jid, "replayed": False}


def claim(lane):
    now = int(time.time())
    with database() as db:
        db.execute(
            """UPDATE jobs SET state=CASE WHEN attempts>=2 THEN 'interrupted' ELSE 'queued' END
                      WHERE lane=? AND state='running' AND expires<?""",
            (lane, now),
        )
        if db.execute(
            "SELECT 1 FROM jobs WHERE lane=? AND state='running'", (lane,)
        ).fetchone():
            return {}
        job = db.execute(
            "SELECT * FROM jobs WHERE lane=? AND state='queued' ORDER BY rowid LIMIT 1",
            (lane,),
        ).fetchone()
        if not job:
            return {}
        lease = uuid.uuid4().hex
        db.execute(
            "UPDATE jobs SET state='running', lease=?, expires=?, attempts=attempts+1 WHERE id=?",
            (lease, now + LEASE_SECONDS, job["id"]),
        )
        return {
            "id": job["id"],
            "project": job["project"],
            "sha": job["sha"],
            "digest": job["digest"],
            "lease": lease,
        }


def validate_result(job, result):
    require(
        isinstance(result, dict)
        and all(result[k] == job[k] for k in ("project", "digest"))
        and result["sha_tested"] == job["sha"],
        "Job identity mismatch",
    )
    status = result["status"]
    require(status in ("pass", "fail", "blocked"), "Unknown result")
    if status != "pass":
        require(
            result.get("failures" if status == "fail" else "blocker"), "Missing reason"
        )
        return
    require(
        result["dirty_tree"] is False and result["artifacts"],
        "Missing artifacts or modified source",
    )
    tests = result["tests"]
    require(
        all(
            type(tests[k]) is int and tests[k] >= 0
            for k in ("passed", "failed", "skipped")
        )
        and tests["passed"]
        and not tests["failed"],
        "Expected passing tests",
    )
    if job["lane"] == "mac":
        apps = apps_for(job["project"])
        require(len(result["simulators"]) == len(apps), "Missing app")
        for app, sim in zip(apps, result["simulators"]):
            require(
                (sim["scheme"], sim["kind"], sim["bundle_id"]) == tuple(app[1:4]),
                "Wrong app",
            )
            require(
                all(
                    sim[k]
                    for k in ("name", "udid", "os", "screenshots", "result_bundle")
                )
                and sim["tests"]["passed"] > 0
                and sim["tests"]["failed"] == 0,
                "Missing simulator proof",
            )
            for key in ("build_exit", "test_exit", "install_exit", "launch_exit"):
                require(
                    type(sim[key]) is int and sim[key] == 0, "Simulator action failed"
                )


def handle(lane, action, data):
    if action == "claim":
        return claim(lane)
    with database() as db:
        job = db.execute(
            "SELECT * FROM jobs WHERE lane=? AND id=? AND lease=?",
            (lane, data["id"], data["lease"]),
        ).fetchone()
        require(job and job["lease"], "Unknown lease")
        if job["state"] == "completed" and action == "finish":
            require(
                json.loads(job["result"]) == data["evidence"], "Result already recorded"
            )
            return {}
        require(
            job["state"] == "running" and job["expires"] >= time.time(), "Expired lease"
        )
        path = ROOT / (job["id"] + ".zip")
        if action == "source":
            return path.read_bytes()
        require(action == "finish", "Unknown action")
        result = data["evidence"]
        validate_result(job, result)
        db.execute(
            "UPDATE jobs SET state='completed',result=? WHERE id=?",
            (json.dumps(result), job["id"]),
        )
    path.unlink(missing_ok=True)
    return {}


def status(jid):
    with database() as db:
        job = db.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
        require(job, "Unknown job")
        return {
            "run_id": jid,
            "status": job["state"],
            "project": job["project"],
            "sha": job["sha"],
            "branch": job["branch"],
            "attempts": job["attempts"],
            "output": job["result"],
        }


def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="cmd", required=True)
    start = commands.add_parser("submit")
    for key in ("project", "branch", "sha"):
        start.add_argument(key)
    start.add_argument("--key", default="manual")
    commands.add_parser("status").add_argument("id")
    commands.add_parser("list")
    args = parser.parse_args()
    if args.cmd == "submit":
        result = submit(args.project, args.branch, args.sha, args.key)
    elif args.cmd == "status":
        result = status(args.id)
        result["output"] = json.loads(result["output"] or "null")
    else:
        with database() as db:
            result = [
                dict(r)
                for r in db.execute(
                    "SELECT id, project, branch, sha, state, attempts FROM jobs ORDER BY rowid DESC LIMIT 30"
                )
            ]
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    os.umask(0o077)
    main()
