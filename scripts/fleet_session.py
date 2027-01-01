"""One locked Hermes session for a fleet worker or reviewer. `make fleet-coder` copies it into the worker home.

Each run gets its own folder, which is ~/.hermes inside the sandbox: Hermes keeps one background process per
home, so runs that shared a home would also share the first run's sandbox. Nothing here falls back: a missing
sandbox, hook, key or setting ends the start.

The sandbox starts empty and has no network. This file is also the programs around it: `attend` starts bwrap and keeps
the caller's files outside, `limited` goes on only within the memory and process limits, `relay` leads the address of
the model to the socket of the workers' bridge, and `probe` looks for a hole before each session.
"""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

HOME = Path.home().resolve()
HERMES = HOME / ".hermes"
# Not below ~/.hermes/profiles: Hermes adds its default plugins to every profile there and edits its config.
CODER = HOME / ".local/share/agent-ops-kit/fleet-coder"
CACHES = CODER / "caches"
TEMP = HOME / ".cache/fleet-tmp"  # short, because the path of a socket may have only 107 characters
# Holds only the socket of the workers' bridge, as install.sh names it. The sandbox shows the folder, not the socket, because
# a bridge that starts again makes a new one.
BRIDGE = HOME / ".local/share/agent-ops-kit/fleet-bridge"
BOX = HOME / ".local/share/agent-ops-kit/box"  # runs tests in a small virtual machine, if it is installed
INSIDE = Path("/run/agent-ops-kit")  # what the sandbox gets from this file
NO_SIGN_IN = INSIDE / "no-github-sign-in"  # empty, and nobody inside can write to it
PYTHON = "/usr/bin/python3"
BWRAP = "/usr/bin/bwrap"
SYSTEMD_RUN = "/usr/bin/systemd-run"
KEY_NAME = "CLAUDE_FLEET_BRIDGE_KEY"
# Hermes expands ~ only at the start of the command, so the guard is started by its own first line.
HOOKS = {"pre_tool_call": [{"command": "~/.hermes/fleet_guard.py", "timeout": 30, "fail_closed": True}]}
# Never shown in the sandbox, not even when a config key or a Read(//...) entry names one of them.
SECRETS = (".ssh", ".gnupg", ".config/gh", ".aws", ".docker", ".claude", ".claude.json", ".codex", ".hermes",
           ".git-credentials", ".config/git", ".netrc", ".npmrc", ".local/share/agent-ops-kit")
# All a session sees of the system, as far as it exists here. A setting that names something in CLOSED ends the start.
SYSTEM = ("/usr", "/bin", "/sbin", "/lib", "/lib64", *(f"/etc/{name}" for name in (
    "alternatives", "group", "hosts", "ld.so.cache", "localtime", "nsswitch.conf", "passwd", "ssl/certs", "ssl/openssl.cnf",
    "timezone")))
CLOSED = tuple(map(Path, ("/run", "/var", "/srv", "/boot", "/root", "/dev", "/proc", "/sys")))
SHARED = tuple(map(Path, ("/tmp", "/etc")))  # a setting may name something in them, but not all of one
DOCKER = ("/run/docker.sock", "/var/run/docker.sock")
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
    """The settings and the guard as `make fleet-coder` wrote them, or an error that says to run it again."""
    kit = json.loads((CODER / "kit.json").read_text())
    if (kit["format"], kit["config_sha256"]) != (1, hashlib.sha256((CODER / "config.yaml").read_bytes()).hexdigest()):
        raise ValueError("The worker home changed. Run: make fleet-coder APPLY=1")
    config = json.loads((CODER / "config.yaml").read_text())  # JSON is YAML, and needs no extra parser here.
    guard = (CODER / "fleet_guard.py").read_bytes()
    if (config.get("hooks") != HOOKS or config.get("hooks_auto_accept") is not True
            or config.get("fallback_providers") != [] or config.get("mcp_servers") != {}
            or hashlib.sha256(guard).hexdigest() != kit["guard_sha256"]):
        raise ValueError("The worker home or its command guard changed. Run: make fleet-coder APPLY=1")
    return config, guard


def dependencies():
    """The Python environment this Hermes install uses now. Updates replace it, so look it up for each start."""
    root = HERMES / "hermes-agent"
    state = HERMES / "installs" / hashlib.sha256(str(root.resolve()).encode()).hexdigest()[:16]
    found = Path(json.loads((state / "facts.json").read_text())["packages"]["venv"]["environment"])
    if not inside(found.resolve(strict=True), state.resolve()) or not (found / "bin/python3").exists():
        raise ValueError("Unexpected Hermes environment")
    return found


def visible(path):
    """A path that a setting or this file may add to the sandbox."""
    path, kit = Path(path), Path(json.loads((CODER / "kit.json").read_text())["root"])
    hidden = [*(HOME / name for name in SECRETS), kit / ".env", kit / "data"]
    if (not path.is_absolute() or path in SHARED or not inside(path, HOME) and any(inside(path, closed) for closed in CLOSED)
            or path.resolve(strict=True) != path or inside(HOME, path)
            or any(inside(path, secret) or inside(secret, path) for secret in hidden)):
        raise ValueError(f"Not allowed in the worker sandbox: {path}")
    return path


def unlinked(path):
    """A path that a session can write to or replace. bwrap follows links outside the sandbox, so one that an earlier
    session left there could show the next one any folder of this computer."""
    if path.resolve() != path:
        raise ValueError(f"Not allowed in the worker sandbox, because it is a link: {path}")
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


def sandbox_works(launch, env):
    """Start the sandbox of this very session once with `probe` in it. Any answer but the right one ends the start."""
    planted = secrets.token_hex(16)
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = str(listener.getsockname()[1])
        # No input, or this check would swallow the task.
        result = subprocess.run(launch(60, "probe", port, planted), env=dict(env, PLANTED=planted), stdin=subprocess.DEVNULL,
                                capture_output=True, text=True)
    if (result.returncode, result.stdout) != (0, "closed\n"):
        raise ValueError(f"No sandbox, so no worker. Its check ended with {result.returncode}: " +
                         (result.stdout + result.stderr).strip()[-300:] +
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


def empty():
    """bwrap arguments. The sandbox starts empty, with little more than the system's programs. /tmp and the home folder are
    memory."""
    args = ["--die-with-parent", "--new-session", "--unshare-user", "--disable-userns", "--unshare-pid", "--unshare-net", "--unshare-ipc",
            "--unshare-cgroup", "--unshare-uts", "--hostname", "localhost", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
            "--tmpfs", str(HOME)]
    for path in filter(os.path.exists, SYSTEM):  # a link stays a link, because Node reads the time zone's name from one
        args += ["--symlink", os.readlink(path), path] if os.path.islink(path) else ["--ro-bind", path, path]
    return args


def alone(folder, seconds, env, *program):
    """(command, environment) of a program that gets one folder and nothing else, in the sandbox and the limits of a
    session."""
    command = [PYTHON, "-I", str(Path(__file__).resolve()), "attend", str(seconds), "8192", "2048",
               "/usr/bin/env", "-i", *(f"{name}={value}" for name, value in env.items()), BWRAP, *empty(), "--bind", folder, folder,
               "--dir", str(NO_SIGN_IN), "--remount-ro", "/", "--chdir", folder, "--", *program]
    return command, {"HOME": str(HOME), KEY_NAME: ""}


def mounts(run, venv, tree=None, repo=None, allow=(), read=(), caches=(), temp=None):
    """bwrap arguments of a session. What is not named here or in empty() does not exist in it. A later mount covers an
    earlier one."""
    args = empty()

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
            if any(Path(other) in Path(path).parents for other in caches):
                raise ValueError("cache_folders: one lies in another, where a worker could replace it")
            # Workers share a copy of their own. The merge tests must never read what a worker wrote.
            own = CACHES / visible(path).relative_to(HOME / ".cache")
            own.mkdir(parents=True, exist_ok=True, mode=0o700)
            show(unlinked(own), path, "--bind")
        if temp:
            show(temp, how="--bind")
        show(unlinked(tree), how="--bind")
        # A changed .git file would make the supervisor's own git, outside, read settings the worker wrote.
        show(unlinked(tree / ".git"))
        if os.path.lexists(tree / ".claude"):
            show(unlinked(tree / ".claude"))
        # A write to the main checkout has to fail. Last, because bwrap adds folders to it for the mounts above.
        args += ["--remount-ro", str(repo)]
        if BOX.is_dir():
            show(BOX)
            show("/dev/kvm", how="--dev-bind")
            # An empty file. It tells the box that it runs in a sandbox already.
            show(CODER / ".no-bundled-skills", INSIDE / "session-sandbox")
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
    show(BRIDGE, INSIDE / "bridge")
    show(Path(__file__).resolve(), INSIDE / "fleet_session.py")
    # A mount of its own, so that it stays closed if a folder above it becomes one too.
    return args + ["--tmpfs", str(NO_SIGN_IN), "--remount-ro", str(NO_SIGN_IN), "--remount-ro", "/", "--chdir", str(tree or "/tmp")]


def start(turns, seconds, toolsets, effort="medium", tree=None, repo=None, allow=(), note="", read=(), caches=(),
          quiet=False, session_memory_mb=8192, session_tasks=2048):
    """(command, environment) of one fresh session. The question goes to its standard input."""
    for name, value, low, high in (("session_memory_mb", session_memory_mb, 64, 1048576),
                                   ("session_tasks", session_tasks, 32, 65536)):
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"{name} must be a whole number from {low} to {high}")
    config, guard = locked_home()
    venv, key = dependencies(), saved_key()
    if not (BRIDGE / "bridge.sock").is_socket():
        raise ValueError("The workers' bridge has no socket. Run: make fleet-bridge-install")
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
    if tree:  # on the disk, because /tmp is memory
        TEMP.mkdir(parents=True, exist_ok=True, mode=0o700)
        temp = tempfile.mkdtemp(prefix="", dir=TEMP)
    root = HERMES / "hermes-agent"
    code = START.format(root=str(root), name=str(root / ".hermes/bin/hermes"))
    program = [str(venv / "bin/python3"), "-I", "-c", code, "chat", "-Q" if quiet else "--oneshot", "--query-file", "-",
               "--reasoning", effort, "--max-turns", str(turns), "--run-budget", str(seconds),
               "--toolsets", toolsets]
    # Written from nothing: HERMES_* and login variables of the caller could switch the hook off or lead elsewhere.
    env = {name: os.environ[name] for name in ("LANG", "LC_ALL", "TZ", "USER", "LOGNAME") if name in os.environ}
    # fnm puts Node on PATH through a link below /run/user, which the sandbox hides. Name the real folders.
    env["PATH"] = ":".join(dict.fromkeys(os.path.realpath(p) for p in os.environ["PATH"].split(":") if p.startswith("/")))
    env.update({"HOME": str(HOME), "HERMES_HOME": str(HERMES), "PYTHONPATH": str(root),
                "HERMES_INSTALL_STATE_DIR": str(HERMES / "install-state"), "HERMES_DISABLE_LAZY_INSTALLS": "1",
                "GIT_OPTIONAL_LOCKS": "0", "GIT_PAGER": "cat", "PAGER": "cat", "NO_COLOR": "1"})
    # Hermes moves a longer command to the background, where a worker cannot read its result. Its own limit is 600.
    env["TERMINAL_MAX_FOREGROUND_TIMEOUT"] = "1800"
    if temp:
        env["FLEET_TMP"] = temp
    env = runpy.run_path(str(Path(__file__).resolve().with_name("git_sign_in.py")))["without_sign_in"](env, NO_SIGN_IN)
    # `env -i`, because the sandbox can read the variables that bwrap itself was started with. Every user of this computer
    # can read a command line, so the key is not in it: `attend` hands it over.
    sandbox = ["/usr/bin/env", "-i", *(f"{name}={value}" for name, value in env.items()), BWRAP,
               *mounts(run, venv, tree, repo, allow, read, caches, temp), "--",
               PYTHON, "-I", str(INSIDE / "fleet_session.py")]

    def launch(limit, *words):
        return [PYTHON, "-I", str(Path(__file__).resolve()), "attend", str(limit), str(session_memory_mb), str(session_tasks),
                *sandbox, *words]

    own = {"HOME": str(HOME), KEY_NAME: key}
    sandbox_works(launch, own)
    port = re.search(r":(\d+)/", config["model"]["base_url"])[1]
    return launch(seconds, "relay", port, *program), own


def seccomp():
    """The filter for bwrap. No namespace keeps the kernel's key store apart, nor a socket to a virtual machine, which also
    reaches this computer. So the calls add_key, request_key and keyctl are refused, and all sockets but Unix, IPv4, IPv6
    and netlink. io_uring and the calls of other machine types are refused because they lead around such a filter."""
    machine, opens, refused = {"x86_64": (0xC000003E, 41, (248, 249, 250, 425)),
                               "aarch64": (0xC00000B7, 198, (217, 218, 219, 425))}[os.uname().machine]
    load, equal, above, families = 0x20, 0x15, 0x35, (1, 2, 10, 16)
    no, yes = (0x06, 0, 0, 0x00050001), (0x06, 0, 0, 0x7FFF0000)  # "not permitted" and go on
    rules = [(load, 0, 0, 4), (equal, 1, 0, machine), no, (load, 0, 0, 0), (above, 0, 1, 0x40000000), no]
    for call in refused:
        rules += [(equal, 0, 1, call), no]
    rules += [(equal, 0, len(families) + 2, opens), (load, 0, 0, 16)]
    rules += [(equal, len(families) - n, 0, family) for n, family in enumerate(families)]
    return b"".join(struct.pack("HBBI", *rule) for rule in [*rules, no, yes])


def copy(source, target, done):
    """Pass on every piece at once, until one side ends. Then tell the other side."""
    with contextlib.suppress(OSError):
        while data := os.read(source, 65536):
            while data:
                data = data[os.write(target, data):]
    with contextlib.suppress(OSError):
        done()


def ended(code):
    """An exit code as a shell gives it: 137 for a program that was killed."""
    return code if code >= 0 else 128 - code


def attend(limit, memory_mb, tasks, *command):
    """Outside, in place of `timeout`: the parent of bwrap, so the sandbox ends with it. The session gets three pipes and no
    file of the caller, because it could read its own log back, or cut it. systemd puts it into a scope of its own, which
    has the limits, and becomes `limited`. Both get the address of the service manager, and `env -i` takes it away before
    bwrap starts. A program that wants too much memory is stopped alone (OOMPolicy)."""
    scope = [SYSTEMD_RUN, "--user", "--scope", "--quiet", "--collect", "--expand-environment=no", "--slice=agents.slice",
             f"--unit=fleet-session-{secrets.token_hex(8)}", "--description=Fleet session", f"--property=MemoryMax={memory_mb}M",
             "--property=MemorySwapMax=0", f"--property=TasksMax={tasks}", "--property=OOMPolicy=continue", PYTHON,
             "-I", str(Path(__file__).resolve()), "limited", memory_mb, tasks, str(os.getpid())]
    handles = []
    for data in (f"--setenv\0{KEY_NAME}\0{os.environ[KEY_NAME]}\0".encode(), seccomp()):
        source, target = os.pipe()
        os.write(target, data)
        os.close(target)
        handles.append(source)
    at = command.index(BWRAP) + 1
    one = os.path.sameopenfile(1, 2)  # one log gets one pipe, which keeps its lines in order
    process = subprocess.Popen([*scope, *command[:at], "--args", str(handles[0]), "--seccomp", str(handles[1]), *command[at:]],
                               env=dict(os.environ, DBUS_SESSION_BUS_ADDRESS=f"unix:path=/run/user/{os.getuid()}/bus"),
                               pass_fds=handles, bufsize=0, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT if one else subprocess.PIPE)
    threading.Thread(target=copy, args=(0, process.stdin.fileno(), process.stdin.close), daemon=True).start()
    outputs = [threading.Thread(target=copy, args=(pipe.fileno(), number, pipe.close), daemon=True)
               for number, pipe in ((1, process.stdout), (2, process.stderr)) if pipe]
    for output in outputs:
        output.start()
    try:
        code = ended(process.wait(int(limit)))
    except subprocess.TimeoutExpired:
        process.kill()
        code = 124
    for output in outputs:
        output.join(15)  # the last lines
    return code or 125 * any(output.is_alive() for output in outputs)  # without them the session did not end well


def limited(memory_mb, tasks, parent, *program):
    """Outside, in the scope that systemd made for this process: become the sandbox if the kernel holds the limits."""
    import ctypes  # only here: with libffi 3.5 it keeps a file open, and `relay` has to stay without one
    group = Path("/sys/fs/cgroup" + Path("/proc/self/cgroup").read_text().strip().removeprefix("0::"))
    found = [(group / name).read_text().strip() for name in ("memory.max", "memory.swap.max", "pids.max")]
    if found != [str(int(memory_mb) * 1024 * 1024), "0", tasks]:
        sys.exit(f"The limits of this session are not set. Its group {group.name} has {found}")
    ctypes.CDLL(None).prctl(1, signal.SIGKILL)  # end with `attend`, as bwrap does later
    if os.getppid() != int(parent):
        sys.exit("The launcher of this session has ended")
    os.execv(program[0], program)


def relay(port, *program):
    """Inside: run the program, and lead what it sends to this port to the socket of the workers' bridge. Nothing else."""
    server = socket.create_server(("127.0.0.1", int(port)))

    def connect(client):
        with client, socket.socket(socket.AF_UNIX) as bridge:
            with contextlib.suppress(OSError):  # a bridge that restarts. Hermes sees a closed connection and tries again.
                bridge.connect(str(INSIDE / "bridge/bridge.sock"))
                both = [threading.Thread(target=copy, daemon=True, args=(
                    source.fileno(), target.fileno(), lambda target=target: target.shutdown(socket.SHUT_WR)))
                    for source, target in ((bridge, client), (client, bridge))]
                for way in both:
                    way.start()
                for way in both:
                    way.join()

    def serve():
        while True:
            threading.Thread(target=connect, args=server.accept()[:1], daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()
    return ended(subprocess.run(program).returncode)


def probe(port, planted):
    """Inside, before each session: what must not be in reach. It only looks and connects."""
    kit = HOME / ".local/share/agent-ops-kit"
    private = [HOME / name for name in SECRETS if HOME / name not in (HERMES, kit)]
    found = [str(path) for path in (*DOCKER, *private, HERMES / ".env", HERMES / "hermes-agent/.env") if os.path.lexists(path)]
    found += [str(path) for path in kit.glob("*") if path != BOX]
    with socket.socket() as s:
        s.settimeout(10)
        if s.connect_ex(("127.0.0.1", int(port))) == 0:
            found.append("a port of this computer")
    if any(planted.encode() in path.read_bytes() for path in Path("/proc").glob("[0-9]*/environ")):
        found.append("a variable of the caller")
    print("in reach: " + ", ".join(found) if found else "closed")


if __name__ == "__main__":
    sys.exit({"attend": attend, "limited": limited, "relay": relay, "probe": probe}[sys.argv[1]](*sys.argv[2:]))
