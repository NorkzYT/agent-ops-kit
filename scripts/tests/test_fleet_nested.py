"""A second Git repository that a worker leaves in its checkout. Its settings only name a harmless canary."""
import contextlib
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
import fleet_handoff as h
import fleet_supervisor
import fleet_team
import kit_eval
import test_fleet_handoff

POLICY = dict(prefixes=["src/"], extensions=[".py"])


class Nested(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        date = "2026-01-01T00:00:00Z"  # so that an armed library has the commit its project names, and Git looks inside
        item = patch.dict(os.environ, HOME=str(self.root), GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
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
        return h.snapshot(dict(repo=str(self.repo), base="main"), "test", self.task, POLICY)[0]

    def arm(self, path):
        """A repository that starts the canary as soon as Git looks at its files."""
        self.init(path)
        self.git(path, "config", "filter.own.clean", f"echo filter >> '{self.fired}'; cat")
        self.git(path, "config", "core.fsmonitor", f"echo watcher >> '{self.fired}'; false")
        (path / ".git/info/attributes").write_text("* filter=own\n")
        (path / "src/a.py").write_text("a = 3\n")

    def refused(self, folder):
        asked, real = [], subprocess.run
        with patch.object(subprocess, "run", lambda command, **more: asked.append(command) or real(command, **more)), \
                self.assertRaises(ValueError) as caught:  # every file of the kit starts Git through this one
            self.snapshot()
        self.assertIn(f"second Git repository in this checkout: {ascii(folder)}", str(caught.exception))
        looks = {"ls-tree", "config"}  # at a commit and at settings, never at the files of a worker
        for command in asked:
            self.assertTrue(looks & set(command), f"this Git call came before the refusal: {command}")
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
        carried, told = h.carry(dict(repo=str(self.repo), base="main"), "test", task, POLICY)
        self.assertIsNone(told)
        self.assertIn("second Git repository in this checkout: 'src/lib'", carried["why"])
        self.assertFalse(self.fired.exists())

    def submodule(self):
        library = self.root / "library"
        self.init(library)
        self.git(self.repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(library), "lib")
        return library

    def test_an_eval_starts_nothing_that_its_worker_left(self):
        self.submodule()
        self.git(self.repo, "config", "-f", ".gitmodules", "submodule.lib.ignore", "none")
        for name in ("src/old.py", "src/same.py"):
            (self.repo / name).write_text("x = 1\n")
        self.commit(self.repo)
        self.git(self.tree, "checkout", "-q", "--", ".")
        self.git(self.tree, "merge", "-q", "main")
        (self.tree / "src/a.py").write_text("a = 2\n")
        self.commit(self.tree)
        (self.tree / "src/new.py").write_text("new = 1\n")
        (self.tree / "src/old.py").unlink()
        self.assertEqual(kit_eval.changed(self.repo, self.tree), ["src/a.py", "src/new.py", "src/old.py"])
        (self.repo / ".git/info/exclude").write_text("src/ignored.py\n")
        (self.tree / "src/ignored.py").write_text("x = 1\n")
        self.assertNotIn("src/ignored.py", kit_eval.changed(self.repo, self.tree))
        self.git(self.tree, "add", "-f", "src/ignored.py")
        self.git(self.tree, "commit", "-qm", "x")
        self.assertIn("src/ignored.py", kit_eval.changed(self.repo, self.tree))
        self.git(self.tree, "reset", "-q", "--hard", "HEAD^")
        (self.tree / "src/new.py").write_text("new = 1\n")
        (self.tree / "src/old.py").unlink()
        self.arm(self.tree / "lib")
        self.assertEqual(kit_eval.changed(self.repo, self.tree), ["src/a.py", "src/new.py", "src/old.py"])
        self.assertFalse(self.fired.exists())
        fleet_supervisor.git(self.tree, "add", "-A")
        self.assertIn("filter", self.fired.read_text(), "the control: this is how it looked before")
        self.fired.unlink()
        self.arm(self.tree / "src/lib")
        with self.assertRaisesRegex(ValueError, "second Git repository in this checkout: 'src/lib'"):
            kit_eval.changed(self.repo, self.tree)
        self.assertFalse(self.fired.exists())

    def test_a_submodule_and_a_bare_repository_of_the_project_are_no_fault(self):
        library = self.submodule()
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
        with self.assertRaisesRegex(ValueError, "cannot be searched .* at 'src/closed': Permission denied"):
            self.snapshot()

    def test_a_path_that_is_too_long_is_refused(self):
        folder = os.open(self.tree, os.O_PATH)
        for _ in range(18):  # 18 * 250 characters. The system takes no path above 4096, but goes there step by step.
            os.mkdir("x" * 250, dir_fd=folder)
            folder, above = os.open("x" * 250, os.O_PATH, dir_fd=folder), folder
            os.close(above)
        os.close(folder)
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.tree)], check=True)
        with self.assertRaisesRegex(ValueError, "cannot be searched .* at 'x{199}: File name too long"):
            self.snapshot()

    def test_a_missing_checkout_fails_in_git_as_before(self):
        shutil.rmtree(self.tree)
        with self.assertRaisesRegex(subprocess.CalledProcessError, "exit status 128"):
            self.snapshot()

    def test_the_search_ends_after_its_time(self):
        self.assertEqual(fleet_supervisor.SEARCH, 15)
        with patch.object(fleet_supervisor, "SEARCH", 0), self.assertRaisesRegex(
                ValueError, "cannot be searched .*tree': the search took longer than 0 seconds"):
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


class Pass(unittest.TestCase):
    """A whole pass of the handoff service, in the project of its own tests."""
    git, script, status, ledger, task = (getattr(test_fleet_handoff.Handoff, name) for name in (
        "git", "script", "status", "ledger", "task"))

    def setUp(self):
        test_fleet_handoff.Handoff.setUp(self)

    def test_a_slow_checkout_waits_and_is_refused_the_third_time_in_a_row(self):
        real, supervisor = subprocess.run, h.fleet.supervisor

        def slow_git(command, **more):
            if command[:3] == ["git", "-C", str(self.u)]:
                raise subprocess.TimeoutExpired("git", 15)
            return real(command, **more)

        def slow_search(tree, base):
            with patch.object(supervisor, "SEARCH", 0):
                search(tree, base)

        search = supervisor.one_repository
        git, looking = patch.object(subprocess, "run", slow_git), patch.object(supervisor, "one_repository", slow_search)
        self.script("review-patch", """echo '{"accept":false,"reason":"wrong"}'""")
        for slow, count in ((git, 1), (looking, 2), (None, None), (looking, 1), (git, 2), (looking, None)):
            with slow or contextlib.nullcontext():
                h.run(self.p)
            self.assertFalse((self.p / "handoff-alert.json").exists())
            self.assertEqual(self.ledger().get("slow"), count)
            if not slow:
                self.assertEqual((self.status(), self.ledger()["evidence"][-5:]), ("blocked", "wrong"))
                self.task(state="review", evidence="Exit 0. Inspect test-" + "c" * 24 + ".log")
            elif count:
                self.assertEqual(self.status(), "review")
        self.assertEqual(self.status(), "blocked")
        self.assertRegex(self.ledger()["evidence"], "Too slow in 3 passes in a row. This checkout cannot be searched")

    def test_a_slow_checkout_merges_in_the_next_pass(self):
        self.task(slow=2)
        h.run(self.p)
        self.assertEqual((self.status(), self.ledger().get("slow")), ("done", None))

    def test_a_new_attempt_starts_the_count_again(self):
        self.task(state="ready", slow=2, depends=[])
        with patch.object(h.fleet.supervisor, "start", return_value="term"):
            self.assertEqual(h.fleet.run(self.p, "dispatch", apply=True)["dispatched"], ["test"])
        self.assertNotIn("slow", self.ledger())

    def test_one_bad_checkout_does_not_end_the_pass_for_other_tasks(self):
        good, supervisor = self.p / "good", h.fleet.supervisor
        self.git(self.repo, "worktree", "add", "-b", "fleet/good-dddddddd", str(good))
        (good / "src/good.py").write_text("good = 1\n")
        state = h.read(self.p / "state.json")
        state["tasks"]["good"] = dict(state["tasks"]["test"], branch="fleet/good-dddddddd", worktree=str(good), attempt="d" * 24,
                                      priority="P1", evidence="Exit 0. Inspect good-" + "d" * 24 + ".log")
        h.save(self.p / "state.json", state)
        real_search, real_git = supervisor.one_repository, supervisor.git

        def slow_search(tree, base):
            with patch.object(supervisor, "SEARCH", 0 if tree == self.u else 15):
                real_search(tree, base)

        def slow_git(path, *args, **options):
            if path == self.u:
                raise subprocess.TimeoutExpired("git", 15)
            return real_git(path, *args, **options)

        def collected():
            _, accepted, rejected = h.collect(self.p, h.read(self.p / "config.json"), h.read(self.p / "handoff.json"), state["tasks"])
            self.assertEqual((list(accepted), list(rejected)), (["good"], ["test"]))
            return rejected["test"]

        with patch.object(supervisor, "one_repository", slow_search):
            repairable, reason = collected()
            self.assertIsNone(repairable, "it waits for the next pass")
            self.assertRegex(reason, "cannot be searched .*longer than 0 seconds")
        with patch.object(supervisor, "git", slow_git):
            repairable, reason = collected()
            self.assertIsNone(repairable)
            self.assertIn("timed out after 15 seconds", reason)
        closed = self.u / "src/closed"
        closed.mkdir(mode=0o000)
        self.addCleanup(lambda: closed.exists() and closed.chmod(0o700))
        if not os.access(closed, os.R_OK):  # not for a user who can read everything
            repairable, reason = collected()
            self.assertIs(repairable, False, "refused at once")
            self.assertRegex(reason, "cannot be searched .*'src/closed': Permission denied")
        closed.chmod(0o700)
        shutil.rmtree(self.u)
        self.assertIn("exit status 128", collected()[1])
        self.script("check-patch", "test -f src/good.py")
        h.run(self.p)
        tasks = h.read(self.p / "state.json")["tasks"]
        self.assertEqual((tasks["test"]["state"], tasks["good"]["state"]), ("blocked", "done"))

    def test_a_merge_starts_nothing_that_a_submodule_names(self):
        """Tests of a change run in the integration checkout, so they can write the settings of a submodule there."""
        library, inside, fired = self.p / "library", self.w / "lib", self.p / "fired"
        shutil.copytree(self.repo / "src", library / "src")
        for args in (("init", "-q"), ("add", "."), ("-c", "user.name=x", "-c", "user.email=x@example.com", "commit", "-qm", "x")):
            self.git(library, *args)
        self.git(self.w, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(library), "lib")
        self.git(self.w, "config", "-f", ".gitmodules", "submodule.lib.ignore", "none")  # overrules a setting, not an argument
        self.git(self.w, "add", ".gitmodules")
        self.git(self.w, "commit", "-qm", "library")
        base = self.git(self.w, "rev-parse", "HEAD")
        self.git(self.u, "merge", "-q", "integration/demo")
        h.save(self.p / "candidate.json", dict(status="verified", revision=base))
        self.task(base=base)
        self.git(inside, "config", "filter.own.clean", f"echo filter >> '{fired}'; cat")
        attributes = Path(self.git(inside, "rev-parse", "--absolute-git-dir"), "info/attributes")
        attributes.parent.mkdir(exist_ok=True)
        attributes.write_text("* filter=own\n")
        (inside / "src/a.py").write_text("a = 3\n")
        config, policy = h.read(self.p / "config.json"), h.read(self.p / "handoff.json")
        for name, call in (("candidate", lambda: h.fleet_candidate.check(self.p, base)),
                           ("baseline", lambda: self.assertEqual(h.fleet.roadmap.baseline(self.p, config), base)),
                           ("trial", lambda: self.assertIsNone(h.trial(self.p, config, policy, dict(test=self.ledger()), base, self.w))),
                           ("manager", self.manager), ("whole pass", lambda: h.run(self.p))):
            with self.subTest(name):
                call()
                self.assertFalse(fired.exists())
        self.assertEqual(self.status(), "done")
        self.git(self.w, "status", "--porcelain")
        self.assertIn("filter", fired.read_text(), "the control: without the argument it starts")

    def manager(self):
        (self.p / "managers").mkdir()
        h.save(self.p / "managers/team.json", dict(dispatch_verified=True))
        with patch.object(fleet_team, "check", return_value=dict(wake=True, roadmap=dict(revision=None, eligible=[]))):
            fleet_team.tick(self.p, "engineering", reserve=True)
        self.assertIs(h.read(self.p / "review-now.json")["dirty"], False)
        shutil.rmtree(self.p / "managers")


if __name__ == "__main__":
    unittest.main()
