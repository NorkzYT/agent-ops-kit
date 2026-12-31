"""Agent runs and test commands get no GitHub sign-in by accident. All homes, helpers and tokens here are made up."""
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import fleet_candidate
import fleet_company
import fleet_handoff
import fleet_mission
import fleet_supervisor
import git_sign_in
import kit_eval

GH = shutil.which("gh")  # the search and the run use this one, wherever it is
NO_BUS = "unix:path=/dev/null"
TOKENS = ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN")
# Stands in for an agent or a test command: keeps the environment that it really received.
DUMP = """#!/usr/bin/python3 -I
import json, os, sys
with open({seen!r}, "a") as out:
    out.write(json.dumps(dict(os.environ)) + "\\n")
print({says!r})
"""


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Fixture(unittest.TestCase):
    """A made-up home outside every repository, with a sign-in for git and one for gh. The real one is never in reach:
    not its files, not the settings of the system and not the keyring."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home, self.bin, self.seen = self.root / "home", self.root / "bin", self.root / "seen.jsonl"
        self.called = self.root / "called"
        (self.home / ".config/gh").mkdir(parents=True)
        self.helper = self.script("helper", f"#!/bin/sh\necho helper >> {self.called}\n"
                                            "[ \"$1\" = get ] && printf 'username=made-up\\npassword=made-up\\n'\nexit 0\n")
        self.ask = self.script("ask", f"#!/bin/sh\necho ask >> {self.called}\necho made-up\n")
        self.gitconfig(f'[credential]\n helper = {self.helper}\n[credential "https://github.com"]\n helper = {self.helper}\n')
        (self.home / ".config/gh/config.yml").write_text('version: "1"\n')
        (self.home / ".config/gh/hosts.yml").write_text(
            "github.com:\n    user: made-up\n    oauth_token: made-up-token\n    git_protocol: https\n"
            "    users:\n        made-up:\n            oauth_token: made-up-token\n")
        self.plain = dict(PATH=f"{self.bin}:/usr/bin:/bin", HOME=str(self.home), GIT_CONFIG_NOSYSTEM="1",
                          GIT_CEILING_DIRECTORIES=str(self.root.parent), XDG_RUNTIME_DIR=str(self.root),
                          DBUS_SESSION_BUS_ADDRESS="unix:path=/nowhere/made-up-bus")  # not the block's, or a test shows nothing
        item = patch.dict(os.environ, dict(self.plain, GIT_ASKPASS=str(self.ask), SSH_ASKPASS=str(self.ask),
                                           **dict.fromkeys(TOKENS, "made-up-token")), clear=True)
        item.start()
        self.addCleanup(item.stop)

    def gitconfig(self, text):
        (self.home / ".gitconfig").write_text(text)

    def script(self, name, text):
        path = self.bin / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
        path.chmod(0o700)
        return path

    def fill(self, env):
        """What `git credential fill` ends with, and which fake programs it asked."""
        self.called.unlink(missing_ok=True)
        result = subprocess.run(["git", "credential", "fill"], input="protocol=https\nhost=github.com\n\n", text=True, env=env,
                                cwd=self.root, capture_output=True, timeout=30)
        asked = self.called.read_text().split() if self.called.exists() else []
        return "password=made-up" in result.stdout, asked


class Block(Fixture):
    def test_git_asks_no_helper(self):
        self.assertEqual(self.fill(self.plain), (True, ["helper"]), "without the block the helper answers")
        self.assertEqual(self.fill(git_sign_in.without_sign_in(self.plain)), (False, []))

    def test_each_of_the_three_entries_is_there_and_empty(self):
        env = git_sign_in.without_sign_in({})
        self.assertEqual([(env[f"GIT_CONFIG_KEY_{n}"], env[f"GIT_CONFIG_VALUE_{n}"]) for n in range(int(env["GIT_CONFIG_COUNT"]))],
                         [("credential.helper", ""), ("credential.https://github.com.helper", ""),
                          ("credential.https://gist.github.com.helper", "")])
        self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")

    def test_nothing_else_changes(self):
        before = dict(os.environ, OTHER="stays", GIT_PAGER="cat")
        after = git_sign_in.without_sign_in(before)
        changed = {name for name in {**before, **after} if before.get(name) != after.get(name)}
        self.assertEqual(changed, {*TOKENS, "SSH_ASKPASS", "GIT_ASKPASS", "GIT_TERMINAL_PROMPT", "GH_CONFIG_DIR", "GIT_CONFIG_COUNT",
                                   "DBUS_SESSION_BUS_ADDRESS", *(f"GIT_CONFIG_{part}_{n}" for part in ("KEY", "VALUE") for n in range(3))})

    def test_entries_that_are_there_stay_and_the_block_still_wins(self):
        env = dict(self.plain, GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0="user.name", GIT_CONFIG_VALUE_0="Somebody",
                   GIT_CONFIG_KEY_1="credential.https://github.com.helper", GIT_CONFIG_VALUE_1=str(self.helper))
        self.gitconfig("")
        self.assertEqual(self.fill(env), (True, ["helper"]))
        blocked = git_sign_in.without_sign_in(env)
        self.assertEqual(self.fill(blocked), (False, []))
        self.assertLessEqual({key: env[key] for key in env if key.startswith("GIT_CONFIG_") and key != "GIT_CONFIG_COUNT"}.items(),
                             blocked.items())
        name = subprocess.run(["git", "config", "user.name"], env=blocked, cwd=self.root, capture_output=True, text=True).stdout
        self.assertEqual(name, "Somebody\n")

    def test_settings_of_git_minus_c_stay_and_the_block_still_wins(self):
        """`git -c` hands its settings on in another variable, which Git reads last."""
        self.gitconfig("")
        env = dict(self.plain, GIT_CONFIG_PARAMETERS=f"'user.name'='Somebody' 'credential.https://github.com.helper'='{self.helper}'")
        self.assertEqual(self.fill(env), (True, ["helper"]))
        blocked = git_sign_in.without_sign_in(env)
        self.assertEqual(self.fill(blocked), (False, []))
        name = subprocess.run(["git", "config", "user.name"], env=blocked, cwd=self.root, capture_output=True, text=True).stdout
        self.assertEqual(name, "Somebody\n")

    def test_no_window_asks_for_a_password(self):
        self.gitconfig(f"[core]\n askPass = {self.ask}\n")
        for extra in ({}, dict(GIT_ASKPASS=str(self.ask)), dict(SSH_ASKPASS=str(self.ask))):
            with self.subTest(extra=extra):
                env = dict(self.plain, GIT_TERMINAL_PROMPT="0", **extra)
                self.assertEqual(self.fill(env), (True, ["ask", "ask"]))
                self.assertEqual(self.fill(git_sign_in.without_sign_in(env)), (False, []))

    def test_a_count_that_is_no_number_ends_the_start(self):
        for count in ("x", "-1", "1 "):
            with self.subTest(count=count), self.assertRaisesRegex(ValueError, "GIT_CONFIG_COUNT"):
                git_sign_in.without_sign_in(dict(GIT_CONFIG_COUNT=count))
        self.assertEqual(git_sign_in.without_sign_in(dict(GIT_CONFIG_COUNT=""))["GIT_CONFIG_COUNT"], "3")

    @unittest.skipUnless(GH or os.getenv("CI"), "gh is not installed")  # in CI it fails without gh
    def test_gh_finds_no_sign_in(self):
        self.assertTrue(GH, "gh is not installed")

        def token(env):
            result = subprocess.run([GH, "auth", "token"], env=env, cwd=self.root, capture_output=True, text=True, timeout=30)
            return result.stdout + result.stderr

        def nothing(env):
            said = token(env)
            self.assertIn("no oauth token", said)  # and not an error about its folder, which would prove nothing
            for made_up in ("made-up-token", "from-variable"):
                self.assertNotIn(made_up, said)
        self.assertEqual(token(self.plain), "made-up-token\n", "without the block gh has one")
        for name in ("GH_TOKEN", "GITHUB_TOKEN"):
            other = {**self.plain, "GH_CONFIG_DIR": str(self.root / "none"), name: "from-variable"}
            self.assertEqual(token(other), "from-variable\n")
            nothing(git_sign_in.without_sign_in(other))
        nothing(git_sign_in.without_sign_in(self.plain))

    def test_gh_does_not_reach_the_keyring(self):
        """With an empty folder gh still asks the keyring of the desktop, over this address."""
        env = git_sign_in.without_sign_in(dict(DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/1000/bus"))
        self.assertEqual(env["DBUS_SESSION_BUS_ADDRESS"], NO_BUS)
        self.assertEqual(git_sign_in.without_sign_in({})["DBUS_SESSION_BUS_ADDRESS"], NO_BUS, "or gh looks for the bus itself")

    def test_the_folder_of_gh_stays_empty(self):
        folder = Path(git_sign_in.without_sign_in({})["GH_CONFIG_DIR"])
        self.assertEqual((folder.is_relative_to(self.home), list(folder.iterdir()), folder.stat().st_mode & 0o777), (True, [], 0o500))
        if os.getuid():
            with self.assertRaises(PermissionError):
                (folder / "hosts.yml").write_text("x")
        folder.chmod(0o700)
        (folder / "hosts.yml").write_text("x")
        with self.assertRaisesRegex(ValueError, "must be empty"):
            git_sign_in.without_sign_in({})
        (folder / "hosts.yml").unlink()
        folder.rmdir()
        folder.symlink_to(self.home / ".config/gh")
        with self.assertRaisesRegex(ValueError, "must be empty"):
            git_sign_in.without_sign_in({})

    def test_a_folder_that_is_right_is_not_touched(self):
        """A service can have a home that it may not write to."""
        folder = git_sign_in.empty_folder()
        with patch.object(Path, "chmod", side_effect=PermissionError), patch.object(Path, "mkdir", side_effect=PermissionError):
            self.assertEqual(git_sign_in.empty_folder(), folder)
        folder.chmod(0o755)
        self.assertEqual(git_sign_in.empty_folder().stat().st_mode & 0o777, 0o500)

    def test_the_caller_and_the_owners_files_stay_as_they_are(self):
        files = {path: path.read_bytes() for path in self.home.rglob("*") if path.is_file()}
        before, env = dict(os.environ), dict(self.plain)
        git_sign_in.without_sign_in(env)
        git_sign_in.without_sign_in()
        self.assertEqual((dict(os.environ), env), (before, self.plain))
        self.assertEqual({path: path.read_bytes() for path in self.home.rglob("*") if path.is_file()}, files)


class Starts(Fixture):
    """One test per place that starts an agent or a test command. A worker's and a reviewer's own session are in
    test_fleet_session.py. Each starts a real process and looks at what that one received."""

    def dump(self, name, says="Answer"):
        return self.script(name, DUMP.format(seen=str(self.seen), says=says))

    def blocked(self, count=1):
        """Every started process had the block, and Git with exactly its environment asks no helper."""
        rows = [json.loads(line) for line in self.seen.read_text().splitlines()]
        self.assertEqual(len(rows), count)
        for env in rows:
            self.assertFalse(set(TOKENS) & set(env))
            self.assertEqual(list(Path(env["GH_CONFIG_DIR"]).iterdir()), [])
            self.assertEqual((env["GIT_TERMINAL_PROMPT"], env["DBUS_SESSION_BUS_ADDRESS"]), ("0", NO_BUS))
            # Some have a home of their own. Give Git the one with the helper, so that only the block can stop it.
            self.assertEqual(self.fill(dict(env, HOME=str(self.home), PATH=self.plain["PATH"])), (False, []))
        self.assertEqual(self.fill(self.plain), (True, ["helper"]))

    def test_specialist_or_planner(self):
        self.dump("hermes")
        self.assertEqual(fleet_mission.ask("alpha", "Question"), "Answer")
        self.blocked()

    def test_company_role(self):
        self.dump("hermes")
        self.assertEqual(fleet_company.ask(self.root, "cto", "Question"), "Answer")
        self.blocked()

    def test_coding_worker(self):
        task = dict(state="running", attempt="a", model="opus", effort="medium", worktree=str(self.root), base="x", created=0,
                    objective="Fix", acceptance="Test")
        (self.root / "state.json").write_text(json.dumps(dict(paused=False, tasks=dict(one=task))))
        (self.root / "config.json").write_text(json.dumps(dict(supervise=True, agent="hermes", limit=1, hermes=str(self.dump("worker")))))
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)
        with patch.object(fleet_supervisor, "verify"):
            self.assertEqual(fleet_supervisor.worker(self.root, "one", "a"), 0)
        self.blocked()

    def test_review_adapter(self):
        shutil.copy(self.dump("review", '{"accept": true, "reason": "covered"}'), self.root / "review-patch")
        with patch.object(fleet_handoff, "assignment", return_value=(b"{}", "digest")):
            fleet_handoff.review(self.root, "one", {}, b"")
        self.blocked()

    def test_operator_checks(self):
        shutil.copy(self.dump("check"), self.root / "check-patch")
        self.assertIsNone(fleet_handoff.check_patch(self.root, self.root, ["one"]))
        self.blocked()

    def test_every_staging_step(self):
        runner = self.script("staging-runner", DUMP.format(seen=str(self.seen), says="") + "sys.exit(sys.argv[1] == 'verify')\n")
        with patch.object(fleet_candidate, "check", return_value=(self.root, runner, b"")), \
                self.assertRaises(subprocess.CalledProcessError):
            fleet_candidate.run(self.root, "0" * 40, apply=True)
        self.blocked(4)

    def test_book_learning_as_make_starts_it(self):
        """With the options that the Makefile gives Python, and with -I, which hides the folder of the script."""
        options = re.search(r'python3 (.*)scripts/knowledge-learn\.py "\$\$\{args\[@\]\}"', (SCRIPTS.parent / "Makefile").read_text())
        agent, book = self.root / "agent", self.root / "hermes/profiles/alpha/knowledge/book.md"
        for path, text in ((agent / "agent/__init__.py", ""), (book, "# One\n"),
                           (agent / "agent/learn_prompt.py", "def build_learn_prompt(request):\n    return '[/learn] ' + request\n")):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        self.dump("hermes")
        env = dict(os.environ, HERMES_HOME=str(self.root / "hermes"), HERMES_AGENT_DIR=str(agent), HERMES_PYTHON=sys.executable)
        for count, flags in enumerate((options[1].split(), ["-I"]), 1):
            with self.subTest(flags=flags):
                result = subprocess.run([sys.executable, *flags, "scripts/knowledge-learn.py", "alpha"], cwd=SCRIPTS.parent, env=env,
                                        capture_output=True, text=True, timeout=60)
                self.assertTrue(self.seen.exists(), result.stdout + result.stderr)
                self.blocked(count)

    def test_code_map(self):
        """With the options that the Makefile gives Python, which hide the folder of the script."""
        self.dump("hermes")
        self.script("node", "#!/bin/sh\n")
        project = self.root / "project"
        project.mkdir()
        (self.home / ".hermes/skills").mkdir(parents=True)
        (self.home / ".local/share/agent-ops-kit/optional/understand-2.10.6").mkdir(parents=True)
        for action in ("understand-install", "understand-update"):
            subprocess.run([sys.executable, "-IB", str(SCRIPTS / "optional-tools.py"), action], check=True, capture_output=True,
                           env=dict(os.environ, PROJECT=str(project), APPLY="1"), timeout=60)
        self.blocked()

    def test_model_behind_the_bridge(self):
        os.environ["CLAUDE_BIN"] = str(self.dump("claude", '{"type": "result", "is_error": false}'))
        bridge = load("hermes_bridge", SCRIPTS / "claude-max-proxy/hermes_bridge.py")
        turn = bridge.Turn(dict(model="opus"), "", "hi", [])
        self.addCleanup(turn.abort)
        self.assertEqual(turn.out.get(timeout=30)[0], "done")
        self.blocked()

    def test_a_bridge_with_a_fault_ends_at_its_start(self):
        """And not in each answer, while the service looks healthy."""
        (git_sign_in.empty_folder().parent / "no-github-sign-in").chmod(0o700)
        (self.home / ".local/share/agent-ops-kit/no-github-sign-in/hosts.yml").write_text("x")
        with socket.create_server(("127.0.0.1", 0)) as free:
            port = free.getsockname()[1]
        result = subprocess.run([sys.executable, str(SCRIPTS / "claude-max-proxy/hermes_bridge.py")], capture_output=True, text=True,
                                env=dict(os.environ, CLAUDE_HERMES_BRIDGE_PORT=str(port)), timeout=20)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must be empty", result.stderr)

    def test_comparison_run_and_its_check_command(self):
        kit = io.BytesIO()
        tarfile.open(fileobj=kit, mode="w").close()
        case = dict(target="role", input={}, seconds=30, checks=[])
        target = dict(command=[str(self.dump("target", '{"answer": "yes"}'))], model="none")
        self.assertIs(kit_eval.attempt(case, kit.getvalue(), target)["passed"], True)
        self.blocked()
        self.seen.unlink()
        self.assertTrue(kit_eval.exits_zero(dict(root=self.root), dict(run=target["command"])))
        env = json.loads(self.seen.read_text())  # its empty folder for gh is in the sandbox
        self.assertEqual(env["GH_CONFIG_DIR"], str(kit_eval.fleet_session.NO_SIGN_IN))
        self.assertEqual(self.fill(dict(env, HOME=str(self.home), PATH=self.plain["PATH"])), (False, []))

    def test_the_publisher_keeps_its_own_sign_in(self):
        """It is approved to push. Only it gets the sign-in, after the agents and tests of its batch have ended."""
        batch = dict(revision="sha", tasks={}, reviews={})
        (self.root / "publish.py").write_text(DUMP.format(seen=str(self.seen), says="") +
                                              "open('published.json', 'w').write('{\"revision\": \"sha\"}')\n")
        for name, value in (("state", dict(tasks={})), ("handoff", {}), ("handoff-pending", {})):
            (self.root / (name + ".json")).write_text(json.dumps(value))
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)
        with patch.object(fleet_handoff, "active"), patch.object(fleet_handoff.fleet.roadmap, "baseline", return_value="sha"):
            fleet_handoff.finish(self.root, {}, batch)
        env = json.loads(self.seen.read_text())
        self.assertEqual((env["GH_TOKEN"], "GH_CONFIG_DIR" in env), ("made-up-token", False))
        self.assertEqual(self.fill(env), (True, ["helper"]))


if __name__ == "__main__":
    unittest.main()
