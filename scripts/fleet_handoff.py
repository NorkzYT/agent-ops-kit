"""Opt-in handoff from supervised worker checkouts to an integration candidate."""
import argparse
from contextlib import contextmanager
import fcntl
import functools
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

import fleet
import fleet_candidate
import fleet_ci
from fleet import require, save, slug
from fleet_supervisor import git, locked, verify
import work_push as work


class Correctable(ValueError):
    """A patch the worker can fix itself. It is still never integrated as submitted."""

CHECKS = 3600  # seconds for the operator's checks, including the wait for another project's tests
NOTE = 12000  # characters of an evidence note


def read(path):
    return json.loads(path.read_text())


def snapshot(config, key, task, policy):
    slug(key)
    attempt = task["attempt"]
    require(task["state"] == "review" and re.fullmatch("[0-9a-f]{24}", attempt)
            and task["branch"] == f"fleet/{key}-{attempt[:8]}"
            and task["evidence"].startswith(f"Exit 0. Inspect {key}-{attempt}")
            and not Path(f"/proc/{int(task['pid'])}").exists(), "Unconfirmed worker exit")
    verify(config, task, continuing=True)
    tree = Path(task["worktree"])
    base = task["base"]
    require(git(tree, "merge-base", base, config["base"]) == base, "Unrelated baseline")
    with tempfile.TemporaryDirectory() as temp:
        env = dict(os.environ, GIT_INDEX_FILE=temp + "/index")

        def run(*args):
            return subprocess.check_output(["git", *args], cwd=tree, env=env, timeout=45)

        run("read-tree", "HEAD")
        names = run("ls-files", "-z", "--others", "--exclude-standard")
        tracked = run("diff", "--name-only", "-z", base, "--")
        paths = sorted(set((tracked + names).decode().split("\0")) - {""})
        require(0 < len(paths) <= 50, "Empty or oversized change")
        for path in paths:
            p = tree / path
            require(re.fullmatch(r"[a-zA-Z0-9_@./()\[\]-]+", path), "Unsupported file name")
            # An operator can allow exact extra files for one task, also in a hidden folder.
            listed = path in policy.get("files", {}).get(key, [])
            allowed = listed or (
                any(path.startswith(prefix) for prefix in policy["prefixes"]) and p.suffix in policy["extensions"]
                and not any(part.startswith(".") for part in p.relative_to(tree).parts))
            if not (allowed and p.is_file()
                    and p.resolve() == p
                    and (not p.stat().st_mode & 0o111
                         or listed and run("ls-tree", base, "--", path).startswith(b"100755"))):
                raise Correctable(f"Unsupported change: {path[:200]}. Leave it unchanged and edit only "
                                  f"{' '.join(policy['extensions'])} files under {' '.join(policy['prefixes'])}.")
            size, limit = p.stat().st_size, 2000000 if listed else 512000
            if size > limit:
                raise Correctable(f"File too large: {path[:200]} has {size} bytes, the limit is {limit}.")
        run("--literal-pathspecs", "add", "--", *paths)
        start, tip, result = base, git(tree, "rev-parse", config["base"]), run("write-tree").decode().strip()
        if run("--literal-pathspecs", "diff", "--name-only", base, tip, "--", *paths):
            start, result = tip, combine(run, base, tip, result, paths)
        patch = run("diff", "--no-ext-diff", "--no-textconv", "--full-index", start, result, "--")
        require(0 < len(patch) <= 120000 and b"Binary files " not in patch
                and b"Subproject commit " not in patch, "Unsupported diff")
        run("diff", "--check", start, result)
        return paths, patch


def combine(run, base, tip, result, paths):
    """Bring a change onto newer versions of its files. Review and all checks see the combined change."""
    again = Correctable("Integration changed worker files. Reapply the change to the current files.")
    who = [arg for key in ("user.name", "user.email") for arg in ("-c", key + "=fleet@localhost")]
    commit = run(*who, "commit-tree", result, "-p", base, "-m", "Worker change").decode().strip()
    try:
        merged = run("merge-tree", "--write-tree", "--merge-base=" + base, tip, commit).decode().split()[0]
    except subprocess.CalledProcessError:
        raise again from None
    if not set(run("diff", "--name-only", "-z", tip, merged).decode().split("\0")) - {""} <= set(paths):
        raise again
    return merged


def assignment(folder, key, task, patch):
    """What a reviewer reads about one change, and the digest that names exactly that change."""
    # Context is selected by the operator, never by the worker.
    request = dict(id=key, objective=task["objective"], acceptance=task["acceptance"], diff=patch.decode())
    policy = read(folder / "handoff.json")
    for path in policy.get("context", {}).get(key, []):
        require(any(path.startswith(prefix) for prefix in policy["prefixes"])
                and Path(path).suffix in policy["extensions"], "Invalid review context")
        request.setdefault("base_files", {})[path] = git(task["worktree"], "show", task["base"] + ":" + path)
    payload = json.dumps(request, sort_keys=True).encode()
    return payload, hashlib.sha256(payload).hexdigest()


def review(folder, key, task, patch):
    payload, digest = assignment(folder, key, task, patch)
    receipt = folder / "reviews" / (digest + ".json")
    receipt.parent.mkdir(mode=0o700, exist_ok=True)
    if not receipt.exists():
        reviewer = folder / "review-patch"
        require(reviewer.is_file() and not reviewer.is_symlink() and reviewer.stat().st_uid == os.getuid()
                and reviewer.stat().st_mode & 0o777 == 0o700, "Check review adapter")
        # 600 seconds for the review itself, and the rest for its optional second route.
        answer = json.loads(subprocess.check_output([reviewer], input=payload, timeout=780, cwd=folder))
        require(type(answer.get("accept")) is bool and isinstance(answer.get("reason"), str)
                and answer["reason"].strip(), "Invalid review")
        save(receipt, dict(answer, digest=digest, at=int(time.time())))
    result = read(receipt)
    require(result["digest"] == digest, "Review mismatch")
    return digest, result


@contextmanager
def approvals(folder):
    """Held changes. They have their own short lock, so approving never waits for a running handoff."""
    file = folder / "approvals.json"
    with (folder / ".approvals.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        rows = read(file) if file.exists() else {}
        before = json.dumps(rows)
        yield rows
        if json.dumps(rows) != before:
            save(file, rows)


def signs(folder):
    """Whether the chief executive signs held changes off. Only the owner switches this on."""
    path = folder / "managers/company.json"
    settings = read(path) if path.exists() else {}
    # claude-max gives every role a shell of its own, and a judge reads a diff nobody trusts yet.
    return (settings.get("enabled") is True and settings.get("approves") is True
            and "claude-max" not in str(settings.get("provider")))


def undecided(row, digest):
    """Whether this exact change is held and nobody approved it, sent it back or sent it to the owner."""
    return row["digest"] == digest and digest not in (row.get("approved"), row.get("refused"), row.get("owner"))


def waiting(folder, tasks):
    """Held changes that need the owner. When the chief executive signs off, only those it sent on."""
    file = folder / "approvals.json"
    rows = {key: row for key, row in (read(file) if file.exists() else {}).items()
            if row["digest"] not in (row.get("approved"), row.get("refused"))}
    if not signs(folder):
        return rows
    return {key: row for key, row in rows.items()
            if row.get("owner") == row["digest"] and tasks.get(key, {}).get("state") == "review"}


@functools.lru_cache
def flaw(name, text):
    """Why a note must not reach a model, else None. It gets the scan of the company notes. Without one it is refused."""
    if len(text) > NOTE:
        return f"longer than {NOTE:,} characters"
    try:
        with tempfile.TemporaryDirectory() as temp:
            copy = Path(temp, name)
            copy.parent.mkdir(parents=True)
            copy.write_text(text)
            tool = work.scanner(read(work.CONFIG) if work.CONFIG.exists() else {})
            rules = {rule for _, rule, _ in work.leaks(temp, tool, ["dir"], None)}
    except (SystemExit, RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError):
        return "not scanned for secrets, check gitleaks in work-push.json"
    return f"possible secret ({', '.join(sorted(rules))})" if rules else None


def evidence(folder, key, digest):
    """The name of Engineering's note on one exact held change, and its text. A note that does not count has no text,
    and one with a flaw has it after its name."""
    name = f"managers/evidence/{key}-{digest[:12]}.md"
    path = folder / name
    real = path.is_file() and not path.is_symlink() and not path.parent.is_symlink()
    text = path.read_text(errors="replace").strip() if real else ""
    if digest[:12] not in text:
        return name, ""
    why = flaw(name, text)
    return (f"{name}: {why}", "") if why else (name, text)


def unsigned(folder, tasks):
    """Held changes the chief executive still has to settle -> the evidence note each still needs first, if any."""
    file, result = folder / "approvals.json", {}
    for key, row in (read(file) if signs(folder) and file.exists() else {}).items():
        if undecided(row, row["digest"]) and tasks.get(key, {}).get("state") == "review":
            name, text = evidence(folder, key, row["digest"])
            result[key] = None if text else name
    return result


def held(folder, key, task, paths, digest, policy):
    """The row of an accepted change that waits for a decision, else False. A decision covers that exact change only."""
    if not any(path.startswith(prefix) for path in paths for prefix in policy.get("approval", [])):
        return False
    with approvals(folder) as rows:
        if rows.get(key, {}).get("digest") != digest:
            rows[key] = dict(digest=digest, objective=task["objective"], paths=paths, worktree=task["worktree"],
                             at=int(time.time()))
        return rows[key].get("approved") != digest and dict(rows[key])


def approve(folder, key, digest=None, by="owner"):
    """The owner approves the change that is held now. Anybody else only the exact change they judged."""
    with approvals(folder) as rows:
        require(key in rows, "No change with this ID waits for approval")
        row = rows[key]
        require(by == "owner" or undecided(row, digest), "The change moved on while it was judged")
        for mark in ("refused", "owner"):
            row.pop(mark, None)
        row.update(approved=row["digest"], by=by)
        return dict(approved=key, files=row["paths"])


def pass_on(folder, key, digest, to, **details):
    """Mark one exact change as "refused", so its worker gets the reason, or as a question for the "owner"."""
    with approvals(folder) as rows:
        require(key in rows and undecided(rows[key], digest), "The change moved on while it was judged")
        rows[key].update(details, **{to: digest})


def reservations(folder, tasks):
    """File -> the change that has waited longest for the owner, or is approved and not merged yet."""
    with approvals(folder) as rows:
        waiting = sorted((row["at"], key) for key, row in rows.items()
                         if tasks.get(key, {}).get("state") == "review")
        return {path: key for _, key in reversed(waiting) for path in rows[key]["paths"]}


def collect(folder, config, policy, tasks):
    patches, accepted, rejected = [], {}, {}
    seen = set()
    # Merging into a file of a change that waits for the owner would void that change and its approval.
    reserved = reservations(folder, tasks)
    # On shared files the higher priority goes first and the other task waits its turn.
    for key, task in sorted(tasks.items(), key=lambda row: (row[1].get("priority", "P9"), row[1].get("created", 0))):
        pid = task.get("pid")
        if task["state"] != "review" or (pid and Path(f"/proc/{int(pid)}").exists()):
            continue
        try:
            paths, patch = snapshot(config, key, task, policy)
            if seen.intersection(paths) or any(reserved.get(path, key) != key for path in paths):
                continue
            try:
                digest, verdict = review(folder, key, task, patch)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                raise RuntimeError(f"Review adapter failed for {key}") from exc
            if verdict["accept"] is not True:
                rejected[key] = (True, str(verdict["reason"])[:1400])
                continue
            seen.update(paths)
            if row := held(folder, key, task, paths, digest, policy):
                if row.get("refused") == digest:
                    rejected[key] = (True, row["reason"][:1400])
                continue
            accepted[key] = digest
            patches.append(patch)
        except (ValueError, subprocess.CalledProcessError, OSError) as exc:
            rejected[key] = (isinstance(exc, Correctable), str(exc)[:600])
    return b"".join(patches), accepted, rejected


def active(folder, config, tasks):
    state = read(folder / "state.json")
    require(enabled(folder) and not state["paused"] and read(folder / "config.json") == config, "Fleet changed")
    require(all(state["tasks"][key] == row for key, row in tasks.items()), "Assignment changed")


def finish(folder, config, batch):
    sha = batch["revision"]
    active(folder, config, batch["tasks"])
    require(fleet.roadmap.baseline(folder, config) == sha, "Staging verification missing")
    subprocess.run([sys.executable, "-IB", str(folder / "publish.py")], check=True, timeout=120)
    require(read(folder / "published.json")["revision"] == sha, "Publication missing")
    # What the adapters proved. A project without staging or a pull request says so here.
    proof = read(folder / "handoff.json").get("verified", "staging and publication")
    with locked(folder) as state:
        active(folder, config, batch["tasks"])
        require(fleet.roadmap.baseline(folder, config) == sha, "Integration advanced")
        for key, digest in batch["reviews"].items():
            state["tasks"][key].update(state="done", updated=int(time.time()),
                evidence=f"Independent review {digest.removeprefix(fleet.CHECKSUM)}, {proof} verified at {sha}.")
        save(folder / "state.json", state)
    with approvals(folder) as rows:
        for key in batch["reviews"]:
            rows.pop(key, None)
    (folder / "handoff-pending.json").replace(folder / ("handoff-" + sha + ".json"))


def reject(state, key, policy, repairable, reason):
    task = state["tasks"][key]
    task.update(state="blocked", updated=int(time.time()),
                evidence="Independent review requires follow-up: " + reason)
    if repairable and policy.get("repair_once") is True and "review_feedback" not in task:
        task.update(state="ready", review_feedback=dict(previous=task["worktree"], reason=reason))


def send_back(folder, key, reason):
    """Give a finished task back to its worker, as if its review had been refused. The handoff service holds
    .handoff.lock for its whole pass, so while this holds it no batch is in work and none can start."""
    folder, reason = folder.resolve(strict=True), fleet.words(reason.strip())
    with locked(folder) as state, (folder / ".handoff.lock").open("a") as service:
        try:
            fcntl.flock(service, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("The handoff service is working and may hold this change. Try again after its pass") from None
        pending, task = folder / "handoff-pending.json", state["tasks"].get(key)
        require(task, "Unknown task ID")
        require(task["state"] in ("review", "blocked"), "Only a task in review or blocked can be sent back")
        require(not pending.exists() or key not in read(pending)["tasks"],
                "The task is part of a merge that is not finished. See handoff-pending.json")
        pid, tree = task.get("pid"), task.get("worktree")
        require(task.get("attempt") and pid and tree and Path(tree).is_dir(),
                "The task has no finished attempt with an existing worktree folder")
        require(not Path(f"/proc/{int(pid)}").exists(), "Its worker may still be alive")
        # The same change can come back with the same digest, so its approval has to end here. It is written first:
        # if this stops halfway, the next pass refuses the change.
        with approvals(folder) as rows:
            if key in rows:
                rows[key].pop("approved", None)
                rows[key].update(refused=rows[key]["digest"], reason=reason)
        task.update(state="ready", updated=int(time.time()), evidence="Sent back: " + reason,
                    review_feedback=dict(previous=tree, reason=reason))
        save(folder / "state.json", state)
    return dict(sent_back=key, previous=tree)


def resume(folder, policy):
    """Continue a worker that ran out of budget once, starting from its preserved checkout."""
    if policy.get("repair_once") is not True:
        return
    with locked(folder) as state:
        stopped = [t for t in state["tasks"].values()
                   if t["state"] == "blocked" and t.get("evidence", "").startswith("Exit ")
                   and " Budget stop (" in t["evidence"] and "review_feedback" not in t
                   and Path(t["worktree"]).is_dir() and not Path(f"/proc/{int(t['pid'])}").exists()]
        for task in stopped:
            task.update(state="ready", updated=int(time.time()), review_feedback=dict(
                previous=task["worktree"], reason="The previous worker ran out of budget before finishing. Review "
                "its diff, carry over what is correct, complete the gaps, run the focused tests and report."))
        if stopped and not state["paused"]:
            save(folder / "state.json", state)


def check_patch(folder, tree, keys):
    """Run the operator's checks. Return the output tail on failure, else None."""
    log = folder / "handoff-check.log"
    with log.open("wb") as output:
        result = subprocess.run([folder / "check-patch"], cwd=tree, timeout=CHECKS, stdout=output,
                                stderr=subprocess.STDOUT, input=json.dumps(keys).encode())
    if result.returncode == 0:
        return None
    shutil.copy(log, folder / "handoff-check.failed.log")  # the next check starts a new log
    text = re.sub(r"\x1b\[[0-9;]*m", "", log.read_text(errors="replace"))
    return re.sub(r"[^\x20-\x7e\n]", "", text)[-1400:].strip() or f"Exit {result.returncode}"


def trial(folder, config, policy, rows, base, tree):
    """Check some of a batch and restore the tree. Return the failure, else None."""
    active(folder, config, rows)
    patch, accepted, _ = collect(folder, config, policy, rows)
    require(list(accepted) == list(rows), "Patch changed")
    subprocess.run(["git", "apply", "--index"], cwd=tree, input=patch, check=True)
    expected = git(tree, "write-tree")
    try:
        return check_patch(folder, tree, list(rows))
    finally:
        require(git(tree, "write-tree") == expected and git(tree, "rev-parse", "HEAD") == base
                and not git(tree, "diff", "--name-only"), "Integration changed during tests")
        subprocess.run(["git", "apply", "--index", "--reverse"], cwd=tree, input=patch, check=True)


def isolate(folder, config, policy, rows, base, tree):
    """Find the change that breaks a batch. Send it back only if it also fails alone."""
    keys, good, bad, failure = list(rows), 0, len(rows), None
    while bad - good > 1:
        middle = (good + bad) // 2
        result = trial(folder, config, policy, {k: rows[k] for k in keys[:middle]}, base, tree)
        if result is None:
            good = middle
        else:
            bad, failure = middle, result
    key = keys[bad - 1]
    if bad > 1:
        failure = trial(folder, config, policy, {key: rows[key]}, base, tree)
    if failure is not None:
        with locked(folder) as state:
            active(folder, config, rows)
            reject(state, key, policy, True, "Operator checks failed: " + failure)
            save(folder / "state.json", state)
    return key


def integrate(folder, config, policy, tasks, base):
    tree, _, _ = fleet_candidate.check(folder, base)
    patch, accepted, rejected = collect(folder, config, policy, tasks)
    with locked(folder) as state:
        active(folder, config, tasks)
        for key, (repairable, reason) in rejected.items():
            reject(state, key, policy, repairable, reason)
        if rejected:
            save(folder / "state.json", state)
    if not accepted:
        return
    rows = {k: tasks[k] for k in accepted}
    active(folder, config, rows)
    require(fleet.roadmap.baseline(folder, config) == base, "Baseline changed")
    require(collect(folder, config, policy, rows) == (patch, accepted, {}), "Patch changed")

    def apply(*args):
        subprocess.run(["git", "apply", "--index", *args], cwd=tree, input=patch, check=True)

    active(folder, config, rows)
    require(fleet.roadmap.baseline(folder, config) == base, "Integration changed")
    apply("--check")
    apply()
    expected = git(tree, "write-tree")
    failure = None
    try:
        failure = check_patch(folder, tree, list(accepted))
        if failure is not None:
            raise subprocess.CalledProcessError(1, "check-patch")
        active(folder, config, rows)
        require(git(tree, "write-tree") == expected and git(tree, "rev-parse", "HEAD") == base
                and git(tree, "branch", "--show-current") == config["base"]
                and not git(tree, "diff", "--name-only"), "Integration changed during tests")
    except Exception:
        if git(tree, "write-tree") == expected and git(tree, "rev-parse", "HEAD") == base:
            apply("--reverse")
        if (failure is None or policy.get("repair_once") is not True
                or fleet.roadmap.baseline(folder, config) != base):
            raise
        if len(rows) > 1:
            key = isolate(folder, config, policy, rows, base, tree)
            return integrate(folder, config, policy, {k: t for k, t in rows.items() if k != key}, base)
        with locked(folder) as state:
            active(folder, config, rows)
            reject(state, next(iter(rows)), policy, True, "Operator checks failed: " + failure)
            save(folder / "state.json", state)
        return
    git(tree, "commit", "-m", "feat: integrate reviewed " + ", ".join(accepted))
    sha = git(tree, "rev-parse", "HEAD")
    require(git(tree, "rev-parse", "HEAD^{tree}") == expected and git(tree, "rev-parse", "HEAD^") == base,
            "Unexpected commit")
    batch = dict(revision=sha, tasks=rows, reviews={key: fleet.CHECKSUM + digest for key, digest in accepted.items()})
    save(folder / "handoff-pending.json", batch)
    active(folder, config, rows)
    fleet_candidate.run(folder, sha)
    fleet_candidate.run(folder, sha, apply=True)
    finish(folder, config, batch)


def enabled(folder):
    team = folder / "managers/team.json"
    return (read(folder / "handoff.json").get("enabled") is True
            and (not team.exists() or read(team).get("enabled") is True))


def run(folder):
    folder = folder.resolve(strict=True)
    with (folder / ".handoff.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # A manual staging run owns its receipt until recovery or verification.
        with (folder / ".staging.lock").open("a") as staging:
            try:
                fcntl.flock(staging, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print("Staging busy")
                return
        if not enabled(folder) or read(folder / "state.json")["paused"]:
            return
        alert = folder / "handoff-alert.json"
        signature = fingerprint(folder)
        previous = read(alert) if alert.exists() else {}
        attempts = previous.get("attempts", 0) if previous.get("signature") == signature else 0
        if attempts >= 2:
            raise RuntimeError("Unchanged handoff requires inspection of handoff-alert.json")
        try:
            advance(folder)
        except Exception as exc:
            candidate = folder / "candidate.json"
            status = read(candidate).get("status") if candidate.exists() else None
            save(alert, dict(at=int(time.time()), signature=signature, attempts=attempts + 1,
                             candidate=status, error=str(exc)[:600]))
            raise
        if alert.exists():
            alert.replace(folder / "handoff-last-alert.json")


def fingerprint(folder):
    state = read(folder / "state.json")
    inputs = {k: (t.get("attempt"), t["state"], t.get("updated"))
              for k, t in state["tasks"].items()}
    paths = ("candidate.json", "published.json", "handoff-pending.json", "handoff.json")
    receipts = [read(folder / p) if (folder / p).exists() else None for p in paths]
    return hashlib.sha256(json.dumps([inputs, receipts], sort_keys=True).encode()).hexdigest()


def advance(folder):
    config = read(folder / "config.json")
    for name in ("check-patch", "publish.py"):
        adapter = folder / name
        require(adapter.is_file() and not adapter.is_symlink() and adapter.stat().st_uid == os.getuid()
                and not adapter.stat().st_mode & 0o022, "Check operator adapter " + name)
    policy = read(folder / "handoff.json")
    require(policy.get("enabled") is True and config.get("supervise") is True
            and config.get("roadmap") is True and config["agent"] == "hermes", "Handoff disabled")
    with locked(folder) as state:
        if state["paused"]:
            return
        tasks = {k: t for k, t in state["tasks"].items() if t["state"] == "review"}
    pending = folder / "handoff-pending.json"
    if pending.exists():
        batch = read(pending)
        candidate = read(folder / "candidate.json")
        # Retry only a failed preparation. Interrupted switches need reconciliation.
        if (candidate["status"] == "preflight_failed" and candidate["revision"] == batch["revision"]
                and not batch.get("retried")):
            active(folder, config, batch["tasks"])
            batch["retried"] = True
            save(pending, batch)
            fleet_candidate.run(folder, batch["revision"], apply=True)
        finish(folder, config, batch)
    elif tasks := fleet_ci.mergeable(folder, config, policy, tasks):
        base = fleet.roadmap.baseline(folder, config)
        require(base, "No verified integration baseline")
        # Integration tests can take long. Fill free worker places first, while the baseline is clean.
        fleet.run(folder, "dispatch", apply=True)
        integrate(folder, config, policy, tasks, base)
    if (folder / "roadmap.json").exists():
        with locked(folder) as state:
            report = fleet.roadmap.reconcile(folder, config, state, int(time.time()))
            if report["queued"]:
                save(folder / "state.json", state)
    resume(folder, policy)
    ci = fleet_ci.check(folder, config, policy) if policy.get("ci") else {}
    active(folder, config, {})
    result = fleet.run(folder, "dispatch", apply=True)
    status = dict(at=int(time.time()), revision=fleet.roadmap.baseline(folder, config),
                  ci=ci.get("status"), **result)
    save(folder / "handoff-status.json", status)
    print(json.dumps(result))


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("project", type=slug)
    parser.add_argument("--approve", type=slug, metavar="ID")
    parser.add_argument("--send-back", type=slug, metavar="ID", help="return a finished task with the reason on stdin")
    args = parser.parse_args()
    root = Path.home() / ".config/agent-ops-kit/fleet" / args.project
    if args.approve:
        print(json.dumps(approve(root, args.approve)))
    elif args.send_back:
        try:
            print(json.dumps(send_back(root, args.send_back, sys.stdin.read())))
        except (OSError, KeyError, ValueError, TypeError) as exc:
            sys.exit("fleet-send-back: " + (str(exc) if type(exc) is ValueError else "Check the project and its ledger"))
    else:
        run(root)
