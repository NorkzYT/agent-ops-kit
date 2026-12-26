"""Enable offline host commands in an existing /opt/repos private Hermes install."""
import argparse
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile

import yaml

from enable_neo import HERE, HOME, ROOT, UNITS, agent_has_mount, compose, replace

SOCKET = "orca-local-host.socket"
SERVICE = "orca-local-host@.service"
PLUGIN = "host-terminal"
PROFILES = (HOME, HOME / "profiles/coder")
NOTE = """
Use the terminal for project commands. It runs on the workstation in /opt/repos,
with no direct network, operator home or Docker access. Use installed dependencies.
Keep all model calls on private Ollama. Do not invoke other agent CLIs.
"""


def profile_changes(profile):
    changes = {}
    for filename in ("plugin.yaml", "__init__.py", "client.py"):
        source = HERE / PLUGIN / filename
        dest = profile / "plugins" / PLUGIN / filename
        if dest.resolve() != dest or dest.exists() and dest.read_bytes() != source.read_bytes():
            raise SystemExit(f"Unexpected plugin path or contents: {dest}")
        if not dest.exists():
            changes[dest] = source.read_bytes()
    config, soul = profile / "config.yaml", profile / "SOUL.md"
    if any(path.resolve(strict=True) != path for path in (config, soul)):
        raise SystemExit("Refusing linked configuration")
    cfg = yaml.safe_load(config.read_bytes())
    if cfg["terminal"]["backend"] not in ("local", "workstation") or PLUGIN in cfg["plugins"].get("disabled", []):
        raise SystemExit("Review existing private terminal settings first")
    if (cfg["model"]["base_url"] != "http://relay:11434/v1" or cfg["fallback_providers"]
            or cfg["delegation"]["fallback_providers"] or cfg["auxiliary"]["allow_cloud_fallback"]):
        raise SystemExit("Expected the isolated Ollama profile")
    cfg["terminal"]["backend"] = "workstation"
    if PLUGIN not in cfg["plugins"]["enabled"]:
        cfg["plugins"]["enabled"].append(PLUGIN)
    if yaml.safe_load(config.read_bytes()) != cfg:
        changes[config] = yaml.safe_dump(cfg).encode()
    if NOTE not in soul.read_text():
        changes[soul] = soul.read_bytes() + NOTE.encode()
    return changes


def plan():
    if (ROOT.resolve() != ROOT or ROOT.stat().st_uid != os.getuid() or ROOT.stat().st_mode & 0o077
            or (ROOT / "workspace").read_text().strip() != "/opt/repos"
            or (ROOT / "compose.yaml").read_bytes() != (HERE / "compose.yaml").read_bytes()):
        raise SystemExit("Expected the kit's private /opt/repos installation")
    changes = {}
    for profile in PROFILES:
        changes.update(profile_changes(profile))
    for src, dest in ((HERE / "host_run.py", ROOT / "host/run.py"),
                      (HERE / SOCKET, UNITS / SOCKET), (HERE / SERVICE, UNITS / SERVICE)):
        if dest.resolve() != dest or dest.exists() and dest.read_bytes() != src.read_bytes():
            raise SystemExit(f"Review existing file: {dest}")
        if not dest.exists():
            changes[dest] = src.read_bytes()
    return changes


def idle(*, relay_only=False):
    cid = compose("ps", "-q", "agent")
    procs = subprocess.check_output(["docker", "top", cid, "-eo", "pid,comm,args"], text=True)
    lines = [line.split(None, 2)[1:] for line in procs.splitlines()[1:]]
    if relay_only:
        # A completed Orca chat can keep its ACP viewer attached. A relay-only
        # replacement leaves that client and its agent running. Check the owner
        # for queued or active work before allowing the viewer to remain.
        with sqlite3.connect((HOME / "state.db").as_uri() + "?mode=ro", uri=True) as db:
            if (db.execute("SELECT 1 FROM session_admissions WHERE status IS NOT 'terminal' LIMIT 1").fetchone()
                    or db.execute("SELECT 1 FROM session_turn_leases WHERE expires_at > unixepoch() LIMIT 1").fetchone()):
                raise SystemExit("Wait for private turns to finish")
        lines = [line for line in lines if line != ["hermes", "python3 -m acp_adapter"]]
    if sorted(name for name, args in lines if args not in (
            "/python/bin/python3 -I -B /state/pane.py",
            "/python/bin/python3 -I -B /state/tail_ssh.py",
            "/python/bin/python3 -I -B /neo/neo.py", "/bin/sh /runtime/hermes_cli/process_supervisor.sh 7",
            "python3 -c import socket; socket.socket(socket.AF_UNIX).connect('/state/.hermes/gateway.sock')"
    )) != ["docker-init", "hermes"]:
        raise SystemExit("Private agent has clients or other processes. Wait for idle")
    board = HOME / "kanban.db"
    if board.exists():
        with sqlite3.connect(board.as_uri() + "?mode=ro", uri=True) as db:
            if db.execute("SELECT 1 FROM tasks WHERE status='running' LIMIT 1").fetchone():
                raise SystemExit("Private Kanban job running")


def preflight():
    agent_has_mount()  # check project ownership, with or without Neo
    subprocess.run(["systemd-analyze", "--user", "verify", HERE / SOCKET, HERE / SERVICE], check=True)
    options = []
    for line in (HERE / SERVICE).read_text().splitlines():
        if line.startswith(("NoNewPrivileges=", "SystemCall", "Restrict", "LockPersonality=", "UMask=")):
            options.extend(["-p", line])
    subprocess.run(["systemd-run", "--user", "--quiet", "--wait", "--pipe", *options,
                    "/usr/bin/python3", "-I", "-B", "-", HERE / "host_run.py"], text=True, check=True,
                   input="""import os, pathlib, runpy, sys
home = pathlib.Path.home()
runpy.run_path(sys.argv[1])['restrict']()
for path in (home, pathlib.Path('/proc/self/environ'), pathlib.Path('/etc/shadow')):
    try:
        os.close(os.open(path, os.O_RDONLY))
    except PermissionError:
        continue
    raise SystemExit("Unexpected access outside workspace")
os.chdir('/opt/repos')
os.execve('/usr/bin/git', ['git', '--version'], {})
""")


def verify():
    code = """import hermes_bootstrap, json, tempfile
from agent.runtime_cwd import set_session_cwd, reset_session_cwd
from hermes_cli.plugins import discover_plugins
from tools.terminal_tool import terminal_tool, _get_env_config
from agent.terminal_env_registry import provider_flag
discover_plugins()
assert _get_env_config()['env_type'] == 'workstation'
assert not provider_flag('workstation', 'skip_container_guards', True)
with tempfile.TemporaryDirectory(dir='/opt/repos', prefix='.host-check-') as root:
    # A default of /opt/repos loses the selected project. Exercise the session
    # context without giving the tool its own explicit workdir override.
    token = set_session_cwd(root)
    try:
        result = json.loads(terminal_tool('pwd && /usr/bin/git --version'))
        assert result['exit_code'] == 0 and result['output'].startswith(root + '\\ngit version')
    finally:
        reset_session_cwd(token)
"""
    for profile in PROFILES:
        home = Path("/state") / profile.relative_to(ROOT / "state")
        subprocess.run(["docker", "compose", "exec", "-T", "-e", "HERMES_HOME=" + str(home),
                        "agent", "python3", "-"], input=code, cwd=ROOT, text=True, check=True, timeout=90)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--activate", action="store_true")
    args = parser.parse_args()
    for key in list(os.environ):
        if key.startswith("COMPOSE_"):
            del os.environ[key]
    os.environ.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    changes = plan()
    preflight()
    if not args.activate:
        print(f"Isolation checks passed. {len(changes)} files would change.")
        return
    if changes:
        idle()
        backup = Path(tempfile.mkdtemp(prefix="before-host-", dir=ROOT))
        print("Original profile files saved in", backup, flush=True)
        for dest, data in changes.items():
            if dest.exists():
                replace(backup / dest.relative_to(ROOT), dest.read_bytes())
            replace(dest, data)
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", "--now", SOCKET], check=True)
    verify()
    print("Private Hermes and coder verified. Start a fresh Ollama chat.")
    if changes:
        print("Reload the idle private agent to pick up the backend in the gateway.")


if __name__ == "__main__":
    main()
