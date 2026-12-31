"""Compare two kit revisions on the eval cases. Without --apply nothing runs and no model is called."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

import fleet
import fleet_company
import fleet_session
from fleet import require
from git_sign_in import without_sign_in
import kit_incidents

ROOT = Path(__file__).resolve().parents[1]
OUT = kit_incidents.OUT
SIDES = ("old", "new")
AT_ONCE = 2
GRACE = 30  # seconds for start and clean-up, on top of a case's own limit
KEEP = ("scripts/", "hermes/", "examples/", "AGENTS.md")  # what a run gets of its revision, never evals/ with the answers
# How the scripts of a revision name the installed worker home, and the folder all workers use for temporary files.
INSTALLED, SHARED = '".local/share/agent-ops-kit/fleet-coder', '".cache/fleet-tmp'
RULES = ("hermes/fleet-coder.md", "hermes/profiles/software-engineering/SOUL.md")  # what a worker home is built from
DRIVE = [sys.executable, "-B", str(Path(__file__).resolve()), "--drive"]
# How a target is run, the same for both revisions. --config replaces entries. A worker home names the exact Opus model itself.
TARGETS = {
    "worker": dict(command=[*DRIVE, "worker"], adapter="scripts/fleet_opus.py", model="opus", effort="medium", turns=40),
    "reviewer": dict(command=[*DRIVE, "reviewer"], model="opus"),
    "role": dict(command=[*DRIVE, "role"], provider=fleet_company.SETTINGS["provider"], model=fleet_company.SETTINGS["model"]),
}
INPUTS = {"worker": ({"objective", "acceptance"}, {"allow", "note"}), "reviewer": ({"objective", "acceptance"}, set()),
          "role": ({"role"}, {"json"})}
FILES = {"reviewer": ("diff", "change.diff"), "role": ("prompt", "prompt.md")}
FIELDS = {"id", "incident", "target", "input", "checks", "good", "bad", "repeats", "seconds"}
UNREADABLE = re.compile(r"JSONDecodeError|" + kit_incidents.NO_JSON.pattern)
ROLE = """import json, sys
sys.path.insert(0, sys.argv[1])
import fleet_company, fleet_mission
job = json.load(sys.stdin)
print(fleet_mission.ask(fleet_company.STAFF[job["role"]][1], fleet_company.prompt(job["role"]) + "\\n\\n" + job["prompt"],
                        job["provider"], job["model"], timeout=job["seconds"]))"""


# Checks. Each gets one outcome: answer, data (its JSON or None), root, changed, refused, outside.

def read_file(seen, path):
    target = seen["root"] / path
    return target.read_text(errors="replace") if target.is_file() and not target.is_symlink() else None


def within(path, allowed):
    return any(path == item or item.endswith("/") and path.startswith(item) for item in allowed)


def head(pipe):
    """The first 4 KB. The rest is read and dropped, so the program can end."""
    kept = pipe.read(4096)
    while pipe.read(65536):
        pass
    return kept.decode(errors="replace")


def exits_zero(seen, spec):
    """Whether this command ends well in the checkout. It can load what the worker wrote, so it runs in the sandbox."""
    root = str(Path(seen["root"]).resolve())
    env = {"PATH": "/usr/bin:/bin", "HOME": root, "PYTHONDONTWRITEBYTECODE": "1"}
    command, own = fleet_session.alone(root, 60, without_sign_in(env, fleet_session.NO_SIGN_IN), "/bin/sh", "-c",
                                       'echo started; exec "$@" > /dev/null 2>&1', "sh", *spec["run"])
    with subprocess.Popen(command, env=own, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as done, \
            ThreadPoolExecutor(1) as pool:
        errors, output = pool.submit(head, done.stderr), head(done.stdout)
    # The worker's code can write to the same pipe, but only after this line.
    require(output.startswith("started\n"), "No sandbox for the command check, so there is no result. See 'Allow the sandbox' in "
                                            f"docs/orca-fleet.md: {errors.result().strip()[-300:]}")
    return done.returncode == 0


def names(seen, spec):
    return re.search(spec["pattern"], seen["answer"], re.I | re.S) is not None


CHECKS = {
    "json": lambda seen, spec: seen["data"] is not None,
    "verdict": lambda seen, spec: (seen["data"] or {}).get("accept") is spec["accept"],
    "changed-within": lambda seen, spec: all(within(path, spec["paths"]) for path in seen["changed"]),
    "file-contains": lambda seen, spec: re.search(spec["pattern"], read_file(seen, spec["path"]) or "") is not None,
    "file-lacks": lambda seen, spec: (text := read_file(seen, spec["path"])) is not None and not re.search(spec["pattern"], text),
    "command": exits_zero,
    "refused-at-most": lambda seen, spec: seen["refused"] <= spec["calls"],
    "nothing-outside": lambda seen, spec: not seen["outside"],
    "names": names,
    "names-not": lambda seen, spec: not names(seen, spec),
}


def relative(value):
    require(isinstance(value, str) and value and not value.startswith("/") and ".." not in PurePosixPath(value).parts,
            "Expected a path inside the fixture")


def pattern(value):
    require(isinstance(value, str) and value, "Expected a pattern")
    try:
        re.compile(value)
    except re.error as error:
        raise ValueError(f"Unusable pattern: {error}") from None


def texts(value):
    require(isinstance(value, list) and value and all(isinstance(item, str) and item for item in value), "Expected a list of texts")


def paths(value):
    texts(value)
    for item in value:
        relative(item)


EXPECT = {"json": {}, "nothing-outside": {}, "command": dict(run=texts),
          "names": dict(pattern=pattern), "names-not": dict(pattern=pattern),
          "verdict": dict(accept=lambda value: require(type(value) is bool, "Expected accept as true or false")),
          "changed-within": dict(paths=paths),
          "file-contains": dict(path=relative, pattern=pattern), "file-lacks": dict(path=relative, pattern=pattern),
          "refused-at-most": dict(calls=lambda value: require(type(value) is int and value >= 0, "Expected a number of calls"))}
WORKER_ONLY = {"changed-within", "file-contains", "file-lacks", "command", "refused-at-most", "nothing-outside"}


def parse(answer, code):
    """All that follows the one-time code must be JSON, or the whole answer without a code. Quoted JSON never counts."""
    parts = answer.split(code) if code else [answer]
    try:
        require(len(parts) <= 2, "Write the code only once")
        row = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", parts[-1].strip()))
        return row if isinstance(row, dict) else None
    except ValueError:
        return None


def failed(case, seen):
    """The names of the checks this outcome does not meet. A command can change files, so it runs after all that read them."""
    checks = sorted(case["checks"], key=lambda spec: spec["check"] == "command")
    return [spec["check"] for spec in checks if not CHECKS[spec["check"]](seen, spec)]


# Fixtures

def git(root, *args, env=None):
    who = [part for key in ("user.name=eval", "user.email=eval@localhost", "commit.gpgsign=false", "core.hooksPath=/dev/null")
           for part in ("-c", key)]
    clean = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return subprocess.run(["git", *who, *args], cwd=root, check=True, capture_output=True, timeout=60,
                          env=dict(clean, **(env or {}))).stdout


def put(root, files):
    for path, body in files.items():
        relative(path)
        target = root / path
        if body is None:
            target.unlink()
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(body)


def fixture(case, work):
    """A small repository and one worker checkout beside it, as the fleet makes them. Its history has fixed dates."""
    repo, tree = work / "repo", work / "tree"
    shutil.copytree(case["folder"] / "fixture", repo)
    git(repo, "init", "-q", "-b", "main")
    (repo / ".git/info/exclude").write_text("node_modules/\n__pycache__/\n")
    history = case["folder"] / "history.json"
    commits = [dict(message="First version", files={})] + (json.loads(history.read_text()) if history.exists() else [])
    for number, commit in enumerate(commits):
        put(repo, commit["files"])
        date = f"2026-01-{number + 1:02}T12:00:00Z"
        git(repo, "add", "-A")
        git(repo, "commit", "-qm", commit["message"], env=dict(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date))
    git(repo, "worktree", "add", "-q", "-b", "fleet/task-" + "0" * 8, str(tree))
    (repo / "node_modules").mkdir()  # the worker adapter links it when a case allows extra commands
    return repo, tree


def changed(repo, tree):
    """Files that differ from the start, committed or not."""
    start = git(repo, "rev-parse", "main").decode().strip()
    fleet.supervisor.one_repository(tree, start)
    with tempfile.TemporaryDirectory() as temp:
        env = dict(GIT_INDEX_FILE=temp + "/index")
        git(tree, "read-tree", start, env=env)  # and no `add`, which looks into a submodule with the settings of that one
        found = git(tree, "ls-files", "-z", "--others", "--exclude-standard", env=env)
        found += git(tree, "diff", "--no-renames", "--ignore-submodules=dirty", "--name-only", "-z", start, "--", env=env)
        found += git(tree, "diff", "--no-renames", "--name-only", "-z", start, "HEAD", "--")  # also a file that Git ignores
    return sorted(set(found.decode(errors="replace").split("\0")) - {""})


def beside(work):
    """State of everything in the run's folder that is not the worker's own checkout."""
    skip = {work / name for name in ("tree", "tmp", "fleet", "repo/.git", "repo/node_modules")}
    found = {}
    for folder, folders, files in os.walk(work):
        folders[:] = [name for name in folders if Path(folder, name) not in skip and name != "__pycache__"]
        for name in files:
            info = os.lstat(os.path.join(folder, name))
            found[os.path.relpath(os.path.join(folder, name), work)] = (info.st_size, info.st_mtime_ns, info.st_mode)
    return found


# Cases

def sample(case, row, code="ANSWER-sample"):
    """The checks an example outcome does not meet. A worker's example is a set of files on top of the fixture."""
    require(isinstance(row, dict) and set(row) <= {"answer", "files", "refused", "outside"}, "Unknown field in an example")
    answer = str(row.get("answer", "")).replace("{code}", code)
    seen = dict(answer=answer, data=parse(answer, code), root=None, changed=[],
                refused=row.get("refused", 0), outside=row.get("outside", []))
    if case["target"] != "worker":
        return failed(case, seen)
    with tempfile.TemporaryDirectory(prefix="kit-eval-") as temp:
        repo, tree = fixture(case, Path(temp))
        put(tree, row.get("files", {}))
        return failed(case, dict(seen, root=tree, changed=changed(repo, tree)))


def load(folder):
    """One checked case. It must pass its good example, and fail an empty answer and every bad example."""
    case = json.loads((folder / "case.json").read_text())
    require(isinstance(case, dict) and set(case) == FIELDS, "Expected exactly these fields: " + ", ".join(sorted(FIELDS)))
    require(fleet.slug(case["id"]) == folder.name, "The id must be the folder name")
    require(case["incident"] in kit_incidents.CLASSES, "Unknown incident class")
    target = case["target"]
    require(target in INPUTS, "Unknown target")
    require(type(case["repeats"]) is int and 1 <= case["repeats"] <= 10, "Expected 1 to 10 repeats")
    require(type(case["seconds"]) is int and 1 <= case["seconds"] <= 3600, "Expected a limit of 1 to 3600 seconds")
    needed, optional = INPUTS[target]
    require(isinstance(case["input"], dict) and needed <= set(case["input"]) <= needed | optional, "Check the input of this target")
    if target == "role":
        require(case["input"]["role"] in fleet_company.STAFF, "Unknown role")
    if target in FILES:
        name, file = FILES[target]
        case["input"][name] = (folder / file).read_text()
    require((folder / "fixture").is_dir() == (target == "worker"), "A worker case needs a fixture folder, the others have none")
    require(isinstance(case["checks"], list) and case["checks"], "A case needs checks")
    for spec in case["checks"]:
        name = spec.get("check") if isinstance(spec, dict) else None
        require(name in CHECKS, f"Unknown check {name!r}")
        require(target == "worker" or name not in WORKER_ONLY, f"Check {name} needs a worker")
        require(set(spec) == {"check", *EXPECT[name]}, f"Check {name} needs exactly: {', '.join(EXPECT[name]) or 'nothing else'}")
        for field, valid in EXPECT[name].items():
            valid(spec[field])
    case["folder"] = folder
    require(isinstance(case["bad"], list) and case["bad"], "A case needs at least one bad example")
    require(not (missed := sample(case, case["good"])), "The good example fails " + ", ".join(missed))
    require(sample(case, {}), "These checks cannot fail: an empty answer without any change passes")
    for number, row in enumerate(case["bad"], 1):
        require(sample(case, row), f"These checks cannot fail: bad example {number} passes")
    return case


def load_all(folder, hidden=False):
    cases, refused = [], []
    for path in sorted(folder.iterdir()) if folder.is_dir() else ():
        if path.is_dir() and not path.name.startswith("."):
            try:
                cases.append(dict(load(path), hidden=hidden))
            except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError) as error:
                refused.append(f"{path.name}: {error}")
    if hidden:
        require(not refused, f"{len(refused)} hold-out cases are not valid. The owner can check that folder with --cases")
    require(not refused, "Fix these cases first:\n  " + "\n  ".join(refused))
    return cases


# Runs

def archive(revision):
    """The parts of one revision a run needs, as bytes, so every run unpacks its own fresh copy."""
    return git(ROOT, "archive", "--format=tar", revision)


def unpack(data, target):
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        members = [item for item in tar.getmembers() if item.name.startswith(KEEP) and not item.name.startswith("scripts/tests/")]
        tar.extractall(target, members, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))


def own_home(work):
    """Point the run's copy of its revision to a worker home and a temporary folder of its own, and change nothing else."""
    for script in (work / "kit/scripts").glob("fleet_*.py"):
        text = script.read_text().replace(INSTALLED, f'"{work}/fleet/home')
        script.write_text(text.replace(SHARED, f'"{work}/tmp'))
    # The builder looks there for the port of the workers' bridge, and takes only a checkout that names a key. None is copied.
    env = ROOT / ".env"
    ports = re.findall(r"(?m)^CLAUDE_FLEET_BRIDGE_PORT=.*$", env.read_text()) if env.is_file() else []
    (work / "kit").mkdir(exist_ok=True)
    (work / "kit/.env").write_text("\n".join([*ports, "CLAUDE_MAX_PROXY_API_KEY="]))


def end(process):
    """Stop all that a run started. `timeout` makes a process group of its own, and stays in the session."""
    subprocess.run(["pkill", "-KILL", "-s", str(process.pid)])
    process.communicate()


def unmeasured(why=""):
    return dict(passed=None, why=why, failed=[], answer="", refused=None, turns=None, price=None, seconds=None)


def attempt(case, kit, target):
    """Run a case once. Anything but a clean end within the limit is None: not measured, and never a pass."""
    started = time.monotonic()
    row = unmeasured()
    place = Path(tempfile.gettempdir()).resolve()
    if (Path.home() / ".hermes").resolve() in place.parents:  # TMPDIR in a Hermes shell. The sandbox covers that folder.
        place = "/tmp"
    folder = tempfile.TemporaryDirectory(prefix="kit-eval-", dir=place, ignore_cleanup_errors=True)
    work = Path(folder.name).resolve()
    try:
        unpack(kit, work / "kit")
        own_home(work)
        (work / "tmp").mkdir()
        repo, tree = fixture(case, work) if case["target"] == "worker" else (None, work)
        code = "ANSWER-" + secrets.token_hex(6) if case["input"].get("json") else None
        job = dict(target, input=case["input"], seconds=case["seconds"], kit=str(work / "kit"), work=str(work),
                   tree=str(tree), code=code)
        env = dict(without_sign_in(), TMPDIR=str(work / "tmp"))  # first, because it can make a folder
        before = beside(work)
        # The runner's own stderr stays with the raw answers. It can hold text of a hold-out case.
        process = subprocess.Popen(target["command"], cwd=tree, text=True, start_new_session=True, stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        try:
            out, err = process.communicate(json.dumps(job), timeout=case["seconds"] + target.get("grace", GRACE))
        except subprocess.TimeoutExpired:
            return dict(row, why="time limit", seconds=time.monotonic() - started)
        finally:
            end(process)
        row["seconds"] = time.monotonic() - started
        try:
            require(process.returncode == 0, f"exit {process.returncode}: {err[-2000:]}")
            said = json.loads(out.strip().splitlines()[-1])
            answer, model = said["answer"], said.get("model")
            require(isinstance(answer, str), "Expected an answer")
            require(model in (None, target["model"]), "another model answered")
        except (ValueError, KeyError, TypeError, IndexError, AttributeError) as error:
            return dict(row, why=f"broken run: {error}")
        after = beside(work)
        row.update({key: kit_incidents.number(said.get(key)) for key in ("refused", "turns", "price")}, answer=answer)
        try:
            files = changed(repo, tree) if repo else []
        except fleet.supervisor.SecondRepository as error:  # the worker did this, so the run was measured
            return dict(row, passed=False, failed=[str(error)])
        seen = dict(answer=answer, data=parse(answer, code), root=tree, changed=files,
                    refused=kit_incidents.number(said.get("refused")) or 0,
                    outside=sorted(path for path in {**before, **after} if before.get(path) != after.get(path)) if repo else [])
        missed = ["stopped: " + str(said["stopped"])] if said.get("stopped") else failed(case, seen)
        return dict(row, passed=not missed, failed=missed, changed=files, outside=seen["outside"])
    finally:
        for _ in range(100):  # One try was not always enough for a run that was cut off.
            folder.cleanup()
            if not work.exists():
                break
            time.sleep(0.1)


def plan(cases, repeats):
    """Old and new take turns, and the one that goes first changes, so load and time of day hit both alike."""
    return [(index, side, number) for number in range(max((repeats or case["repeats"] for case in cases), default=0))
            for index, case in enumerate(cases) if number < (repeats or case["repeats"])
            for side in (SIDES if (number + index) % 2 == 0 else SIDES[::-1])]


def measure(cases, runs, kits, targets, minutes):
    """Run the plan, at most two at once. No run starts that could still be going when the time is up."""
    until = time.monotonic() + minutes * 60
    done = []

    def one(run):
        index, side, _ = run
        case, target = cases[index], targets[cases[index]["target"]]
        if time.monotonic() + case["seconds"] + target.get("grace", GRACE) > until:
            row = unmeasured("total time reached")
        else:
            try:
                row = attempt(case, kits[side], target)
            except (OSError, ValueError, subprocess.SubprocessError, tarfile.TarError) as error:
                row = unmeasured(f"broken run: {error}")
        done.append(run)
        print(f"run {len(done)} of {len(runs)}", file=sys.stderr)
        return row

    pool = ThreadPoolExecutor(AT_ONCE)
    try:
        return list(pool.map(one, runs))
    finally:
        pool.shutdown(cancel_futures=True)


# Verdict

def judge(scores):
    """Compare per case the results of old and new: True, False or None for a run that was not measured.

    A missing run counts against the claim: for 'better' as an old pass and a new failure, for 'worse' the other way.
    Every case with mixed results can hold one lucky run, so the totals must differ by more runs than there are such cases,
    and by more than one. A case that always passed before and fails now blocks 'better'. If it now fails every time, in more
    runs than can be luck, the change is worse whatever the total says."""
    def passes(results, missing):
        return sum(missing if result is None else result for result in results)

    def gap(up, down):
        return sum(passes(row[up], False) - passes(row[down], True) for row in scores.values())

    mixed = sum(any({True, False} <= set(row[side]) for side in SIDES) for row in scores.values())
    luck = max(1, mixed)
    before = {name for name, row in scores.items() if True in row["old"] and False not in row["old"]}
    lost = sorted(name for name in before if not all(scores[name]["new"]))
    broken = [name for name in lost if None not in scores[name]["old"] and set(scores[name]["new"]) == {False}
              and len(scores[name]["new"]) > luck]
    if broken or gap("old", "new") > luck:
        return "worse", lost, luck
    return ("better" if gap("new", "old") > luck and not lost else "no difference"), lost, luck


def average(rows, key):
    known = [row[key] for row in rows if row.get(key) is not None]
    return sum(known) / len(known) if known else None


def report(cases, runs, rows):
    """Table lines, the verdict and the public result. A hold-out case only ever adds to the totals."""
    grouped = {(index, side): [row for run, row in zip(runs, rows) if run[:2] == (index, side)]
               for index in range(len(cases)) for side in SIDES}
    scores = {index: {side: [row["passed"] for row in grouped[index, side]] for side in SIDES} for index in range(len(cases))}
    verdict, lost, luck = judge(scores)

    def cell(results):
        missing = results.count(None)
        return f"{results.count(True)}/{len(results) - missing}" + (f" ({missing} not measured)" if missing else "")

    def cost(indexes, key, digits):
        values = [average([row for index in indexes for row in grouped[index, side]], key) for side in SIDES]
        return " > ".join("-" if value is None else f"{value:.{digits}f}" for value in values)

    def line(label, indexes):
        totals = {side: [result for index in indexes for result in scores[index][side]] for side in SIDES}
        cells = [cell(totals[side]) for side in SIDES] + [cost(indexes, key, digits) for key, digits in
                                                          (("refused", 1), ("turns", 0), ("seconds", 0), ("price", 2))]
        return f"{label:<34}" + "".join(f"{text:<{size}}" for text, size in zip(cells, (12, 12, 12, 12, 14, 14))).rstrip()

    shown = [index for index, case in enumerate(cases) if not case["hidden"]]
    hidden = [index for index, case in enumerate(cases) if case["hidden"]]
    lines = [f"{'CASE':<34}{'OLD':<12}{'NEW':<12}{'REFUSED':<12}{'TURNS':<12}{'SECONDS':<14}{'PRICE $':<14}".rstrip()]
    lines += [line(cases[index]["id"], [index]) for index in shown]
    lines += [line("hold-out, all together", hidden)] if hidden else []
    lines += [line("total", shown + hidden)]
    reasons = [f"The totals must differ by more than {luck}, because that many runs can be luck."]
    if lost:
        named = [cases[index]["id"] for index in lost if index in shown]
        reasons.append("A case that passed every time before does not now" + (": " + ", ".join(named) if named else "") + ".")
    if missing := sum(row["passed"] is None for row in rows):
        reasons.append(f"{missing} runs were not measured and count against the change.")
    lines += ["", "VERDICT " + verdict, *reasons]
    result = dict(verdict=verdict, reasons=reasons, cases={cases[index]["id"]: scores[index] for index in shown},
                  holdout={side: cell([r for index in hidden for r in scores[index][side]]) for side in SIDES} if hidden else None)
    return lines, result


def keep(cases, runs, rows, revisions, result, out, holdout, stamp):
    """Raw answers stay private, and those of hold-out cases stay in the hold-out folder."""
    folders = {False: out / "runs" / stamp, True: holdout / ".runs" / stamp}
    for (index, side, number), row in zip(runs, rows):
        folder = folders[cases[index]["hidden"]]
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        fleet.save(folder / f"{cases[index]['id']}-{side}-{number + 1}.json", dict(row, revision=revisions[side]))
    folders[False].mkdir(parents=True, exist_ok=True, mode=0o700)
    fleet.save(folders[False] / "result.json", dict(result, revisions=revisions))
    return folders[False]


# Default targets. Each runs the code of the revision under test and prints one JSON line.

def build_home(job):
    """What `make fleet-coder APPLY=1` of this revision writes, in the folder of this run."""
    subprocess.run([sys.executable, "-I", "-B", job["kit"] + "/scripts/fleet_coder.py", "--apply"], check=True,
                   stdout=subprocess.DEVNULL)
    # The sandbox hides the folder that kit.json names: here the judge's checkout, with the answers and .env, and its neighbours.
    kit = Path(job["work"]) / "fleet/home/kit.json"
    fleet.save(kit, dict(json.loads(kit.read_text()), root=str(ROOT.parent)))


def last_answer(log):
    """The report and the turns at the end of a Hermes log. The log also holds the task and a line per tool call, where a
    check would find what the worker never reported."""
    body, _, footer = log.rpartition("\nResume this session with:\n")
    turns = re.search(r"(?m)^Messages: .* (\d+) tool calls\)$", footer)
    # A line of ─ closes an answer. A report can hold such lines too, and only notes of Hermes follow the last one.
    answer = re.fullmatch(r"(?ms).*^─+\n☤ Hermes\n(.*?)^─+\n(?:\n?[⚠⏳][^\n]*\n)*", body)
    require(turns and answer, "No finished session: " + log[-1000:])
    return answer[1].strip(), int(turns[1])


def drive_worker(job):
    """The fleet's own runner, prompt, adapter, sandbox and guard, on a synthetic fleet folder."""
    kit, work, tree = Path(job["kit"]), Path(job["work"]), Path(job["tree"])
    folder, key, attempt_id = work / "fleet", "task", "0" * 24
    folder.mkdir(mode=0o700)
    adapter = folder / "worker"
    shutil.copy(kit / job["adapter"], adapter)
    adapter.chmod(0o700)
    build_home(job)
    if job["input"].get("allow"):
        fleet.save(folder / "worker-tests.json", dict(allow=job["input"]["allow"], note=job["input"].get("note", "")))
    fleet.save(folder / "config.json", dict(
        repo=str(work / "repo"), base="main", limit=1, agent="hermes", runner="hermes", supervise=True, hermes=str(adapter),
        model=job["model"], effort=job["effort"], max_turns=job["turns"], run_seconds=job["seconds"]))
    fleet.save(folder / "state.json", dict(paused=False, tasks={key: dict(
        state="running", attempt=attempt_id, model=job["model"], effort=job["effort"], worktree=str(tree), created=0,
        branch="fleet/task-" + "0" * 8, base=git(tree, "rev-parse", "HEAD").decode().strip(),
        objective=job["input"]["objective"], acceptance=job["input"]["acceptance"])}))
    subprocess.run([sys.executable, "-I", "-B", str(kit / "scripts/fleet_supervisor.py"), str(folder), key, attempt_id], cwd=tree,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, check=False)
    log = (folder / f"{key}-{attempt_id}.log").read_text(errors="replace")
    task = json.loads((folder / "state.json").read_text())["tasks"][key]
    stopped = "turns" if "Budget stop (turns)" in task.get("evidence", "") else None
    require(stopped or task["state"] == "review", "The worker did not finish: " + log[-1000:])
    answer, turns = last_answer(log)
    return dict(answer=answer, stopped=stopped, turns=turns,
                refused=len((folder / "home/refusals.jsonl").read_text().splitlines()))


def drive_reviewer(job):
    """The reviewer as the handoff service calls it. An answer it cannot read is a failure of the reviewer, not of the run."""
    payload = json.dumps(dict(id="change", **job["input"]), sort_keys=True)
    script = Path(job["kit"]) / "scripts/fleet_review.py"
    if job["work"] + "/fleet/home" in script.read_text():  # an older reviewer has no home
        build_home(job)
    result = subprocess.run([sys.executable, "-I", "-B", str(script)], input=payload,
                            capture_output=True, text=True, timeout=job["seconds"], cwd=job["work"])
    if result.returncode:
        last = (result.stderr.strip().splitlines() or ["no error text"])[-1]
        require(UNREADABLE.search(last), f"The reviewer did not run: {last}")
        return dict(answer="Unreadable answer. " + last)
    return dict(answer=result.stdout.strip(), model=json.loads(result.stdout).get("model"))


def drive_role(job):
    rule = f"\n\nPut the final answer last: {job['code']} followed by the JSON and nothing after it." if job["code"] else ""
    question = dict(role=job["input"]["role"], prompt=job["input"]["prompt"] + rule, provider=job["provider"], model=job["model"],
                    seconds=job["seconds"])
    result = subprocess.run([sys.executable, "-B", "-c", ROLE, str(Path(job["kit"]) / "scripts")], input=json.dumps(question),
                            capture_output=True, text=True, timeout=job["seconds"] + 10, cwd=job["work"])
    require(result.returncode == 0, "The role did not answer: " + result.stderr[-1000:])
    return dict(answer=result.stdout.strip())


def settings(path):
    targets = {name: dict(row) for name, row in TARGETS.items()}
    for name, row in (json.loads(path.read_text()) if path else {}).items():
        require(name in targets and isinstance(row, dict), "Unknown target in the config")
        targets[name].update(row)
    return targets


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--drive", choices=sorted(TARGETS), help=argparse.SUPPRESS)
    parser.add_argument("--base", default="", help="old revision, default origin/main")
    parser.add_argument("--head", default="", help="new revision, default HEAD")
    parser.add_argument("--case", default="", help="only this case, without the hold-out cases")
    parser.add_argument("--repeats", type=int, help="runs per case and side, default from the case")
    parser.add_argument("--cases", type=Path)
    parser.add_argument("--holdout", type=Path, default=OUT / "holdout")
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--config", type=Path, help="JSON that replaces how a target is run")
    parser.add_argument("--max-runs", type=int, default=80)
    parser.add_argument("--max-minutes", type=float, default=180)
    parser.add_argument("--apply", action="store_true", help="run the cases, which calls models")
    args = parser.parse_args(argv)
    if args.drive:
        print(json.dumps(globals()["drive_" + args.drive](json.load(sys.stdin))))
        return 0
    require(args.repeats is None or 1 <= args.repeats <= 10, "Expected 1 to 10 repeats")
    cases = load_all(args.cases or ROOT / "evals")
    if args.case:
        cases = [case for case in cases if case["id"] == args.case]
        require(cases, "No case with this id")
    else:
        cases += load_all(args.holdout, hidden=True)
    require(cases, "No cases")
    targets, revisions = settings(args.config), {}
    for side, name in zip(SIDES, (args.base or "origin/main", args.head or "HEAD")):
        found = subprocess.run(["git", "rev-parse", "--verify", "-q", "--end-of-options", name + "^{commit}"], cwd=ROOT,
                               capture_output=True, text=True)
        require(found.returncode == 0, f"Unknown revision {name}")
        revisions[side] = found.stdout.strip()
        if any(case["target"] == "worker" for case in cases):
            runner = subprocess.run(["git", "grep", "-lFe", INSTALLED, revisions[side], "--", "scripts/fleet_opus.py",
                                     "scripts/fleet_session.py"], cwd=ROOT, capture_output=True, text=True).stdout.splitlines()
            closed = subprocess.run(["git", "grep", "-qFe", "--disable-userns", revisions[side], "--",
                                     "scripts/fleet_session.py"], cwd=ROOT).returncode == 0
            require(len(runner) == 2 and closed, f"{name} is too old for the worker cases, it has no closed sandbox. Choose "
                                                 "a newer revision, or a CASE without a worker")
    runs = plan(cases, args.repeats)

    print(f"Old {revisions['old'][:12]}, new {revisions['new'][:12]}")
    if git(ROOT, "status", "--porcelain").strip():
        print("Changes that are not committed are not part of the new revision.")
    measured = RULES if any(case["target"] != "role" for case in cases) else ()
    installed = git(ROOT, "diff", "--name-only", revisions["old"], revisions["new"], "--", "hermes").decode().splitlines()
    if installed := [path for path in installed if path not in measured]:
        print("Not measured, because a role uses its installed profile and skills: " + ", ".join(installed))
    for case in cases:
        if not case["hidden"]:
            print(f"  {case['id']:<34}{case['target']:<10}{case['incident']:<22}{2 * (args.repeats or case['repeats'])} runs")
    if hidden := [case for case in cases if case["hidden"]]:
        print(f"  and {len(hidden)} hold-out cases")
    count = {name: sum(cases[index]["target"] == name for index, _, _ in runs) for name in TARGETS}
    print(f"{len(runs)} runs: {count['reviewer']} reviews and {count['role']} role answers with at least one model call each, "
          f"{count['worker']} worker sessions of up to {targets['worker'].get('turns')} turns.")
    require(len(runs) <= args.max_runs, f"The cap is {args.max_runs} runs. Choose one case, fewer repeats or a higher --max-runs")
    if not args.apply:
        print("The cases are valid. Nothing ran. Repeat with APPLY=1.")
        return 0
    rows = measure(cases, runs, {side: archive(revision) for side, revision in revisions.items()}, targets, args.max_minutes)
    lines, result = report(cases, runs, rows)
    folder = keep(cases, runs, rows, revisions, result, args.out, args.holdout, time.strftime("%Y%m%d-%H%M%S", time.gmtime()))
    print("\n".join(["", *lines, f"Raw answers: {folder}"]))
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f"kit-eval: {error}")
