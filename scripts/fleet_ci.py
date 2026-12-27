"""Watch CI for the published integration commit and queue bounded repairs. Only `rerun` writes to GitHub."""
from datetime import datetime
import hashlib
import json
import re
import subprocess
import time

import fleet
from fleet import require, save
from fleet_supervisor import locked

ATTENTION = ("failed", "interrupted", "stalled", "unavailable")
REPAIRS = 2  # per failing step since CI last passed
STALL_SECONDS = 7200
RERUN_SECONDS = 600  # for GitHub to show the second attempt
MISSES = 5
# The reviewer sees only the diff, so ask for nothing it cannot verify there.
ACCEPTANCE = ("The diff plausibly fixes the root cause of the named step without side effects on what users see. It "
              "never raises a budget or threshold, skips or weakens a test, or edits CI configuration. It adds a "
              "test for any changed behaviour. Operator checks and CI rerun the step after this review, so its "
              "output is not part of the diff and is not required here.")
LABEL = re.compile(r"[\w .,:;()/&+@#=-]{1,120}")


def api(repository, path, *options):
    return json.loads(subprocess.check_output(["gh", "api", *options, f"repos/{repository}/{path}"], text=True,
                                              stderr=subprocess.PIPE, timeout=30) or "{}")


def observe(ci, published, now):
    """Return a status, [job, step] pairs and the run. Logs are never read."""
    sha, repository = published["revision"], ci["repository"]
    runs = [r for r in api(repository, f"actions/runs?head_sha={sha}&per_page=100")["workflow_runs"]
            if r["path"] == ci["workflow"] and r["head_sha"] == sha]
    run = max(runs, key=lambda r: r["id"]) if runs else {"status": "missing"}
    if run["status"] != "completed":
        started = ci.get("rerun") and run.get("run_started_at")  # a second try has its own two hours
        since = max(published["at"], datetime.fromisoformat(started).timestamp() if started else 0)
        return "stalled" if now - since > STALL_SECONDS else "pending", [], run
    if run["conclusion"] == "success":
        return "passed", [], run
    result = api(repository, f"actions/runs/{int(run['id'])}/jobs?filter=latest&per_page=100")
    require(result["total_count"] <= len(result["jobs"]), "Incomplete job list")
    failures, broken = [], False
    for job in result["jobs"]:
        if job["conclusion"] in ("success", "skipped", "neutral"):
            continue
        # A cancelled or lost job has no failing step, so no code repair is queued.
        steps = [s["name"] for s in job.get("steps", []) if s["conclusion"] == "failure"]
        broken |= job["conclusion"] != "cancelled" and (bool(steps) or job["conclusion"] != "failure")
        step = steps[0] if job["conclusion"] == "failure" and steps else None
        safe = LABEL.fullmatch(job["name"]) and (step is None or LABEL.fullmatch(step))
        failures.append([job["name"], step] if safe else ["unrecognized job", None])
    # A run that only lost jobs says nothing about the commit.
    lost = not broken and (failures or run["conclusion"] == "cancelled")
    return "interrupted" if lost else "failed", failures, run


def repeat(folder, ci, run, failures, new, now):
    """Ask GitHub once to repeat the failed jobs of a first attempt. True while the second one is on its way."""
    last = new.get("rerun", dict(run=0))
    if run.get("run_attempt") != 1 or json.loads((folder / "state.json").read_text())["paused"]:
        return False
    if run["id"] <= last["run"]:  # never twice, but GitHub needs a moment to show the second attempt
        return run["id"] == last["run"] and not last.get("refused") and now - last["at"] <= RERUN_SECONDS
    new["rerun"] = dict(revision=new["revision"], run=run["id"], at=now, failures=failures)
    save(folder / "ci-status.json", dict(new, status="pending"))  # first, so a crash cannot ask again
    try:
        api(ci["repository"], f"actions/runs/{run['id']}/rerun-failed-jobs", "--method", "POST")
    except (OSError, ValueError, subprocess.SubprocessError):
        new["rerun"]["refused"] = True
    return "refused" not in new["rerun"]


def queue(tasks, sha, failures, policy, since):
    """Add one repair per failing step. Return what happened to each failure."""
    rows = []
    for job, step in failures:
        row = dict(job=job, step=step, repair=None, note="needs operator inspection")
        rows.append(row)
        if step is None:
            continue
        ref = hashlib.sha256(json.dumps([job, step]).encode()).hexdigest()[:12]
        prior = [k for k, t in tasks.items() if t.get("ci") == ref and t["created"] > since]
        pending = [k for k in prior if tasks[k]["state"] != "done"]
        if pending:
            stuck = tasks[pending[0]]["state"] == "blocked"
            row.update(repair=pending[0], note="repair blocked" if stuck else "repair queued")
            continue
        if len(prior) >= REPAIRS:
            row["note"] = "repairs exhausted"
            continue
        key = f"ci-{ref}-{sha[:8]}"
        fleet.add(tasks, dict(
            id=key, lane="ci", priority="P0",
            objective=f'CI job "{job}" failed at step "{step}" for integration commit {sha}. Find that step in '
                      f"{policy['ci']['workflow']}. Run its command and any prerequisite builds locally, then fix "
                      f"the root cause with the smallest change. Edit only {' '.join(policy['extensions'])} files "
                      f"under {' '.join(policy['prefixes'])}. Report the step's output before and after. If the "
                      "failure does not reproduce or its cause is outside those files, change nothing and report "
                      "the evidence.",
            acceptance=ACCEPTANCE))
        tasks[key]["ci"] = ref
        row.update(repair=key, note="repair queued")
    return rows


def check(folder, config, policy):
    ci = policy["ci"]
    require(re.fullmatch(r"[\w.-]+/[\w.-]+", ci["repository"])
            and re.fullmatch(r"\.github/workflows/[\w.-]+\.ya?ml", ci["workflow"])
            and type(ci.get("rerun", False)) is bool, "Check CI settings")
    path = folder / "ci-status.json"
    old = json.loads(path.read_text()) if path.exists() else {}
    receipt = folder / "published.json"
    published = json.loads(receipt.read_text()) if receipt.exists() else {}
    sha = published.get("revision")
    # Repairs start from the integration tip, so only judge CI for that commit.
    if not sha or fleet.roadmap.baseline(folder, config) != sha:
        return old
    known = old if old.get("revision") == sha else {}
    if known.get("status") == "passed":
        return old
    now = int(time.time())
    new = dict(revision=sha, status=known.get("status", "pending"), failures=known.get("failures", []),
               passed_at=old.get("passed_at", 0), misses=0)
    if "rerun" in old:  # also from an older commit, so no run is asked for twice
        new["rerun"] = old["rerun"]
    try:
        new["status"], failures, run = observe(ci, published, now)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        new["misses"] = min(known.get("misses", 0) + 1, MISSES)
        if new["misses"] == MISSES:
            new["status"] = "unavailable"
    else:
        new["failures"] = []
        if new["status"] == "passed":
            new["passed_at"] = now
        elif new["status"] == "failed" and ci.get("rerun") and repeat(folder, ci, run, failures, new, now):
            new["status"], failures = "pending", []
        with locked(folder) as state:
            if state["paused"]:
                return old
            before = len(state["tasks"])
            new["failures"] = queue(state["tasks"], sha, failures, policy, new["passed_at"])
            if len(state["tasks"]) != before:
                save(folder / "state.json", state)
        if new["status"] == "passed" and new.get("rerun", {}).get("run") == run["id"]:
            row = dict(at=now, revision=sha, run=run["id"], failures=new["rerun"]["failures"])
            with (folder / "ci-reruns.jsonl").open("a") as log:  # or nobody repairs a machine that fails every day
                log.write(json.dumps(row) + "\n")
    if new != old:
        save(path, new)
    return new


def mergeable(folder, config, policy, tasks):
    """The reviewed tasks that may merge now, given CI for the published commit."""
    if (policy.get("ci") or {}).get("hold") is not True:
        return tasks
    path = folder / "ci-status.json"
    report = json.loads(path.read_text()) if path.exists() else {}
    status = report.get("status")
    if status not in ("pending", "failed") or report["revision"] != fleet.roadmap.baseline(folder, config):
        return tasks  # an interrupted, stalled or unavailable run holds nothing, so a lost runner cannot block delivery
    # A push would cancel the running CI. After a failure only repairs merge, so nothing is built on a broken commit.
    return {k: t for k, t in tasks.items() if status == "failed" and t["lane"] == "ci"}


def alert(folder):
    """Digest of a CI problem for the Engineering inbox, or None."""
    path = folder / "ci-status.json"
    report = json.loads(path.read_text()) if path.exists() else {}
    if report.get("status") not in ATTENTION:
        return None
    return hashlib.sha256(json.dumps([report["revision"], report["status"], report["failures"]]).encode()).hexdigest()
