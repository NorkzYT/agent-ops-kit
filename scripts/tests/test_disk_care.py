"""Disk care against temp folders, a fake docker and a fake clock. Never talks to the real Docker."""
import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import disk_care as care

REPO = Path(__file__).resolve().parents[2]
START = 1767250800  # 1 Jan 2026
OLD, NAMED, USED, PLAIN = "a" * 64, "shop_data", "b" * 64, "c" * 64
# Only these may ever reach Docker. BuildKit's build history can crash the daemon, and a wide prune deletes too much.
ALLOWED = re.compile(r"system df (-v )?--format \{\{json \.\}\}|volume rm [0-9a-f]{64}"
                     r"|builder prune -af --max-used-space 15gb")
DOCKER = """import json, sys
from pathlib import Path
here = Path(__file__).parent
args, world = sys.argv[1:], json.loads((here / "world.json").read_text())
with (here / "docker.calls").open("a") as calls:
    calls.write(" ".join(args) + "\\n")
if world["down"] in ("all", args[0]):
    sys.exit("Cannot connect to the Docker daemon at unix:///sample.sock")
if args[:3] == ["system", "df", "-v"]:
    print(json.dumps(dict(Images=[], Containers=[], Volumes=world["volumes"], BuildCache=[])))
elif args[:2] == ["system", "df"]:
    for kind, size in world["sizes"].items():
        print(json.dumps(dict(Type=kind, Size=size, Reclaimable=world["free"] + " (29%)", TotalCount="9",
                              Active="5")))
elif args[:2] == ["volume", "rm"]:
    if args[2] in world["refuse"]:
        sys.exit(f"Error response from daemon: remove {args[2]}: volume is in use - [0123]")
    world["volumes"] = [row for row in world["volumes"] if row["Name"] != args[2]]
elif args[:2] == ["builder", "prune"]:
    print("ID\\tRECLAIMABLE\\tSIZE\\tLAST ACCESSED\\nabc\\ttrue\\t27GB\\t2 days ago\\nTotal:\\t27.4GB")
(here / "world.json").write_text(json.dumps(world))
"""
# Prints what `du -0 -a -d1 --time` prints, with sizes in GB from a file.
DU = """import json, sys, time
from pathlib import Path
here, path = Path(__file__).parent, sys.argv[-1]
with (here / "du.calls").open("a") as calls:
    calls.write(path + "\\n")
gb, changed = json.loads((here / "sizes.json").read_text()).get(Path(path).name, [0, 0])
if gb == "slow":
    time.sleep(60)
print(f"4096\\t{changed}\\t{path}/part\\0{int(gb * 1000 ** 3)}\\t{changed}\\t{path}", end="\\0")
"""


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home, self.bin, self.repos, self.proc, self.caches = (
            self.root / name for name in ("home", "bin", "repos", "proc", "home/.cache"))
        for path in (self.caches, self.bin, self.repos, self.proc):
            path.mkdir(parents=True)
        for name in ("docker", "docker-buildx"):  # both write to docker.calls
            self.tool(name, DOCKER)
        self.world = dict(down="", refuse=[], free="0B", volumes=[],
                          sizes={"Images": "20GB", "Containers": "13.81MB", "Local Volumes": "5.5GB",
                                 "Build Cache": "42GB"})
        self.sizes, self.now, self.slept, self.ends, self.percent = {}, START, 0, 0, 50
        self.mounts = {"/": "ext4"}
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "DOCKER_"))}
        env |= dict(HOME=str(self.home), PATH=f"{self.bin}:{env['PATH']}")
        for item in (patch.dict(os.environ, env, clear=True),
                     patch.object(care.time, "time", lambda: self.now), patch.object(care.time, "sleep", self.sleep),
                     patch.object(care, "mounts", lambda: self.mounts), patch.object(care, "PROC", self.proc),
                     patch.object(care.shutil, "disk_usage", lambda _: SimpleNamespace(
                         used=self.percent * care.GB, free=(100 - self.percent) * care.GB))):
            item.start()
            self.addCleanup(item.stop)
        self.settings(caches=[str(self.caches)], folders=[str(self.repos)])

    def tearDown(self):
        for call in self.calls():
            self.assertRegex(call, rf"^(?:{ALLOWED.pattern})$", "this Docker command is not allowed")

    def tool(self, name, text):
        (self.bin / name).write_text(f"#!{sys.executable}\n{text}")
        (self.bin / name).chmod(0o755)

    def sleep(self, seconds):
        if seconds >= 1:  # subprocess sleeps too, for moments
            self.now += seconds
            self.slept += seconds
            if self.slept >= self.ends:
                shutil.rmtree(self.proc / "42", ignore_errors=True)

    def process(self, command, ends=float("inf")):
        """The only process in the list, until the tool has slept that long."""
        (self.proc / "42").mkdir(exist_ok=True)
        (self.proc / "42/cmdline").write_text(command.replace(" ", "\0") + "\0")
        self.ends = ends

    def settings(self, **values):
        path = self.home / ".config/agent-ops-kit/disk-care.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps((json.loads(path.read_text()) if path.exists() else {}) | values))

    def calls(self, start="", tool="docker"):
        path = self.bin / f"{tool}.calls"
        return [row for row in path.read_text().splitlines() if row.startswith(start)] if path.exists() else []

    def run_tool(self, *args, code=0):
        (self.bin / "world.json").write_text(json.dumps(self.world))
        (self.bin / "sizes.json").write_text(json.dumps(self.sizes))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            result = care.main(list(args))
        self.world = json.loads((self.bin / "world.json").read_text())
        self.assertEqual(result, code, out.getvalue() + err.getvalue())
        return out.getvalue() + err.getvalue()

    def state(self, name):
        path = self.home / f".config/agent-ops-kit/disk-care-{name}.json"
        return json.loads(path.read_text()) if path.exists() else None


class Clean(Base):
    def setUp(self):
        super().setUp()
        self.world["volumes"] = [self.volume(OLD)]

    def volume(self, name, links="0", labels=care.LABEL + "="):
        return dict(Name=name, Links=links, Labels=labels, Size="28.5MB", Driver="local")

    def clean(self, hours=0, code=0):
        self.now = START + hours * 3600
        return self.run_tool("clean", "--apply", code=code)

    def left(self):
        return {row["Name"] for row in self.world["volumes"]}

    def test_deletes_a_leftover_after_24_hours(self):
        self.assertIn("deleted 0", self.clean())
        self.assertEqual((self.home / ".config/agent-ops-kit/disk-care-volumes.json").stat().st_mode & 0o777, 0o600)
        self.assertIn("Volumes: deleted 1, freed 28 MB", self.clean(24))
        self.assertEqual((self.left(), self.state("volumes")), (set(), {}))

    def test_keeps_a_volume_unused_for_23_hours(self):
        self.clean()
        self.clean(23)
        self.assertEqual(self.left(), {OLD})

    def test_keeps_a_named_volume(self):
        self.world["volumes"].append(self.volume(NAMED))
        self.clean()
        self.clean(48)
        self.assertEqual(self.left(), {NAMED})

    def test_keeps_a_volume_in_use(self):
        self.world["volumes"].append(self.volume(USED, links="1"))
        self.clean()
        self.clean(48)
        self.assertEqual(self.left(), {USED})

    def test_keeps_a_volume_without_the_label(self):
        self.world["volumes"].append(self.volume(PLAIN, labels="com.example.note=" + care.LABEL))
        self.clean()
        self.clean(48)
        self.assertEqual(self.left(), {PLAIN})

    def test_a_volume_used_in_between_starts_again_from_zero(self):
        self.clean()
        self.world["volumes"] = [self.volume(OLD, links="1")]
        self.clean(12)
        self.assertEqual(self.state("volumes"), {})
        self.world["volumes"] = [self.volume(OLD)]
        self.clean(20)
        self.clean(30)
        self.assertEqual(self.left(), {OLD})
        self.clean(44)
        self.assertEqual(self.left(), set())

    def test_a_docker_error_changes_no_state(self):
        self.clean()
        before = self.state("volumes")
        self.world["down"] = "all"
        self.assertIn("disk-care: docker system df failed: Cannot connect", self.clean(24, code=1))
        self.assertEqual((self.state("volumes"), self.left()), (before, {OLD}))
        self.world["down"] = "volume"  # breaks between the list and the first removal
        self.assertIn("docker volume rm failed", self.clean(25, code=1))
        self.assertEqual((self.state("volumes"), len(self.calls("builder"))), (before, 1))  # only the first night

    def test_a_refusal_is_reported_and_not_retried(self):
        self.world["refuse"] = [OLD]
        self.clean()
        self.assertIn("Docker refused volume aaaaaaaaaaaa", self.clean(24))
        self.clean(47)
        self.assertEqual(len(self.calls("volume rm")), 1)

    def test_the_build_cache_keeps_its_newest_part(self):
        self.assertIn("Build cache: freed 27 GB, the newest 15gb stay", self.clean())
        self.assertEqual(self.calls("builder"), ["builder prune -af --max-used-space 15gb"])

    def test_waits_for_a_running_build(self):
        self.process("docker build .", ends=120)
        self.assertIn("freed 27 GB", self.clean())
        self.assertEqual(self.slept, 120)

    def test_a_build_that_does_not_end_skips_the_cache(self):
        self.process("docker build .")
        self.assertIn("Build cache: left alone, an image build is running", self.clean())
        self.assertEqual((self.slept, self.calls("builder")), (30 * 60, []))

    def test_knows_a_build_by_its_process(self):
        for command in ("docker build .", "docker --context sample buildx bake", "docker compose -f a.yml build web",
                        "docker compose up --build", "/usr/libexec/docker/cli-plugins/docker-buildx buildx build ."):
            with self.subTest(command):
                self.process(command)
                self.assertTrue(care.building())
        for command in ("docker run --rm shop", "docker builder prune -af", "/usr/bin/dockerd -H fd://", "make build"):
            with self.subTest(command):
                self.process(command)
                self.assertFalse(care.building())

    def test_never_asks_for_the_build_history(self):
        self.process("docker build .", ends=60)
        self.clean()
        self.run_tool("clean")
        self.run_tool("check", "--show")
        self.assertEqual({call.split()[0] for call in self.calls()}, {"system", "builder"})  # not buildx, not history

    def test_the_preview_deletes_nothing(self):
        self.clean()
        self.bin.joinpath("docker.calls").unlink()
        before, self.now = self.state("volumes"), START + 30 * 3600
        out = self.run_tool("clean")
        self.assertIn("Volumes: would delete 1 (28 MB)", out)
        self.assertIn("Build cache: would free about 26 GB of 42 GB", out)
        self.assertEqual((self.calls("volume"), self.calls("builder"), self.left()), ([], [], {OLD}))
        self.assertEqual((self.state("volumes"), self.state("last")["started"]), (before, START))

    def test_two_runs_cannot_overlap(self):
        with (self.home / ".config/agent-ops-kit/disk-care.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIn("Another cleanup is running", self.clean(code=1))
        self.assertEqual(self.calls(), [])


class Check(Base):
    def setUp(self):
        super().setUp()
        self.tool("du", DU)
        self.ok()

    def ok(self):
        """The nightly cleanup went well."""
        (self.home / ".config/agent-ops-kit/disk-care-last.json").write_text(
            json.dumps(dict(started=self.now, ok=self.now, cache=self.now)))

    def folder(self, name, gb, days=0, where=None):
        path = (where or self.repos) / name
        path.mkdir(exist_ok=True)
        self.sizes[name] = [gb, int(self.now - days * 86400)]
        os.utime(path, (self.now - days * 86400,) * 2)
        return path

    def check(self, day, percent=None, clean=True):
        """The check on this day. `clean` says whether the cleanup of the night before went well."""
        self.now, self.percent = START + day * 86400, percent or self.percent
        if clean:
            self.ok()
        return self.run_tool("check")

    def git(self, tree, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                        *args], cwd=tree, check=True, capture_output=True)

    def test_silent_when_all_is_well(self):
        self.folder("shop", 30)
        self.assertEqual([self.check(day, 80) for day in range(5)], [""] * 5)
        self.assertEqual(self.state("measured")["items"][f"{self.repos}/shop"], [30e9, START + 4 * 86400])

    def test_a_full_disk_is_told_once_and_again_after_7_days(self):
        self.folder("shop", 30)
        first = self.check(0, 87)
        self.assertIn("The disk is 87% full, 13 GB are free.", first)
        self.assertIn("nothing is deleted or moved without your yes.", first)
        self.assertEqual([bool(self.check(day, 88)) for day in range(1, 9)], [False] * 6 + [True, False])

    def test_a_clearly_fuller_disk_is_told_sooner(self):
        self.assertTrue(self.check(0, 87))
        self.assertFalse(self.check(1, 89))
        self.assertIn("90% full", self.check(2, 90))

    def test_a_solved_problem_counts_as_new_when_it_comes_back(self):
        self.assertTrue(self.check(0, 87))
        self.assertEqual([self.check(1, 84), self.check(2, 86)], ["", ""])  # just around the limit
        self.assertFalse(self.check(3, 70))
        self.assertTrue(self.check(4, 86))

    def test_at_most_one_message_a_day(self):
        self.assertTrue(self.check(0, 87))
        self.assertFalse(self.check(0.5, 99))
        self.assertTrue(self.check(1, 99))

    def test_growth_is_told_once(self):
        self.folder("shop", 20)
        self.assertEqual(self.check(0), "")
        self.folder("shop", 32)
        self.assertIn(f"Grew since 1 Jan: `{self.repos}/shop` by 12 GB to 32 GB\n", self.check(1))
        self.assertEqual(self.check(2), "")
        self.folder("shop", 41)  # 9 GB more
        self.assertEqual(self.check(3), "")
        self.folder("shop", 53)
        self.assertIn("by 12 GB to 53 GB", self.check(4))

    def test_docker_and_new_folders_grow_too(self):
        self.folder("shop", 20)
        self.check(0)
        self.world["sizes"]["Local Volumes"] = "35.6GB"
        self.folder("copy", 11)
        out = self.check(1)
        self.assertIn("Docker volumes by 30 GB to 36 GB", out)
        self.assertIn(f"`{self.repos}/copy` by 11 GB to 11 GB", out)
        self.assertNotIn("spread over", out)  # the parent folder grew only because of `copy`

    def test_growth_spread_over_many_folders(self):
        for number in range(4):
            self.folder(f"tree{number}", 2)
        self.check(0)
        for number in range(4):
            self.folder(f"tree{number}", 5)
        self.assertIn(f"`{self.repos}` by 12 GB to 20 GB, spread over its folders", self.check(1))

    def test_a_slow_folder_is_named_and_never_counted_as_empty(self):
        self.folder("shop", 20)
        self.check(0)
        with patch.object(care, "ITEM", 0.5):
            self.sizes["shop"][0] = "slow"
            out = self.check(1, 87)
        self.assertIn(f"Not measured: `{self.repos}/shop`\n", out)
        self.assertNotIn(f"{self.repos}/shop`:", out)
        self.assertEqual(self.state("measured")["items"][f"{self.repos}/shop"], [20e9, START])
        self.folder("shop", 31)
        self.assertIn("Grew since 1 Jan", self.check(2))  # compared with the last real number

    def test_the_whole_check_has_a_time_limit(self):
        self.folder("shop", 20)
        self.check(0)
        self.settings(minutes=0)
        self.assertIn(f"Not measured: `~/.cache`, `{self.repos}`\n", self.check(1, 87))
        self.settings(minutes=20)
        self.assertEqual(self.check(2), "")  # `shop` is not new, it was only not listed

    def test_never_touches_a_network_share(self):
        shares = [self.folder(name, 50) for name in ("share", "auto", "odd")]
        self.folder("shop", 2)
        away, link = self.folder("away", 50, where=self.root), self.root / "link"
        link.symlink_to(away)
        self.folder("inner", 50, where=away)
        self.mounts |= {str(path): kind for path, kind in zip([*shares, away], ("cifs", "autofs", "newfs", "nfs4"))}
        self.settings(folders=[str(self.repos), str(away), str(link)])
        out = self.check(0, 87)
        self.assertEqual(self.calls(tool="du"), [f"{self.repos}/shop"])
        for name in ("share", "auto", "odd", "away", "link", "inner"):
            self.assertNotIn(name, out)

    def test_suggestions(self):
        self.folder("shop", 30, days=89)
        self.folder("attic", 28, days=90)
        self.folder("tool", 26, where=self.caches)
        self.folder("builds", 24, where=self.caches)
        self.world["free"] = "8.05GB"
        self.settings(archive="/mnt/sample-archive", leave={"~/.cache/builds": "used by every build"})
        self.assertEqual(self.check(0, 87).splitlines()[1:-1], [
            "Largest:",
            "- Docker build cache: 42 GB, last change unknown. Leave alone: the nightly cleanup trims it",
            f"- `{self.repos}/shop`: 30 GB, changed 89 days ago. Leave alone: still in use",
            f"- `{self.repos}/attic`: 28 GB, changed 90 days ago. Move to the archive folder `/mnt/sample-archive`",
            "- `~/.cache/tool`: 26 GB, changed in the last 2 days. Delete: a cache, its tool fills it again",
            "- `~/.cache/builds`: 24 GB, changed in the last 2 days. Leave alone: used by every build",
            "- Docker images: 20 GB, last change unknown. Delete: 8.1 GB of it is used by no container",
            "- Docker volumes: 5.5 GB, last change unknown. Leave alone: the nightly cleanup deletes the leftovers"])

    def test_shows_eight_folders_and_safe_names(self):
        for number in range(12):
            self.folder(f"tree{number}", 50 + number)
        self.folder("a`b\nc", 90)
        out = self.check(0, 87)
        self.assertEqual(out.count("\n- "), 8)
        self.assertIn(f"- `{self.repos}/a?b?c`: 90 GB", out)

    def test_unsaved_git_work_is_named(self):
        remote = self.root / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
        for name in ("saved", "work"):
            tree = self.folder(name, 5)
            self.git(tree, "clone", "-q", str(remote), ".")
            (tree / "file").write_text(f"SECRET={name}\n")
            self.git(tree, "add", "-A")
            self.git(tree, "commit", "-qm", "first")
            self.git(tree, "push", "-qf", "origin", "HEAD:main")
        (tree / "file").write_text("SECRET=2\n")
        self.git(tree, "commit", "-qam", "second")
        (tree / "new").write_text("SECRET=3\n")
        out = self.check(0, 87)
        self.assertRegex(out, r"/work`.*\. Careful: 1 changed files, 1 commits on no remote\n")
        self.assertRegex(out, r"/saved`.*still in use\n")
        self.assertNotIn("SECRET", out)
        self.mounts[f"{tree}/share"] = "cifs"
        self.assertRegex(self.check(9, 87), r"/work`.*Careful: changed files not checked, a network folder is inside, 1")

    def test_no_program_named_in_a_submodule_is_started(self):
        """A worker can write the settings of a repository inside its checkout. The message says what was left out."""
        tree, started = self.folder("work", 5), self.root / "started"
        started.touch()
        self.git(tree, "init", "-q", "-b", "main")
        (tree / "file").write_text("a\n")
        self.git(tree, "add", "-A")
        self.git(tree, "commit", "-qm", "first")
        self.git(tree, "clone", "-q", ".", "lib")
        (tree / ".gitmodules").write_text('[submodule "lib"]\n\tpath = lib\n\turl = ./lib\n\tignore = none\n')
        self.git(tree, "add", "-A")
        self.git(tree, "commit", "-qm", "a submodule")
        (tree / "lib/.git/info/attributes").write_text("* filter=own\n")
        self.git(tree / "lib", "config", "filter.own.clean", f"echo filter >> '{started}'; cat")
        os.utime(tree / "lib/file", (0, 0))  # so Git reads the file again
        out = self.check(0, 87)
        self.assertEqual(started.read_text(), "")
        self.assertRegex(out, r"/work`.*Careful: submodules not checked, 2 commits on no remote\n")

    def test_a_failed_or_missing_cleanup_is_told(self):
        self.assertEqual(self.check(0), "")
        self.now += 3600
        self.world["down"] = "all"
        self.run_tool("clean", "--apply", code=1)
        self.world["down"] = ""
        self.assertIn("The nightly Docker cleanup of 1 Jan failed. See ~/.config/agent-ops-kit/disk-care.log",
                      self.check(1, clean=False))
        self.assertEqual(self.check(2, clean=False), "")  # unchanged
        self.assertEqual(self.check(3), "")  # repaired
        self.assertEqual(self.check(6, clean=False), "")
        self.assertIn("has not run since 4 Jan", self.check(7, clean=False))

    def test_a_cleanup_that_never_ran_or_always_met_a_build_is_told(self):
        (self.home / ".config/agent-ops-kit/disk-care-last.json").unlink()
        self.assertEqual([self.check(day, clean=False) for day in (0, 2)], ["", ""])
        self.process("docker build .")
        self.run_tool("clean", "--apply")
        self.assertIn("could not clean the build cache since 1 Jan", self.check(4, clean=False))

    def test_a_cleanup_that_still_runs_did_not_fail(self):
        self.assertEqual(self.check(0), "")
        (self.home / ".config/agent-ops-kit/disk-care-last.json").write_text(
            json.dumps(dict(started=self.now + 9, ok=self.now)))
        with (self.home / ".config/agent-ops-kit/disk-care.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.check(1, clean=False), "")

    def test_docker_does_not_answer(self):
        self.world["down"] = "all"
        out = self.check(0, 87)
        self.assertIn("Not measured: Docker images, Docker containers, Docker volumes, Docker build cache\n", out)
        self.assertNotIn("sample.sock", out)

    def test_show_prints_and_remembers_nothing(self):
        self.folder("shop", 30)
        self.assertIn("The disk is 50% full", self.run_tool("check", "--show"))
        self.assertIsNone(self.state("measured"))

    def test_wrong_settings_stop_the_check(self):
        self.settings(archive_day=1)
        self.assertIn("unknown settings: archive_day", self.run_tool("check", code=1))
        (self.home / ".config/agent-ops-kit/disk-care.json").write_text("{")
        self.assertIn("disk-care.json is not valid JSON", self.run_tool("check", code=1))


class RealTools(Base):
    def test_measures_with_the_real_du_and_a_fetch_is_no_change(self):
        tree = self.repos / "attic"
        (tree / ".git").mkdir(parents=True)
        (tree / "file").write_bytes(b"x" * 300_000)
        (tree / ".git/FETCH_HEAD").write_bytes(b"x" * 100_000)
        for path in (tree / "file", tree):
            os.utime(path, (START - 95 * 86400,) * 2)
        os.utime(tree / ".git/FETCH_HEAD", (START,) * 2)
        os.utime(tree / ".git", (START,) * 2)
        item = care.folder(str(self.repos), care.time.monotonic() + 60, self.mounts)[str(tree)]
        self.assertEqual((item["size"] >= 400_000, item["changed"], item["least"]), (True, START - 95 * 86400, False))

    def test_reads_a_real_process(self):
        with subprocess.Popen(["docker", "-c", "read x", "build"], executable="/bin/sh", stdin=subprocess.PIPE) as tool:
            (self.proc / str(tool.pid)).symlink_to(f"/proc/{tool.pid}")
            self.assertTrue(care.building())
        self.assertFalse(care.building())

    def test_reads_the_real_mount_table(self):
        patch.stopall()
        self.assertIn("/", care.mounts())


class Install(Base):
    def setUp(self):
        super().setUp()
        for name in ("systemctl", "hermes"):
            self.tool(name, f"import sys\nfrom pathlib import Path\nhere = Path(__file__).parent\n"
                            f"open(here / '{name}.calls', 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
                            f"print((here / 'jobs').read_text() if (here / 'jobs').exists() else '')\n")

    def install(self):
        return subprocess.run(["bash", str(REPO / "scripts/disk-care-install.sh")], check=True, capture_output=True,
                              text=True).stdout

    def test_installs_both_timers(self):
        self.assertNotIn("hermes", self.install())
        units = self.home / ".config/systemd/user"
        files = [units / f"agent-ops-disk-{name}" for name in ("care.service", "care.timer", "check.service", "check.timer")]
        first = [path.read_text() for path in files]
        for line in ("Nice=15", "IOSchedulingClass=idle", "TimeoutStartSec=2h",
                     "ExecStart=/usr/bin/python3 -B scripts/disk_care.py clean --apply",
                     "StandardOutput=append:%h/.config/agent-ops-kit/disk-care.log"):
            self.assertIn(line + "\n", first[0])
        self.assertIn("OnCalendar=*-*-* 03:30\nPersistent=true\n", first[1])
        self.assertIn("Nice=15\nIOSchedulingClass=idle\n", first[2])
        self.assertIn("OnCalendar=*-*-* 08:30\nPersistent=true\n", first[3])
        self.install()
        self.assertEqual([path.read_text() for path in files], first)
        self.assertEqual(self.calls(tool="systemctl"), [
            "--user daemon-reload", "--user enable --now agent-ops-disk-care.timer agent-ops-disk-check.timer"] * 2)
        self.assertFalse((self.home / ".hermes").exists())
        self.assertEqual(self.calls(), [])  # installing never talks to Docker

    def test_names_the_old_hermes_job_and_does_not_touch_it(self):
        (self.bin / "jobs").write_text("    Name:      disk-care-check\n")
        self.assertIn("\nhermes cron remove disk-care-check && rm -f ~/.hermes/scripts/disk-care-check.sh\n", self.install())
        self.assertEqual(self.calls(tool="hermes"), ["cron list --all"])

    def check(self):
        """What the service at 08:30 runs: its exit code, and the message that then waits for Orca."""
        (self.bin / "world.json").write_text(json.dumps(self.world))
        unit = (self.home / ".config/systemd/user/agent-ops-disk-check.service").read_text()
        row = dict(line.split("=", 1) for line in unit.splitlines() if "=" in line)
        result = subprocess.run(shlex.split(row["ExecStart"]), cwd=row["WorkingDirectory"], capture_output=True, text=True,
                                env=dict([row["Environment"].split("=", 1)], HOME=str(self.home)))
        self.assertEqual((result.stdout, bool(result.stderr)), ("", bool(result.returncode)))  # the log names the reason
        path = self.home / ".config/agent-ops-kit/watch/state.json"
        waiting = json.loads(path.read_text())["outbox"] if path.exists() else []
        return result.returncode, [text for _, text in waiting]

    def test_the_check_leaves_its_message_for_orca(self):
        self.install()
        self.settings(disk_percent=101, caches=[], folders=[])
        self.assertEqual(self.check(), (0, []))
        self.assertTrue(self.state("measured")["items"]["Docker images"][0])
        self.settings(disk_percent=0)
        code, (text,) = self.check()
        self.assertEqual(code, 0)
        self.assertRegex(text, r"^The disk is \d+% full.*\nLargest:\n- Docker build cache: 42 GB")

    def test_a_check_that_hangs_or_fails_is_told_and_fails_its_service(self):
        self.install()
        text = "The daily disk check failed. The reason is in ~/.config/agent-ops-kit/disk-care.log"
        self.tool("docker", "import time\ntime.sleep(20)\n")
        unit = self.home / ".config/systemd/user/agent-ops-disk-check.service"
        unit.write_text(unit.read_text().replace(" 1h ", " 1s "))
        self.assertEqual(self.check(), (1, [text]))
        self.settings(sample=1)
        self.assertEqual(self.check(), (1, [text] * 2))


if __name__ == "__main__":
    unittest.main()
