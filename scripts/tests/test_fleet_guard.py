"""The command guard of fleet workers, run as Hermes runs it: JSON on stdin, exit code and JSON back."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

GUARD = Path(__file__).resolve().parents[1] / "fleet_guard.py"
ALLOW = ["Bash(go test:*)", "Bash(node --test:*)", "Bash(npm run lint)"]


class Guard(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.home, self.tree, self.docs, self.other = (root / n for n in ("home", "tree", "docs", "other"))
        for folder in (self.home, self.tree / "src", self.docs, self.other):
            folder.mkdir(parents=True)
        (self.other / "secret").write_text("synthetic")
        (self.tree / "out").symlink_to(self.other)
        shutil.copy(GUARD, self.home / "fleet_guard.py")
        self.rules(allow=[*ALLOW, f"Read(/{self.docs}/**)"])

    def rules(self, **changes):
        rules = dict(dict(worktree=str(self.tree), task="task-1", allow=ALLOW, read=[]), **changes)
        (self.home / "rules.json").write_text(json.dumps(rules))

    def run_guard(self, payload):
        return subprocess.run(["/usr/bin/python3", "-I", str(self.home / "fleet_guard.py")], input=payload,
                              capture_output=True, text=True, timeout=60)

    def call(self, tool, **args):
        return self.run_guard(json.dumps(dict(hook_event_name="pre_tool_call", tool_name=tool, tool_input=args)))

    def allowed(self, tool, **args):
        result = self.call(tool, **args)
        self.assertEqual((result.returncode, result.stdout), (0, ""), (tool, args, result.stdout))

    def refused(self, tool, says="", **args):
        result = self.call(tool, **args)
        self.assertEqual(result.returncode, 2, (tool, args))
        answer = json.loads(result.stdout)
        self.assertEqual(answer["action"], "block")
        self.assertIn(says, answer["message"])
        return answer["message"]

    def test_allowed_work(self):
        tree = str(self.tree)
        for command in ("go test ./...", "go test -run 'TestA|TestB$' ./src", "node --test src/*.test.js",
                        "npm run lint", "git status --short", "git diff HEAD~1 -- src", "git log --oneline -5",
                        f"git -C {tree} grep -n 'a|b' -- '*.go'", "git grep '/api/v1'", "git --no-pager show HEAD",
                        "git -C src ls-files", "git blame src/a.go", "git rev-parse HEAD", "git diff main..HEAD",
                        "git diff --no-ext-diff --text"):
            with self.subTest(command=command):
                self.allowed("terminal", command=command)
        self.allowed("terminal", command="go test ./...", workdir="src", timeout=600, background=False, pty=None)
        self.allowed("read_file", path="src/a.go", offset=1, limit=20)
        self.allowed("read_file", path=str(self.docs / "guide.md"))
        self.allowed("search_files", pattern="/api/../x")
        self.allowed("search_files", pattern="*.go", target="files", path=tree)
        self.allowed("write_file", path="src/new.go", content="text")
        self.allowed("patch", path=tree + "/.gitignore", old_string="a", new_string="b")
        self.allowed("patch", patch="*** Begin Patch\n*** Update File: src/a\n-a\n+b\n*** Add File: src/b\n+c\n*** End Patch")
        self.allowed("skills_list")
        self.allowed("skill_view", name="software-engineering-library")
        self.assertFalse((self.home / "refusals.jsonl").exists())

    def test_shell_forms(self):
        for command in ("go test ./... | tail", "go test ./... && rm x", "go test; id", "go test || id", "go test &",
                        "go test > out", "go test < in", "go test 2>&1", "go test $(id)", "go test `id`",
                        'go test "$(id)"', 'go test "`id`"', "go test $HOME", "go test\nid", "go test\rid",
                        "go test 'open", 'go test "a\\"" ; id "', "go test \\; id", "go test <(id)", "(go test)",
                        "go test ~/x", "~/go test", "", "   ", "''"):
            with self.subTest(command=command):
                self.refused("terminal", command=command)
        for command in (None, 5, ["go", "test"]):
            self.refused("terminal", command=command)

    def test_other_commands_name_the_allowed_way(self):
        for command, says in (("ls -la", "search_files"), ("cat a", "read_file"), ("sed -i s/a/b/ a", "patch"),
                              ("cp a b", "patch"), ("python3 -", "patch"), ("rm a", "Delete File"),
                              ("cd src", "workdir"), ("find . -name a", "search_files"), ("rg x", "search_files"),
                              ("/bin/cat a", "read_file"), ("curl http://x", "go test"), ("npm run lint --fix", "npm run lint"),
                              ("go build ./...", "go test"), ("gotest", "go test"), ("GOFLAGS=-exec=x go test", "go test")):
            with self.subTest(command=command):
                self.refused("terminal", says, command=command)

    def test_git_is_read_only(self):
        for command in ("git commit -m x", "git add .", "git checkout main", "git push", "git config a b", "git stash",
                        "git -C /elsewhere status", f"git -C {self.other} status", "git -C .. status", "git -C out status",
                        "git -C ~/x status", "git -C", "git", "git -c core.pager=id log", "git -c diff.external=id diff",
                        "git --exec-path=x status", "git --git-dir=x status", "git -p log",
                        "git diff --ext-diff", "git diff --ext-d", "git log --textconv", "git diff --output=x",
                        "git diff --output x", "git log --outp=x", "git grep -Oid x", "git grep -nOid x",
                        "git grep --open-files-in-pager=id x", "git diff --no-index a b", "git blame --contents x a",
                        "git diff /etc/hostname /etc/hosts", "git diff ../other/secret src", "git diff out/secret src",
                        "git diff {/etc/hostname,/etc/hosts}", "git diff *", "git log -- '*.go' --output=x; id"):
            with self.subTest(command=command):
                self.refused("terminal", command=command)

    def test_background_and_folder(self):
        for extra in (dict(background=True), dict(pty=True), dict(notify=["x"]), dict(watch_patterns=["x"]),
                      dict(persist_on_release=True), dict(heartbeat=60), dict(workdir="/"), dict(workdir="../other"),
                      dict(workdir="out"), dict(workdir="~"), dict(workdir=str(self.other))):
            with self.subTest(extra=extra):
                self.refused("terminal", command="go test ./...", **extra)

    def test_paths(self):
        outside = ("/etc/hostname", "../other/secret", "src/../../other/secret", "out/secret", str(self.other / "secret"),
                   "~/x", "$HOME/x", " /etc/hostname", "", None, 7, "a\0b", str(self.tree) + "-x/a")
        for path in outside:
            with self.subTest(path=path):
                self.refused("read_file", path=path)
                self.refused("write_file", path=path, content="x")
                self.refused("patch", path=path, old_string="a", new_string="b")
                if path:
                    self.refused("search_files", pattern="x", path=path)
        (self.tree / "alias").symlink_to(self.tree / ".git")
        for path in (".git", ".git/config", ".GIT/hooks/x", ".claude/settings.json", "src/.claude/x", "src/../.git/x",
                     str(self.tree / ".git/x"), "alias/x", ".", str(self.docs / "guide.md")):
            with self.subTest(path=path):
                self.refused("write_file", path=path, content="x")
        self.refused("search_files", pattern="/etc/*", target="files")
        self.refused("search_files", pattern="../*", target="find")
        self.refused("search_files", pattern="x", file_glob="../*")

    def test_every_path_of_a_patch(self):
        good = "*** Begin Patch\n*** Update File: src/a\n-a\n+b\n"
        for bad in ("*** Add File: ../x\n+a", "***Update File: /etc/x\n-a\n+b", "*** Delete File: .git/config",
                    "*** Move File: src/a -> ../b", "*** Move File: ../b -> src/a", "***  Add  File:  out/x \r\n+a"):
            with self.subTest(bad=bad):
                self.refused("patch", patch=good + bad + "\n*** End Patch")
        self.refused("patch", path="src/a", patch="*** Update File: ../x\n-a\n+b")
        self.refused("patch", path="../x", patch=good)
        self.refused("patch", "Name the file", patch="no file here")
        self.refused("patch", path="src/a", old_string="a", new_string="b", cross_profile=True)

    def test_other_tools(self):
        for tool in ("skill_manage", "process_manage", "execute_code", "delegate_task", "web_search", "mcp__x__y", "", None):
            self.refused(tool, name="x", action="create")

    def test_malformed_input_and_crashes_refuse(self):
        call = dict(hook_event_name="pre_tool_call", tool_name="read_file", tool_input=dict(path="src/a"))
        self.assertEqual(self.run_guard(json.dumps(call)).returncode, 0)
        for payload in ("", "x", "[]", "null", "{}", json.dumps(dict(call, tool_input=None)),
                        json.dumps(dict(call, tool_input="src/a")), json.dumps(dict(call, hook_event_name="other")),
                        json.dumps(dict(call, tool_name=["read_file"]))):
            with self.subTest(payload=payload):
                self.assertEqual(self.run_guard(payload).returncode, 2)
        self.rules(allow=["Bash(go 'test:*)"])
        self.refused("terminal", command="go test")
        for rules in (dict(worktree="/"), dict(worktree="tree"), dict(worktree=str(self.tree / "out")), dict(allow=None)):
            self.rules(**rules)
            self.assertEqual(self.run_guard(json.dumps(call)).returncode, 2, rules)
        (self.home / "rules.json").unlink()
        self.assertEqual(self.run_guard(json.dumps(call)).returncode, 2)

    def test_open_entries_do_not_allow_everything(self):
        self.rules(allow=["Bash(:*)", "Bash(*)", "Bash", "Read(//**)", "Read(/etc/**)", "Read(//etc/*/x)"])
        self.refused("terminal", command="id")
        self.refused("read_file", path="/etc/hostname")

    def test_refusal_log(self):
        self.refused("terminal", command="cat private-name secret-value")
        self.refused("terminal", command="TOKEN=secret-value id")
        self.refused("write_file", path="../secret-value", content="secret-value")
        text = (self.home / "refusals.jsonl").read_text()
        rows = [json.loads(line) for line in text.splitlines()]
        self.assertEqual([(r["task"], r["tool"], r["words"]) for r in rows],
                         [("task-1", "terminal", "cat private-name"), ("task-1", "terminal", "? id"),
                          ("task-1", "write_file", "")])
        self.assertTrue(all(set(r) == {"time", "task", "tool", "words", "reason"} and r["reason"] for r in rows))
        self.assertNotIn("secret-value", text)
        # A log that cannot be written does not turn a refusal into a pass, and a link is not followed.
        (self.home / "refusals.jsonl").unlink()
        (self.home / "refusals.jsonl").symlink_to(self.other / "secret")
        self.refused("terminal", command="ls")
        self.assertEqual((self.other / "secret").read_text(), "synthetic")


if __name__ == "__main__":
    unittest.main()
