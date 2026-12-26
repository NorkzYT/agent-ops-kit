"""Operator-initiated stable upgrade. Only change installations behind stable."""
import argparse
from contextlib import closing
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time

import yaml

import upgrade_check as check
from enable_host import idle
from install import HERE, PROJECT, REVISION, ROOT
from update_runtime import PARTS, copy_state, publish, stopped

PRIVATE = ROOT / "state/.hermes"


def require_idle(home, *, native=False):
    # Never select session IDs, prompts, tool output or memory.
    with closing(sqlite3.connect((home / "state.db").as_uri() + "?mode=ro", uri=True)) as db:
        # The regular updater drains its own gateway. Queued/unknown receipts
        # can survive many restarts without a live turn. Docker stop has no
        # native drain, so require every private admission to be terminal.
        allowed = ("terminal", "queued", "unknown") if native else ("terminal",)
        marks = ",".join("?" for _ in allowed)
        if (db.execute(f"SELECT 1 FROM session_admissions WHERE status IS NULL OR status NOT IN ({marks}) LIMIT 1",
                       allowed).fetchone()
                or db.execute("SELECT 1 FROM session_turn_leases WHERE expires_at > unixepoch() LIMIT 1").fetchone()):
            raise SystemExit(f"Wait for queued or active turns in {home}")
    board = home / "kanban.db"
    if board.exists():
        with closing(sqlite3.connect(board.as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("SELECT 1 FROM tasks WHERE status='running' LIMIT 1").fetchone():
                raise SystemExit(f"Wait for running Kanban work in {home}")


def check_database(path):
    if path.is_symlink() or not path.is_file() or not path.stat().st_size:
        raise SystemExit("Missing database in upgrade backup")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
            raise SystemExit("Database backup failed integrity check")


def regular_backup():
    # The normal pre-update snapshot skips large databases. Use SQLite's
    # online backup so committed WAL pages are included even on a live host.
    backups = check.PUBLIC / "backups"
    backups.mkdir(mode=0o700, exist_ok=True)
    if backups.resolve() != backups:
        raise SystemExit("Review the linked regular backup directory")
    dest = Path(tempfile.mkdtemp(prefix="before-upgrade-", dir=backups)) / "state.db"
    print("Saving regular session database", dest)
    with closing(sqlite3.connect((check.PUBLIC / "state.db").as_uri() + "?mode=ro", uri=True)) as src, \
            closing(sqlite3.connect(dest)) as out:
        src.backup(out, pages=2048)
    check_database(dest)


def upgrade_regular(sha):
    if not sys.stdin.isatty():
        raise SystemExit("Run make hermes-upgrade APPLY=1 from the operator terminal to update regular Hermes")
    if subprocess.check_output(["git", "--no-optional-locks", "-C", check.PUBLIC / "hermes-agent",
                                "status", "--porcelain"]):
        raise SystemExit("Regular checkout has local changes. Review them before updating")
    require_idle(check.PUBLIC, native=True)
    regular_backup()
    require_idle(check.PUBLIC, native=True)
    print("Running the regular Hermes stable updater with a full backup")
    subprocess.run([ROOT / "original-hermes", "update", "--channel", "stable", "--backup"], check=True)
    if check.public_revision() != sha:
        raise SystemExit("Regular updater did not land on the tested commit. Private installation unchanged")
    subprocess.run(["systemctl", "--user", "is-active", "--quiet", "hermes-gateway"], check=True)
    check.check_launcher()


def private_agent():
    ids = subprocess.check_output([
        "docker", "ps", "-q", "--no-trunc", "--filter", f"label=com.docker.compose.project={PROJECT}",
        "--filter", "label=com.docker.compose.service=agent"], text=True).split()
    if len(ids) != 1:
        raise SystemExit("Expected one running private agent")
    cid = ids[0]
    details = json.loads(subprocess.check_output(["docker", "inspect", cid]))[0]
    mounts = {m["Destination"]: (m["Source"], m["RW"]) for m in details["Mounts"]}
    if (details["Config"]["Labels"]["com.docker.compose.project.working_dir"] != str(ROOT)
            or details["State"]["Health"]["Status"] != "healthy"
            or any(mounts.get(dst) != (str(ROOT / name), name == "state") for dst, name in
                   (("/runtime", "upstream"), ("/deps", "deps"), ("/python", "python"), ("/state", "state")))):
        raise SystemExit("Unexpected private agent owner, health or mounts")
    require_idle(PRIVATE)
    idle()
    return cid


def start(cid):
    subprocess.run(["docker", "start", cid], check=True)
    for _ in range(75):
        status = subprocess.check_output(["docker", "inspect", "-f", "{{.State.Health.Status}}", cid],
                                         text=True).strip()
        if status == "healthy":
            return
        time.sleep(2)
    raise SystemExit("Private gateway health check timed out")


def live_check(cid):
    check.private_routes(PRIVATE)
    model = json.loads((ROOT / "models.json").read_text())[0]
    workspace = (ROOT / "workspace").read_text().strip()
    print("Checking the private gateway, local embeddings and synthetic Ollama chat")
    subprocess.run(["docker", "exec", "-i", cid, "python3", "-B", "-", workspace, model],
                   input=(HERE / "verify.py").read_bytes(), check=True, timeout=240)


def activate(stage, sha):
    check.check_launcher()
    check.private_routes(PRIVATE)
    for plugin in ("kit-window", "task-recovery", "local-specialist"):
        expected = stage / "state/.hermes/plugins" / plugin
        for file in expected.glob("*.py"):
            if file.read_bytes() != (PRIVATE / "plugins" / plugin / file.name).read_bytes():
                raise SystemExit(f"Review installed {plugin} before upgrading")
    if check.public_revision() != sha:
        raise SystemExit("Regular revision changed. Rerun the check")
    (stage / "runtime").rename(stage / "upstream")
    (stage / "runtime-revision").write_text(sha + "\n")
    (stage / "operator-release").write_text(sha + "\n")
    parts = (*PARTS, "operator-release")
    cid = private_agent()
    backup = Path(tempfile.mkdtemp(prefix="before-runtime-", dir=ROOT))
    print("Stopping only the idle private agent. Rollback directory", backup)
    subprocess.run(["docker", "stop", "--timeout", "90", cid], check=True)
    swapped = False
    try:
        stopped()
        require_idle(PRIVATE)
        copy_state(backup / "state")
        check_database(backup / "state/.hermes/state.db")
        print("Private backup verified. Installing the exact tested runtime")
        stopped()
        publish(stage, ROOT, backup, parts)
        swapped = True
        start(cid)
        live_check(cid)
    except BaseException:
        if swapped:
            # Never discard new work if a client has already connected.
            if subprocess.check_output(["docker", "inspect", "-f", "{{.State.Running}}", cid],
                                       text=True).strip() == "true":
                require_idle(PRIVATE)
                idle()
                subprocess.run(["docker", "stop", "--timeout", "90", cid], check=True)
            stopped()
            require_idle(PRIVATE)
            print("Restoring the previous private runtime. Preserving the failed attempt")
            failed = backup / "failed"
            failed.mkdir()
            for name in parts:
                (ROOT / name).rename(failed / name)
                if (backup / name).exists():
                    (backup / name).rename(ROOT / name)
            PRIVATE.rename(failed / ".hermes")
            (backup / "state/.hermes").rename(PRIVATE)
        stopped()
        start(cid)
        print("Previous private agent is running")
        raise
    print("Private gateway healthy. Local chat and embeddings passed")


def apply(private_only=False):
    public, installed, sha = check.inspect_installations()
    if private_only and (public != sha or sha != REVISION):
        raise SystemExit("Private-only activation requires the tested kit release on regular Hermes")
    if public == installed == sha:
        print("Both installations already match stable. No changes or restarts needed.")
        return
    if installed != sha:
        private_agent()
    else:
        print("Private agent already matches stable. Leaving it running.")
    if public == sha:
        print("Regular Hermes already matches stable. Leaving it running.")
    else:
        require_idle(check.PUBLIC, native=True)
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        stage = Path(tmp)
        check.probe(stage, sha)
        if check.stable()[1] != sha or check.public_revision() != public:
            raise SystemExit("Release or regular checkout changed during verification. Retry")
        if public != sha:
            if installed != sha:
                private_agent()
            upgrade_regular(sha)
        if installed != sha:
            activate(stage, sha)
    print("Both installations match stable", sha)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--private-only", action="store_true")
    args = parser.parse_args()
    if not args.apply:
        return check.main()
    os.umask(0o022)
    for key in list(os.environ):
        if key.startswith("COMPOSE_"):
            del os.environ[key]
    if ROOT.resolve() != ROOT or ROOT.stat().st_uid != os.getuid() or ROOT.stat().st_mode & 0o077:
        raise SystemExit("Expected a private, user-owned installation")
    with os.fdopen(os.open(ROOT / ".upgrade.lock", os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        apply(args.private_only)


if __name__ == "__main__":
    try:
        main()
    except (KeyError, TypeError, ValueError, OSError, sqlite3.Error,
            subprocess.SubprocessError, yaml.YAMLError) as exc:
        raise SystemExit(f"Upgrade stopped ({type(exc).__name__}). Check the last reported step.") from None
