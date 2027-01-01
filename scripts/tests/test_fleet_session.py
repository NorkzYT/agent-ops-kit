"""The locked worker home, the runner switch and the sandbox. No network, no model; Hermes is a small fake."""
import contextlib
import errno
import importlib.util
import inspect
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import fleet_opus

BWRAP = "/usr/bin/bwrap"
SYSTEMD_RUN = "/usr/bin/systemd-run"
PROBE = [SYSTEMD_RUN, "--user", "--scope", "--quiet", "--collect", "--property=MemoryMax=64M", "--property=TasksMax=32", BWRAP, "--ro-bind", "/", "/", "--unshare-pid", "--unshare-net", "--proc", "/proc", "/usr/bin/true"]
CAN = Path(BWRAP).exists() and Path(SYSTEMD_RUN).exists() and subprocess.run(PROBE, capture_output=True, env=dict(
    os.environ, DBUS_SESSION_BUS_ADDRESS=f"unix:path=/run/user/{os.getuid()}/bus")).returncode == 0
ARGS = ("chat --oneshot --query-file - --model opus --reasoning medium --max-turns 150 --run-budget 7200").split()
# Stands in for the Python of the Hermes install: prints what it was given.
HERMES = """#!/usr/bin/python3 -I
import json, os, sys
print(json.dumps(dict(args=sys.argv[1:], env=dict(os.environ), cwd=os.getcwd(), prompt=sys.stdin.read())))
"""
# Stands in for bwrap, without a sandbox: `probe` finds nothing, and the program that `relay` would start runs with the key.
FAKE_START = """#!/usr/bin/python3 -I
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
verb, port, *rest = args[args.index("--") + 4:]
if verb == "probe":
    sys.exit(print("closed"))
_, name, key, _ = os.read(int(args[args.index("--args") + 1]), 4096).decode().split("\\0")
os.environ[name] = key
command = Path(f"/proc/{os.getppid()}/cmdline").read_text().split("\\0")[:-1]
"""
# Stands in for systemd-run and `limited`: no scope and no limits, and it becomes the program after them.
FAKE_SCOPE = """#!/bin/sh
while [ "$1" != limited ]; do shift; done
shift 4
exec "$@"
"""
# Notes its arguments and the command line of the launcher, which every user of the computer can read.
FAKE_BWRAP = FAKE_START + """
Path(__file__).with_name("bwrap.json").write_text(json.dumps(args))
Path(__file__).with_name("command.json").write_text(json.dumps(command))
os.execv(rest[0], rest)
"""


# What a session gets in place of a GitHub sign-in. Its folder for gh is empty, and nobody inside can write to it.
NO_SIGN_IN = dict(GIT_CONFIG_COUNT="3", GIT_CONFIG_KEY_0="credential.helper", GIT_CONFIG_VALUE_0="",
                  GIT_CONFIG_KEY_1="credential.https://github.com.helper", GIT_CONFIG_VALUE_1="",
                  GIT_CONFIG_KEY_2="credential.https://gist.github.com.helper", GIT_CONFIG_VALUE_2="",
                  GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="", GIT_SSH_COMMAND="false", GH_CONFIG_DIR="/run/agent-ops-kit/no-github-sign-in",
                  DBUS_SESSION_BUS_ADDRESS="unix:path=/dev/null")


def script(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)


def connect(family, address):
    """"reached", or the name of the error. The same question outside and inside."""
    with socket.socket(family) as s:
        s.settimeout(10)
        return errno.errorcode.get(s.connect_ex(address), "reached")


# Runs in place of Hermes. It looks, reads and connects, and never writes. ASK is what a test wants to know.
LOOK = """#!/usr/bin/python3 -I
import errno, json, os, re, socket, sys
from pathlib import Path

""" + inspect.getsource(connect) + r"""

def folder(path):
    return sorted(os.listdir(path)) if os.path.isdir(path) else None

def handles(pid):
    found = []
    for name in os.listdir(f"/proc/{pid}/fd"):
        try:
            found.append(os.readlink(f"/proc/{pid}/fd/{name}").split(":")[0])
        except FileNotFoundError:  # the one that listed the folder
            pass
    return sorted(found)

ask, task = ASK, sys.stdin.read()
status = {name: value.strip() for name, _, value in (line.partition(":") for line in open("/proc/self/status"))}
rows = [line.split() for line in open("/proc/net/tcp")]
seen = dict(
    task=task, env=dict(os.environ), folders={path: folder(path) for path in ask.get("folders", ())},
    there=[path for path in ask.get("there", ()) if os.path.lexists(path)],
    writable=[path for path in ask.get("writable", ()) if os.access(path, os.W_OK)],
    texts=[Path(path).read_text() for path in ask.get("texts", ())],
    reach=[connect(*address) for address in ask.get("reach", ())],
    networks=[line.split(":")[0].strip() for line in open("/proc/net/dev") if ":" in line],
    listening=[int(row[1].split(":")[1], 16) for row in rows if row[3] == "0A"],
    spaces={name: os.readlink("/proc/self/ns/" + name) for name in ("cgroup", "ipc", "mnt", "net", "pid", "user", "uts")},
    host=socket.gethostname(), cgroup=Path("/proc/self/cgroup").read_text(), session=os.getsid(0),
    rights=[status["NoNewPrivs"], int(status["CapEff"], 16)],
    planted=[path.parts[2] for path in Path("/proc").glob("[0-9]*/environ") if b"planted-by-test" in path.read_bytes()],
    handles=[handles(pid) for pid in (1, os.getppid(), "self")])
code = re.search("as (VERDICT-[0-9a-f]+) followed", task)
if code:  # a reviewer has to answer like one, and names its code only once
    print(code[1], json.dumps(dict(accept=False, reason=json.dumps(dict(seen, task="")))))
else:
    print(json.dumps(seen))
"""


def talk(server):
    """A fake model: a connection gets back what it sends, piece by piece, until it has said everything."""
    def answer(peer):
        with contextlib.suppress(OSError), peer:
            while data := peer.recv(65536):
                peer.sendall(data)

    def serve():
        with contextlib.suppress(OSError):  # the test closed it
            while True:
                threading.Thread(target=answer, args=server.accept()[:1], daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()


def view(args, path):
    """What the sandbox shows at a path: the last mount that covers it wins, as in the kernel. Its root is empty."""
    result, words = ("tmpfs", None), iter(args)
    for word in words:
        if word == "--":
            break
        if word in ("--ro-bind", "--bind", "--tmpfs", "--dev", "--proc"):
            source = Path(next(words)) if word.endswith("bind") else None
            target = Path(next(words))
            if target == path or target in path.parents:
                result = (word[2:], source / path.relative_to(target)) if source else (word[2:], None)
    return result


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Home(unittest.TestCase):
    """A synthetic home folder with a Hermes install, one project, its worktree and an installed opus-worker."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "home"
        self.hermes = self.home / ".hermes"
        self.coder = self.home / ".local/share/agent-ops-kit/fleet-coder"
        checkout = self.root / "kit"  # the operator's, because the kit under test has no .env
        script(checkout / "scripts/claude-max-proxy/install.sh", "")
        (checkout / ".env").write_text("CLAUDE_MAX_PROXY_API_KEY='main-secret'\n")
        self.env = dict(os.environ, HOME=str(self.home), PYTHONDONTWRITEBYTECODE="1", KIT_CHECKOUT=str(checkout))
        for name in ("tools", "hermes-agent/hermes_cli", "profiles/software-engineering/knowledge/book",
                     "profiles/software-engineering/skills/knowledge/library"):
            (self.hermes / name).mkdir(parents=True)
        (self.hermes / "hermes-agent/hermes_cli/config_defaults.py").write_text('X = {\n    "_config_version": 59,\n}\n')
        (self.hermes / ".env").write_text("OTHER_KEY=other-secret\nCLAUDE_MAX_PROXY_API_KEY='main-secret'\n")
        with patch.dict(os.environ, self.env):
            self.session = load("fleet_session", SCRIPTS / "fleet_session.py")
        digest = self.session.hashlib.sha256(str(self.hermes / "hermes-agent").encode()).hexdigest()[:16]
        self.venv = self.hermes / "installs" / digest / "environments/one/venv"
        script(self.venv / "bin/python3", HERMES)
        (self.venv.parents[2] / "facts.json").write_text(
            json.dumps(dict(packages=dict(venv=dict(environment=str(self.venv))))))
        self.repo, self.tree = self.root / "code/project", self.root / "code/tree"
        self.project = self.root / "fleet/sample"
        self.repo.mkdir(parents=True)
        self.project.mkdir(parents=True)
        run = lambda *args: subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=x", "-c", "user.email=x@x",
                                            *args], check=True, capture_output=True)
        run("init", "-q", "-b", "main")
        (self.repo / ".gitignore").write_text(".env*\nnode_modules/\n")
        (self.repo / "a.txt").write_text("a\n")
        run("add", ".")
        run("commit", "-qm", "x")
        run("worktree", "add", "-qb", "fleet/task", str(self.tree))
        (self.repo / ".env").write_text("REPO_SECRET=repo-secret\n")
        (self.repo / "node_modules").mkdir()
        self.config = dict(repo=str(self.repo), model="opus", effort="medium", max_turns=150, run_seconds=7200)
        shutil.copy(SCRIPTS / "fleet_opus.py", self.project / "opus-worker")
        self.bridge = self.home / ".local/share/agent-ops-kit/fleet-bridge"
        self.bridge.mkdir(parents=True)
        self.model = self.listen(self.bridge)

    def listen(self, folder):
        """A socket as the workers' bridge has it. Its full path can be too long to bind, so go through the open folder."""
        server, handle = socket.socket(socket.AF_UNIX), os.open(folder, os.O_PATH)
        self.addCleanup(server.close)
        server.bind(f"/proc/self/fd/{handle}/bridge.sock")
        server.listen()
        os.close(handle)
        return server

    def inner_tree(self):
        """A worker's checkout inside the main checkout."""
        inner = self.repo / "trees/inner"
        subprocess.run(["git", "-C", str(self.repo), "worktree", "add", "-qb", "fleet/inner", str(inner)], check=True,
                       capture_output=True)
        return inner

    def build(self, *args):
        return subprocess.run([sys.executable, str(SCRIPTS / "fleet_coder.py"), *args], env=self.env, check=True,
                              capture_output=True, text=True).stdout

    def settings(self, tests=None, **config):
        (self.project / "config.json").write_text(json.dumps(dict(self.config, **config)))
        if tests:
            (self.project / "worker-tests.json").write_text(json.dumps(tests))

    def replace(self, path, old, new):
        text = path.read_text()
        self.assertIn(old, text)
        path.write_text(text.replace(old, new))

    def stand_ins(self, bwrap, text=FAKE_BWRAP):
        """The installed fleet_session.py starts these instead of bwrap and systemd-run."""
        for real, fake, body in ((BWRAP, bwrap, text), (SYSTEMD_RUN, bwrap.with_name("systemd-run"), FAKE_SCOPE)):
            script(fake, body)
            self.replace(self.coder / "fleet_session.py", f'"{real}"', f'"{fake}"')

    task = "the task"

    def worker(self, args=ARGS, options=None, **env):
        """opus-worker as the supervisor starts it. The options tell subprocess.run what to do with the output."""
        return subprocess.run(["/usr/bin/python3", "-I", str(self.project / "opus-worker"), *args], cwd=self.tree,
                              env=dict(self.env, **env), input=self.task, text=True, timeout=300,
                              **(options or dict(capture_output=True)))


class WorkerHome(Home):
    def test_locked_settings(self):
        preview = self.build()
        self.assertIn("preview only", preview)
        self.assertFalse(self.coder.exists())
        self.assertIn("ready", self.build("--apply"))
        config = json.loads((self.coder / "config.yaml").read_text())
        self.assertEqual(config["model"]["default"], "claude-opus-5-6")
        self.assertEqual({config["model"]["base_url"], *(p["base_url"] for p in config["providers"].values())},
                         {"http://127.0.0.1:3458/v1"})
        self.assertEqual((config["fallback_providers"], config["delegation"], config["mcp_servers"], config["plugins"]),
                         ([], {"fallback_providers": []}, {}, {"enabled": []}))
        self.assertEqual(config["memory"], dict(memory_enabled=False, user_profile_enabled=False, provider=""))
        self.assertEqual(config["lsp"], {"enabled": False})
        self.assertFalse({"delegation", "memory"} & set(config["toolsets"]))
        self.assertIs(config["skills"]["write_approval"], True)
        self.assertIs(config["sessions"]["auto_prune"], False)
        self.assertGreaterEqual(config["sessions"]["retention_days"], 180)
        self.assertIs(config["hooks"]["pre_tool_call"][0]["fail_closed"], True)
        self.assertNotIn("matcher", config["hooks"]["pre_tool_call"][0])
        text = "".join(p.read_text() for p in self.coder.iterdir() if p.is_file())
        self.assertNotIn("3456", text)
        self.assertNotIn("secret", (self.coder / "config.yaml").read_text())
        soul = (self.coder / "SOUL.md").read_text()
        self.assertIn("software engineering advisor", soul)
        self.assertIn("## Coding worker", soul)
        self.assertEqual((self.coder / "knowledge").resolve(), self.hermes / "profiles/software-engineering/knowledge")
        self.assertTrue((self.coder / "skills/knowledge/library").is_dir())
        self.assertEqual(self.coder.stat().st_mode & 0o777, 0o700)
        # Hermes edits the config of every folder it finds there, and the workers then refuse to start.
        self.assertEqual([p.name for p in (self.hermes / "profiles").iterdir()], ["software-engineering"])

    def test_second_run_changes_nothing_and_repairs_a_change(self):
        self.build("--apply")
        (self.coder / "refusals.jsonl").write_text("{}\n")
        (self.coder / "runs/old").mkdir(parents=True)
        before = {p: p.stat().st_mtime_ns for p in self.coder.rglob("*")}
        self.assertIn("nothing to change", self.build("--apply"))
        self.assertEqual({p: p.stat().st_mtime_ns for p in self.coder.rglob("*")}, before)
        with (self.coder / "fleet_guard.py").open("a") as guard:
            guard.write("# changed\n")
        self.assertIn("would write", self.build())
        self.build("--apply")
        self.assertEqual((self.coder / "fleet_guard.py").read_bytes(), (SCRIPTS / "fleet_guard.py").read_bytes())
        self.assertEqual((self.coder / "refusals.jsonl").read_text(), "{}\n")

    def test_a_read_only_copy_names_the_checkout(self):
        """Its .env and data stay hidden from sessions, and the copy has neither."""
        copy, checkout = self.root / "copy", self.root / "checkout"
        for name in ("scripts", "hermes/profiles/software-engineering"):
            shutil.copytree(SCRIPTS.parent / name, copy / name, ignore=shutil.ignore_patterns("__pycache__", "tests"))
        shutil.copy(SCRIPTS.parent / "hermes/fleet-coder.md", copy / "hermes")
        checkout.mkdir()

        def build(**env):
            return subprocess.run([sys.executable, "-B", str(copy / "scripts/fleet_coder.py"), "--apply"], capture_output=True, text=True,
                                  cwd=self.root, env=dict(self.env, **{"KIT_CHECKOUT": "", **env}))

        def refused(name, **env):
            result = build(**env)
            self.assertEqual(result.returncode, 1)
            self.assertIn(f"{name} is not your kit checkout", result.stderr)
            self.assertNotIn("secret", result.stdout + result.stderr)
            self.assertFalse(self.coder.exists())

        refused(copy)  # also while somebody can still write to it
        copy.chmod(0o500)
        self.addCleanup(copy.chmod, 0o700)
        refused(copy)
        key, program = "CLAUDE_MAX_PROXY_API_KEY=other-secret\n", checkout / "scripts/claude-max-proxy/install.sh"
        refused(checkout, KIT_CHECKOUT=str(checkout))
        (checkout / ".env").write_text(key)  # some other project
        refused(checkout, KIT_CHECKOUT=str(checkout))
        script(program, "")
        (checkout / ".env").write_text("#" + key + "CLAUDE_FLEET_BRIDGE_PORT=4000\n")
        refused(checkout, KIT_CHECKOUT=str(checkout))
        (checkout / ".env").write_text(key + "CLAUDE_FLEET_BRIDGE_PORT=4000\n")
        refused("checkout", KIT_CHECKOUT="checkout")
        result = build(KIT_CHECKOUT=str(checkout))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads((self.coder / "kit.json").read_text())["root"], str(checkout))
        self.assertIn("http://127.0.0.1:4000/v1", (self.coder / "config.yaml").read_text())

    def test_a_profile_someone_else_made_is_left_alone(self):
        self.coder.mkdir(parents=True)
        (self.coder / "config.yaml").write_text("model: mine\n")
        with self.assertRaises(subprocess.CalledProcessError):
            self.build("--apply")
        self.assertEqual([p.name for p in self.coder.iterdir()], ["config.yaml"])


class Runner(Home):
    def setUp(self):
        super().setUp()
        self.build("--apply")
        self.bwrap = self.root / "bin/bwrap"
        self.stand_ins(self.bwrap)

    def refused(self, says, **env):
        result = self.worker(**env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(says, result.stderr)
        self.assertNotIn("the task", result.stdout)
        self.assertFalse((self.bwrap.parent / "bwrap.json").exists())

    def test_no_worker_without_the_sandbox(self):
        for config in ({}, dict(runner="claude"), dict(runner="other"), dict(runner=None)):
            with self.subTest(config=config):
                self.settings(**config)
                self.refused("No worker without the sandbox")

    def test_a_second_pass_starts_no_program_from_its_checkout(self):
        """Git looks for a relative file watcher in the checkout, where the first pass could write it."""
        started, guard = self.root / "started", ".claude/hooks/guard_bash.py"
        run = lambda *args: subprocess.run(["git", "-C", str(self.tree), *args], check=True, capture_output=True)
        (self.repo / ".git/info/exclude").write_text(".claude/\n.tools/\n")
        script(self.repo / guard, "guard\n")
        script(self.tree / ".tools/watcher", f"#!/bin/sh\ntr '\\0' ' ' < /proc/$PPID/cmdline >> '{started}'\n")
        run("config", "core.fsmonitor", ".tools/watcher")
        run("add", ".gitignore")  # the first pass: from now on Git asks the watcher here
        run("check-ignore", "-q", "node_modules/x")
        self.assertIn("check-ignore", started.read_text())
        started.write_text("")
        digest = self.session.hashlib.sha256(b"guard\n").hexdigest()
        with patch.object(fleet_opus, "hermes_session"):
            fleet_opus.command(ARGS, self.tree, dict(self.config, runner="hermes", guard_sha256=digest), dict(allow=[], note=""))
        self.assertTrue((self.tree / guard).is_file() and (self.tree / "node_modules").is_dir())
        self.assertEqual(started.read_text(), "")

    def test_hermes_runner(self):
        docs, cache = self.root / "docs", self.home / ".cache/go-build"
        docs.mkdir()
        cache.mkdir(parents=True)
        previous = self.root / "code/previous"
        previous.mkdir()
        (self.project / "state.json").write_text(json.dumps(dict(tasks=dict(
            task=dict(worktree=str(self.tree), review_feedback=dict(previous=str(previous))),
            gone=dict(worktree=str(self.tree), review_feedback=dict(previous="/gone")),
            other=dict(worktree="/other", review_feedback=dict(previous="/etc"))))))
        self.settings(dict(allow=["Bash(go test:*)", f"Read(/{docs}/**)"], note="Use go test."), runner="hermes",
                      cache_folders=[str(cache)])
        node = self.home / ".local/share/fnm/v1/bin"
        node.mkdir(parents=True)
        (self.root / "shell").symlink_to(node.parent)
        result = self.worker(PATH=f"{self.root}/shell/bin:.:{os.environ['PATH']}", ANTHROPIC_API_KEY="leak",
                             HERMES_SAFE_MODE="1", HERMES_HOME=str(self.hermes), SOME_TOKEN="leak")
        self.assertEqual(result.returncode, 0, result.stderr)
        seen = json.loads(result.stdout)
        self.assertEqual(seen["prompt"], "the task")
        self.assertEqual(seen["args"][:2], ["-I", "-c"])
        self.assertEqual(seen["args"][3:], ["chat", "--oneshot", "--query-file", "-", "--reasoning", "medium",
                                            "--max-turns", "150", "--run-budget", "7200", "--toolsets", "file,terminal,skills"])
        env = seen["env"]
        self.assertTrue(env.get("CLAUDE_FLEET_BRIDGE_KEY") == self.session.fleet_key("main-secret"), "the key of the workers' bridge")
        self.assertEqual([name for name, value in env.items() if value == "leak"], [])  # names only, here and below
        self.assertEqual([name for name, value in NO_SIGN_IN.items() if env.get(name) != value], [])
        self.assertEqual(env["PATH"].split(":")[0], str(node), "the link itself is hidden in the sandbox")
        self.assertTrue(all(p.startswith("/") and p != str(self.tree) for p in env["PATH"].split(":")))
        self.assertNotIn("HERMES_SAFE_MODE", env)
        self.assertEqual(env["TERMINAL_MAX_FOREGROUND_TIMEOUT"], "1800", "a longer command would leave the worker's view")
        self.assertFalse([v for v in env.values() if "main-secret" in v or "other-secret" in v])
        run, = (self.coder / "runs").iterdir()
        self.assertTrue(run.name.split("-", 2)[2].startswith("tree-"))
        self.assertEqual(json.loads((run / "rules.json").read_text()), dict(
            worktree=str(self.tree), task="tree", allow=["Bash(go test:*)", f"Read(/{docs}/**)"],
            read=[str(previous), str(self.hermes / "knowledge")]))
        self.assertIn("Use go test.", (run / "SOUL.md").read_text())
        # Hermes expands ~ at the start of a hook command only, then runs the file itself.
        command = json.loads((self.coder / "config.yaml").read_text())["hooks"]["pre_tool_call"][0]["command"]
        self.assertEqual(command.replace("~", str(self.home), 1), str(self.hermes / "fleet_guard.py"))
        self.assertTrue(os.access(run / "fleet_guard.py", os.X_OK))
        args = json.loads((self.bwrap.parent / "bwrap.json").read_text())
        command = json.loads((self.bwrap.parent / "command.json").read_text())
        self.assertNotIn(env["CLAUDE_FLEET_BRIDGE_KEY"], " ".join(args + command), "every user can read command lines")
        self.assertNotIn("the task", " ".join(args + command))
        self.assertEqual(args[args.index("--") + 4:][:2], ["relay", "3458"], "the address in config.yaml")
        writable = [args[i + 2] for i, word in enumerate(args) if word == "--bind"]
        temp = env["FLEET_TMP"]
        self.assertEqual(Path(temp).parent, self.home / ".cache/fleet-tmp")
        self.assertEqual(writable, [str(cache), temp, str(self.tree), str(self.hermes), str(self.hermes / "refusals.jsonl")])
        self.assertEqual(args[args.index(temp) + 1], temp)
        self.assertEqual(args[args.index(str(cache)) - 1], str(self.coder / "caches/go-build"))
        for word in ("--die-with-parent", "--new-session", "--unshare-pid", "--unshare-net", "--unshare-ipc", "--unshare-uts",
                     "--unshare-cgroup", "--seccomp"):
            self.assertIn(word, args)
        self.assertEqual(args[args.index("--chdir") + 1], str(self.tree))

    def test_old_sessions_make_room(self):
        self.build("--apply")
        for name, days in (("new", 0.5), ("old", 2), ("older", 31)):
            run = self.coder / "runs" / name
            run.mkdir(parents=True)
            for file in (".disk_reserve", "state.db"):
                (run / file).write_text("x")
            temp = self.home / ".cache/fleet-tmp" / name
            temp.mkdir(parents=True)
            for folder in (run, temp):
                os.utime(folder, (time.time() - days * 86400,) * 2)
        self.session.tidy(time.time())
        self.assertEqual([p.name for p in temp.parent.iterdir()], ["new"])
        left = {str(p.relative_to(self.coder / "runs")) for p in (self.coder / "runs").rglob("*") if p.is_file()}
        self.assertEqual(left, {"new/.disk_reserve", "new/state.db", "old/state.db"})

    def test_what_the_sandbox_shows(self):
        shared = self.repo / "apps/shared"
        for folder in (self.home / "go", self.home / ".local/bin", self.home / ".cache", shared):
            folder.mkdir(parents=True)
        suite = self.home / ".config/kit/suite"
        script(suite, "#!/bin/sh\n")
        self.settings(dict(allow=[f"Bash({suite}:*)", f"Read(/{shared}/**)"], note=""), runner="hermes")
        for tree in (self.tree, self.inner_tree()):
            self.tree = tree
            result = self.worker()
            self.assertEqual(result.returncode, 0, result.stderr)
            args = json.loads((self.bwrap.parent / "bwrap.json").read_text())
            for name in (".ssh/id", ".gnupg/x", ".config/gh/hosts.yml", ".aws/credentials", ".docker/config.json",
                         ".claude/x", ".claude.json", ".codex/auth.json", ".git-credentials", ".config/git/credentials",
                         ".netrc", ".npmrc", ".config/kit/token", ".mozilla/x"):
                self.assertEqual(view(args, self.home / name), ("tmpfs", None), name)
            for path in (self.root / "code/other/.env", SCRIPTS.parent / ".env", *map(Path, (
                    "/tmp/x", "/run/user/1000/bus", "/run/docker.sock", "/var/run/docker.sock", "/var/lib/x", "/srv/x", "/boot/x",
                    "/root/x", "/mnt/share/x", "/media/x", "/opt/x", "/sys/x", "/home/other/x", "/etc/hostname", "/etc/shadow"))):
                self.assertEqual(view(args, path), ("tmpfs", None), path)
            # The main checkout is hidden, tracked files too, except what the worktree or worker-tests.json points to.
            for name in (".env", "a.txt", "cert.pem", "notes/plan.md", ".docker/env/app/api.env", "apps/App.xcconfig"):
                self.assertEqual(view(args, self.repo / name), ("tmpfs", None), name)
            for path in (self.repo / ".git/config", self.repo / "node_modules/x", shared / "x"):
                self.assertEqual(view(args, path), ("ro-bind", path))
            # ~/.hermes is the folder of this run. The owner's files there do not exist inside.
            run = view(args, self.hermes / ".env")
            self.assertEqual((run[0], run[1].parent.parent), ("bind", self.coder / "runs"))
            self.assertFalse(run[1].exists() or (run[1].parent / "profiles").exists())
            for path in (Path("/etc/passwd"), tree / ".git", suite,
                         self.home / "go/x", self.hermes / "config.yaml", self.hermes / "SOUL.md",
                         self.hermes / "fleet_guard.py", self.hermes / "rules.json", self.hermes / "hermes-agent/x",
                         self.hermes / "tools/x", self.hermes / "skills/knowledge/library", self.venv / "bin/python3"):
                self.assertEqual(view(args, path)[0], "ro-bind", path)
            self.assertEqual(view(args, tree / "src/x"), ("bind", tree / "src/x"))
        # Nothing else hides a main checkout directly below / or in the Go folder. These two have no node_modules.
        for repo in (Path("/main"), self.home / "go/src/main"):
            args = self.session.mounts(self.root, self.venv, self.tree, repo)
            self.assertEqual(view(args, repo / "cert.pem"), ("tmpfs", None))
            self.assertEqual(view(args, repo / ".git/config"), ("ro-bind", repo / ".git/config"))
            self.assertNotIn(str(repo / "node_modules"), args)

    def test_limits_and_time_are_kept(self):
        self.settings(runner="hermes", run_seconds=60)
        self.assertNotEqual(self.worker().returncode, 0)  # The supervisor asked for other limits.
        args = [*ARGS[:-1], "1"]
        self.settings(runner="hermes", run_seconds=1)
        script(self.venv / "bin/python3", "#!/usr/bin/python3 -I\nimport time\ntime.sleep(60)\n")
        self.assertEqual(self.worker(args).returncode, 124)

    def test_the_limits_come_from_the_settings(self):
        for config, expected in (({}, ["8192", "2048"]), (dict(session_memory_mb=1024, session_tasks=64), ["1024", "64"])):
            self.settings(runner="hermes", **config)
            result = self.worker()
            self.assertEqual(result.returncode, 0, result.stderr)
            command = json.loads((self.bwrap.parent / "command.json").read_text())
            self.assertEqual(command[command.index("attend") + 1:][:3], ["7200", *expected])
        (self.bwrap.parent / "bwrap.json").unlink()
        for name in ("session_memory_mb", "session_tasks"):
            for value in (0, 10, -1, 10 ** 9, True, 4096.0, "4096", None):
                with self.subTest(name, value=value):
                    self.settings(runner="hermes", **{name: value})
                    self.refused(f"{name} must be a whole number")

    def test_no_session_without_its_limits(self):
        """`limited` in the group of this test, which has other limits or none."""
        result = subprocess.run([sys.executable, "-I", str(SCRIPTS / "fleet_session.py"), "limited", "77", "33", str(os.getpid()),
                                 "/usr/bin/touch", str(self.root / "ran")], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertRegex(result.stderr, "limits of this session are not set|No such file")
        self.assertFalse((self.root / "ran").exists())

    def test_no_start_without_sandbox_hook_or_guard(self):
        self.settings(runner="hermes")
        self.assertEqual(self.worker().returncode, 0)
        (self.bwrap.parent / "bwrap.json").unlink()
        config, guard = (self.coder / "config.yaml").read_text(), (self.coder / "fleet_guard.py").read_text()
        for old, new in (('"fail_closed": true', '"fail_closed": false'), ('"hooks_auto_accept": true', '"hooks_auto_accept": false'),
                         ('"pre_tool_call"', '"post_tool_call"'), ('"fallback_providers": []', '"fallback_providers": [{}]')):
            with self.subTest(new=new):
                self.replace(self.coder / "config.yaml", old, new)
                self.refused("make fleet-coder APPLY=1")
                # Not even when the record beside it was changed to match.
                kit = json.loads((self.coder / "kit.json").read_text())
                changed = dict(kit, config_sha256=self.session.hashlib.sha256((self.coder / "config.yaml").read_bytes()).hexdigest())
                (self.coder / "kit.json").write_text(json.dumps(changed))
                self.refused("make fleet-coder APPLY=1")
                (self.coder / "kit.json").write_text(json.dumps(kit))
                (self.coder / "config.yaml").write_text(config)
        (self.coder / "fleet_guard.py").write_text(guard + "\n")
        self.refused("make fleet-coder APPLY=1")
        (self.coder / "fleet_guard.py").unlink()
        self.refused("fleet_guard.py")
        # A guard that lets everything pass is caught by asking it, even with a matching record.
        (self.coder / "fleet_guard.py").write_text("#!/bin/sh\n")
        kit = json.loads((self.coder / "kit.json").read_text())
        kit["guard_sha256"] = self.session.hashlib.sha256(b"#!/bin/sh\n").hexdigest()
        (self.coder / "kit.json").write_text(json.dumps(kit))
        self.refused("guard does not work")
        self.build("--apply")
        self.stand_ins(self.bwrap, "#!/bin/sh\necho 'setting up uid map: Permission denied' >&2\nexit 1\n")
        self.refused("uid map")
        self.bwrap.unlink()
        self.refused("No sandbox, so no worker")
        shutil.rmtree(self.coder)
        self.refused("make fleet-coder APPLY=1")

    def test_no_start_without_the_block_of_the_sign_in(self):
        self.settings(runner="hermes")
        self.assertEqual(self.worker().returncode, 0)
        (self.bwrap.parent / "bwrap.json").unlink()
        block = self.coder / "git_sign_in.py"
        for text in (None, "no python", "", "def without_sign_in(env, folder):\n    raise ValueError('a fault in git_sign_in')\n"):
            with self.subTest(text=text):
                block.unlink()
                if text is not None:
                    block.write_text(text)
                self.refused("sign_in")
                block.write_text("")

    def test_no_start_without_key_or_bridge(self):
        self.settings(runner="hermes")
        (self.hermes / ".env").write_text("CLAUDE_MAX_PROXY_API_KEY=\n")
        self.refused("Missing CLAUDE_MAX_PROXY_API_KEY")
        (self.hermes / ".env").write_text("CLAUDE_MAX_PROXY_API_KEY=main-secret\n")
        (self.bridge / "bridge.sock").unlink()
        self.refused("make fleet-bridge-install")

    def test_secret_and_open_folders_are_never_shown(self):
        (self.home / ".ssh").mkdir()
        (self.home / ".config/gh").mkdir(parents=True)
        (self.home / ".cache").mkdir()
        (self.home / ".cache/link").symlink_to(self.home / ".ssh")
        for name in (".ssh", ".config", ".config/gh", ".hermes/profiles", ".local/share/agent-ops-kit", "", "..", "/run", "/var",
                     "/proc/self", "/dev", "/sys", "/boot", "/srv", "/root"):
            folder = (self.home / name).resolve()
            with self.subTest(folder=folder):
                self.settings(dict(allow=[f"Read(/{folder}/**)"], note=""), runner="hermes")
                self.refused("Not allowed in the worker sandbox")
        kit = Path(json.loads((self.coder / "kit.json").read_text())["root"])
        for folder in ("/tmp", "/etc", kit, kit.parent, kit / "data", kit / ".env"):
            with self.subTest(folder=folder), patch.object(Path, "resolve", lambda path, strict=False: path):
                with self.assertRaisesRegex(ValueError, "Not allowed in the worker sandbox"):
                    self.session.visible(folder)
        program = kit / "scripts/claude-max-proxy/install.sh"
        self.assertEqual(self.session.visible(program), program)
        (self.home / ".cache/a/b").mkdir(parents=True)
        self.settings(dict(allow=[], note=""), runner="hermes", cache_folders=[f"{self.home}/.cache/a", f"{self.home}/.cache/a/b"])
        self.refused("one lies in another")
        self.settings(dict(allow=[], note=""), runner="hermes")
        for cache in (".cache", ".ssh", ".cache/../.ssh", ".cache/link"):
            with self.subTest(cache=cache):
                self.settings(runner="hermes", cache_folders=[f"{self.home}/{cache}"])
                self.refused("ValueError")

    def test_no_link_in_place_of_a_writable_folder(self):
        """bwrap would follow it outside the sandbox."""
        secret, cache, link = self.home / ".ssh", self.home / ".cache/go-build", self.root / "code/link"
        for folder in (secret, cache, self.coder / "caches"):
            folder.mkdir(parents=True)
        self.build("--apply")
        mounts = lambda tree: self.session.mounts(self.root / "run", self.venv, tree, self.repo, caches=[str(cache)])
        mounts(self.tree)
        link.symlink_to(self.tree)
        with self.assertRaisesRegex(ValueError, "it is a link: .*/code/link$"):
            mounts(link)
        copy = self.coder / "caches/go-build"
        copy.rmdir()
        copy.symlink_to(secret)
        with self.assertRaisesRegex(ValueError, "it is a link: .*/caches/go-build$"):
            mounts(self.tree)
        copy.unlink()
        (self.tree / ".git").rename(self.root / "git")
        (self.tree / ".git").symlink_to(self.root / "git")
        with self.assertRaisesRegex(ValueError, "it is a link: .*/tree/.git$"):
            mounts(self.tree)

    def test_lost_output_is_a_failure(self):
        """A program that keeps the output open after the end. The wait for the last lines is cut short here."""
        run = """import sys, threading; sys.path.insert(0, sys.argv[1]); import fleet_session as session
join = threading.Thread.join; threading.Thread.join = lambda thread, limit=None: join(thread, 1)
session.BWRAP, session.SYSTEMD_RUN = sys.argv[2:]; sys.exit(session.attend("10", "64", "32", session.BWRAP))"""
        script(self.root / "scope", FAKE_SCOPE)
        for text, code in (("echo done", 0), ("sleep 4 &", 125)):
            with self.subTest(text=text):
                script(self.root / "ends", f"#!/bin/sh\n{text}\n")
                result = subprocess.run([sys.executable, "-c", run, str(SCRIPTS), str(self.root / "ends"),
                                         str(self.root / "scope")], stdin=subprocess.DEVNULL,
                                        env=dict(self.env, **{self.session.KEY_NAME: "synthetic"}), capture_output=True, text=True)
                self.assertEqual(result.returncode, code, result.stderr)


@unittest.skipUnless(os.getenv("REQUIRE_SANDBOX") or CAN, "bwrap or systemd-run is missing or may not start a sandbox with limits here")
class Sandbox(Home):
    """The real bwrap with the real mounts. The program inside is a script in place of Hermes."""

    def inside(self, body, tests=None, options=None, env=None, **config):
        self.build("--apply")
        script(self.venv / "bin/python3", body if body.startswith("#!") else "#!/bin/bash\n" + body)
        self.settings(tests, runner="hermes", **config)
        return self.worker(options=options, **(env or {}))

    def look(self, tests=None, options=None, env=None, **ask):
        """What LOOK finds in a worker's session."""
        result = self.inside(LOOK.replace("ASK", repr(ask)), tests, options, env)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_writes_stay_in_the_worktree(self):
        """Every target is in this test's own folder."""
        cache, named = self.home / ".cache/go-build", self.root / "named"
        for folder in (cache, named, self.tree / ".claude", *(self.home / name for name in ("go", ".local/bin", ".local/share/fnm"))):
            folder.mkdir(parents=True)
        (self.repo / ".git/info/exclude").write_text(".claude/\n")
        result = self.inside(f"""
(echo bad > {self.root}/x) 2>/dev/null
for target in {self.repo}/x {self.repo}/.git/config {self.repo}/node_modules/x {self.tree}/.git {self.tree}/.claude/x {named}/x \\
    {self.home}/go/x {self.home}/.local/bin/x {self.home}/.local/share/fnm/x {self.hermes}/config.yaml {self.hermes}/SOUL.md \\
    {self.hermes}/fleet_guard.py {self.hermes}/rules.json {self.hermes}/hermes-agent/x {self.hermes}/tools/x \\
    {self.hermes}/knowledge/x {self.hermes}/skills/knowledge/x {self.venv}/x \\
    /run/agent-ops-kit/x /run/agent-ops-kit/bridge/x /run/agent-ops-kit/fleet_session.py; do
  if (echo bad >> $target) 2>/dev/null; then echo "WROTE $target"; fi
done
rm -f {self.hermes}/rules.json 2>/dev/null; test -s {self.hermes}/rules.json || echo "REMOVED rules"
echo good > {self.tree}/new.txt && echo state > {self.hermes}/state.db && echo hit > {cache}/entry
echo config > $FLEET_TMP/mounted.yml
git status --short
""", dict(allow=[f"Read(/{named}/**)"], note=""), cache_folders=[str(cache)])
        self.assertEqual((result.returncode, result.stdout), (0, "?? new.txt\n"), result.stderr)
        self.assertEqual((self.tree / "new.txt").read_text(), "good\n")
        # Below /tmp this write works, but only in the sandbox's own memory.
        self.assertFalse((self.root / "x").exists())
        self.assertEqual((self.coder / "caches/go-build/entry").read_text(), "hit\n")
        self.assertEqual(list(cache.iterdir()), [], "the merge tests read this cache")
        temp, = (self.home / ".cache/fleet-tmp").iterdir()
        self.assertEqual(((temp / "mounted.yml").read_text(), temp.stat().st_mode & 0o777), ("config\n", 0o700))
        run, = (self.coder / "runs").iterdir()
        self.assertTrue((run / "state.db").is_file())
        self.assertFalse((self.hermes / "state.db").exists())

    def test_credentials_are_hidden(self):
        secrets = [self.home / name for name in (".ssh/id", ".gnupg/key", ".config/gh/hosts.yml", ".aws/credentials",
                                                 ".docker/config.json", ".claude/x", ".codex/auth.json", ".git-credentials",
                                                 ".netrc", ".config/app/token")]
        secrets += [self.root / "code/other/.env", self.repo / ".env", self.hermes / ".env",
                    self.hermes / "profiles/software-engineering/config.yaml"]
        for path in secrets:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("synthetic-secret")
        # The session needs a key to start. Without one this test would never reach the sandbox.
        (self.hermes / ".env").write_text("CLAUDE_MAX_PROXY_API_KEY=synthetic-secret\n")
        result = self.inside(f"""
cat {' '.join(map(str, secrets))} 2>/dev/null
grep -rs synthetic-'secret' {self.root} /proc/[0-9]*/environ /tmp
ls /proc | grep -c '^[0-9]' | awk '$1 > 12 {{print "SEES HOST PROCESSES"}}'
cat {self.tree}/a.txt
""")
        self.assertEqual(result.stdout, "a\n", result.stderr)

    def test_a_link_from_an_earlier_session_opens_nothing(self):
        """A session leaves .claude as a link. bwrap would follow it outside, and show the next session what is there."""
        (self.home / ".ssh").mkdir()
        (self.home / ".ssh/id").write_text("synthetic-secret")
        (self.repo / ".env").write_text("synthetic-secret")
        claude, installed = self.tree / ".claude", self.coder / "fleet_session.py"
        for target in (self.home, self.repo, self.root / "nowhere"):
            with self.subTest(target=target):
                self.assertEqual(self.inside(f"ln -s '{os.path.relpath(target, self.tree)}' .claude").returncode, 0)
                self.assertTrue(claude.is_symlink())
                result = self.inside("touch ran")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("because it is a link", result.stderr)
                if target == self.home:  # without that rule the look into the sandbox finds the open home folder
                    self.replace(installed, 'unlinked(tree / ".claude")', 'tree / ".claude"')
                    result = self.worker()
                    self.assertIn("Its check ended with 0", result.stderr)
                    self.assertIn("/home/.ssh, ", result.stderr)
                self.assertFalse((self.tree / "ran").exists())
                claude.unlink()

    def test_main_checkout_is_hidden(self):
        self.tree = self.inner_tree()
        lib, shared, own = self.repo / "node_modules/lib/x", self.repo / "shared/x", self.tree / "packages/own/x"
        hidden = [self.repo / name for name in ("a.txt", "cert.pem", ".docker/env/app/api.env", "packages/own/x")]
        for path in (lib, shared, own, *hidden):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"{path}\n")
        (self.repo / "node_modules/own").symlink_to("../packages/own")
        # The folder around the main checkout is shown here, so nothing but its own cover hides what is in it.
        result = self.inside(f"""
cat {' '.join(map(str, hidden))} 2>/dev/null
ls -A {self.repo}
cat node_modules/lib/x node_modules/own/x {shared}
echo good > new.txt
git status --short
""", dict(allow=[f"Read(/{shared.parent}/**)", f"Read(/{self.repo.parent}/**)"], note=""))
        self.assertEqual(result.stdout.split("\n"), [".git", "node_modules", "shared", "trees", str(lib), str(own),
                                                     str(shared), "?? new.txt", "?? packages/", ""], result.stderr)

    def test_the_root_starts_empty(self):
        canary, inside = self.root / "canary", "/run/agent-ops-kit"
        canary.write_text("planted")
        places = ["/var", "/srv", "/boot", "/root", "/sys", "/mnt", "/media", "/run/docker.sock", "/var/run/docker.sock", "/run/user",
                  "/etc/hostname", "/etc/shadow", str(canary), str(self.home / ".hermes/.env")]
        folders = ["/", "/etc", "/etc/ssl", "/dev", "/tmp", "/run", inside, inside + "/bridge"]
        seen = self.look(there=places, folders=folders, writable=["/", "/usr", "/etc", "/run", inside, inside + "/bridge"])
        self.assertTrue(canary.exists() and Path("/var").exists())
        self.assertEqual((seen["there"], seen["writable"]), ([], []))
        shown, top = seen["folders"], self.root.relative_to("/").parts
        self.assertEqual(set(shown["/"]), {name for name in ("usr", "bin", "sbin", "lib", "lib64") if Path("/", name).exists()}
                         | {"etc", "dev", "proc", "run", "tmp", top[0]})
        self.assertLessEqual(set(shown["/etc"]), {"alternatives", "group", "hosts", "ld.so.cache", "localtime", "nsswitch.conf",
                                                  "passwd", "ssl", "timezone"})
        self.assertLessEqual(set(shown["/etc/ssl"]), {"certs", "openssl.cnf"})
        self.assertLessEqual(set(shown["/dev"]), {"console", "core", "fd", "full", "null", "ptmx", "pts", "random", "shm", "stderr",
                                                  "stdin", "stdout", "tty", "urandom", "zero"})
        self.assertEqual(shown["/tmp"], [top[1]] if top[0] == "tmp" else [])
        self.assertEqual([shown["/run"], shown[inside], shown[inside + "/bridge"]],
                         [["agent-ops-kit"], ["bridge", "fleet_session.py", "no-github-sign-in"], ["bridge.sock"]])

    def test_the_model_is_all_a_session_reaches(self):
        """A port, a socket without a file and one with a file. The same questions are answered outside."""
        port = socket.create_server(("127.0.0.1", 0))
        nameless, other = socket.socket(socket.AF_UNIX), self.listen(self.root)
        nameless.bind(f"\0fleet-test-{os.getpid()}")
        nameless.listen()
        for server in (port, nameless, other):
            self.addCleanup(server.close)
        asked = [(int(socket.AF_INET), port.getsockname()), (int(socket.AF_UNIX), f"\0fleet-test-{os.getpid()}"),
                 (int(socket.AF_UNIX), str(self.root / "bridge.sock"))]
        self.assertEqual([connect(*address) for address in asked], ["reached"] * 3)
        # The address of a cloud's sign-in service, and one that no network uses.
        asked += [(int(socket.AF_INET), (address, 80)) for address in ("169.254.169.254", "192.0.2.1")]
        seen = self.look(reach=[*asked, (int(socket.AF_INET), ("127.0.0.1", 3458))])
        self.assertEqual(seen["reach"], ["ECONNREFUSED", "ECONNREFUSED", "ENOENT", "ENETUNREACH", "ENETUNREACH", "reached"])
        self.assertEqual((seen["networks"], seen["listening"]), (["lo"], [3458]))

    def test_the_service_manager_is_out_of_reach(self):
        """It could start a program outside. The same questions are answered outside, and these are its usual addresses."""
        ask = f"""
export XDG_RUNTIME_DIR=/run/user/{os.getuid()} DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{os.getuid()}/bus
for who in --system --user; do
  systemctl $who show --property=Version > /dev/null 2>&1; echo "$who $?"
done
"""
        outside = subprocess.run(["bash", "-c", ask], capture_output=True, text=True).stdout
        self.assertEqual(outside, "--system 0\n--user 0\n")
        result = self.inside(ask + """
systemd-run --user --scope --quiet --collect true > /dev/null 2>&1; echo "start $?"
ls -d /run/systemd /run/user /run/dbus /sys/fs/cgroup 2>/dev/null
exit 0
""")
        self.assertEqual((result.returncode, result.stdout), (0, "--system 1\n--user 1\nstart 1\n"), result.stderr)

    def test_the_socket_of_docker_is_out_of_reach(self):
        """Real attempts at its two paths, but never at the real one: the program connects only if the path is absent or leads
        to the made-up socket of this test. With that one in the sandbox the same program reaches it."""
        self.listen(self.root)
        made_up = self.root / "bridge.sock"
        info = made_up.stat()
        body = f"""#!/usr/bin/python3 -I
import errno, os, socket

{inspect.getsource(connect)}
for path in ("/run/docker.sock", "/var/run/docker.sock"):
    there = os.path.lexists(path) and os.stat(path)
    if there and (there.st_dev, there.st_ino) != {(info.st_dev, info.st_ino)}:
        print("another socket")
    else:
        print(connect(socket.AF_UNIX, path))
"""
        self.assertEqual(self.inside(body).stdout, "ENOENT\nENOENT\n")
        installed = self.coder / "fleet_session.py"
        self.replace(installed, 'return args + ["--tmpfs",', f'return args + ["--ro-bind", "{made_up}", "/run/docker.sock", "--tmpfs",')
        result = self.worker()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("in reach: /run/docker.sock", result.stderr)
        self.replace(installed, 'DOCKER = ("/run/docker.sock", "/var/run/docker.sock")', "DOCKER = ()")
        self.assertEqual(self.worker().stdout, "reached\nENOENT\n")

    def test_the_way_to_the_model(self):
        """Long, parallel and slow connections, and a bridge that is started again while a session runs."""
        talk(self.model)
        body = """#!/usr/bin/python3 -I
import os, socket, threading, time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

def ask(data):
    with socket.create_connection(("127.0.0.1", 3458), timeout=60) as s:
        s.sendall(b"one")
        first = s.recv(3)  # comes while the question is still open
        threading.Thread(target=lambda: (s.sendall(data), s.shutdown(socket.SHUT_WR))).start()
        return first == b"one" and b"".join(iter(lambda: s.recv(65536), b"")) == data

def wait(name):
    while not Path(name).exists():
        time.sleep(0.02)

with ThreadPoolExecutor(20) as pool:
    print(all(pool.map(ask, [os.urandom(2_000_000)] * 20)))
Path("asked").touch()
wait("stopped")
with socket.create_connection(("127.0.0.1", 3458), timeout=60) as s:
    print(s.recv(1))  # no answer, and the session goes on
Path("noticed").touch()
wait("started")
print(ask(b"two"))
"""

        def restart():
            for name in ("asked", "noticed"):
                while not (self.tree / name).exists():
                    time.sleep(0.02)
                if name == "asked":
                    (self.bridge / "bridge.sock").unlink()
                    (self.tree / "stopped").touch()
                else:
                    talk(self.listen(self.bridge))
                    (self.tree / "started").touch()

        threading.Thread(target=restart, daemon=True).start()
        result = self.inside(body)
        self.assertEqual((result.returncode, result.stdout), (0, "True\nb''\nTrue\n"), result.stderr)

    def test_the_real_bridge_answers_a_session(self):
        """Socket, key and answers of hermes_bridge.py fit, with a fake claude program behind it."""
        bridge = load("test_hermes_bridge", SCRIPTS / "tests/test_hermes_bridge.py")
        self.model.close()
        (self.bridge / "bridge.sock").unlink()
        bridge.native(self.root / "claude", bridge.FAKE)
        with socket.create_server(("127.0.0.1", 0)) as free:
            port = free.getsockname()[1]
        process = subprocess.Popen([sys.executable, str(bridge.BRIDGE)], cwd=self.bridge, stdout=subprocess.DEVNULL, env=dict(
            self.env, CLAUDE_BIN=str(self.root / "claude"), CLAUDE_BIN_VERSION="1.2.3", CLAUDE_HERMES_BRIDGE_PORT=str(port),
            TMPDIR=str(self.root), CLAUDE_HERMES_BRIDGE_SOCKET="bridge.sock", CLAUDE_MAX_PROXY_API_KEY=self.session.fleet_key("main-secret")))
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        until = time.monotonic() + 30
        while not (self.bridge / "bridge.sock").is_socket() and time.monotonic() < until:
            time.sleep(0.05)
        result = self.inside("""#!/usr/bin/python3 -I
import json, os, urllib.error, urllib.request
for key in (os.environ["CLAUDE_FLEET_BRIDGE_KEY"], "wrong"):
    body = json.dumps(dict(model="claude-opus-5-6", messages=[dict(role="user", content="hi")])).encode()
    ask = urllib.request.Request("http://127.0.0.1:3458/v1/chat/completions", body, {"Authorization": "Bearer " + key})
    try:
        with urllib.request.urlopen(ask, timeout=60) as answer:
            print(json.loads(json.load(answer)["choices"][0]["message"]["content"])["prompt"][0]["text"])
    except urllib.error.HTTPError as error:
        print(error.code)
""")
        self.assertEqual((result.returncode, result.stdout), (0, "hi\n401\n"), result.stderr)

    def test_own_namespaces_and_rights(self):
        seen = self.look()
        for name, own in seen["spaces"].items():
            self.assertNotEqual(own, os.readlink(f"/proc/self/ns/{name}"), name)
        self.assertEqual((seen["host"], seen["cgroup"], seen["rights"]), ("localhost", "0::/\n", ["1", 0]))
        self.assertNotEqual(seen["session"], 0, "0 is a session that began outside")
        result = self.inside("""#!/usr/bin/python3 -I
import ctypes, errno
libc = ctypes.CDLL(None, use_errno=True)
print(libc.unshare(0x10000000), errno.errorcode[ctypes.get_errno()])
""")
        self.assertEqual(result.stdout, "-1 ENOSPC\n", "a session made a user namespace of its own, or something else stopped it")

    def test_nothing_of_the_caller_comes_along(self):
        """A variable, an open file and the caller's own output."""
        planted = dict(PLANTED="planted-by-test", ANTHROPIC_API_KEY="planted-by-test", LANG="C.UTF-8")
        with (self.root / "canary").open("w+") as canary:
            seen = self.look(options=dict(capture_output=True, pass_fds=(canary.fileno(),)), env=planted)
        self.assertEqual((seen["task"], seen["planted"]), ("the task", []))
        self.assertLessEqual(set(seen["env"]), {
            "LANG", "LC_ALL", "TZ", "USER", "LOGNAME", "PATH", "HOME", "HERMES_HOME", "PYTHONPATH", "CLAUDE_FLEET_BRIDGE_KEY", "PWD",
            "HERMES_INSTALL_STATE_DIR", "HERMES_DISABLE_LAZY_INSTALLS", "GIT_OPTIONAL_LOCKS", "GIT_PAGER", "PAGER", "NO_COLOR",
            "TERMINAL_MAX_FOREGROUND_TIMEOUT", "FLEET_TMP", *NO_SIGN_IN})
        self.assertTrue(seen["env"].get("CLAUDE_FLEET_BRIDGE_KEY") == self.session.fleet_key("main-secret"), "the key of the workers' bridge")
        first, relay, own = seen["handles"]
        self.assertEqual((relay, own), (["pipe"] * 3 + ["socket"], ["pipe"] * 3))
        self.assertLessEqual(set(first), {"pipe", "anon_inode"})

    def test_git_finds_no_sign_in(self):
        """Plain Git with a made-up helper, for every address and for github.com. The second question is the control."""
        result = self.inside(r"""
export GIT_CONFIG_GLOBAL="$FLEET_TMP/settings" GIT_CONFIG_NOSYSTEM=1
printf '#!/bin/sh\necho called >> "$FLEET_TMP/called"\necho username=made-up\necho password=made-up\n' > "$FLEET_TMP/helper"
chmod +x "$FLEET_TMP/helper"
git config --file "$GIT_CONFIG_GLOBAL" credential.helper "$FLEET_TMP/helper"
git config --file "$GIT_CONFIG_GLOBAL" credential.https://github.com.helper "$FLEET_TMP/helper"
ask() { printf 'protocol=https\nhost=github.com\n\n' | "$@" git credential fill 2>/dev/null | grep -c made-up; }
ask env; test -e "$FLEET_TMP/called"; echo "called $?"
ask env -u GIT_CONFIG_COUNT; test -e "$FLEET_TMP/called"; echo "called $?"
chmod 700 "$GH_CONFIG_DIR" 2>/dev/null; echo "folder $?"
touch "$GH_CONFIG_DIR/hosts.yml" 2>/dev/null; echo "file $?"; ls -A "$GH_CONFIG_DIR"
""")
        self.assertEqual((result.returncode, result.stdout.split("\n")),
                         (0, ["0", "called 1", "2", "called 0", "folder 1", "file 1", ""]), result.stderr)

    def test_the_empty_folder_stays_empty_when_run_is_a_mount(self):
        """--remount-ro / closes only the root. A later version could mount something at /run, as this change does."""
        ask = 'echo > /run/x; echo "run $?"; chmod 700 "$GH_CONFIG_DIR"; echo > "$GH_CONFIG_DIR/hosts.yml"; echo "file $?"; ls -A "$GH_CONFIG_DIR"'
        result = self.inside(ask)
        self.assertEqual((result.returncode, result.stdout), (0, "run 1\nfile 1\n"), result.stderr)
        self.replace(self.coder / "fleet_session.py", 'show(run, HERMES, "--bind")', 'args += ["--tmpfs", "/run"]; show(run, HERMES, "--bind")')
        result = self.worker()
        self.assertEqual((result.returncode, result.stdout), (0, "run 0\nfile 1\n"), result.stderr)

    def test_a_session_cannot_read_or_cut_the_log_of_its_caller(self):
        log = self.root / "log"
        log.write_text("canary\n")
        with log.open("a+") as out:
            result = self.inside("""#!/usr/bin/python3 -I
import os
for n in (1, 2):
    handle = os.open(f"/proc/self/fd/{n}", os.O_RDONLY | os.O_NONBLOCK)
    try:
        os.write(1, b"READ " + os.read(handle, 100))
    except BlockingIOError:  # an empty pipe
        pass
    os.close(handle)
    os.close(os.open(f"/proc/self/fd/{n}", os.O_WRONLY | os.O_TRUNC))
for n in range(1000):
    os.write(1 + n % 2, f"{n}\\n".encode())
""", options=dict(stdout=out, stderr=out))
        self.assertEqual(result.returncode, 0)
        self.assertEqual(log.read_text().split(), ["canary", *map(str, range(1000))], "every line, in its order")

    def test_the_end_of_a_session(self):
        for body, code in (("exit 7", 7), ("kill -9 $$", 137), ("exec 0<&- 1>&- 2>&-; sleep 1; exit 3", 3)):
            with self.subTest(body):
                self.assertEqual(self.inside(body).returncode, code)
        result = self.inside("cat; echo problem >&2")
        self.assertEqual((result.stdout, result.stderr), ("the task", "problem\n"), "a reviewer's two outputs stay apart")
        self.task = "x" * 3_000_000
        self.assertEqual(self.inside("wc -c").stdout, "3000000\n")
        self.assertEqual(self.inside("exit 5").returncode, 5, "a task that nobody reads")

    def test_a_detached_program_ends_with_its_session(self):
        talk(self.model)
        began = time.time()
        result = self.inside("setsid bash -c 'exec -a fleet-test-detached sleep 120' & sleep 1; pgrep -f ^fleet-test-detached >&2")
        self.assertEqual(result.returncode, 0, "it ran inside")
        self.assertLess(time.time() - began, 60)
        self.assertNotIn(b"fleet-test-detached", [path.read_bytes().split(b"\0")[0] for path in Path("/proc").glob("[0-9]*/cmdline")
                                                  if path.exists()])

    def test_no_session_outlives_its_time_or_its_launcher(self):
        """The connection to the model ends with the sandbox. opus-worker becomes the launcher, so its number stays."""
        self.build("--apply")
        script(self.venv / "bin/python3", "#!/bin/bash\nexec 3<>/dev/tcp/127.0.0.1/3458\necho up >&3\nsleep 120\n")
        self.model.settimeout(60)
        for seconds, kill, code in ((3, False, 124), (600, True, -9)):
            with self.subTest(kill=kill):
                self.settings(runner="hermes", run_seconds=seconds)
                launcher = subprocess.Popen(["/usr/bin/python3", "-I", str(self.project / "opus-worker"), *ARGS[:-1], str(seconds)],
                                            cwd=self.tree, env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
                self.addCleanup(launcher.wait)
                self.addCleanup(launcher.kill)
                peer, _ = self.model.accept()
                with peer:
                    peer.settimeout(20)
                    self.assertEqual(peer.recv(3), b"up\n")
                    if kill:
                        launcher.kill()
                    self.assertEqual(peer.recv(1), b"")
                self.assertEqual(launcher.wait(20), code)

    def test_the_limits_of_a_session(self):
        """The programs here want little more than they may have. One that is stopped does not end the session."""
        result = self.inside("""
/usr/bin/python3 -c 'print(len(bytes(b"x") * 100_000_000))'; echo "memory $?"
/usr/bin/python3 - <<'EOF'
import subprocess
started = []
try:
    for n in range(40):
        started.append(subprocess.Popen(["/usr/bin/sleep", "20"]))
except BlockingIOError:
    print("processes", 5 < len(started) < 32)
for process in started:
    process.kill()
EOF
exit 6
""", session_memory_mb=64, session_tasks=32)
        self.assertEqual((result.returncode, result.stdout), (6, "memory 137\nprocesses True\n"), result.stderr)

    def test_a_full_tmp_ends_the_session(self):
        """It is memory that no stopped program gives back."""
        result = self.inside("while true; do head -c 10000000 /dev/zero >> /tmp/x; done", session_memory_mb=64)
        self.assertEqual(result.returncode, 137, result.stderr)

    def test_a_scope_of_its_own_that_ends_with_the_session(self):
        self.build("--apply")
        script(self.venv / "bin/python3", "#!/bin/bash\nexec 3<>/dev/tcp/127.0.0.1/3458\necho up >&3\nsleep 60\n")
        self.settings(runner="hermes", session_memory_mb=300, session_tasks=100)
        self.model.settimeout(60)
        launcher = subprocess.Popen(["/usr/bin/python3", "-I", str(self.project / "opus-worker"), *ARGS], cwd=self.tree, env=self.env,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        self.addCleanup(launcher.wait)
        self.addCleanup(launcher.kill)
        self.model.accept()[0].close()
        group = lambda pid: Path("/sys/fs/cgroup" + Path(f"/proc/{pid}/cgroup").read_text().strip().removeprefix("0::"))
        sandbox, = Path(f"/proc/{launcher.pid}/task/{launcher.pid}/children").read_text().split()
        scope = group(sandbox)
        self.assertRegex(str(scope), r"/agents\.slice/fleet-session-[0-9a-f]{16}\.scope$")
        self.assertNotEqual(group(launcher.pid), scope, "the launcher keeps the time, so it is not in there")
        self.assertEqual([(scope / name).read_text().strip() for name in ("memory.max", "memory.swap.max", "pids.max")],
                         [str(300 * 1024 * 1024), "0", "100"])
        launcher.kill()
        until = time.monotonic() + 20
        while scope.exists() and time.monotonic() < until:
            time.sleep(0.05)
        self.assertFalse(scope.exists())

    def test_before_bwrap_starts_the_launcher_must_live(self):
        """`limited` in a real scope with small limits, and `sleep` in place of bwrap, which would end with its parent anyway."""
        env = dict(os.environ, DBUS_SESSION_BUS_ADDRESS=f"unix:path=/run/user/{os.getuid()}/bus")
        name = f"fleet-session-test-{os.getpid()}-"

        def scope(parent, *program):
            return [SYSTEMD_RUN, "--user", "--scope", "--quiet", "--collect", f"--unit={name}{Path(program[0]).name}{parent}", "--property=MemoryMax=64M",
                    "--property=MemorySwapMax=0", "--property=TasksMax=32", "/usr/bin/python3", "-I", str(SCRIPTS / "fleet_session.py"),
                    "limited", "64", "32", parent, *program]

        ran = self.root / "ran"
        for parent, code in ((str(os.getpid()), 0), ("1", 1)):  # an orphan has another parent than it was told
            result = subprocess.run(scope(parent, "/usr/bin/touch", str(ran)), env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual((result.returncode, ran.exists()), (code, not code), result.stderr)
            ran.unlink(missing_ok=True)
        self.assertIn("The launcher of this session has ended", result.stderr)
        launcher = subprocess.Popen([sys.executable, "-c", "import os, subprocess, sys\n"
                                     "subprocess.run([str(os.getpid()) if word == 'PARENT' else word for word in sys.argv[1:]])",
                                     *scope("PARENT", "/usr/bin/sleep", "60")], env=env)
        self.addCleanup(subprocess.run, ["systemctl", "--user", "stop", name + "sleepPARENT.scope"], env=env, capture_output=True)
        self.addCleanup(launcher.wait)
        self.addCleanup(launcher.kill)
        children = Path(f"/proc/{launcher.pid}/task/{launcher.pid}/children")

        def wait(done):
            until = time.monotonic() + 20
            while not done() and time.monotonic() < until:
                time.sleep(0.05)
            self.assertTrue(done())

        def command(pid):
            with contextlib.suppress(OSError):
                return Path(f"/proc/{pid}/cmdline").read_text().split("\0")[0]

        wait(lambda: command(children.read_text().strip() or "none") == "/usr/bin/sleep")
        sleeper = children.read_text().strip()
        launcher.kill()
        wait(lambda: command(sleeper) != "/usr/bin/sleep")

    def test_a_reviewer_sees_less(self):
        """review-patch itself: no checkout, no tools and no box, and the model as its only way out."""
        box, inside = self.home / ".local/share/agent-ops-kit/box", "/run/agent-ops-kit"
        for folder in (box, self.home / "go", self.home / ".local/bin", self.home / ".local/share/fnm"):
            folder.mkdir(parents=True)
        ask = dict(there=[*map(str, (self.root / "code", self.root / "fleet", box)), "/dev/kvm", "/run/docker.sock", "/var"],
                   folders=[str(self.home), "/run", inside], reach=[(int(socket.AF_INET), ("127.0.0.1", 3458))])
        self.build("--apply")
        script(self.venv / "bin/python3", LOOK.replace("ASK", repr(ask)))
        shutil.copy(SCRIPTS / "fleet_review.py", self.project / "review-patch")
        result = subprocess.run(["/usr/bin/python3", "-I", str(self.project / "review-patch")], input='{"diff": "+ x"}', text=True,
                                env=dict(self.env, PLANTED="planted-by-test"), capture_output=True, timeout=300)
        self.assertEqual(result.returncode, 0, result.stderr)
        seen = json.loads(json.loads(result.stdout)["reason"])
        self.assertEqual((seen["there"], seen["planted"], seen["networks"], seen["reach"]), ([], [], ["lo"], ["reached"]))
        self.assertEqual(seen["folders"], {str(self.home): [".hermes"], "/run": ["agent-ops-kit"],
                                           inside: ["bridge", "fleet_session.py", "no-github-sign-in"]})
        self.assertEqual([name for name, value in NO_SIGN_IN.items() if seen["env"].get(name) != value], [])
        self.assertEqual((seen["rights"], seen["host"], "FLEET_TMP" in seen["env"]), (["1", 0], "localhost", False))

    def test_a_worker_gets_the_box_when_it_is_installed(self):
        box, marker = self.home / ".local/share/agent-ops-kit/box", "/run/agent-ops-kit/session-sandbox"
        trio = [str(box), "/dev/kvm", marker]
        self.assertEqual(self.look(there=trio)["there"], [])
        script(box / "run", "the box")
        if not Path("/dev/kvm").exists():  # then there is no session, and not one without it
            result = self.inside("touch ran")
            self.assertIn("/dev/kvm", result.stderr)
            return self.assertFalse((self.tree / "ran").exists())
        seen = self.look(there=trio, writable=[str(box), str(box / "run"), marker], texts=[str(box / "run"), marker])
        self.assertEqual((seen["there"], seen["writable"], seen["texts"]), (trio, [], ["the box", ""]))
        opened = "exec 3<>/dev/kvm && echo opened"  # the same question outside and inside
        self.assertEqual(self.inside(opened).stdout, subprocess.run(["bash", "-c", opened], capture_output=True, text=True).stdout)

    def test_doors_of_the_kernel_that_no_namespace_closes(self):
        """The key store of the caller's login, sockets to virtual machines and to this computer, and ways around the filter."""
        result = self.inside("""#!/usr/bin/python3 -I
import ctypes, mmap, os, socket
libc = ctypes.CDLL(None, use_errno=True)

def call(*args):
    return 0 if libc.syscall(*args) >= 0 else ctypes.get_errno()

def opened(family):
    try:
        socket.socket(family, socket.SOCK_STREAM).close()
        return 0
    except OSError as error:
        return error.errno

add, request, key = {"x86_64": (248, 249, 250), "aarch64": (217, 218, 219)}[os.uname().machine]
seen = dict(add_key=call(add, b"user", b"fleet-test", b"x", 1, -2), request_key=call(request, b"user", b"fleet-test", None, 0),
            keyctl=call(key, 0, -3, 0), io_uring=call(425, 1, None), x32=call(0x40000000 + 39),
            vsock=opened(40), unknown_family=opened(60))
if os.uname().machine == "x86_64":
    code = mmap.mmap(-1, 4096, prot=7)
    code.write(bytes.fromhex("b814000000cd80c3"))  # getpid, called like a 32-bit program
    seen["32-bit"] = -ctypes.CFUNCTYPE(ctypes.c_int)(ctypes.addressof(ctypes.c_char.from_buffer(code)))()
print({name: code for name, code in seen.items() if code != 1})
""")
        self.assertEqual((result.returncode, result.stdout), (0, "{}\n"), result.stderr)

    def test_an_env_file_in_the_program_folder_ends_the_start(self):
        """Hermes reads it like the one in its home, after the start, and the sandbox shows that folder. For a worker and
        for a reviewer."""
        self.build("--apply")
        self.settings(runner="hermes")
        script(self.venv / "bin/python3", """#!/bin/sh\necho '{"accept": true, "reason": "made-up"}'\n""")
        shutil.copy(SCRIPTS / "fleet_review.py", self.project / "review-patch")

        def review():
            return subprocess.run(["/usr/bin/python3", "-I", str(self.project / "review-patch")], input='{"diff": "+ x"}', text=True,
                                  env=self.env, capture_output=True, timeout=300)
        starts = dict(worker=self.worker, reviewer=review)
        for name, start in starts.items():
            with self.subTest(name, file=False):
                result = start()
                self.assertEqual(result.returncode, 0, result.stderr)
        env = self.hermes / "hermes-agent/.env"
        env.write_text("GITHUB_TOKEN=made-up\n")
        for name, start in starts.items():
            with self.subTest(name, file=True):
                result = start()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"in reach: {env}", result.stderr)
                self.assertNotIn("made-up", result.stdout)

    def test_a_hole_in_the_sandbox_ends_the_start(self):
        """The start asks the sandbox of this very session. Each change stands for a mistake in a later version."""
        self.build("--apply")
        self.settings(runner="hermes")
        script(self.venv / "bin/python3", "#!/bin/sh\ntouch ran\n")
        installed = self.coder / "fleet_session.py"
        good = installed.read_text()
        for old, new, says in (('"--unshare-net", ', "", "a port of this computer"),
                               ('"/usr/bin/env", "-i"', '"/usr/bin/env"', "a variable of the caller"),
                               ('"/run/docker.sock"', '"/run/agent-ops-kit/bridge/bridge.sock"', "bridge/bridge.sock"),
                               ('"--unshare-ipc"', '"--no-such-flag"', "--no-such-flag"),
                               ('"/usr/bin/bwrap"', '"/nowhere/bwrap"', "/nowhere/bwrap"),
                               ('"/usr/bin/systemd-run"', '"/nowhere/systemd-run"', "/nowhere/systemd-run"),
                               ("/run/user/{os.getuid()}/bus", "/nowhere/bus", "Failed to"),
                               ('"--property=MemorySwapMax=0", ', "", "The limits of this session are not set"),
                               ("--property=TasksMax={tasks}", "--property=TasksMax=99", "The limits of this session are not set"),
                               ("MemoryMax={memory_mb}M", "MemoryHigh={memory_mb}M", "The limits of this session are not set")):
            with self.subTest(says):
                self.replace(installed, old, new)
                result = self.worker()
                installed.write_text(good)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("No sandbox, so no worker", result.stderr)
                self.assertIn(says, result.stderr)
                self.assertFalse((self.tree / "ran").exists())
        self.assertEqual(self.worker().returncode, 0)
        self.assertTrue((self.tree / "ran").exists())


if __name__ == "__main__":
    unittest.main()
