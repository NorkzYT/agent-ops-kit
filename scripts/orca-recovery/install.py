"""Preview or enable checkpointing for the kit's regular and installed private Hermes accounts."""

import argparse
import hashlib
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
KIT = HERE.parents[1]
HOME = Path.home()
ROOT = HOME / ".local/share/agent-ops-kit"
DEST = ROOT / "recovery"
PLUGIN = KIT / "hermes/plugins/task-recovery"
UNITS = HOME / ".config/systemd/user"
UNIT = "hermes-task-recovery"
sys.path.insert(0, str(KIT / "docker/orca-local"))
from enable_neo import replace
from prepare import BASE, CONTINUITY

STOCK = {
    "f266bd04cae4765bc3e6cb085fe46b7732980641b2e2ab348995ef31b866c849",
    "ca82955161cd1a2626848eecdb62f827d57ec0e71065e08187da1440d9eae32a",
    "81c0954ae7ff4a6eb11f4f827821be87c5dde718da293910135e040b8be1e929",
}
PREVIOUS = {
    "plugins/task-recovery/goal_guard.py": {"367926e987feee5129a671d22e2ac59c18a3fc7b6a498b569982856637b05ffd",
                                       "227343f8796cad3484092c0c49aeef53a0839864da093a8b52fb51a0a8a12904"},
    "plugins/task-recovery/recovery.py": {"ffc82fd01e12cf0fddb6592bc65712d1a4dfbf222cc0eb7a4f51396bc0ff6ead",
                                      "6646ea5581a078ba7ac0a4f9e497b2ec45b3d823168c88bad03dad29bd678b90"},
    "recovery/recovery.py": {"ffc82fd01e12cf0fddb6592bc65712d1a4dfbf222cc0eb7a4f51396bc0ff6ead",
                                      "6646ea5581a078ba7ac0a4f9e497b2ec45b3d823168c88bad03dad29bd678b90"},
    "plugins/task-recovery/__init__.py": {"4f274f560649413973eaf5c23b2a12ce48c3046282db1b7230230547bedc42d0",
                                       "05c910ad5a41604d6cb2fe91c6f5f547d29b30496ef97f42cef3d4fefd997244",
                                       "6e4d2ecf990cb49cecf6d4d19e5e8a6480749d3db809cba910af13b851843fbe",
                                       "05e17a3b3a0fb7bfc346bb4818a0284e4bc3eb52b4dcaf2a4098cc5d8f1845c4"},
    "recovery/supervise.py": {"5d3a68585c75a2eac0f6fd3d62241bd223eb68360c16fbce23bcccddfbfd7268",
                              "17d808193c419c1b8b2bb3bf0a18f47455cf9ef3ce82d202cd9f3ebe50f52194",
                              "cc51f025aa86976ba802ca732f32137e34230dde7506e25c837bb9b31d3285a1"},
}


def plan(homes):
    changes = {}

    def stage(path, data, original=None):
        if path.resolve() != path:
            raise SystemExit(f"Refusing linked destination {path}")
        old = path.read_bytes() if path.exists() else None
        if old != data:
            digest = hashlib.sha256(old or b"").hexdigest()
            if old != original and not any(
                path.match(name) and digest in known for name, known in PREVIOUS.items()
            ):
                raise SystemExit(f"Review existing file {path}")
            changes[path] = old, data

    for home in homes:
        private = home != HOME / ".hermes"
        if home.resolve() != home or home.stat().st_uid != os.getuid() or home.stat().st_mode & 0o077:
            raise SystemExit("Expected a private user-owned Hermes home")
        cfg = home / "config.yaml"
        raw = cfg.read_bytes()
        config = yaml.safe_load(raw)
        plugins = config["plugins"]
        enabled = plugins["enabled"]
        anchor = "local-specialist" if private else "model-router"
        if anchor not in enabled or "task-recovery" in plugins.get("disabled", []):
            raise SystemExit("Review existing plugin policy")
        updated = raw
        if "task-recovery" not in enabled:
            line = ("  " if private else "    ") + "- " + anchor + "\n"
            updated = raw.decode().replace(line, line + line.replace(anchor, "task-recovery"), 1).encode()
            enabled.insert(enabled.index(anchor) + 1, "task-recovery")
            if yaml.safe_load(updated) != config:
                raise SystemExit("Review the plugin list formatting")
        if private:
            if config["model"].get("context_length") != 65536 or "kit-window" in plugins.get("disabled", []):
                raise SystemExit("Review private window policy")
            engine = config.setdefault("context", {}).setdefault("engine", "kit-window")
            if engine != "kit-window":
                raise SystemExit("Review custom private context engine")
            if yaml.safe_load(updated) != config:
                updated += b"\ncontext:\n  engine: kit-window\n"
                if yaml.safe_load(updated) != config:
                    raise SystemExit("Review private context settings")
            stage(home / "plugins/kit-window/__init__.py", (PLUGIN.parent / "kit-window/__init__.py").read_bytes())
        stage(cfg, updated, raw)
        for name in ("goal_guard.py", "progress.py", "__init__.py", "recovery.py", "plugin.yaml"):
            stage(home / "plugins/task-recovery" / name, (PLUGIN / name).read_bytes())
        memory = home / "honcho.json"
        data = json.loads(memory.read_bytes())
        host = data["hosts"]["hermes"]
        if not host.get("enabled") or config["memory"]["provider"] != "honcho":
            raise SystemExit("Expected enabled Honcho")
        if private:
            if (
                config["model"]["base_url"] != BASE
                or config["fallback_providers"]
                or config["delegation"]["base_url"] != BASE
                or config["delegation"]["fallback_providers"]
                or config["auxiliary"]["allow_cloud_fallback"]
                or data["baseUrl"] != "http://memory:8000"
                or host.get("baseUrl", data["baseUrl"]) != "http://memory:8000"
            ):
                raise SystemExit("Private routing mismatch")
            host.update(recallMode="hybrid", contextTokens=1200, dialecticCadence=5, reasoningHeuristic=False)
        else:
            host.setdefault("recallMode", "hybrid")
            host.setdefault("contextTokens", 1200)
        if data != json.loads(memory.read_bytes()):
            stage(memory, (json.dumps(data, indent=2) + "\n").encode(), memory.read_bytes())
        soul = home / "SOUL.md"
        text = soul.read_bytes()
        if private:
            if CONTINUITY.encode() not in text:
                stage(soul, text + b"\n" + CONTINUITY.encode(), text)
        else:
            new = (KIT / "hermes/SOUL.md").read_bytes()
            if text != new and hashlib.sha256(text).hexdigest() not in STOCK:
                raise SystemExit("Review custom SOUL.md before applying the kit coordinator")
            stage(soul, new, text)
    for name in ("progress.py", "recovery.py"):
        stage(DEST / name, (PLUGIN / name).read_bytes())
    stage(DEST / "supervise.py", (HERE / "supervise.py").read_bytes())
    for ext in (".service", ".timer"):
        stage(UNITS / (UNIT + ext), (HERE / (UNIT + ext)).read_bytes())
    return changes


def busy(home):
    # The previous Discord gateway may leave queued entries behind. Ignore
    # only inactive Discord entries from older epochs. A live lease always wins.
    with closing(sqlite3.connect((home / "state.db").as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("""
            SELECT 1 FROM session_turn_leases WHERE expires_at>unixepoch()
            UNION ALL SELECT 1 FROM async_delegations WHERE state IN ('running','pending')
            UNION ALL SELECT 1 FROM session_admissions a LEFT JOIN sessions s ON s.id=a.target_session_id
            WHERE a.status IS NOT 'terminal' AND NOT (
                s.source IS 'discord' AND a.status IN ('queued','unknown')
                AND coalesce(a.owner_epoch < (SELECT max(owner_epoch) FROM session_admissions),0)
            ) LIMIT 1
        """).fetchone():
            return True
    board = home / "kanban.db"
    if board.exists():
        with closing(sqlite3.connect(board.as_uri() + "?mode=ro", uri=True)) as db:
            return bool(db.execute("SELECT 1 FROM tasks WHERE status='running' LIMIT 1").fetchone())
    return False


def wait_idle(homes, wait):
    while any(busy(home) for home in homes):
        if not wait:
            raise SystemExit("Active Hermes work. Retry activation when idle or pass --wait.")
        time.sleep(30)


def reload_plugins(home):
    # Hermes' reload-plugins control verb loads hooks without a gateway restart.
    path = home / "gateway.sock"
    if not path.is_socket():
        return
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(45)
        conn.connect(str(path))
        conn.sendall(b'{"verb":"reload-plugins","id":1,"protocol":1}\n')
        response = json.loads(conn.makefile("rb").readline(4 * 1024 * 1024))
    if "task-recovery" not in response.get("result", {}).get("plugins", []):
        raise SystemExit("Recovery plugin not loaded. Check the gateway before enabling the timer.")


def apply_changes(changes):
    if changes:
        backup = Path(tempfile.mkdtemp(prefix="before-recovery-", dir=ROOT))
        print("Previous files saved in", backup, flush=True)
        for path, (old, data) in changes.items():
            if (path.read_bytes() if path.exists() else None) != old:
                raise SystemExit(f"File changed since preview: {path}")
            if old is not None:
                replace(backup / path.relative_to(HOME), old)
            replace(path, data)


def install_idle_plugins(homes, changes, wait):
    """Stage each home independently. Keep the shared supervisor on its old version until both are ready."""
    if not wait:
        wait_idle(homes, False)
        return set()
    pending = set(homes)
    while pending:
        for home in list(pending):
            if busy(home):
                continue
            batch = {p: changes[p] for p in changes if p.is_relative_to(home)}
            apply_changes(batch)
            wait_idle([home], True)
            reload_plugins(home)
            print("Reloaded recovery plugin for", "regular" if home == HOME / ".hermes" else "private", flush=True)
            for path in batch:
                del changes[path]
            pending.remove(home)
        if pending:
            time.sleep(30)
    return set(homes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--activate", action="store_true")
    parser.add_argument("--wait", action="store_true", help="Wait for idle accounts before activation")
    opts = parser.parse_args()
    os.umask(0o077)
    os.environ.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    homes = [HOME / ".hermes"]
    private = ROOT / "orca-local/state/.hermes"
    if private.is_dir():
        homes.append(private)
    changes = plan(homes)
    subprocess.run(
        ["systemd-analyze", "--user", "verify", HERE / (UNIT + ".service"), HERE / (UNIT + ".timer")],
        check=True,
    )
    if opts.activate:
        reloaded = install_idle_plugins(homes, changes, opts.wait)
        if plan(homes) != changes:
            raise SystemExit("Installation changed while waiting. Preview again.")
    subprocess.run(
        [sys.executable, "-IB", HERE / "supervise.py", "--initialize"]
        if opts.activate
        else [HOME / ".local/bin/orca-ide", "agent", "list", "--environment", "local", "--json"],
        stdout=subprocess.DEVNULL,
        check=True,
        timeout=30,
    )
    print(f"Preflight passed for {len(homes)} homes. {len(changes)} files to update.", flush=True)
    if not opts.activate:
        return
    apply_changes(changes)
    for home in homes:
        if home not in reloaded:
            wait_idle([home], opts.wait)
            reload_plugins(home)
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", "--now", UNIT + ".timer"], check=True)


if __name__ == "__main__":
    main()
