"""Opt in to BrowserOS Neo on a previously installed private Orca stack."""
import argparse
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile

import yaml

import neo
from prepare import HERE, KIT, SOUL

ROOT = Path.home() / ".local/share/agent-ops-kit/orca-local"
HOME = ROOT / "state/.hermes"
UNITS = Path.home() / ".config/systemd/user"
SOCKET = "orca-local-neo.socket"
NOTE = """
Use the browseros_neo MCP tools when a task needs a browser. Use the page ID returned by tabs.
Web activity goes through the shared Neo browser. Do not send private files, prompts or secrets
to websites. Stop if Neo is paused or unavailable. Never enter credentials or payment details.
Keep real sign-ins out of this pilot. Ask before externally visible actions unless authorized.
"""

EXPLICIT_NEO = """
Use the browseros_neo MCP tools only when the operator requests Neo. In that pilot use
the page ID from tabs, respect pauses and keep real sign-ins, private data and secrets
out of the shared browser. Ask before externally visible changes unless authorized.
"""


def updated_config(original):
    cfg = yaml.safe_load(original)
    entry = yaml.safe_load((KIT / "hermes/mcp/browseros-neo.yaml").read_text())["mcp_servers"]["browseros_neo"]
    del entry["url"]
    entry.update(command="/python/bin/python3", args=["-I", "-B", "/neo/neo.py"])
    servers = cfg.setdefault("mcp_servers", {})
    if servers.setdefault("browseros_neo", entry) != entry:
        raise SystemExit("Existing browseros_neo settings differ")
    for items in (cfg["toolsets"], cfg["platform_toolsets"]["acp"], cfg["platform_toolsets"]["cli"]):
        if "no_mcp" in items:
            raise SystemExit("Profile explicitly disables MCP")
        if "browseros_neo" not in items:
            items.append("browseros_neo")
    return yaml.safe_dump(cfg).encode()


def plan():
    if ROOT.is_symlink() or ROOT.stat().st_uid != os.getuid() or ROOT.stat().st_mode & 0o077:
        raise SystemExit("Expected a private orca-local install owned by this user")
    if (ROOT / "compose.yaml").read_bytes() != (HERE / "compose.yaml").read_bytes():
        raise SystemExit("Review the installed private stack before adding Neo")
    files = {ROOT / "neo/neo.py": HERE / "neo.py",
             ROOT / "compose.override.yaml": HERE / "neo.override.yaml",
             UNITS / SOCKET: HERE / SOCKET,
             UNITS / "orca-local-neo@.service": HERE / "orca-local-neo@.service"}
    changes = {}
    for dest, src in files.items():
        if dest.is_symlink() or dest.parent.is_symlink() or dest.exists() and dest.read_bytes() != src.read_bytes():
            raise SystemExit(f"Refusing to overwrite {dest}")
        if not dest.exists():
            changes[dest] = src.read_bytes()
    for profile in (HOME, HOME / "profiles/coder"):
        config, soul = profile / "config.yaml", profile / "SOUL.md"
        for dest in (config, soul):
            if dest.resolve(strict=True) != dest:
                raise SystemExit("Refusing linked profile paths")
        raw = config.read_bytes()
        updated = updated_config(raw)
        if yaml.safe_load(raw) != yaml.safe_load(updated):
            changes[config] = updated
        previous = text = soul.read_text()
        if profile == HOME and text in (SOUL, SOUL + NOTE):
            text = text.replace("Do not contact public services or run host launchers.",
                                "Use only Neo for authorized web access. Do not run host launchers.")
        note = EXPLICIT_NEO if "orca_pane" in yaml.safe_load(updated)["mcp_servers"] else NOTE
        if note not in text:
            text += note
        if text != previous:
            changes[soul] = text.encode()
    return changes


def compose(*args):
    return subprocess.check_output(["docker", "compose", *args], text=True, cwd=ROOT).strip()


def agent_has_mount():
    cid = compose("ps", "-q", "agent")
    if not cid:
        raise SystemExit("Start the private stack first")
    info = json.loads(subprocess.check_output(["docker", "inspect", cid]))[0]
    if info["Config"]["Labels"]["com.docker.compose.project.working_dir"] != str(ROOT):
        raise SystemExit("Another installation owns the private agent")
    for mount in info["Mounts"]:
        if mount["Destination"] == "/neo":
            if mount["Source"] != str(ROOT / "neo") or mount["RW"]:
                raise SystemExit("Unexpected Neo mount")
            return True
    return False


def idle():
    cid = compose("ps", "-q", "agent")
    procs = subprocess.check_output(["docker", "top", cid, "-eo", "pid,comm,args"], text=True)
    lines = [line.split(None, 2)[1:] for line in procs.splitlines()[1:]]
    if sorted(name for name, args in lines if args != "/python/bin/python3 -I -B /state/pane.py") != [
            "docker-init", "hermes"]:
        raise SystemExit("Private agent has active clients or jobs. Wait for idle before enabling Neo")
    board = HOME / "kanban.db"
    if board.exists():
        with sqlite3.connect(board.as_uri() + "?mode=ro", uri=True) as db:
            if db.execute("SELECT 1 FROM tasks WHERE status='running' LIMIT 1").fetchone():
                raise SystemExit("Private Kanban job running")


def replace(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
    Path(tmp.name).replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--activate", action="store_true", help="install the socket and recreate only the idle private agent")
    args = parser.parse_args()
    for key in list(os.environ):
        if key.startswith("COMPOSE_") or key in ("LOCAL_WORKSPACE", "LOCAL_UID", "LOCAL_GID",
                "DB_PASSWORD", "CHAT_MODELS", "LOCAL_MODEL", "OLLAMA_BASE_URL", "EMBED_MODEL"):
            del os.environ[key]
    os.environ.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    changes = plan()
    mounted = agent_has_mount()
    if os.getenv("BROWSEROS_NEO_PROJECT", "browseros-neo") != "browseros-neo" or os.getenv("BROWSEROS_NEO_DATA"):
        raise SystemExit("Only the default Neo profile and pause path are supported")
    status = subprocess.check_output(["bash", "scripts/browseros-neo.sh", "status"],
                                     cwd=KIT, stderr=subprocess.STDOUT, text=True, env=dict(os.environ, NO_COLOR="1"))
    if "agent path: OPEN at http://127.0.0.1:19010/mcp" not in status:
        raise SystemExit("Expected the default open BrowserOS Neo gate")
    if not {"tabs", "snapshot", "act"} <= {t["name"] for t in neo.browser("tools/list", {})["tools"]}:
        raise SystemExit("Required browser tools unavailable")
    subprocess.run(["systemd-analyze", "--user", "verify", HERE / SOCKET,
                    HERE / "orca-local-neo@.service"], check=True)
    compose("-f", "compose.yaml", "-f", str(HERE / "neo.override.yaml"), "config", "-q")
    if not args.activate:
        print(f"Preflight passed. {len(changes)} files would change. No services changed.")
        return
    if not mounted:
        idle()
    if changes:
        if mounted and any(path.name != "SOUL.md" for path in changes):
            raise SystemExit("Incomplete Neo installation. Review existing files before activation")
        backup = Path(tempfile.mkdtemp(prefix="before-neo-", dir=ROOT))
        for path, data in changes.items():
            if path.exists():
                replace(backup / path.relative_to(ROOT), path.read_bytes())
            replace(path, data)
        print(f"Saved previous profile files under {backup}")
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", "--now", SOCKET], check=True)
    if not mounted:
        idle()
        compose("up", "-d", "--no-deps", "--force-recreate", "--pull", "never", "--wait",
                "--wait-timeout", "220", "agent")
    msg = json.dumps(dict(jsonrpc="2.0", id=1, method="tools/list")) + "\n"
    result = subprocess.check_output(["docker", "compose", "exec", "-T", "agent",
                                      "/python/bin/python3", "-I", "-B", "/neo/neo.py"],
                                     cwd=ROOT, text=True, input=msg, timeout=20)
    tools = {t["name"] for t in json.loads(result)["result"]["tools"]}
    if not {"tabs", "snapshot", "act"} <= tools <= neo.TOOLS:
        raise SystemExit("Unexpected tool list")
    print(f"Private browser connection verified with {len(tools)} tools. Open a new chat.")


if __name__ == "__main__":
    main()
