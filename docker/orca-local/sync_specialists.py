"""Refresh private book data and the private specialist plugin without replacing the agent."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sqlite3
import time
import tempfile

import yaml

from enable_neo import HOME, ROOT, replace
from library import HERE, plugin_files, snapshot
from prepare import BASE, write_profile

OLD = {"__init__.py": "2f6b2891b0b411087cce30811dc3cf97bffdca322cd4ef1a1f14abdb671d582e",
       "plugin.yaml": "1b8c15bb9adee512c96f763a5e3bf1416f039597fc575c1c75bde1fbeef36645"}


def validate(home):
    for file in ("config.yaml", "honcho.json"):
        if (home / file).resolve(strict=True) != home / file:
            raise ValueError("Unexpected configuration link")
    cfg = yaml.safe_load((home / "config.yaml").read_bytes())
    memory = json.loads((home / "honcho.json").read_bytes())
    if (cfg["model"]["base_url"] != BASE or cfg["providers"]["ollama"]["base_url"] != BASE
            or cfg["model"]["provider"] != "custom:ollama" or cfg["fallback_providers"]
            or cfg["delegation"]["base_url"] != BASE or cfg["delegation"]["fallback_providers"]
            or cfg["auxiliary"]["allow_cloud_fallback"]
            or any(x.get("base_url") != BASE or x.get("fallback_chain")
                   for x in cfg["auxiliary"].values() if isinstance(x, dict))
            or memory["baseUrl"] != "http://memory:8000"
            or any(x.get("baseUrl", memory["baseUrl"]) != memory["baseUrl"] for x in memory["hosts"].values())):
        raise ValueError("Expected private Ollama and Honcho")
    return cfg


def prepare(stage, public, home):
    config = validate(home)
    if ("local-specialist" not in config["plugins"]["enabled"] or
            "local_specialist" not in config["platform_toolsets"]["acp"]):
        raise ValueError("Private specialist tool disabled")
    counts = snapshot(public, stage / "profiles")
    if not counts:
        raise ValueError("No learned profiles found")
    for name in counts:
        profile = home / "profiles" / name
        if profile.exists():
            cfg = validate(profile)
            if cfg["plugins"]["enabled"] != ["honcho"] or cfg["mcp_servers"]:
                raise ValueError("Unexpected specialist configuration")
        else:
            models = config["providers"]["ollama"]["models"]
            write_profile(stage / "profiles" / name, models, name, home / "plugins/honcho", None)
    plugin = stage / "plugins/local-specialist"
    plugin.mkdir(parents=True)
    for filename, path in plugin_files().items():
        shutil.copyfile(path, plugin / filename)
    return counts


def plan(stage, home):
    changes = []
    # Install helper modules first. The new entrypoint becomes visible last.
    for source in sorted(stage.rglob("*"), key=lambda p: p.name == "__init__.py"):
        dest = home / source.relative_to(stage)
        if source.is_symlink() or dest.resolve() != dest:
            raise ValueError("Refusing linked specialist material")
        if source.is_dir():
            continue
        if dest.exists():
            old = dest.read_bytes()
            if old == source.read_bytes():
                continue
            if dest.parent == home / "plugins/local-specialist":
                if hashlib.sha256(old).hexdigest() != OLD.get(dest.name):
                    raise ValueError("Review custom specialist plugin before updating")
            elif dest.name == "SOUL.md":
                raise ValueError("Review changed specialist SOUL before updating " + dest.parent.name)
            elif "skills" not in dest.relative_to(home).parts:
                raise ValueError("Unexpected change outside specialist skills")
        else:
            old = None
        changes.append((source, dest, old))
    return changes


def publish(changes, home, backup):
    for source, dest, old in changes:
        if dest.resolve() != dest or (dest.read_bytes() if dest.exists() else None) != old:
            raise ValueError("Specialist files changed during staging")
        if old is not None:
            replace(backup / dest.relative_to(home), old)
        replace(dest, source.read_bytes())
        if dest.read_bytes() != source.read_bytes():
            raise ValueError("Installation verification failed")


def busy(home):
    for filename, queries in [
        ("state.db", ["SELECT 1 FROM session_turn_leases WHERE expires_at > unixepoch() LIMIT 1",
                      "SELECT 1 FROM session_admissions WHERE status IS NOT 'terminal' LIMIT 1"]),
        ("kanban.db", ["SELECT 1 FROM tasks WHERE status='running' LIMIT 1"]),
    ]:
        path = home / filename
        if path.exists():
            db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
            try:
                if any(db.execute(query).fetchone() for query in queries):
                    return True
            finally:
                db.close()
    return False


def wait_idle(wait):
    if busy(HOME):
        if not wait:
            raise SystemExit("Private work active. Retry when idle or use WAIT=1")
        print("Waiting for private work to finish before activation", flush=True)
        while busy(HOME):
            time.sleep(30)


def reload_plugin():
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(45)
        conn.connect(str(HOME / "gateway.sock"))
        conn.sendall(b'{"verb":"reload-plugins","id":1,"protocol":1}\n')
        result = json.loads(conn.makefile("rb").readline(4 * 1024 * 1024)).get("result", {})
    if not result.get("reloaded") or "local-specialist" not in result.get("plugins", []):
        raise SystemExit("Private plugin reload unconfirmed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--activate", action="store_true")
    parser.add_argument("--wait", action="store_true", help="wait for active turns before activation")
    args = parser.parse_args()
    os.umask(0o077)
    for key in list(os.environ):
        if key.startswith("COMPOSE_"):
            del os.environ[key]
    if ROOT.resolve() != ROOT or ROOT.stat().st_uid != os.getuid() or ROOT.stat().st_mode & 0o077:
        raise SystemExit("Expected a private user-owned installation")
    with tempfile.TemporaryDirectory(dir=ROOT) as temp:
        stage = Path(temp)
        counts = prepare(stage, Path.home() / ".hermes", HOME)
        changes = plan(stage, HOME)
        print(f"{len(counts)} profiles, {sum(counts.values())} book files, {len(changes)} changes", flush=True)
        if not args.activate:
            return
        # Adding previously absent book pages and atomically publishing the
        # stock plugin leaves an already loaded process alone. Defer any
        # change to an existing learned skill, and always defer live reload.
        if not args.wait or any(old is not None and dest.parent != HOME / "plugins/local-specialist"
                                for _, dest, old in changes):
            wait_idle(args.wait)
        if changes:
            backup = Path(tempfile.mkdtemp(prefix="before-specialists-", dir=ROOT))
            print("Backup", backup, flush=True)
            publish(changes, HOME, backup)
        wait_idle(args.wait)
        if plan(stage, HOME):
            raise SystemExit("Files changed while waiting. Check the private snapshot.")
        # Do not enable a broken plugin. Exercise the installed files in an
        # isolated interpreter without touching operator session history.
        try:
            subprocess.run(["docker", "compose", "exec", "-T", "agent", "python3", "-B", "-"],
                           cwd=ROOT, input=(HERE / "verify_specialists.py").read_bytes(), check=True, timeout=150)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            raise SystemExit("Private snapshot copied. Verification failed before plugin reload "
                             f"({type(exc).__name__}). Retry only make orca-local-specialist-sync "
                             "APPLY=1 WAIT=1 when Ollama is available.") from None
        wait_idle(args.wait)
        reload_plugin()
        print("Private specialist plugin reloaded", flush=True)


if __name__ == "__main__":
    main()
