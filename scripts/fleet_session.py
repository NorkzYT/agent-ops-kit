"""One locked Hermes session for a fleet worker or reviewer. `make fleet-coder` copies it into the worker home.

Each run gets its own folder, which is ~/.hermes inside the sandbox: Hermes keeps one background process per
home, so runs that shared a home would also share the first run's sandbox. Nothing here falls back: a missing
sandbox, hook, key or setting ends the start.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

HOME = Path.home().resolve()
HERMES = HOME / ".hermes"
# Not below ~/.hermes/profiles: Hermes adds its default plugins to every profile there and edits its config.
CODER = HOME / ".local/share/agent-ops-kit/fleet-coder"
CACHES = CODER / "caches"
TEMP = HOME / ".cache/fleet-tmp"  # short, because the path of a socket may have only 107 characters
BWRAP = "/usr/bin/bwrap"
KEY_NAME = "CLAUDE_FLEET_BRIDGE_KEY"
# Hermes expands ~ only at the start of the command, so the guard is started by its own first line.
HOOKS = {"pre_tool_call": [{"command": "~/.hermes/fleet_guard.py", "timeout": 30, "fail_closed": True}]}
# Never shown in the sandbox, not even when a config key or a Read(//...) entry names one of them.
SECRETS = (".ssh", ".gnupg", ".config/gh", ".aws", ".docker", ".claude", ".claude.json", ".codex", ".hermes",
           ".git-credentials", ".config/git", ".netrc", ".npmrc", ".local/share/agent-ops-kit")
TOOLS = ("go", ".local/bin", ".local/share/fnm")
START = ("import sys; sys.path.insert(0, {root!r}); sys.argv[0] = {name!r}; sys._hermes_pin_default_home = True; "
         "import hermes_bootstrap; from hermes_cli.main import main; sys.exit(main())")


def inside(path, root):
    return path == root or root in path.parents


def fleet_key(main_key):
    """The key of the workers' bridge. It opens neither the full-shell proxy nor the owner's own bridge."""
    if not main_key:
        raise ValueError("Missing CLAUDE_MAX_PROXY_API_KEY")
    return hashlib.sha256(b"claude-hermes-bridge-fleet:" + main_key.encode()).hexdigest()  # as in install.sh


def saved_key():
    for line in reversed((HERMES / ".env").read_text().splitlines()):
        name, _, value = line.removeprefix("export ").partition("=")
        if name.strip() == "CLAUDE_MAX_PROXY_API_KEY":
            return fleet_key(value.strip().strip("\"'"))
    return fleet_key("")


def locked_home():
    """The worker home as `make fleet-coder` wrote it, or an error that says to run it again."""
    kit = json.loads((CODER / "kit.json").read_text())
    if (kit["format"], kit["config_sha256"]) != (1, hashlib.sha256((CODER / "config.yaml").read_bytes()).hexdigest()):
        raise ValueError("The worker home changed. Run: make fleet-coder APPLY=1")
    config = json.loads((CODER / "config.yaml").read_text())  # JSON is YAML, and needs no extra parser here.
    guard = (CODER / "fleet_guard.py").read_bytes()
    if (config.get("hooks") != HOOKS or config.get("hooks_auto_accept") is not True
            or config.get("fallback_providers") != [] or config.get("mcp_servers") != {}
            or hashlib.sha256(guard).hexdigest() != kit["guard_sha256"]):
        raise ValueError("The worker home or its command guard changed. Run: make fleet-coder APPLY=1")
    return kit, guard


def dependencies():
    """The Python environment this Hermes install uses now. Updates replace it, so look it up for each start."""
    root = HERMES / "hermes-agent"
    state = HERMES / "installs" / hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:16]
    found = Path(json.loads((state / "facts.json").read_text())["packages"]["venv"]["environment"])
    if not inside(found.resolve(strict=True), state.resolve()) or not (found / "bin/python3").exists():
        raise ValueError("Unexpected Hermes environment")
    return found


def visible(path):
    """A path that may be shown again on top of the hidden home folder."""
    path = Path(path)
    if (not path.is_absolute() or path.resolve(strict=True) != path or inside(HOME, path)
            or any(inside(path, HOME / name) or inside(HOME / name, path) for name in SECRETS)):
        raise ValueError(f"Not allowed in the worker sandbox: {path}")
    return path


def guard_works(run):
    """The copy this run will use has to refuse a chained command and allow git status."""
    for command, expected in (("git status; id", 2), ("git status", 0)):
        call = dict(hook_event_name="pre_tool_call", tool_name="terminal", tool_input=dict(command=command))
        result = subprocess.run([str(run / "fleet_guard.py")], input=json.dumps(call),
                                capture_output=True, text=True, timeout=60)
        if result.returncode != expected:
            raise ValueError("The command guard does not work: " + (result.stdout or result.stderr)[:300])
    (run / "refusals.jsonl").unlink()


def sandbox_works():
    try:
        probe = subprocess.run([BWRAP, "--ro-bind", "/", "/", "--unshare-pid", "--proc", "/proc", "/usr/bin/true"],
                               capture_output=True, text=True, timeout=60)
    except OSError as error:
        raise ValueError(f"No sandbox, so no worker: {BWRAP}: {error.strerror}") from None
    if probe.returncode:
        raise ValueError("No sandbox, so no worker. bwrap says: " + probe.stderr.strip()[:200] +
                         ". On Ubuntu see 'Allow the sandbox' in docs/orca-fleet.md")


def tidy(now):
    """Hermes reserves 17 MB per home. Give that back after a day, and drop the whole session after 30 days.
    Temporary folders go after a day."""
    for run in [*(CODER / "runs").iterdir(), *(TEMP.iterdir() if TEMP.is_dir() else ())]:
        try:
            age = now - run.lstat().st_mtime
            if age > (1 if run.parent == TEMP else 30) * 86400:
                shutil.rmtree(run)
            elif age > 86400:
                (run / ".disk_reserve").unlink(missing_ok=True)
        except OSError:  # another start was faster, or a leftover needs a person; neither may stop this worker
            pass


def mounts(run, kit, venv, tree=None, repo=None, allow=(), read=(), caches=(), temp=None):
    """bwrap arguments. A later mount covers an earlier one, so hide first and show again after."""
    args = ["--die-with-parent", "--new-session", "--unshare-pid", "--ro-bind", "/", "/", "--dev", "/dev",
            "--proc", "/proc", "--tmpfs", "/tmp"]
    hide = {Path(kit["root"]), Path("/run/user"), Path("/mnt"), Path("/media"),  # mounted drives and network shares
            *((repo.parent, tree.parent) if repo and tree else ())}
    for folder in sorted(hide, key=lambda p: len(p.parts)):
        if folder.is_dir() and folder != Path("/") and not (repo and inside(folder, repo)):
            args += ["--tmpfs", str(folder)]
    args += ["--tmpfs", str(HOME)]

    def show(path, target=None, how="--ro-bind"):
        args.extend([how, str(path), str(target or path)])

    if repo and tree:
        for name in TOOLS:
            if (HOME / name).is_dir():
                show(visible(HOME / name))
        programs = [re.match(r"Bash\((/[^\s:)]+)", entry) for entry in allow]
        folders = [re.fullmatch(r"Read\(/(/[^*?\[\]]+?)(?:/\*\*)?\)", entry) for entry in allow]
        named = [visible(path) for path in [found[1] for found in [*folders, *programs] if found] + list(read)]
        for path in named:
            show(path)
        # The worktree has every tracked file. Of the main checkout it needs only Git's data and the installed packages.
        # Hidden here, because a folder above may lie around the main checkout. What is named inside it comes back.
        args += ["--tmpfs", str(repo)]
        show(repo / ".git")
        if (repo / "node_modules").is_dir():
            show(repo / "node_modules")
        for path in named:
            if inside(path, repo):
                show(path)
        for path in caches:
            if not inside(Path(path), HOME / ".cache") or Path(path) == HOME / ".cache" or not Path(path).is_dir():
                raise ValueError("cache_folders: name existing folders below ~/.cache")
            # Workers share a copy of their own. The merge tests must never read what a worker wrote.
            own = CACHES / visible(path).relative_to(HOME / ".cache")
            own.mkdir(parents=True, exist_ok=True, mode=0o700)
            show(own, path, "--bind")
        if temp:
            show(temp, how="--bind")
        show(tree, how="--bind")
        # A changed .git file would make the supervisor's own git, outside, read settings the worker wrote.
        show(tree / ".git")
        if (tree / ".claude").is_dir():
            show(tree / ".claude")
        # A write to the main checkout has to fail. Last, because bwrap adds folders to it for the mounts above.
        args += ["--remount-ro", str(repo)]
    show(run, HERMES, "--bind")
    show(CODER / "refusals.jsonl", HERMES / "refusals.jsonl", "--bind")
    show(CODER / "config.yaml", HERMES / "config.yaml")
    for name in ("SOUL.md", "fleet_guard.py", "rules.json"):
        show(run / name, HERMES / name)
    for name in ("knowledge", "skills/knowledge"):
        if (CODER / name).is_dir():
            show((CODER / name).resolve(), HERMES / name)
    for path in (HERMES / "hermes-agent", HERMES / "tools", venv):
        show(path)
    return args + ["--chdir", str(tree or "/tmp")]


def start(turns, seconds, toolsets, effort="medium", tree=None, repo=None, allow=(), note="", read=(), caches=(),
          quiet=False):
    """(command, environment) of one fresh session. The question goes to its standard input."""
    kit, guard = locked_home()
    sandbox_works()
    venv, key = dependencies(), saved_key()
    task = tree.name if tree else "review"
    run = CODER / "runs" / f"{time.strftime('%Y%m%d-%H%M%S')}-{task}-{os.getpid()}"
    run.mkdir(parents=True, mode=0o700)
    tidy(time.time())
    (run / "install-state").mkdir()
    (run / ".no-bundled-skills").touch()
    (run / "fleet_guard.py").write_bytes(guard)
    (run / "fleet_guard.py").chmod(0o700)
    (run / "rules.json").write_text(json.dumps(dict(worktree=str(tree or "/tmp"), task=task, allow=list(allow),
                                                    read=[*map(str, read), str(HERMES / "knowledge")])))
    soul = (CODER / "SOUL.md").read_text()
    if tree:
        soul += (f"\n## This project\n\nWorktree: {tree}\n{note}\n\nCommands you may run, besides read-only git:\n" +
                 "".join(f"- {entry}\n" for entry in allow if entry.startswith("Bash(")) + "\nFolders you may read:\n" +
                 "".join(f"- {entry}\n" for entry in [tree, *read, *allow] if not str(entry).startswith("Bash(")))
    (run / "SOUL.md").write_text(soul)
    guard_works(run)
    temp = None
    if tree:
        # Docker runs outside the sandbox. It finds a file to mount only if the path is the same on both sides.
        TEMP.mkdir(parents=True, exist_ok=True, mode=0o700)
        temp = tempfile.mkdtemp(prefix="", dir=TEMP)
    root = HERMES / "hermes-agent"
    code = START.format(root=str(root), name=str(root / ".hermes/bin/hermes"))
    command = ["/usr/bin/timeout", "--kill-after=15", str(seconds),
               BWRAP, *mounts(run, kit, venv, tree, repo, allow, read, caches, temp), "--",
               str(venv / "bin/python3"), "-I", "-c", code, "chat", "-Q" if quiet else "--oneshot", "--query-file", "-",
               "--reasoning", effort, "--max-turns", str(turns), "--run-budget", str(seconds),
               "--toolsets", toolsets]
    # Written from nothing: HERMES_* and login variables of the caller could switch the hook off or lead elsewhere.
    env = {name: os.environ[name] for name in ("LANG", "LC_ALL", "TZ", "USER", "LOGNAME") if name in os.environ}
    # fnm puts Node on PATH through a link below /run/user, which the sandbox hides. Name the real folders.
    env["PATH"] = ":".join(dict.fromkeys(os.path.realpath(p) for p in os.environ["PATH"].split(":") if p.startswith("/")))
    env.update({"HOME": str(HOME), "HERMES_HOME": str(HERMES), "PYTHONPATH": str(root), KEY_NAME: key,
                "HERMES_INSTALL_STATE_DIR": str(HERMES / "install-state"), "HERMES_DISABLE_LAZY_INSTALLS": "1",
                "GIT_OPTIONAL_LOCKS": "0", "GIT_PAGER": "cat", "PAGER": "cat", "NO_COLOR": "1"})
    # Hermes moves a longer command to the background, where a worker cannot read its result. Its own limit is 600.
    env["TERMINAL_MAX_FOREGROUND_TIMEOUT"] = "1800"
    if temp:
        env["FLEET_TMP"] = temp
    return command, env
