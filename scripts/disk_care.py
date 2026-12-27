"""Keep the disk from filling up: a nightly Docker cleanup, and a daily check that speaks only when needed."""
import argparse
import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

import work_push as work

HOUR, DAY, GB = 3600, 24 * 3600, 1000 ** 3
LABEL = "com.docker.volume.anonymous"
KEEP, KEEP_BYTES = "15gb", 15 * 1024 ** 3
PROC, BUILD = Path("/proc"), {"build", "bake", "--build"}
PATIENCE = 30 * 60  # how long the cleanup waits for a running build
ITEM = 5 * 60  # and the check for one folder
ONCE, AGAIN, WORSE, SHOWN = 20 * HOUR, 7 * DAY - 4 * HOUR, 3, 8
VOLUMES, LAST, MEASURED, SETTINGS = (f"disk-care{name}.json" for name in ("-volumes", "-last", "-measured", ""))
DOCKER = {"Images": "Docker images", "Containers": "Docker containers", "Local Volumes": "Docker volumes",
          "Build Cache": "Docker build cache"}
DEFAULTS = dict(disk="/", caches=["~/.cache"], folders=["/opt/repos"], archive="", leave={},
                disk_percent=85, growth_gb=10, archive_days=90, minutes=20)
# Everything else counts as a network share, also what this list does not know.
LOCAL = {"ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "f2fs", "bcachefs", "jfs", "tmpfs", "overlay"}


class Failed(Exception):
    pass


def place(name):
    return Path.home() / ".config/agent-ops-kit" / name


def load(name):
    try:
        return json.loads(place(name).read_text())
    except FileNotFoundError:
        return {}
    except ValueError as error:
        raise Failed(f"{name} is not valid JSON: {error}")


def save(name, data):
    new = place(name).with_suffix(".new")
    new.write_text(json.dumps(data))
    os.replace(new, place(name))


def run(*args, seconds):
    """Exit code, output and errors, or None after the time limit, also when a dead disk keeps the process alive."""
    process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, errors="surrogateescape", env=dict(os.environ, LC_ALL="C"))
    try:
        out, err = process.communicate(timeout=seconds)
    except subprocess.TimeoutExpired:
        process.kill()
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.communicate(timeout=5)
        return None
    return process.returncode, out, err


def docker(*args, seconds=600):
    result = run("docker", *args, seconds=seconds)
    if result is None:
        raise Failed(f"docker {' '.join(args[:2])} took longer than {seconds // 60} minutes")
    if result[0]:
        raise Failed(f"docker {' '.join(args[:2])} failed: {result[2].strip()[-300:]}")
    return result[1]


def categories():
    return {row["Type"]: row for row in map(json.loads, docker("system", "df", "--format", "{{json .}}").splitlines())}


def number(text):
    """Bytes of a size as Docker prints it, for example 7.655GB or 8.05GB (29%)."""
    match = re.match(r"([\d.]+)([kMGTP]?)B", text)
    return float(match[1]) * 1000 ** " kMGTP".index(match[2] or " ") if match else 0


def size(count):
    return f"{count / GB:.{0 if count >= 10 * GB else 1}f} GB" if count >= GB / 10 else f"{count / 1000 ** 2:.0f} MB"


def day(when):
    return time.strftime("%-d %b", time.localtime(when))


# The nightly cleanup


def leftovers(rows):
    """Volumes without a name of their own that no container uses, not even a stopped one."""
    return {row["Name"]: number(row["Size"]) for row in rows
            if re.fullmatch(r"[0-9a-f]{64}", row["Name"]) and row["Links"] == "0"
            and LABEL in [label.partition("=")[0] for label in row["Labels"].split(",")]}


def volumes(apply, now):
    unused = leftovers(json.loads(docker("system", "df", "-v", "--format", "{{json .}}"))["Volumes"] or [])
    known = load(VOLUMES)
    # Docker does not record when a volume became unused. One that is used again or gone drops out here.
    seen = {name: min(known.get(name, now), now) for name in unused}
    old = [name for name in seen if now - seen[name] >= DAY]
    if not apply:
        print(f"Volumes: would delete {len(old)} ({size(sum(unused[name] for name in old))}), "
              f"{len(seen) - len(old)} more are not known to be unused for 24 hours")
        return
    gone, refused = [], []
    for name in old:
        try:
            docker("volume", "rm", name)
            gone.append(name)
        except Failed as error:
            if "Error response from daemon" not in str(error):  # Docker did not refuse, it is broken
                raise
            refused.append(f"Docker refused volume {name[:12]}: {error}")
        del seen[name]
    save(VOLUMES, seen)
    print(f"Volumes: deleted {len(gone)}, freed {size(sum(unused[name] for name in gone))}, "
          f"{len(seen)} are not unused for 24 hours yet", *refused, sep="\n")


def building():
    """Whether an image build runs on this computer."""
    # The process list shows every build started with docker, Buildx or Compose, and reading it cannot hurt Docker.
    # Never ask BuildKit for its build history instead: that crashed Docker 28.2.2 with all its containers. A build
    # that a program sends straight to the socket stays unseen.
    for process in PROC.glob("[0-9]*"):
        with contextlib.suppress(OSError):  # it just ended
            tool, *words = (process / "cmdline").read_bytes().decode(errors="replace").split("\0")
            tool = os.path.basename(tool)
            if tool == "docker-buildx" or tool in ("docker", "docker-compose") and BUILD.intersection(words):
                return True
    return False


def cache(apply):
    """Whether the build cache is down to its limit."""
    waited = 0
    while building():
        if not apply or waited >= PATIENCE:
            print("Build cache: left alone, an image build is running")
            return False
        time.sleep(60)
        waited += 60
    if not apply:
        total = number(categories()["Build Cache"]["Size"])
        print(f"Build cache: would free about {size(max(0, total - KEEP_BYTES))} of {size(total)}")
        return False
    out = docker("builder", "prune", "-af", "--max-used-space", KEEP, seconds=3600)
    total = re.search(r"^Total:\s+(\S+)", out, re.M)
    print(f"Build cache: freed {size(number(total[1]) if total else 0)}, the newest {KEEP} stay")
    return True


def clean(apply):
    now = time.time()
    print(time.strftime("%F %R", time.localtime(now)), "cleanup" if apply else "preview, nothing is deleted")
    with place("disk-care.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Failed("Another cleanup is running")
        last = load(LAST)
        if apply:
            save(LAST, dict(last, started=now))  # without a later `ok` the check reports a failure, also after a kill
        volumes(apply, now)  # first, so that waiting for a build does not shift the 24 hours
        done = cache(apply)
        if apply:
            save(LAST, dict(started=now, ok=time.time(), cache=time.time() if done else last.get("cache")))


def cleanup_problem(since, now):
    """What is wrong with the nightly cleanup. `since` is the first check, for a cleanup that never ran."""
    last = load(LAST)
    if last.get("started", 0) > last.get("ok", 0):
        with place("disk-care.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return ""  # still running
        return f"The nightly Docker cleanup of {day(last['started'])} failed. See ~/.config/agent-ops-kit/disk-care.log"
    for name, text in (("ok", "has not run"), ("cache", "could not clean the build cache")):
        if now - (last.get(name) or since) > 3 * DAY:
            return f"The nightly Docker cleanup {text} since {day(last.get(name) or since)}"
    return ""


# The daily check


def mounts():
    """File system type of every mount point. The kernel answers this without asking a server."""
    rows = {}
    for line in Path("/proc/self/mountinfo").read_text(errors="surrogateescape").splitlines():
        left, right = line.split(" - ", 1)
        rows[re.sub(r"\\(\d{3})", lambda code: chr(int(code[1], 8)), left.split()[4])] = right.split()[0]
    return rows


def remote(path, table):
    points = [point for point in table if path == point or path.startswith(point.rstrip("/") + "/")]
    return table[max(points, key=len)] not in LOCAL


def tree(path, changed, seconds):
    """Size and last change of one folder. Changes inside .git do not count, because a fetch is not work."""
    found = run("du", "-x", "-a", "-d1", "-B1", "-0", "--time", "--time-style=+%s", "--", path, seconds=seconds)
    rows = [row.split("\t", 2) for row in found[1].split("\0") if row] if found else []
    if not rows or rows[-1][2] != path:
        return dict(size=None)
    return dict(size=int(rows[-1][0]), least="Permission denied" in found[2],
                changed=max([changed, *(int(when) for _, when, name in rows[:-1] if name != path + "/.git")]))


def folder(root, end, table):
    """The folder as `path/` and its direct children. A size of None means not measured, never empty."""
    def left(most):
        return max(0, min(most, end - time.monotonic()))
    shown = os.path.expanduser(root).rstrip("/")
    if remote(shown, table):
        return {}
    found = run("realpath", "-e", "--", shown, seconds=left(10))
    path = found[1].rstrip("\n") if found and not found[0] else None
    if path and remote(path, table):
        return {}
    found = path and run("find", path, "-mindepth", "1", "-maxdepth", "1", "-printf", r"%y %b %T@ %f\0",
                         seconds=left(60))
    if not found or found[0]:
        return {shown + "/": dict(size=None)}
    items = {}
    for row in found[1].split("\0")[:-1]:
        kind, blocks, changed, name = row.split(" ", 3)
        if kind == "f":
            item = dict(size=int(blocks) * 512, changed=float(changed))
        elif kind == "d" and f"{path}/{name}" not in table:  # another file system is mounted there
            item = tree(f"{path}/{name}", float(changed), left(ITEM))
        else:
            continue
        items[f"{shown}/{name}"] = dict(item, path=f"{path}/{name}", root=shown + "/")
    sizes = [item["size"] for item in items.values()]
    return items | {shown + "/": dict(size=None if None in sizes else sum(sizes), listed=True)}


def measure(settings, table):
    try:
        rows = categories()
        items = {name: dict(size=number(rows[kind]["Size"]), free=number(rows[kind]["Reclaimable"]), docker=True)
                 for kind, name in DOCKER.items()}
    except (Failed, OSError, ValueError, KeyError):
        items = {name: dict(size=None, docker=True) for name in DOCKER.values()}
    end = time.monotonic() + settings["minutes"] * 60
    for kind in ("caches", "folders"):
        for root in settings[kind]:
            items |= {key: dict(item, cache=kind == "caches") for key, item in folder(root, end, table).items()}
    return items


def growth(items, old, at, limit):
    """What grew by more than the limit, as key -> (bytes, since). Folders inside a listed folder explain its growth."""
    grew, inside = {}, {}
    for key, item in sorted(items.items(), key=lambda row: row[0].endswith("/")):
        if key in old:
            before = old[key]
        else:  # a new folder grew from nothing, but only when its parent was listed before
            before = [0, at] if item.get("root") in old else None
        if item["size"] is None or before is None:
            continue
        more = item["size"] - before[0] - inside.get(key, 0)
        if more > limit:
            grew[key] = more, before[1]
            inside[item.get("root")] = inside.get(item.get("root"), 0) + more
    return grew


def remember(items, old, now):
    """The new comparison values. What was not measured keeps its old one."""
    unlisted = tuple(key for key, item in items.items() if key.endswith("/") and not item.get("listed"))
    kept = {key: value for key, value in old.items() if key.startswith(unlisted)}
    return kept | {key: old.get(key) if item["size"] is None else [item["size"], now] for key, item in items.items()}


def due(news, percent, told, now):
    """Unchanged news is repeated after 7 days. Sooner with other news, or when the disk is 3 points fuller."""
    return bool(news) and (not told or bool(news - set(told["news"])) or now - told["at"] >= AGAIN
                           or "disk" in news and percent >= told["percent"] + WORSE)


def label(key):
    """A name that is safe to print in a chat."""
    if key in DOCKER.values():
        return key
    home = str(Path.home())
    key = "~" + key[len(home):] if key.startswith(home + "/") else key
    return "`" + "".join(c if c.isprintable() and c != "`" else "?" for c in key.rstrip("/")) + "`"


def unsaved(path, table):
    """What a Git checkout would lose."""
    if not os.path.lexists(path + "/.git"):
        return ""
    found = []
    try:
        if any(point.startswith(path + "/") and kind not in LOCAL for point, kind in table.items()):
            found.append("changed files not checked, a network folder is inside")
        elif files := work.git(path, "-c", "core.fsmonitor=false", "status", "--porcelain", "--ignore-submodules=dirty",
                               seconds=60).splitlines():
            found.append(f"{len(files)} changed files")
        if os.path.lexists(path + "/.gitmodules"):  # Their settings can name a program, and Git would start it.
            found.append("submodules not checked")
        # A linked worktree holds only its own commit, the main checkout every branch and stash.
        refs = ["HEAD"] if os.path.isfile(path + "/.git") else ["HEAD", "--all"]
        if commits := int(work.git(path, "rev-list", "--count", *refs, "--not", "--remotes", seconds=60)):
            found.append(f"{commits} commits on no remote")
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError):
        found.append("Git state unknown")
    return ". Careful: " + ", ".join(found) if found else ""


def advice(key, item, settings, now):
    for name, why in settings["leave"].items():
        if os.path.expanduser(name).rstrip("/") == key:
            return f"Leave alone: {why}"
    if key == "Docker images" and item["free"] >= GB:
        return f"Delete: {size(item['free'])} of it is used by no container"
    if item.get("docker"):
        return "Leave alone: " + {"Docker volumes": "the nightly cleanup deletes the leftovers",
                                  "Docker build cache": "the nightly cleanup trims it"}.get(key, "in use")
    if item["cache"]:
        return "Delete: a cache, its tool fills it again"
    if now - item["changed"] >= settings["archive_days"] * DAY:
        return "Move to the archive folder" + (f" {label(settings['archive'])}" if settings["archive"] else "")
    return "Leave alone: still in use"


def candidates(items, settings, table, now):
    rows = [(key, item) for key, item in items.items() if (item["size"] or 0) >= GB and not key.endswith("/")]
    for key, item in sorted(rows, key=lambda row: -row[1]["size"])[:SHOWN]:
        days = int((now - item["changed"]) / DAY) if "changed" in item else None
        when = ("last change unknown" if days is None else f"changed {days} days ago" if days > 1
                else "changed in the last 2 days")
        yield (f"- {label(key)}: {'at least ' if item.get('least') else ''}{size(item['size'])}, {when}. "
               + advice(key, item, settings, now) + (unsaved(item["path"], table) if "path" in item else ""))


def check(show):
    now, given, state = time.time(), load(SETTINGS), load(MEASURED)
    if wrong := given.keys() - DEFAULTS.keys():
        raise Failed(f"{SETTINGS} has unknown settings: {', '.join(sorted(wrong))}")
    settings, told, old = DEFAULTS | given, state.get("told"), state.get("items", {})
    limit = settings["disk_percent"]
    if told and now - told["at"] < ONCE and not show:
        return
    table = mounts()
    if remote(settings["disk"], table):
        raise Failed("The disk to watch is on a network share")
    disk = shutil.disk_usage(settings["disk"])
    percent = 100 * disk.used / (disk.used + disk.free)
    items = measure(settings, table)
    grew = growth(items, old, state.get("at"), settings["growth_gb"] * GB)
    problem = cleanup_problem(state.get("since", now), now)
    news = {f"{key} since {since}" for key, (_, since) in grew.items()}
    news |= {name for name, true in (("disk", percent > limit), ("cleanup", problem)) if true}
    if told:  # forget what is solved, so that it counts as new when it comes back
        told["news"] = [name for name in told["news"] if name in news or name == "disk" and percent > limit - WORSE]
    speak = due(news, percent, told, now)
    if show or speak:
        print(f"The disk is {percent:.0f}% full, {size(disk.free)} are free.")
        for key, (more, since) in sorted(grew.items(), key=lambda row: -row[1][0])[:SHOWN]:
            print(f"Grew since {day(since)}: {label(key)} by {size(more)} to {size(items[key]['size'])}"
                  + (", spread over its folders" if key.endswith("/") else ""))
        if problem:
            print(problem)
        print("Largest:", *candidates(items, settings, table, now), sep="\n")
        # A listed folder has no size when one of its folders has none, and that one is named.
        if missing := [label(key) for key, item in items.items() if item["size"] is None and not item.get("listed")]:
            print("Not measured: " + ", ".join(missing[:5]) + (f" and {len(missing) - 5} more" if missing[5:] else ""))
        print("Apart from the nightly Docker cleanup, nothing is deleted or moved without your yes.")
    if show:
        return
    if speak:
        told = dict(at=now, percent=percent, news=sorted(news))
    if now - state.get("at", 0) >= ONCE:
        old, state["at"] = remember(items, old, now), now
    save(MEASURED, dict(since=state.get("since", now), at=state["at"], items=old, told=told))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("clean", help="trim Docker's build cache and delete leftover volumes")\
        .add_argument("--apply", action="store_true", help="do it; without it only show what would go")
    commands.add_parser("check", help="print a message only when something needs a decision")\
        .add_argument("--show", action="store_true", help="print the numbers now and remember nothing")
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        place("").mkdir(parents=True, exist_ok=True)
        clean(args.apply) if args.command == "clean" else check(args.show)
    except (Failed, OSError, ValueError, KeyError) as error:
        print(f"disk-care: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
