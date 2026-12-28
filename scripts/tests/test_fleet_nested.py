"""A second Git repository that a worker leaves in its checkout. Its settings only name a harmless canary."""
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
import fleet_handoff
import fleet_supervisor

POLICY = dict(prefixes=["src/"], extensions=[".py"])


class Nested(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        item = patch.dict(os.environ, HOME=str(self.root), GIT_CONFIG_NOSYSTEM="1")
        item.start()
        self.addCleanup(item.stop)
        self.repo, self.tree, self.fired = self.root / "repo", self.root / "tree", self.root / "fired"
        self.init(self.repo)
        self.git(self.repo, "worktree", "add", "-qb", "fleet/test-cccccccc", str(self.tree))
        (self.tree / "src/a.py").write_text("a = 2\n")
        self.based()

    def git(self, path, *args):
        return subprocess.run(["git", "-C", str(path), "-c", "user.name=x", "-c", "user.email=x@example.com", *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def init(self, path):
        (path / "src").mkdir(parents=True)
        (path / "src/a.py").write_text("a = 1\n")
        self.git(path, "init", "-q", "-b", "main")
        self.commit(path)

    def commit(self, path):
        self.git(path, "add", "-A")
        self.git(path, "commit", "-qm", "x")

    def based(self):
        """The checkout starts from its present commit."""
        self.task = dict(state="review", branch="fleet/test-cccccccc", worktree=str(self.tree), pid=99999999, attempt="c" * 24,
                         base=self.git(self.tree, "rev-parse", "HEAD"), evidence=f"Exit 0. Inspect test-{'c' * 24}.log")

    def snapshot(self):
        return fleet_handoff.snapshot(dict(repo=str(self.repo), base="main"), "test", self.task, POLICY)[0]

    def arm(self, path):
        """A repository that starts the canary as soon as Git looks at its files."""
        self.init(path)
        self.git(path, "config", "filter.own.clean", f"echo filter >> '{self.fired}'; cat")
        self.git(path, "config", "core.fsmonitor", f"echo watcher >> '{self.fired}'; false")
        (path / ".git/info/attributes").write_text("* filter=own\n")
        (path / "src/a.py").write_text("a = 3\n")

    def refused(self, folder):
        asked = []
        real = fleet_supervisor.git
        with patch.object(fleet_supervisor, "git", lambda path, *args: asked.append(args) or real(path, *args)), \
                self.assertRaises(ValueError) as caught:
            self.snapshot()
        self.assertIn(f"second Git repository in this checkout: {ascii(folder)}", str(caught.exception))
        self.assertLessEqual({args[1] for args in asked}, {"ls-tree"}, "no Git call that looks at the files came before")
        self.assertFalse(self.fired.exists())

    def test_the_canary_fires_when_git_looks_inside(self):
        """The control: without a refusal these calls start the program, although SAFE is on their command line."""
        self.arm(self.tree / "src/lib")
        for args in (("add", "--all"), ("add", "--all")):  # the second one compares the folder with the first
            fleet_supervisor.git(self.tree, *args)
        self.assertIn("filter", self.fired.read_text())
        self.fired.unlink()
        fleet_supervisor.git(self.tree, "status", "--porcelain")
        self.assertIn("filter", self.fired.read_text())

    def test_an_ordinary_checkout_passes(self):
        self.assertEqual(self.snapshot(), ["src/a.py"])
        for name in ("src/HEAD", "src/git", "src/.gitkeep", "src/.github/x"):  # these are no repositories
            (self.tree / name).parent.mkdir(exist_ok=True)
            (self.tree / name).write_text("x")
        (self.tree / "src/link").symlink_to(self.repo)  # Git does not follow it
        fleet_supervisor.one_repository(self.tree, self.task["base"])

    def test_every_form_of_a_second_repository_is_refused(self):
        def folder(path):
            self.arm(path)

        def moved(path):
            self.arm(path)
            (path / ".git").rename(self.root / "own")

        def file(path):
            moved(path)
            (path / ".git").write_text(f"gitdir: {self.root}/own\n")

        def link(path):
            moved(path)
            (path / ".git").symlink_to(self.root / "own")

        def spelled(path):  # the same name on some file systems
            self.arm(path)
            (path / ".git").rename(path / ".Git")

        def broken(path):
            path.mkdir(parents=True)
            (path / ".git").symlink_to("nowhere")

        def bare(path):
            path.mkdir(parents=True)
            self.git(path, "init", "-q", "--bare")

        def shared(path):  # its objects and refs lie elsewhere
            path.mkdir(parents=True)
            (path / "HEAD").write_text("ref: refs/heads/main\n")
            (path / "commondir").write_text(f"{self.repo}/.git\n")

        forms = [(make, "src/lib") for make in (folder, file, link, spelled, broken, bare, shared)]
        forms += [(folder, name) for name in ("lib", "src/" + "/".join("abcdefghijkl"), "src/a b\n'\"$(id)", "src/ü\udcff",
                                              ":(top)src", ".hidden/x", "ignored/x")]
        (self.repo / ".git/info/exclude").write_text("ignored/\n")
        for make, name in forms:
            with self.subTest(make=make.__name__, name=ascii(name)):
                make(self.tree / name)
                self.refused(name)
                subprocess.run(["rm", "-rf", str(self.root / "own"), os.fsencode(self.tree / name)], check=True)
        self.assertEqual(self.snapshot(), ["src/a.py"])

    def test_a_repair_places_nothing_from_such_a_checkout(self):
        self.arm(self.tree / "src/lib")
        new = self.root / "new"
        self.git(self.repo, "worktree", "add", "-qb", "fleet/test-dddddddd", str(new))
        task = dict(self.task, worktree=str(new), branch="fleet/test-dddddddd", review_feedback=dict(previous=str(self.tree), reason="x"))
        carried, told = fleet_handoff.carry(dict(repo=str(self.repo), base="main"), "test", task, POLICY)
        self.assertIsNone(told)
        self.assertIn("second Git repository in this checkout: 'src/lib'", carried["why"])
        self.assertFalse(self.fired.exists())

    def test_a_submodule_and_a_bare_repository_of_the_project_are_no_fault(self):
        library = self.root / "library"
        self.init(library)
        self.git(self.repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(library), "lib")
        self.git(self.repo, "clone", "-q", "--bare", str(library), str(self.repo / "src/fixture.git"))
        (self.repo / "src/fixture.git/refs/keep").write_text("")  # Git keeps no empty folder
        self.commit(self.repo)
        self.git(self.tree, "checkout", "-q", "--", ".")
        self.git(self.tree, "merge", "-q", "main")
        self.git(self.tree, "-c", "protocol.file.allow=always", "submodule", "update", "--init", "-q")
        self.based()
        (self.tree / "src/a.py").write_text("a = 2\n")
        self.assertTrue((self.tree / "lib/.git").is_file() and (self.tree / "src/fixture.git/HEAD").is_file())
        self.assertEqual(self.snapshot(), ["src/a.py"])
        for name in ("lib2", "src/fixture.git"):  # only its beginning is a submodule, and one in the project's test files
            planted = self.tree / name
            (planted / "src").mkdir(parents=True, exist_ok=True)
            self.git(planted, "init", "-q")
            self.refused(name)
            shutil.rmtree(self.tree / name)
            self.git(self.tree, "checkout", "-q", "--", "src")

    def test_a_folder_that_cannot_be_read_is_refused(self):
        closed = self.tree / "src/closed"
        closed.mkdir(mode=0o000)
        self.addCleanup(closed.chmod, 0o700)
        if os.access(closed, os.R_OK):
            self.skipTest("this user can read everything")
        with self.assertRaisesRegex(OSError, "src/closed"):
            self.snapshot()

    def test_the_search_is_quick(self):
        for number in range(200):
            folder = self.tree / f"build/{number % 10}/{number}"
            folder.mkdir(parents=True)
            for name in range(20):
                (folder / str(name)).touch()
        began = time.monotonic()
        fleet_supervisor.one_repository(self.tree, self.task["base"])
        self.assertLess(time.monotonic() - began, 2)


if __name__ == "__main__":
    unittest.main()
