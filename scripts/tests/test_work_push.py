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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fleet
import work_push as work


class Push(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.remote, self.repo = self.root / "remote.git", self.root / "repo"
        subprocess.run(["git", "init", "-q", "--bare", str(self.remote)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        for key, value in (("user.name", "t"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            self.git("config", key, value)
        self.write("app.txt", "one\n")
        self.write(".gitignore", "ignored/\n")
        self.commit("first")
        self.git("remote", "add", "origin", str(self.remote))
        self.git("push", "-q", "origin", "main")
        self.found, self.pulls = [], (set(), set())
        for item in (patch.object(work, "github", side_effect=lambda url: str(self.remote)),
                     patch.object(work, "pull_requests", side_effect=lambda url: self.pulls),
                     patch.object(work, "leaks", side_effect=lambda repo, scanner, args, rules:
                                  self.found if args[0] == "git" else [])):
            item.start()
            self.addCleanup(item.stop)

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd or self.repo, check=True, capture_output=True, text=True).stdout.strip()

    def write(self, name, text, root=None):
        path = (root or self.repo) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-qm", message)

    def run_push(self, apply=True, **extra):
        return work.push(dict(repo=str(self.repo), **extra), apply, ["gitleaks"])

    def remote_branches(self):
        return self.git("branch", "--format=%(refname:short)", cwd=self.remote).split()

    def branch(self, name, text, base="main"):
        """A local branch with one commit of its own."""
        self.git("checkout", "-qb", name, base)
        self.write(name.replace("/", "-") + ".txt", text)
        self.commit(name)
        self.git("checkout", "-q", "main")
        return self.git("rev-parse", name)

    def checkout(self, name, hours, files, base="main"):
        """A second checkout with files that are not in a commit and are `hours` old."""
        tree = self.root / name.replace("/", "-")
        self.git("worktree", "add", "-q", "-b", name, str(tree), base)
        for file, text in files.items():
            self.write(file, text, tree)
            os.utime(tree / file, (time.time() - hours * 3600,) * 2)
        return tree

    def test_every_branch_goes_to_its_own_name_once(self):
        first, second = self.branch("fix/one", "1\n"), self.branch("feat/two", "2\n")
        self.assertEqual(self.run_push(apply=False)["branches"], ["feat/two", "fix/one"])
        self.assertEqual(self.remote_branches(), ["main"])
        self.assertEqual(self.run_push()["status"], "pushed")
        self.assertEqual([self.git("rev-parse", n, cwd=self.remote) for n in ("fix/one", "feat/two")], [first, second])
        self.assertEqual(self.run_push()["status"], "nothing to push")

    def test_merged_shared_and_open_branches_are_left_alone(self):
        squashed, listed = self.branch("fix/squashed", "x\n"), self.branch("fix/listed", "y\n")
        self.git("merge", "-q", "--squash", squashed)
        self.git("commit", "-qm", "squashed")
        self.git("push", "-q", "origin", "main")
        for name in ("develop", "integration/pilot", "release/1", "backup/old", "team/main", "fix/open"):
            self.branch(name, name + "\n")
        self.pulls = ({"fix/open"}, {listed})
        result = self.run_push()
        self.assertEqual((result["branches"], list(result["left"])), ([], ["fix/open"]))
        self.assertEqual(self.remote_branches(), ["main"])

    def test_a_branch_behind_github_is_not_new_work(self):
        self.branch("fix/behind", "1\n")
        self.git("push", "-q", "origin", "fix/behind")
        self.git("branch", "-f", "fix/behind", "fix/behind~1")
        self.git("fetch", "-q", "origin")
        self.assertEqual((self.run_push()["branches"], self.run_push()["left"]), ([], {}))

    def test_commits_of_others_are_never_replaced(self):
        self.branch("fix/shared", "mine\n")
        self.git("push", "-q", "origin", "main:fix/shared")
        other = self.git("commit-tree", "main^{tree}", "-p", "main", "-m", "other")
        self.git("push", "-q", "origin", other + ":refs/heads/fix/shared")
        self.assertIn("other commits", self.run_push()["left"]["fix/shared"])
        self.assertEqual(self.git("rev-parse", "fix/shared", cwd=self.remote), other)

    def test_only_a_quiet_checkout_is_finished_and_it_stays_as_it_was(self):
        done = self.checkout("fix/quiet", 30, {"done.txt": "done\n"})
        self.checkout("fix/busy", 1, {"half.txt": "half\n"})
        (done / "node_modules").symlink_to(self.root)
        self.write("app.txt", "edited by a person\n")
        os.utime(self.repo / "app.txt", (0, 0))
        self.git("checkout", "-qb", "fix/person")
        before = self.git("status", "--porcelain", cwd=done), self.git("rev-parse", "fix/quiet")
        result = self.run_push()
        self.assertEqual((result["branches"], sorted(result["left"])), (["fix/quiet"], ["fix/busy", "fix/person"]))
        self.assertEqual(self.git("diff", "--name-only", "main", "fix/quiet", cwd=self.remote), "done.txt")
        self.assertEqual((self.git("status", "--porcelain", cwd=done), self.git("rev-parse", "fix/quiet")), before)
        self.assertEqual(self.run_push()["branches"], [])
        self.write("done.txt", "more\n", done)
        os.utime(done / "done.txt", (0, 0))
        self.assertEqual(self.run_push()["branches"], ["fix/quiet"])
        self.assertEqual(self.git("show", "fix/quiet:done.txt", cwd=self.remote), "more")

    def test_a_checkout_is_saved_without_starting_its_programs(self):
        """Git looks for a relative hook folder or file watcher in the checkout it works in."""
        done, started = self.checkout("fix/quiet", 30, {"done.txt": "done\n"}), self.root / "started"
        started.touch()
        for name in ("post-index-change", "watcher"):
            self.write("ignored/" + name, f"#!/bin/sh\necho {name} >> '{started}'\n", done)
            (done / "ignored" / name).chmod(0o700)
        self.git("config", "core.hooksPath", "ignored")
        self.git("config", "core.fsmonitor", "ignored/watcher")
        self.assertEqual(self.run_push()["branches"], ["fix/quiet"])
        self.assertEqual(started.read_text(), "")

    def test_a_checkout_is_saved_without_starting_a_program_named_in_a_submodule(self):
        started, commit = self.root / "started", self.git("rev-parse", "HEAD")
        started.touch()
        self.write(".gitmodules", '[submodule "lib"]\n\tpath = lib\n\turl = ./lib\n\tignore = none\n')
        self.git("update-index", "--add", "--cacheinfo", f"160000,{commit},lib")
        self.git("add", ".gitmodules")
        self.git("commit", "-qm", "a submodule")
        lib = self.checkout("fix/quiet", 30, {"done.txt": "done\n"}) / "lib"
        self.git("clone", "-q", str(self.repo), str(lib))
        self.git("reset", "-q", "--hard", commit, cwd=lib)
        self.write(".git/info/attributes", "* filter=own\n", lib)
        self.git("config", "filter.own.clean", f"echo filter >> '{started}'; cat", cwd=lib)
        os.utime(lib / "app.txt", (0, 0))  # so Git reads the file again
        self.assertEqual(self.run_push()["branches"], ["fix/quiet"])
        self.assertEqual(started.read_text(), "")

    def test_a_worker_is_finished_when_its_change_waits_for_review(self):
        folder, hour = self.root / "fleet", int(time.time()) - 4000
        tasks = {}
        for name, state, updated in (("waits", "review", hour), ("fresh", "review", hour + 3900), ("runs", "running", hour)):
            self.checkout("fleet/" + name, 2, {name + ".txt": "x\n"})
            tasks[name] = dict(state=state, branch="fleet/" + name, updated=updated)
        self.write("state.json", json.dumps(dict(tasks=tasks)), folder)
        self.write("managers/OWNER.md", "x\n", folder)
        for name in ("worker.log", ".lock", "auth.json", "before-x/old.md", "bin/tool"):
            self.write(name, "x\n", folder)
        self.assertEqual(self.run_push(folder=str(folder))["branches"], ["company/notes", "fleet/waits"])
        self.assertEqual(self.git("ls-tree", "-r", "--name-only", "company/notes", cwd=self.remote).split(),
                         ["managers/OWNER.md", "state.json"])
        self.assertEqual(self.run_push(folder=str(folder))["status"], "nothing to push")

    def test_notes_can_stay_here_while_worker_branches_go(self):
        folder = self.root / "fleet"
        self.checkout("fleet/waits", 2, {"waits.txt": "x\n"})
        task = dict(state="review", branch="fleet/waits", updated=int(time.time()) - 4000)
        self.write("state.json", json.dumps(dict(tasks=dict(waits=task))), folder)
        self.assertEqual(self.run_push(folder=str(folder), notes=False)["branches"], ["fleet/waits"])
        self.assertEqual(self.remote_branches(), ["fleet/waits", "main"])
        self.assertEqual(self.run_push(folder=str(folder), notes=True)["branches"], ["company/notes"])

    def test_secrets_private_and_large_files_stay_here(self):
        leak = self.branch("fix/leaky", "synthetic\n")
        self.found = [(leak, "sample-rule", "key.txt")]
        self.checkout("fix/mixed", 30, {n: "x\n" for n in (".env", "deploy.pem", ".env.example", "ok.txt", "ignored/x")}
                      | {"large.bin": "x" * 200})
        with patch.object(work, "MAX_FILE", 100):
            result = self.run_push()
        self.assertEqual((result["held"], result["branches"]), ({"fix/leaky": ["sample-rule"]}, ["fix/mixed"]))
        self.assertEqual(result["left"], {"fix/mixed": "not pushed: .env, deploy.pem, large.bin"})
        self.assertEqual(self.git("diff", "--name-only", "main", "fix/mixed", cwd=self.remote).split(),
                         [".env.example", "ok.txt"])
        missing = subprocess.run(["git", "cat-file", "-e", leak], cwd=self.remote, capture_output=True)
        self.assertNotEqual(missing.returncode, 0)


SCANNER = shutil.which("gitleaks") or next(iter(sorted(map(str, Path.home().glob(
    ".config/agent-ops-kit/fleet/*/bin/gitleaks")))), None)


@unittest.skipUnless(SCANNER, "needs gitleaks")
class Checksums(unittest.TestCase):
    def test_a_marked_checksum_passes_and_a_bare_value_is_found(self):
        with tempfile.TemporaryDirectory() as temp:
            notes = Path(temp)
            digest = "9f86d081884c7d659a2feaa0c55ad015" + "a3bf4f1b2b0b822cd15d6c15b0f00a08"
            (notes / "state.json").write_text('{"free-access.md": "%s"}' % (fleet.CHECKSUM + digest))
            (notes / "company-state.json").write_text('{"free-access.md": "%s"}' % digest)
            self.assertEqual({row[2] for row in work.leaks(notes, [SCANNER], ["dir"], None)}, {"company-state.json"})


class Remote(unittest.TestCase):
    def test_public_and_unknown_remotes_are_refused(self):
        row = lambda private: subprocess.CompletedProcess([], 0, json.dumps(dict(private=private, full_name="a/b")))
        with patch.object(work.subprocess, "run", return_value=row(True)):
            self.assertEqual(work.github("git@github.com:a/b.git"), "https://github.com/a/b.git")
            with self.assertRaises(RuntimeError):
                work.github("https://example.com/a/b.git")
        with patch.object(work.subprocess, "run", return_value=row(False)), self.assertRaises(RuntimeError):
            work.github("https://github.com/a/b")


if __name__ == "__main__":
    unittest.main()
