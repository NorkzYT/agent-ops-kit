"""Count real agent failures by class from the fleet folders. Read-only, no model, and never the content of a log."""
import argparse
import contextlib
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from statistics import median
import sys

import fleet
import fleet_handoff as handoff
from fleet import require

ROOT = Path.home() / ".config/agent-ops-kit/fleet"
HOMES = Path.home() / ".local/share/agent-ops-kit"
OUT = Path.home() / ".config/agent-ops-kit/improve"
# The ids are stable, because eval cases name the class they came from.
CLASSES = ("refused-tool-call", "sent-back-by-review", "repair-failed", "suite-failed", "flaky", "budget-stop",
           "launch-failed", "unreadable-answer", "service-alert", "owner-wait")
DAY = 86400
POINTERS = 3
SHOWN = 5  # details per class in the table, the JSON file has all
COSTS = ("turns", "price", "seconds")
BROKEN = (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError)
LOG = re.compile(r"(.+)-([0-9a-f]{24})(?:-[a-z]+)?\.log")
ERROR = re.compile(r"([A-Za-z_][\w.]*)(?:: (.*))?$")
CHAINED = ("During handling of the above", "The above exception was")
REVIEW = "Independent review requires follow-up: "
SUITE = handoff.CHECKS_FAILED
BUDGET = "The previous worker ran out of budget"
NO_JSON = re.compile(r"Expecting |Extra data|Unterminated string|Invalid (?:control|\\|review)|Expected (?:a|one) JSON|"
                     r"Write the code")
TESTS = [re.compile(pattern) for pattern in (
    r"\s*FAIL\s+(?:\|[^|]+\|\s+)?(\S+ > .+)",  # vitest
    r"\s*--- FAIL: ([^\s/]+)",  # go
    r"(?:FAIL|ERROR): (\S+) \(",  # unittest
    r"FAILED (\S+::\S+)",  # pytest
    r"\s*not ok \d+ - (.+)",  # tap
    r"\s*[✗✖] (?!failing tests)(.+?)(?: \([\d.]+ms\))?$")]


def number(value):
    return value if type(value) in (int, float) and value >= 0 else None


def moment(value):
    """Unix seconds from seconds, nanoseconds or ISO text."""
    if isinstance(value, str):
        value = datetime.fromisoformat(value).timestamp()
    value = number(value)
    return None if value is None else int(value / 1e9 if value > 1e14 else value)


def command_words(command):
    """The first two words, without values: no assignment, path, quote or option value can carry private text."""
    parts = command.split()
    while parts and re.match(r"\w+=", parts[0]):
        parts.pop(0)
    first = parts[0].rsplit("/", 1)[-1] if parts else ""
    if not re.fullmatch(r"[\w.+-]{1,40}", first):
        return "other command"
    return " ".join([first] + [word for word in parts[1:2] if re.fullmatch(r"-{0,2}[a-z][a-z-]{0,30}", word)])


def call(tool, command):
    require(isinstance(tool, str) and re.fullmatch(r"[\w.:-]{1,80}", tool), "Unknown tool")
    return command_words(command) if isinstance(command, str) and command.strip() else tool


def failed_tests(line):
    for pattern in TESTS:
        if match := pattern.match(line):
            return " ".join(match[1].split())[:120]
    return None


def plain(text):
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


class Book:
    """Everything found so far. A broken file or line is counted and never stops the count."""

    def __init__(self):
        self.rows, self.skipped, self.runs = {}, 0, 0

    @contextlib.contextmanager
    def tolerant(self):
        try:
            yield
        except BROKEN:
            self.skipped += 1

    def load(self, path):
        data = {}
        if path.exists():
            with self.tolerant():
                data = json.loads(path.read_text())
                if not isinstance(data, dict):
                    data = {}
                    raise ValueError("Expected an object")
        return data

    def add(self, cls, detail, project, where, at=None, cost=None, share=1):
        row = self.rows.setdefault((cls, detail), dict(count=0, projects=set(), times=[], evidence=[], priced=0,
                                                       **dict.fromkeys(COSTS)))
        row["count"] += 1
        row["projects"].add(project)
        row["times"] += [at] if at else []
        if where not in row["evidence"] and len(row["evidence"]) < POINTERS:
            row["evidence"].append(where)
        for key in COSTS:
            if (value := (cost or {}).get(key)) is not None:
                row[key] = (row[key] or 0) + value * share
        row["priced"] += (cost or {}).get("price") is not None

    def result(self):
        """Most expensive first: how often times the average list price. An unknown price counts as a typical one."""
        typical = median([row["price"] / row["priced"] for row in self.rows.values() if row["priced"]] or [1])
        rows, classes = [], {}
        for (cls, detail), row in self.rows.items():
            score = row["count"] * (row["price"] / row["priced"] if row["priced"] else typical)
            costs = {key: None if row[key] is None else round(row[key], 2) for key in COSTS}
            rows.append({"class": cls, "detail": detail, "count": row["count"], "projects": sorted(row["projects"]),
                         "first": min(row["times"], default=None), "last": max(row["times"], default=None),
                         "evidence": row["evidence"], "score": round(score, 2), **costs})
            classes[cls] = classes.get(cls, 0) + row["count"]
        rows.sort(key=lambda row: (-row["score"], -row["count"], row["class"], row["detail"]))
        return dict(incidents=rows, classes=dict(sorted(classes.items())), runs=self.runs, skipped=self.skipped)


class Project:
    def __init__(self, book, folder):
        self.book, self.folder, self.name = book, folder, folder.name
        self.runs, self.stopped = {}, set()  # (task, first 8 of the attempt) -> cost, and those that ran out of turns
        tasks = book.load(folder / "state.json").get("tasks")
        self.tasks = {}
        for key, task in sorted(tasks.items()) if isinstance(tasks, dict) else ():
            with book.tolerant():
                require(isinstance(task, dict), "Expected a task")
                self.tasks[key] = task

    def add(self, cls, detail, where, **more):
        self.book.add(cls, detail, self.name, f"{self.name}/{where}", **more)

    def collect(self):
        for step in (self.workers, self.reviews, self.service, self.company, self.waits):
            with self.book.tolerant():
                step()

    def workers(self):
        live = {t.get("attempt") for t in self.tasks.values() if t.get("state") in ("launching", "running")}
        for path in sorted(self.folder.glob("*.log")):
            if match := LOG.fullmatch(path.name):
                with self.book.tolerant():
                    self.worker(path, match[1], match[2], match[2] in live)
        for key, task in self.tasks.items():
            if task.get("state") == "uncertain":
                self.add("launch-failed", "uncertain", "state.json:1", at=moment(task.get("updated")))

    def worker(self, path, key, attempt, live):
        lines = plain(path.read_text(errors="replace")).rstrip().splitlines()
        at, where, line = int(path.stat().st_mtime), f"{path.name}:{max(1, len(lines))}", lines[-1] if lines else ""
        if live:
            return
        self.book.runs += 1
        tail = "\n".join(lines[-30:])
        length = re.search(r"(?m)^Duration:\s+(?:(\d+)h )?(?:(\d+)m )?(\d+)s", tail)
        spent = re.search(r"(?m)^⚠ Iteration budget reached \((\d+)/\d+\)", tail)
        if not lines:
            self.add("launch-failed", "no output", where, at=at)
        elif length:  # a Hermes worker
            hours, minutes, seconds = (int(part or 0) for part in length.groups())
            cost = dict(seconds=hours * 3600 + minutes * 60 + seconds, turns=int(spent[1]) if spent else None)
            self.finish(key, attempt, cost, spent, where, at)
        elif line.startswith("{"):
            answer = json.loads(line)
            require(answer.get("type") == "result", "Expected a result")
            turns, time = number(answer.get("num_turns")), number(answer.get("duration_ms"))
            cost = dict(turns=turns, price=number(answer.get("total_cost_usd")), seconds=time and time / 1000)
            self.finish(key, attempt, cost, answer.get("subtype") == "error_max_turns", where, at)
            if turns == 0:
                self.add("launch-failed", "no turn", where, at=at, cost=cost)
            # What one refused call costs is not logged. It takes one turn, so it gets the average turn of its run.
            one = {name: value / turns for name, value in cost.items() if value is not None} if turns else dict(turns=1)
            for item in answer.get("permission_denials") or []:
                with self.book.tolerant():
                    detail = call(item["tool_name"], (item.get("tool_input") or {}).get("command"))
                    self.add("refused-tool-call", detail, where, at=at, cost=one)
        elif "Traceback (most recent call last):" in tail and (error := ERROR.match(line)):
            self.add("launch-failed", error[1].rsplit(".", 1)[-1], where, at=at)
        else:
            raise ValueError("Unfinished log")

    def finish(self, key, attempt, cost, spent, where, at):
        known = self.runs.setdefault((key, attempt[:8]), dict(cost={}, where=where, at=at))
        for name, value in cost.items():
            if value is not None:
                known["cost"][name] = known["cost"].get(name, 0) + value
        if spent:
            self.stopped.add((key, attempt[:8]))
            self.add("budget-stop", "turns", where, at=at, cost=cost)

    def reviews(self):
        """Work that came back. The cost is the extra run it needed."""
        refused = {}
        for path in sorted((self.folder / "reviews").glob("*.json")):
            with self.book.tolerant():
                row = json.loads(path.read_text())
                if row["accept"] is not True:
                    refused[row["reason"][:1400]] = (moment(row.get("at")), f"reviews/{path.name}:1")
        used = set()
        for key, task in self.tasks.items():
            with self.book.tolerant():
                self.returned(key, task, refused, used)
        for reason in sorted(set(refused) - used):
            at, where = refused[reason]
            self.add("sent-back-by-review", "reviewer", where, at=at)

    def returned(self, key, task, refused, used):
        now = self.runs.get((key, str(task.get("attempt"))[:8]), {})
        updated, notes = moment(task.get("updated")), [str(task.get(name) or "") for name in ("evidence", "previous_evidence")]
        final = next((note.removeprefix(REVIEW) for note in notes if note.startswith(REVIEW)), None)
        feedback = task.get("review_feedback")
        if match := re.fullmatch(r'CI job "(.+?)" failed at step "(.+?)" for .*', str(task.get("objective")).split(". ")[0]):
            if task.get("ci"):
                self.add("suite-failed", f"CI {match[1]}: {match[2]}", now.get("where", "state.json:1"),
                         at=moment(task.get("created")), cost=now.get("cost"))
        for note in notes:
            stop = re.search(r" Budget stop \(([a-z ]+)\)", note) if note.startswith("Exit ") else None
            if stop and stop[1] != "turns" and (key, str(task.get("attempt"))[:8]) not in self.stopped:
                self.add("budget-stop", stop[1], now.get("where", "state.json:1"), at=updated, cost=now.get("cost"))

        def record(cls, reason, at, run):
            receipt = refused.get(reason[:1400])
            if receipt:
                used.add(reason[:1400])
            where = run.get("where") or (receipt or (0, "state.json:1"))[1]
            at = receipt[0] if receipt else at
            if reason.startswith(SUITE) and cls != "repair-failed":
                names = sorted({name for line in reason.removeprefix(SUITE).splitlines() if (name := failed_tests(line))})
                for name in names or ["unnamed"]:
                    self.add("suite-failed", name, where, at=at, cost=run.get("cost"), share=1 / len(names or [1]))
                return
            detail = ("reviewer" if receipt else "suite" if reason.startswith(SUITE)
                      else "file not allowed" if reason.startswith("Unsupported change: ")
                      else "base moved" if reason.startswith("Integration changed worker files") else "operator or sign-off")
            self.add(cls, detail, where, at=at, cost=run.get("cost"))

        if isinstance(feedback, dict):
            before = Path(str(feedback.get("previous"))).name.rpartition("-")[2]
            old, reason = self.runs.get((key, before), {}), str(feedback["reason"])
            extra = now if now and before != str(task.get("attempt"))[:8] else {}
            if not reason.startswith(BUDGET):
                record("sent-back-by-review", reason, old.get("at") or updated, extra)
            elif (key, before) not in self.stopped:  # only a stop on time leaves no mark in the log
                self.add("budget-stop", "timeout", old.get("where", "state.json:1"), at=old.get("at") or updated,
                         cost=old.get("cost"))
            if final and task.get("state") in ("blocked", "done"):
                record("repair-failed", final, updated, extra)
            elif task.get("state") == "blocked" and notes[0].startswith("Exit ") and "Budget stop" not in notes[0]:
                self.add("repair-failed", "run failed", extra.get("where", "state.json:1"), at=updated, cost=extra.get("cost"))
        elif final:
            record("sent-back-by-review", final, updated, {})

    def passed(self, revision):
        """When this revision passed a complete run, else None."""
        for path in (self.folder / f"handoff-{revision}.json", self.folder / "proof" / revision):
            if path.exists():
                return int(path.stat().st_mtime)
        receipt = self.book.load(self.folder / "candidate.json")
        return moment(receipt.get("at")) if (receipt.get("revision"), receipt.get("status")) == (revision, "verified") else None

    def service(self):
        path = self.folder / "handoff.log"
        lines = plain(path.read_text(errors="replace")).splitlines() if path.exists() else []
        stops, tests, group = [], {}, None  # tests: failing test -> line, since the last complete run

        def close_group():
            if group and not any(line > group[1] for line in tests.values()):
                tests.setdefault("group " + group[0], group[1])

        inside = own = False
        for count, line in enumerate(lines, 1):
            if line.startswith("Traceback (most"):
                inside, own = True, "fleet_handoff.py" in "".join(lines[count:count + 1])
            elif inside and not line.startswith((" ", "\t")) and (error := ERROR.match(line)):
                following = next((text for text in lines[count:count + 5] if text.strip()), "")
                inside = False
                # An adapter's own error comes right before that of the service it stopped. Both are one stop.
                if not following.startswith(CHAINED if own else (*CHAINED, "Traceback (most")):
                    close_group()
                    sha = re.search(r"'prepare', '([0-9a-f]{40,64})'", line)
                    stops.append(dict(line=count, type=error[1].rsplit(".", 1)[-1], message=error[2] or "", at=None,
                                      revision=sha and sha[1], tests=tests))
                    tests, group = {}, None
            elif inside:
                continue
            elif match := re.match(r"FAILED (\S+), see ", line):
                close_group()
                group = match[1], count
            elif line.startswith(("passed ", "logs ")):
                close_group()
                group = None
            elif line.startswith('{"'):
                close_group()
                stops += [dict(line=count, type=None, message="", at=None, revision=None, tests=tests)] if tests else []
                tests, group = {}, None
            elif name := failed_tests(line):
                tests.setdefault(name, count)
        close_group()
        stops += [dict(line=len(lines), type=None, message="", at=None, revision=None, tests=tests)] if tests else []

        for name in ("handoff-last-alert.json", "handoff-alert.json"):  # the log has no times, the alerts do
            alert = self.book.load(self.folder / name)
            if alert:
                first = (str(alert.get("error")).splitlines() or [""])[0]
                same = [stop for stop in stops if stop["type"] and not stop["at"] and stop["message"].startswith(first)]
                if same:
                    same[-1]["at"] = moment(alert.get("at"))
                else:
                    self.add("service-alert", "handoff", name + ":1", at=moment(alert.get("at")))
        for stop in stops:
            self.stop(stop)

        status = self.book.load(self.folder / "ci-status.json").get("status")
        if status in ("failed", "interrupted", "stalled", "unavailable"):
            at = int((self.folder / "ci-status.json").stat().st_mtime)
            self.add("service-alert", "CI " + status, "ci-status.json:1", at=at)
        path = self.folder / "ci-reruns.jsonl"  # steps that passed on a second try, without a change
        for count, line in enumerate(path.read_text(errors="replace").splitlines() if path.exists() else (), 1):
            with self.book.tolerant():
                row = json.loads(line)
                for name in [": ".join(filter(None, ("CI " + job, step))) for job, step in row["failures"]]:
                    self.add("flaky", name, f"ci-reruns.jsonl:{count}", at=moment(row["at"]))

    def stop(self, stop):
        """A failed revision that passed later is flaky. It is counted there and not as a failed suite."""
        passed = self.passed(stop["revision"]) if stop["revision"] else None
        tests = stop["tests"] or ({"preparation": stop["line"]} if stop["revision"] else {})
        for name, line in tests.items():
            self.add("flaky" if passed else "suite-failed", name, f"handoff.log:{line}", at=stop["at"] or passed)
        if stop["type"] and not stop["revision"]:
            unread = stop["message"].startswith("Review adapter failed")
            self.add("unreadable-answer" if unread else "service-alert", "reviewer" if unread else "handoff " + stop["type"],
                     f"handoff.log:{stop['line']}", at=stop["at"])

    def company(self):
        path = self.folder / "company.log"
        for count, line in enumerate(path.read_text(errors="replace").splitlines() if path.exists() else (), 1):
            if line.startswith("company: "):
                unread = NO_JSON.search(line)
                self.add("unreadable-answer" if unread else "service-alert", "role" if unread else "company",
                         f"company.log:{count}")
        checks = self.book.load(self.folder / "company-state.json").get("checks") or {}
        for _, row in sorted(checks.items()):
            if row.get("open"):
                self.add("service-alert", "signed-out check", "company-state.json:1", at=moment(row.get("at")))

    def waits(self):
        """Older than a day at the newest time in the folder, so reading it again gives the same answer."""
        held = handoff.waiting(self.folder, self.tasks)
        owner = self.book.load(self.folder / "managers/owner.json")
        times = [self.book.load(self.folder / "handoff-status.json").get("at")]
        times += [row.get("at") for row in (*held.values(), *owner.values())]
        times += [task.get(name) for task in self.tasks.values() for name in ("created", "updated")]
        newest = max((moment(value) for value in times if number(value)), default=0)
        for detail, name, rows in (("held change", "approvals.json", held), ("decision", "managers/owner.json", owner)):
            for _, row in sorted(rows.items()):
                if (waited := newest - moment(row["at"])) > DAY:
                    self.add("owner-wait", detail, name + ":1", at=moment(row["at"]), cost=dict(seconds=waited))


def refusals(book, homes, project):
    """What a worker's own guard refused, one JSON object per line."""
    for path in sorted(homes.glob("fleet-*/refus*.jsonl")):
        name = path.parent.name.removeprefix("fleet-")
        if project in (None, name):
            with book.tolerant():
                for count, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
                    with book.tolerant():
                        row = json.loads(line)
                        head = next((row[key] for key in ("words", "command_head", "command head", "command", "head") if row.get(key)), None)
                        book.add("refused-tool-call", call(row["tool"], head), name, f"home:{path.parent.name}/{path.name}:{count}",
                                 at=moment(row.get("time")), cost=dict(turns=1))


def collect(root=ROOT, homes=HOMES, project=None):
    require(project is None or (root / fleet.slug(project)).is_dir(), "No fleet folder with this name")
    book = Book()
    for folder in sorted(root.iterdir()) if root.is_dir() else ():
        if folder.is_dir() and project in (None, folder.name):
            with book.tolerant():
                Project(book, folder).collect()
    refusals(book, homes, project)
    return book.result()


def day(at):
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%d") if at else "-"


def table(result):
    rows = result["incidents"]
    lines = [f"{'CLASS':<44}{'COUNT':>6}{'PROJECTS':>9}  {'FIRST':<11}{'LAST':<11}{'TURNS':>7}{'PRICE $':>9}{'HOURS':>8}"]

    def line(label, group):
        def total(key):
            known = [row[key] for row in group if row[key] is not None]
            return sum(known) if known else None

        turns, price, seconds = (total(key) for key in COSTS)
        times = [row[key] for row in group for key in ("first", "last") if row[key]]
        return (f"{label[:43]:<44}{sum(row['count'] for row in group):>6}{len({p for row in group for p in row['projects']}):>9}  "
                f"{day(min(times, default=None)):<11}{day(max(times, default=None)):<11}"
                f"{'-' if turns is None else round(turns):>7}{'-' if price is None else format(price, '.2f'):>9}"
                f"{'-' if seconds is None else format(seconds / 3600, '.1f'):>8}")

    groups = {cls: [row for row in rows if row["class"] == cls] for cls in {row["class"] for row in rows}}
    for cls, group in sorted(groups.items(), key=lambda item: (-sum(row["score"] for row in item[1]), item[0])):
        lines.append(line(cls, group))
        for row in group[:SHOWN]:
            lines += [line("  " + row["detail"], [row]), "    " + "  ".join(row["evidence"])]
        lines += [f"  and {len(group) - SHOWN} more"] if len(group) > SHOWN else []
    if any(row["count"] > 1 for row in rows):
        lines.append("For a mistake that repeats, first add a check that needs no model. Write a rule only for what no check can catch.")
    return "\n".join(lines + [f"{result['runs']} worker runs read, {result['skipped']} broken files or lines skipped. "
                              "Price is the list price, '-' is unknown."])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project")
    parser.add_argument("--fleet", type=Path, default=ROOT)
    parser.add_argument("--homes", type=Path, default=HOMES)
    parser.add_argument("--out", type=Path, default=OUT, help="private folder for incidents.json")
    parser.add_argument("--apply", action="store_true", help="write incidents.json")
    args = parser.parse_args(argv)
    result = collect(args.fleet, args.homes, args.project or None)
    print(table(result))
    if args.apply:
        args.out.mkdir(parents=True, exist_ok=True, mode=0o700)
        fleet.save(args.out / "incidents.json", result)  # a private temporary file, then one rename
        print(f"Saved {args.out / 'incidents.json'}")
    return 0


if __name__ == "__main__":
    os.umask(0o077)
    try:
        sys.exit(main())
    except ValueError as error:
        sys.exit(f"kit-incidents: {error}")
