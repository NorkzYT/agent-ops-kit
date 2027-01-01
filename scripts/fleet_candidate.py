"""Run a reviewed, project-local staging adapter for an exact integration commit."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time

from fleet import require, save, slug
from fleet_supervisor import git, locked
from git_sign_in import without_sign_in


def check(folder, revision):
    with locked(folder) as state:
        cfg = json.loads((folder / "config.json").read_text())
        require(cfg.get("supervise") is True and not state["paused"], "Fleet inactive")
        spec = json.loads((folder / "integration.json").read_text())
        tree = Path(spec["worktree"]).resolve(strict=True)
        repo = Path(cfg["repo"]).resolve(strict=True)
        branch = spec["branch"]
        require(tree != repo and branch.startswith("integration/") and
                git(tree, "branch", "--show-current") == branch, "Wrong integration branch")
        require(git(tree, "rev-parse", "--path-format=absolute", "--git-common-dir") ==
                git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir"), "Wrong repository")
        require(re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", revision)
                and git(tree, "rev-parse", "HEAD") == revision
                and not git(tree, "status", "--porcelain", "--ignore-submodules=dirty"), "Expected clean, pinned integration HEAD")
        runner = folder / "staging-runner"
        info = runner.lstat()
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o700, "Expected owner-only staging adapter")
        return tree, runner, hashlib.sha256(runner.read_bytes()).digest()


def run(folder, revision, apply=False):
    with (folder / ".staging.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        tree, runner, digest = check(folder, revision)
        receipt = folder / "candidate.json"
        old = json.loads(receipt.read_text()) if receipt.exists() else {}
        if not apply:
            return dict(candidate=revision, previous=old)
        require(old.get("status") in (None, "verified", "recovered", "preflight_failed"),
                "Reconcile interrupted staging run first")
        if old.get("status") == "verified" and old["revision"] == revision:
            return old

        def record(status):
            row = dict(revision=revision, status=status, at=time.time_ns())
            save(receipt, row)
            return row

        env = without_sign_in()  # once and before the first record: a fault later must not stop the way back

        def step(name):
            subprocess.run([runner, name, revision], cwd=tree, stdin=subprocess.DEVNULL, check=True, env=env)

        record("preparing")
        try:
            step("prepare")
            require(check(folder, revision) == (tree, runner, digest), "Candidate changed")
        except Exception:
            record("preflight_failed")
            raise
        record("switching")
        try:
            step("switch")
            step("verify")
        except Exception:
            record("recovering")
            try:
                step("recover")
            except Exception:
                record("recovery_failed")
                raise
            record("recovered")
            raise
        return record("verified")


if __name__ == "__main__":
    os.umask(0o077)
    root = Path.home() / ".config/agent-ops-kit/fleet" / slug(os.getenv("PROJECT"))
    print(json.dumps(run(root, os.getenv("REVISION", ""), os.getenv("APPLY") == "1")))
