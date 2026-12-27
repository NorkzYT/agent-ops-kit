"""The locked worker home, the runner switch and the sandbox. No network, no model; Hermes is a small fake."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import fleet_opus

BWRAP = "/usr/bin/bwrap"
PROBE = [BWRAP, "--ro-bind", "/", "/", "--unshare-pid", "--proc", "/proc", "/usr/bin/true"]
ARGS = ("chat --oneshot --query-file - --model opus --reasoning medium --max-turns 150 --run-budget 7200").split()
# Stands in for the Python of the Hermes install: prints what it was given.
HERMES = """#!/usr/bin/python3 -I
import json, os, sys
print(json.dumps(dict(args=sys.argv[1:], env=dict(os.environ), cwd=os.getcwd(), prompt=sys.stdin.read())))
"""
# Stands in for bwrap: notes its arguments and runs what follows "--", or the probe, without a sandbox.
FAKE_BWRAP = """#!/usr/bin/python3 -I
import json, os, sys
args = sys.argv[1:]
rest = args[args.index("--") + 1:] if "--" in args else args[-1:]
if "--" in args:
    open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "bwrap.json"), "w").write(json.dumps(args))
os.execv(rest[0], rest)
"""


def script(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)


def view(args, path):
    """What the sandbox shows at a path: the last mount that covers it wins, as in the kernel."""
    result, words = None, iter(args)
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
        self.env = dict(os.environ, HOME=str(self.home), PYTHONDONTWRITEBYTECODE="1")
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

    def worker(self, args=ARGS, **env):
        return subprocess.run(["/usr/bin/python3", "-I", str(self.project / "opus-worker"), *args], cwd=self.tree,
                              env=dict(self.env, **env), input="the task", capture_output=True, text=True, timeout=300)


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
        script(self.bwrap, FAKE_BWRAP)
        self.replace(self.coder / "fleet_session.py", f'BWRAP = "{BWRAP}"', f'BWRAP = "{self.bwrap}"')

    def refused(self, says, **env):
        result = self.worker(**env)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(says, result.stderr)
        self.assertNotIn("the task", result.stdout)
        self.assertFalse((self.bwrap.parent / "bwrap.json").exists())

    def test_claude_runner_is_unchanged(self):
        expected = ["/usr/bin/timeout", "--kill-after=15", "7200", str(Path.home() / ".local/bin/claude"), "-p",
                    "--model", "opus", "--effort", "medium", "--max-turns", "150", "--output-format", "json",
                    "--permission-mode", "acceptEdits", "--tools", "Read,Edit,Write,Glob,Grep,Bash",
                    "--strict-mcp-config", "--no-session-persistence"]
        self.assertEqual(fleet_opus.command(ARGS, self.tree, self.config), expected)
        self.assertEqual(fleet_opus.command(ARGS, self.tree, dict(self.config, runner="claude")), expected)
        tests = dict(allow=["Bash(go test:*)", "Read(//docs/**)"], note="Use go test.")
        self.assertEqual(fleet_opus.command(ARGS, self.tree, self.config, tests, Path("/private/own.json")), [
            *expected, "--append-system-prompt", "Use go test.", "--allowedTools", "Bash(go test:*),Read(//docs/**)",
            "--setting-sources", "user,project", "--settings", "/private/own.json"])
        with self.assertRaises(ValueError):
            fleet_opus.command(ARGS, self.tree, dict(self.config, runner="other"))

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
        fleet_opus.command(ARGS, self.tree, dict(self.config, guard_sha256=digest), dict(allow=[], note=""))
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
        self.assertEqual(env["CLAUDE_FLEET_BRIDGE_KEY"], self.session.fleet_key("main-secret"))
        self.assertNotIn("leak", env.values())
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
        self.assertNotIn(env["CLAUDE_FLEET_BRIDGE_KEY"], " ".join(args))
        writable = [args[i + 2] for i, word in enumerate(args) if word == "--bind"]
        temp = env["FLEET_TMP"]
        self.assertEqual(Path(temp).parent, self.home / ".cache/fleet-tmp")
        self.assertEqual(writable, [str(cache), temp, str(self.tree), str(self.hermes), str(self.hermes / "refusals.jsonl")])
        self.assertEqual(args[args.index(temp) + 1], temp, "Docker needs the same path on both sides")
        self.assertEqual(args[args.index(str(cache)) - 1], str(self.coder / "caches/go-build"))
        for word in ("--die-with-parent", "--new-session", "--unshare-pid"):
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
            for path in (self.root / "code/other/.env", SCRIPTS.parent / ".env", Path("/tmp/x"), Path("/run/user/1000/bus"),
                         Path("/mnt/share/x")):
                self.assertIn(view(args, path), [("tmpfs", None)], path)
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
            args = self.session.mounts(self.root, dict(root="/kit"), self.venv, self.tree, repo)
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
        self.replace(self.coder / "fleet_session.py", f'BWRAP = "{BWRAP}"', f'BWRAP = "{self.bwrap}"')
        script(self.bwrap, "#!/bin/sh\necho 'setting up uid map: Permission denied' >&2\nexit 1\n")
        self.refused("uid map")
        self.bwrap.unlink()
        self.refused("No sandbox, so no worker")
        shutil.rmtree(self.coder)
        self.refused("make fleet-coder APPLY=1")

    def test_no_start_without_key(self):
        self.settings(runner="hermes")
        (self.hermes / ".env").write_text("CLAUDE_MAX_PROXY_API_KEY=\n")
        self.refused("Missing CLAUDE_MAX_PROXY_API_KEY")

    def test_secret_and_open_folders_are_never_shown(self):
        (self.home / ".ssh").mkdir()
        (self.home / ".config/gh").mkdir(parents=True)
        (self.home / ".cache").mkdir()
        (self.home / ".cache/link").symlink_to(self.home / ".ssh")
        for name in (".ssh", ".config", ".config/gh", ".hermes/profiles", ".local/share/agent-ops-kit", "", ".."):
            folder = (self.home / name).resolve()
            with self.subTest(folder=folder):
                self.settings(dict(allow=[f"Read(/{folder}/**)"], note=""), runner="hermes")
                self.refused("Not allowed in the worker sandbox")
        self.settings(dict(allow=[], note=""), runner="hermes")
        for cache in (".cache", ".ssh", ".cache/../.ssh", ".cache/link"):
            with self.subTest(cache=cache):
                self.settings(runner="hermes", cache_folders=[f"{self.home}/{cache}"])
                self.refused("ValueError")


@unittest.skipUnless(os.getenv("REQUIRE_SANDBOX") or Path(BWRAP).exists() and
                     subprocess.run(PROBE, capture_output=True).returncode == 0,
                     "bwrap is missing or may not create a sandbox on this computer")
class Sandbox(Home):
    """The real bwrap with the real mounts. The program inside is a shell script in place of Hermes."""

    def inside(self, body, tests=None, **config):
        self.build("--apply")
        script(self.venv / "bin/python3", "#!/bin/bash\n" + body)
        self.settings(tests, runner="hermes", **config)
        return self.worker()

    def test_writes_stay_in_the_worktree(self):
        cache = self.home / ".cache/go-build"
        cache.mkdir(parents=True)
        result = self.inside(f"""
(echo bad > {self.root}/x) 2>/dev/null
for target in {self.repo}/x {self.repo}/.git/config {self.tree}/.git /etc/x {self.hermes}/config.yaml \\
    {self.hermes}/fleet_guard.py {self.hermes}/rules.json {self.hermes}/hermes-agent/x; do
  if (echo bad >> $target) 2>/dev/null; then echo "WROTE $target"; fi
done
rm -f {self.hermes}/rules.json 2>/dev/null; test -s {self.hermes}/rules.json || echo "REMOVED rules"
echo good > {self.tree}/new.txt && echo state > {self.hermes}/state.db && echo hit > {cache}/entry
echo config > $FLEET_TMP/mounted.yml
git status --short
""", cache_folders=[str(cache)])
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


if __name__ == "__main__":
    unittest.main()
