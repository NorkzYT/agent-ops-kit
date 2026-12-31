"""Agent runs and test commands get no GitHub sign-in by accident. All homes, helpers and tokens here are made up."""
import base64
import contextlib
import http.server
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import subprocess
import sys
import tarfile
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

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

    def fill(self, env, more=""):
        """What `git credential fill` ends with, and which fake programs it asked."""
        self.called.unlink(missing_ok=True)
        result = subprocess.run(["git", "credential", "fill"], input=f"protocol=https\nhost=github.com\n{more}\n", text=True, env=env,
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
        before = dict(os.environ, SSH_AUTH_SOCK="/made-up", OTHER="stays", GIT_PAGER="cat")
        after = git_sign_in.without_sign_in(before)
        changed = {name for name in {**before, **after} if before.get(name) != after.get(name)}
        self.assertEqual(changed, {*TOKENS, "SSH_ASKPASS", "GIT_ASKPASS", "GIT_TERMINAL_PROMPT", "GH_CONFIG_DIR", "GIT_CONFIG_COUNT",
                                   "DBUS_SESSION_BUS_ADDRESS", "SSH_AUTH_SOCK", "GIT_SSH_COMMAND", *(f"GIT_CONFIG_{part}_{n}" for part in ("KEY", "VALUE") for n in range(3))})

    def test_entries_that_are_there_stay_and_the_block_still_wins(self):
        env = dict(self.plain, GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0="user.name", GIT_CONFIG_VALUE_0="Somebody",
                   GIT_CONFIG_KEY_1="credential.https://github.com.helper", GIT_CONFIG_VALUE_1=str(self.helper))
        self.gitconfig("")
        self.assertEqual(self.fill(env), (True, ["helper"]))
        blocked = git_sign_in.without_sign_in(env)
        self.assertEqual(self.fill(blocked), (False, []))
        # Names only, here and in the other comparisons of environments: a failed test must not print one.
        self.assertEqual([key for key in env if key.startswith("GIT_CONFIG_") and key != "GIT_CONFIG_COUNT" and blocked.get(key) != env[key]], [])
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
        self.assertEqual(blocked["GIT_CONFIG_PARAMETERS"], env["GIT_CONFIG_PARAMETERS"] + " 'credential.helper='"
                         " 'credential.https://github.com.helper=' 'credential.https://gist.github.com.helper='")

    def test_a_helper_under_a_narrower_key_does_not_answer(self):
        """A key with a path, with a user name or in other letters: in the settings of the home, numbered, and from a `git -c`
        around the run."""
        keys = {"credential.https://github.com/made-up.helper": "path=made-up/a.git\n",
                "credential.https://made-up@github.com.helper": "username=made-up\n",
                "credential.https://made-up@github.com/made-up.helper": "username=made-up\npath=made-up/a.git\n",
                "Credential.https://GitHub.com.HELPER": ""}
        for key, more in keys.items():
            section, address, name = key.split(".", 1)[0], key.split(".", 1)[1].rsplit(".", 1)[0], key.rsplit(".", 1)[1]
            places = {"home": (f'[{section} "{address}"]\n {name} = {self.helper}\n', {}),
                      "numbered": ("", dict(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0=key, GIT_CONFIG_VALUE_0=str(self.helper))),
                      "git -c around it": ("", dict(GIT_CONFIG_PARAMETERS=f"'{key}'='{self.helper}'")),
                      "git -c of an old git": ("", dict(GIT_CONFIG_PARAMETERS=f"'{key}={self.helper}'"))}
            for place, (text, extra) in places.items():
                with self.subTest(key, place=place):
                    self.gitconfig(text)
                    env = dict(self.plain, **extra)
                    self.assertEqual(self.fill(env, more), (True, ["helper"]), "without the block the helper answers")
                    self.assertEqual(self.fill(git_sign_in.without_sign_in(env), more), (False, []))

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

    def test_git_over_ssh_starts_no_program(self):
        """Not the one of the repository, not one from around the run and not one that the run names itself with -c."""
        marker, address = self.script("marker", f"#!/bin/sh\necho marker >> {self.called}\nexit 1\n"), "ssh://git@made-up.invalid/a.git"
        shutil.copy(marker, self.bin / "ssh")  # what Git takes when nothing is set. No test here reaches the real one
        repo = self.root / "repo"
        subprocess.run(["git", "init", "-q", str(repo)], env=self.plain, check=True)

        def started(env, *options):
            self.called.unlink(missing_ok=True)
            result = subprocess.run(["git", *options, "ls-remote", address], env=env, cwd=repo, capture_output=True, text=True, timeout=30)
            self.assertNotEqual(result.returncode, 0)
            return self.called.exists()

        setting = f"core.sshCommand={marker}"
        routes = {"nothing set": {}, "GIT_SSH": dict(GIT_SSH=str(marker)), "GIT_SSH_COMMAND": dict(GIT_SSH_COMMAND=str(marker)),
                  "git -c around it": dict(GIT_CONFIG_PARAMETERS=f"'core.sshcommand'='{marker}'"),
                  "numbered": dict(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="core.sshCommand", GIT_CONFIG_VALUE_0=str(marker))}
        for saved in (False, True):
            if saved:
                (self.bin / "ssh").write_text("#!/bin/sh\nexit 1\n")  # from here on only the setting leads to the marker
                subprocess.run(["git", "config", *setting.split("=")], env=self.plain, cwd=repo, check=True)
                routes = {"repository": {}}
            for name, extra in routes.items():
                for variant in ({}, dict(GIT_SSH_VARIANT="ssh"), dict(GIT_SSH_VARIANT="simple")):
                    with self.subTest(name, **variant):
                        env = {**self.plain, **extra, **variant}
                        self.assertTrue(started(env), "without the block the marker runs")
                        self.assertFalse(started(git_sign_in.without_sign_in(env)))
        subprocess.run(["git", "config", "--unset", "core.sshCommand"], env=self.plain, cwd=repo, check=True)
        self.assertTrue(started(self.plain, "-c", setting))
        self.assertFalse(started(git_sign_in.without_sign_in(self.plain), "-c", setting))

    def test_no_ssh_agent(self):
        """The real agent with a made-up key."""
        key, address = self.root / "key", str(self.root / "agent")
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "made-up", "-f", str(key)], env=self.plain, check=True)
        agent = subprocess.Popen(["ssh-agent", "-D", "-a", address], env=self.plain, stdout=subprocess.PIPE, text=True)
        self.addCleanup(agent.communicate)
        self.addCleanup(agent.terminate)
        agent.stdout.readline()  # it listens now
        env = dict(self.plain, SSH_AUTH_SOCK=address)
        subprocess.run(["ssh-add", "-q", str(key)], env=env, check=True, capture_output=True)

        def keys(env):
            return "made-up" in subprocess.run(["ssh-add", "-l"], env=env, capture_output=True, text=True).stdout
        self.assertTrue(keys(env))
        self.assertFalse(keys(git_sign_in.without_sign_in(env)))

    def test_what_a_server_gets_over_https(self):
        """Each way on which Git finds a sign-in, against a server on this computer. The last three are open, as the docs say."""
        got = []

        class Server(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                got.append(self.headers.get("Authorization"))
                self.send_response(404 if got[-1] else 401)
                self.send_header("WWW-Authenticate", 'Basic realm="made-up"')
                self.send_header("Content-Length", "0")
                self.end_headers()
        cert, key = self.root / "cert.pem", self.root / "key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=localhost",
                        "-keyout", str(key), "-out", str(cert)], env=self.plain, check=True, capture_output=True)
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        host, repo = f"127.0.0.1:{server.server_port}", self.root / "repo"
        basic = "Basic " + base64.b64encode(b"made-up:made-up").decode()
        subprocess.run(["git", "init", "-q", str(repo)], env=self.plain, check=True)
        system, saved = self.root / "system", (repo / ".git/config").read_text()
        helper, one = f"[credential]\n helper = {self.helper}\n", f'[credential "https://{host}"]\n helper = {self.helper}\n'
        rows = {"system helper": (system, helper, True), "global helper": (self.home / ".gitconfig", helper, True),
                "helper of one address": (self.home / ".gitconfig", one, True),
                "repository helper": (repo / ".git/config", saved + helper, True),
                "core.askPass": (self.home / ".gitconfig", f"[core]\n askPass = {self.ask}\n", True),
                "GIT_ASKPASS": (None, dict(GIT_ASKPASS=str(self.ask)), True), "SSH_ASKPASS": (None, dict(SSH_ASKPASS=str(self.ask)), True),
                "netrc": (self.home / ".netrc", "machine 127.0.0.1 login made-up password made-up\n", False),
                "extra header": (self.home / ".gitconfig", f"[http]\n extraHeader = Authorization: {basic}\n", False),
                "token in the address": (None, {}, False)}
        for name, (path, text, closed) in rows.items():
            with self.subTest(name):
                for old in (system, self.home / ".gitconfig", self.home / ".netrc"):
                    old.write_text("")
                (repo / ".git/config").write_text(saved)
                if path:
                    path.write_text(text)
                env = dict(self.plain, GIT_CONFIG_SYSTEM=str(system), GIT_SSL_NO_VERIFY="1", GIT_TERMINAL_PROMPT="0", **({} if path else text))
                del env["GIT_CONFIG_NOSYSTEM"]
                address = f"https://{'made-up:made-up@' if name == 'token in the address' else ''}{host}/a.git"
                for run, expected in ((env, True), (git_sign_in.without_sign_in(env), not closed)):
                    got.clear()
                    subprocess.run(["git", "ls-remote", address], env=run, cwd=repo, capture_output=True, timeout=30)
                    self.assertTrue(got, "Git asked the server")
                    self.assertEqual(basic in got, expected)

    @unittest.skipUnless(GH or os.getenv("CI"), "gh is not installed")  # in CI it fails without gh
    def test_gh_finds_no_sign_in(self):
        self.assertTrue(GH, "gh is not installed")

        def token(env, *where):
            result = subprocess.run([GH, "auth", "token", *where], env=env, cwd=self.root, capture_output=True, text=True, timeout=30)
            return result.stdout + result.stderr

        def nothing(env, *where):
            said = token(env, *where)  # never in a failure text, because it is a token when the block has a fault
            self.assertTrue("no oauth token" in said, "gh did not say that it has no token")  # and not an error about its folder
            for made_up in ("made-up-token", "from-variable"):
                self.assertFalse(made_up in said, "gh found a token")
        self.assertEqual(token(self.plain), "made-up-token\n", "without the block gh has one")
        for name in TOKENS:
            where = ("--hostname", "made-up.example.com") if "ENTERPRISE" in name else ()
            other = {**self.plain, "GH_CONFIG_DIR": str(self.root / "none"), name: "from-variable"}
            self.assertEqual(token(other, *where), "from-variable\n")
            nothing(git_sign_in.without_sign_in(other), *where)
        nothing(git_sign_in.without_sign_in(self.plain))

    @unittest.skipUnless(GH or os.getenv("CI"), "gh is not installed")
    def test_gh_does_not_reach_the_keyring(self):
        """With an empty folder gh still asks the keyring of the desktop, over this address. The bus here only notes a call."""
        bus, calls = socket.socket(socket.AF_UNIX), []
        self.addCleanup(bus.close)
        bus.bind(str(self.root / "bus"))  # also the place where gh looks without an address
        bus.listen()

        def serve():
            while True:
                try:
                    client = bus.accept()[0]
                except OSError:  # the test has ended
                    return
                calls.append(1)
                client.close()
        threading.Thread(target=serve, daemon=True).start()
        env = dict(self.plain, GH_CONFIG_DIR=str(self.root / "none"), DBUS_SESSION_BUS_ADDRESS=f"unix:path={self.root}/bus")
        for run, expected in ((env, True), (git_sign_in.without_sign_in(env), False)):
            calls.clear()
            subprocess.run([GH, "auth", "token"], env=run, cwd=self.root, capture_output=True, timeout=30)
            self.assertEqual(bool(calls), expected)
        env = git_sign_in.without_sign_in(dict(DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/1000/bus"))
        self.assertEqual(env["DBUS_SESSION_BUS_ADDRESS"], NO_BUS)
        self.assertEqual(git_sign_in.without_sign_in({})["DBUS_SESSION_BUS_ADDRESS"], NO_BUS, "or gh looks for the bus itself")

    def test_a_real_user_manager_is_not_found(self):
        """Also not by its private socket, which systemctl could take without the address of the bus."""
        run = Path(f"/run/user/{os.getuid()}")
        if not (shutil.which("systemctl") and (run / "systemd/private").is_socket()):
            self.skipTest("no user manager of systemd here")
        plain = dict(self.plain, XDG_RUNTIME_DIR=str(run), DBUS_SESSION_BUS_ADDRESS=f"unix:path={run}/bus")

        def version(env):  # this only reads
            return subprocess.run(["systemctl", "--user", "show", "-p", "Version"], env=env, capture_output=True, text=True, timeout=30)
        if version(plain).returncode:
            self.skipTest("the user manager of systemd does not answer here")
        result = version(git_sign_in.without_sign_in(plain))
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("Failed to connect", result.stderr)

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
        for now, then in ((dict(os.environ), before), (env, self.plain)):
            self.assertEqual(sorted(name for name in {**now, **then} if now.get(name) != then.get(name)), [])
        self.assertEqual({path: path.read_bytes() for path in self.home.rglob("*") if path.is_file()}, files)


class EnvFiles(Fixture):
    def test_the_command_of_the_docs_names_each_file_and_no_value(self):
        """As the docs give it: out of a commit, through standard input, with nothing of the checkout."""
        text = (SCRIPTS.parent / "docs/orca-fleet.md").read_text()
        command = re.search(r'GIT_NO_REPLACE_OBJECTS=1 git show "\$commit:scripts/git_sign_in\.py" \| (python3 .*)', text)[1].split()
        self.assertIn("Only the line `No .env file of Hermes sets a variable of the block` counts as clean", text)
        hermes = self.home / ".hermes"
        bad = [hermes / name for name in (".env", ".op.env", "hermes-agent/.env", "profiles/alpha/.env", "profiles/beta/.op.env")]
        for path in (*bad, hermes / "profiles/gamma/.env"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("A=made-up-value\n")

        def run():
            result = subprocess.run([sys.executable, *command[1:]], input=(SCRIPTS / "git_sign_in.py").read_text(), text=True,
                                    cwd=self.root, capture_output=True, timeout=30)
            self.assertNotIn("made-up-value", result.stdout + result.stderr)
            return result.returncode, result.stdout.splitlines()
        self.assertEqual(run(), (0, ["No .env file of Hermes sets a variable of the block"]))
        for path in bad:
            path.write_text("GITHUB_TOKEN=made-up-value\nGH_CONFIG_DIR=made-up-value\n")
        code, lines = run()
        self.assertEqual((code, len(lines)), (1, len(bad)), lines)
        for path in bad:
            self.assertEqual([f"{path} sets GH_CONFIG_DIR, GITHUB_TOKEN" in line for line in lines].count(True), 1, path)
        self.assertFalse((self.home / ".local").exists(), "it only looks")

    def look(self, **env):
        result = subprocess.run([sys.executable, "-I", str(SCRIPTS / "git_sign_in.py"), "--env-files"], text=True, cwd=self.root,
                                env=dict(os.environ, **env), capture_output=True, timeout=30)
        self.assertNotIn("made-up-value", result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        return result.returncode, result.stdout.splitlines()

    def test_the_command_and_a_start_look_at_the_same_files(self):
        """Also at the one beside a Hermes that is installed in another place."""
        hermes, other = self.home / ".hermes", self.root / "other-agent"
        alpha = hermes / "profiles/alpha"
        alpha.mkdir(parents=True)
        (hermes / "profiles/a-file").write_text("")
        other.mkdir()
        with patch.dict(os.environ, HERMES_AGENT_DIR=str(other)):
            self.assertEqual(self.look(), (0, ["No .env file of Hermes sets a variable of the block"]))
            for home in (hermes, alpha):
                for path in (home / ".env", home / ".op.env", hermes / "hermes-agent/.env", other / ".env"):
                    with self.subTest(path=path):
                        path.parent.mkdir(exist_ok=True)
                        path.write_text("GITHUB_TOKEN=made-up-value\n")
                        with self.assertRaisesRegex(ValueError, f"{re.escape(str(path))} sets GITHUB_TOKEN"):
                            git_sign_in.env_files_keep_block(home)
                        self.assertEqual(self.look(), (1, [f"No start without the GitHub sign-in, because {path} sets GITHUB_TOKEN. "
                                                           "Remove that there"]))
                        path.unlink()
                        git_sign_in.env_files_keep_block(home)

    def test_nothing_to_look_at_is_a_fault_and_not_a_clean_result(self):
        """A home folder that is not there, or one without Hermes: for the command and for a start."""
        hermes = self.home / ".hermes"
        for home in (self.home, self.root / "no-home"):
            with self.subTest(home=home.name):
                code, lines = self.look(HOME=str(home))
                self.assertEqual((code, len(lines)), (1, 1), lines)
                self.assertIn(f"is missing: {home}/.hermes", lines[0])
        hermes.mkdir()
        self.assertEqual(self.look()[0], 0, "the control")
        for home in (hermes / "profiles/alpha", self.root / "elsewhere"):
            with self.subTest(home=home.name), self.assertRaisesRegex(ValueError, f"is missing: {re.escape(str(home))}"):
                git_sign_in.env_files_keep_block(home)
        (self.root / "elsewhere").mkdir()
        git_sign_in.env_files_keep_block(self.root / "elsewhere")


class Starts(Fixture):
    """One test per place that starts an agent or a test command. A worker's and a reviewer's own session are in
    test_fleet_session.py. Each starts a real process and looks at what that one received."""

    def dump(self, name, says="Answer"):
        return self.script(name, DUMP.format(seen=str(self.seen), says=says))

    def profile(self, name):
        path = self.home / ".hermes/profiles" / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def blocked(self, count=1):
        """Every started process had the block, and Git with exactly its environment asks no helper."""
        rows = [json.loads(line) for line in self.seen.read_text().splitlines()]
        self.assertEqual(len(rows), count)
        for env in rows:
            self.assertFalse(set(TOKENS) & set(env))
            self.assertEqual(list(Path(env["GH_CONFIG_DIR"]).iterdir()), [])
            self.assertEqual([name for name, value in (("GIT_TERMINAL_PROMPT", "0"), ("DBUS_SESSION_BUS_ADDRESS", NO_BUS))
                              if env.get(name) != value], [])
            # Some have a home of their own. Give Git the one with the helper, so that only the block can stop it.
            self.assertEqual(self.fill(dict(env, HOME=str(self.home), PATH=self.plain["PATH"])), (False, []))
        self.assertEqual(self.fill(self.plain), (True, ["helper"]))

    def test_specialist_or_planner(self):
        self.dump("hermes")
        self.profile("alpha")
        self.assertEqual(fleet_mission.ask("alpha", "Question"), "Answer")
        self.blocked()

    def test_company_role(self):
        self.dump("hermes")
        self.profile(fleet_company.STAFF["cto"][1])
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

    def test_the_way_back_of_staging_runs_although_the_block_has_a_fault_by_then(self):
        """The fault comes after staging was touched. Each step has the block that was made before the first one."""
        folder = git_sign_in.empty_folder()
        for at in ("switch", "verify"):
            with self.subTest(at):
                for old in (self.seen, self.root / "candidate.json"):
                    old.unlink(missing_ok=True)
                self.script("staging-runner", DUMP.format(seen=str(self.seen), says="") + f"""
if sys.argv[1] == {at!r}:
    os.chmod({str(folder)!r}, 0o700)
    open({str(folder / "x")!r}, "w").close()
    sys.exit(1)
with open({str(self.root / "steps")!r}, "a") as steps:
    steps.write(sys.argv[1] + " ")
""")
                (self.root / "steps").write_text("")
                with patch.object(fleet_candidate, "check", return_value=(self.root, self.bin / "staging-runner", b"")), \
                        self.assertRaises(subprocess.CalledProcessError):
                    fleet_candidate.run(self.root, "0" * 40, apply=True)
                self.assertEqual((self.root / "steps").read_text().split()[-1], "recover")
                self.assertEqual(json.loads((self.root / "candidate.json").read_text())["status"], "recovered")
                (folder / "x").unlink()
                self.blocked(3 if at == "switch" else 4)

    def test_a_fault_before_staging_leaves_no_record(self):
        folder = git_sign_in.empty_folder()
        folder.chmod(0o700)
        (folder / "x").touch()
        with patch.object(fleet_candidate, "check", return_value=(self.root, self.dump("staging-runner"), b"")), \
                self.assertRaisesRegex(ValueError, "must be empty"):
            fleet_candidate.run(self.root, "0" * 40, apply=True)
        self.assertEqual((self.seen.exists(), (self.root / "candidate.json").exists()), (False, False))

    def test_a_profile_whose_env_file_names_a_variable_of_the_block_gets_no_question(self):
        """Hermes reads these files after its start, and what they say wins."""
        self.dump("hermes")
        hermes = self.home / ".hermes"
        for name in ("alpha", fleet_company.STAFF["cto"][1]):
            (hermes / "profiles" / name).mkdir(parents=True)
        (hermes / "hermes-agent").mkdir()
        starts = {"alpha": lambda: fleet_mission.ask("alpha", "Question"),
                  fleet_company.STAFF["cto"][1]: lambda: fleet_company.ask(self.root, "cto", "Question")}
        named = "GITHUB_TOKEN=made-up-value"
        bad = [f"A=b\n{name}=made-up-value\n".encode() for name in (
            *TOKENS, "SSH_AUTH_SOCK", "SSH_ASKPASS", "GIT_ASKPASS", "GIT_SSH_COMMAND", "GIT_TERMINAL_PROMPT", "GH_CONFIG_DIR",
            "DBUS_SESSION_BUS_ADDRESS", "GIT_CONFIG_COUNT", "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_12", "GIT_CONFIG_PARAMETERS")]
        bad += [text.encode() for text in (f"  export  {named}", "'GITHUB_TOKEN' = made-up-value", f"A=b\r{named}", f"\ufeff{named}",
                                           f"#x\r\n\t{named}", "GITHUB_TOKEN=", "GITHUB_TOKEN\x0b= made-up-value")]
        bad += [f"A=\u00e9\n{named}".encode("utf-16"), f"\ufeff{named}".encode("utf-16"), named.encode("utf-8-sig") + b"\nA=\xff",
                named.replace("_", "\0_").encode(), b"A=\xff\n" + named.encode()]
        fine = [b"", b"A=GITHUB_TOKEN=x\n# GITHUB_TOKEN=x\nMY_GITHUB_TOKEN=x\nGITHUB_TOKEN_OLD=x\nGITHUB_TOKEN\n", None]
        for name, start in starts.items():
            for file in (hermes / "profiles" / name / ".env", hermes / "profiles" / name / ".op.env", hermes / "hermes-agent/.env"):
                for text in (*bad, *fine):
                    with self.subTest(name, file=file.name, text=text):
                        self.seen.unlink(missing_ok=True)
                        file.unlink(missing_ok=True)
                        if text is not None:
                            file.write_bytes(text)
                        if text in fine:
                            self.assertEqual(start(), "Answer")
                            self.blocked()
                            continue
                        with self.assertRaises(ValueError) as caught:
                            start()
                        self.assertIn(str(file), str(caught.exception))
                        self.assertNotIn("made-up-value", repr(caught.exception))
                        self.assertFalse(self.seen.exists())
                file.unlink(missing_ok=True)

    def test_the_question_goes_to_the_profile_that_was_looked_at(self):
        """Hermes looks for profiles beside a HERMES_HOME of the caller."""
        self.dump("hermes")
        self.profile("alpha")
        with patch.dict(os.environ, HERMES_HOME=str(self.root / "elsewhere")):
            fleet_mission.ask("alpha", "Question")
        self.assertEqual(json.loads(self.seen.read_text())["HERMES_HOME"], str(self.home / ".hermes/profiles/alpha"))

    def test_no_question_to_a_profile_that_hermes_would_look_for_elsewhere(self):
        """Hermes takes ~/.hermes for "default" and writes each name small, and the check would look at another folder."""
        self.dump("hermes")
        for name in ("default", "Default", "Alpha"):
            self.profile(name)
        for name in ("missing", "default", "Default", "Alpha"):
            with self.subTest(name), self.assertRaisesRegex(ValueError, "No Hermes profile"):
                fleet_mission.ask(name, "Question")
        self.assertFalse(self.seen.exists())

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
        self.seen.unlink()
        for path in (book.parents[1] / ".env", book.parents[1] / ".op.env", agent / ".env", self.home / ".hermes/hermes-agent/.env"):
            with self.subTest(path=path):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("GITHUB_TOKEN=made-up-value\n")
                result = subprocess.run([sys.executable, "-I", "scripts/knowledge-learn.py", "alpha"], cwd=SCRIPTS.parent, env=env,
                                        capture_output=True, text=True, timeout=60)
                path.unlink()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"{path} sets GITHUB_TOKEN", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertNotIn("made-up-value", result.stdout + result.stderr)
                self.assertFalse(self.seen.exists())

    def test_code_map(self):
        """With the options that the Makefile gives Python, which hide the folder of the script."""
        self.dump("hermes")
        self.script("node", "#!/bin/sh\n")
        project = self.root / "project"
        project.mkdir()
        (self.home / ".hermes/skills").mkdir(parents=True)
        (self.home / ".local/share/agent-ops-kit/optional/understand-2.10.6").mkdir(parents=True)

        def run(action, **env):
            return subprocess.run([sys.executable, "-IB", str(SCRIPTS / "optional-tools.py"), action], capture_output=True, text=True,
                                  env=dict(os.environ, PROJECT=str(project), APPLY="1", **env), timeout=60)
        for action in ("understand-install", "understand-update"):
            result = run(action)
            self.assertEqual(result.returncode, 0, result.stderr)
        self.blocked()
        self.seen.unlink()
        # It names no profile, so Hermes takes the one of HERMES_HOME, or the one that `hermes profile use` keeps, or ~/.hermes.
        hermes, alpha, active = self.home / ".hermes", self.profile("alpha"), self.home / ".hermes/active_profile"
        other = self.root / "other"
        other.mkdir()
        for path, name, env in ((hermes / ".env", None, {}), (hermes / ".op.env", "default", {}), (hermes / "hermes-agent/.env", None, {}),
                                (alpha / ".env", "alpha\n", {}), (alpha / ".op.env", None, dict(HERMES_HOME=str(alpha))),
                                (other / ".env", None, dict(HERMES_HOME=str(other)))):
            with self.subTest(path=path, name=name):
                path.parent.mkdir(exist_ok=True)
                path.write_text("GITHUB_TOKEN=made-up-value\n")
                active.write_text(name or "")
                result = run("understand-update", **env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(f"{path} sets GITHUB_TOKEN", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertNotIn("made-up-value", result.stdout + result.stderr)
                self.assertFalse(self.seen.exists())
                path.unlink()
        active.write_text("gone")  # a profile that was removed: Hermes would start in an empty folder
        result = run("understand-update")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(f"is missing: {hermes / 'profiles/gone'}", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(self.seen.exists())
        active.write_text("alpha")
        (hermes / ".env").write_text("GITHUB_TOKEN=made-up-value\n")  # not read with a profile
        self.assertEqual(run("understand-update").returncode, 0)
        self.assertEqual(json.loads(self.seen.read_text())["HERMES_HOME"], str(alpha))

    def test_model_behind_the_bridge(self):
        os.environ["CLAUDE_BIN"] = str(self.dump("claude", '{"type": "result", "is_error": false}'))
        bridge = load("hermes_bridge", SCRIPTS / "claude-max-proxy/hermes_bridge.py")
        turn = bridge.Turn(dict(model="opus"), "", "hi", [])
        self.addCleanup(turn.abort)
        self.assertEqual(turn.out.get(timeout=30)[0], "done")
        self.blocked()

    def test_a_model_that_is_no_text_leaves_no_folder_in_the_bridge(self):
        """For a caller that did not look at the model itself."""
        temp = self.root / "temp"
        temp.mkdir()
        os.environ["CLAUDE_BIN"] = str(self.dump("claude", '{"type": "result", "is_error": false}'))
        bridge = load("hermes_bridge", SCRIPTS / "claude-max-proxy/hermes_bridge.py")
        with patch.object(tempfile, "tempdir", str(temp)):
            for body in ({}, dict(model=None), dict(model=["opus"]), dict(model=7), dict(model=b"opus")):
                with self.subTest(body=body), self.assertRaisesRegex(ValueError, "model"):
                    bridge.Turn(body, "", "hi", [])
            self.assertEqual((bridge.turns, list(temp.iterdir()), self.seen.exists()), ({}, [], False))
            turn = bridge.Turn(dict(model="opus"), "", "hi", [])  # the control
            self.addCleanup(turn.abort)
            self.assertEqual(turn.out.get(timeout=30)[0], "done")

    def test_a_fault_while_the_bridge_runs_keeps_no_turn(self):
        """Not its place among the turns, and not its folder, which holds the prompt."""
        temp, folder = self.root / "temp", git_sign_in.empty_folder()
        temp.mkdir()
        with patch.dict(os.environ, CLAUDE_BIN=str(self.dump("claude", '{"type": "result", "is_error": false}')),
                        CLAUDE_HERMES_BRIDGE_MAX_TURNS="2", CLAUDE_MAX_PROXY_API_KEY=""):
            bridge = load("hermes_bridge", SCRIPTS / "claude-max-proxy/hermes_bridge.py")
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), bridge.Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        def ask(system="Be brief."):
            body = json.dumps(dict(model="opus", messages=[dict(role="system", content=system), dict(role="user", content="hi")])).encode()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}/v1/chat/completions", body, timeout=30) as answer:
                    return answer.status
            except urllib.error.HTTPError as error:
                error.close()
                return error.code
        with patch.object(tempfile, "tempdir", str(temp)), patch.object(bridge, "say"):
            folder.chmod(0o700)
            (folder / "x").touch()
            self.assertEqual([ask() for _ in range(4)], [502] * 4)  # and not 503, which says that all places are taken
            self.assertEqual((bridge.turns, list(temp.iterdir()), self.seen.exists()), ({}, [], False))
            (folder / "x").unlink()
            self.assertEqual([ask("\ud800") for _ in range(4)], [502] * 4)  # half a character, which no file can hold
            self.assertEqual((bridge.turns, list(temp.iterdir()), self.seen.exists()), ({}, [], False))
            self.assertEqual(ask(), 200)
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

    def test_a_block_with_a_fault_starts_nothing(self):
        """The first start in each of these tests again, now with a sign-in in the empty folder. Its own test shows that it
        would start. A later start in the same test is not reached here, and the names are listed by hand."""
        folder = git_sign_in.empty_folder()
        folder.chmod(0o700)
        (folder / "hosts.yml").write_text("x")
        for name in ("specialist_or_planner", "company_role", "coding_worker", "review_adapter", "operator_checks", "every_staging_step",
                     "book_learning_as_make_starts_it", "code_map", "model_behind_the_bridge", "comparison_run_and_its_check_command"):
            # A subTest inside would keep the error to itself.
            with self.subTest(name), patch.object(self, "blocked"), patch.object(self, "subTest", lambda **_: contextlib.nullcontext()):
                with self.assertRaises(Exception) as caught:
                    getattr(self, "test_" + name)()
                self.assertIn("must be empty", f"{caught.exception} {getattr(caught.exception, 'stderr', '')}")
                self.assertFalse(self.seen.exists())

    def test_no_launcher_loads_without_the_block(self):
        kit = self.root / "kit/scripts"
        shutil.copytree(SCRIPTS, kit, ignore=shutil.ignore_patterns("git_sign_in.py", "tests", "__pycache__"))
        shutil.copytree(SCRIPTS.parent / "hermes/plugins", kit.parent / "hermes/plugins")
        load = "import importlib.util as u, sys; sys.path[:0] = sys.argv[2:]; s = u.spec_from_file_location('x', sys.argv[1]); " \
               "s.loader.exec_module(u.module_from_spec(s))"
        for name in ("honcho_env.py", "fleet_mission.py", "fleet_company.py", "fleet_handoff.py", "fleet_candidate.py", "kit_eval.py",
                     "knowledge-learn.py", "claude-max-proxy/hermes_bridge.py"):
            with self.subTest(name):
                with_it = subprocess.run([sys.executable, "-B", "-c", load, str(SCRIPTS / name), str(SCRIPTS)], capture_output=True, text=True)
                self.assertEqual(with_it.returncode, 0, with_it.stderr)
                result = subprocess.run([sys.executable, "-B", "-c", load, str(kit / name), str(kit)], capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("git_sign_in", result.stderr)
        # optional-tools.py loads the block only when it starts Hermes. test_code_map shows that it starts with the block.
        self.dump("hermes")
        self.script("node", "#!/bin/sh\n")
        (self.root / "project").mkdir()
        (self.home / ".hermes/skills").mkdir(parents=True)
        (self.home / ".local/share/agent-ops-kit/optional/understand-2.10.6").mkdir(parents=True)

        def tools(folder, action):
            return subprocess.run([sys.executable, "-IB", str(folder / "optional-tools.py"), action], capture_output=True, text=True,
                                  env=dict(os.environ, PROJECT=str(self.root / "project"), APPLY="1"), timeout=60)
        self.assertEqual(tools(SCRIPTS, "understand-install").returncode, 0)
        for folder, starts in ((SCRIPTS, True), (kit, False)):
            with self.subTest("optional-tools.py", starts=starts):
                self.seen.unlink(missing_ok=True)
                result = tools(folder, "understand-update")
                self.assertEqual((result.returncode == 0, self.seen.exists()), (starts, starts), result.stderr)
                if not starts:
                    self.assertIn("git_sign_in", result.stderr)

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
        self.assertEqual((env.get("GH_TOKEN") == "made-up-token", "GH_CONFIG_DIR" in env), (True, False))
        self.assertEqual(self.fill(env), (True, ["helper"]))


if __name__ == "__main__":
    unittest.main()
