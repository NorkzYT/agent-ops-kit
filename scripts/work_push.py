"""Push finished work that exists only on this computer, each branch under its own name."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import fcntl
import fnmatch
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

CONFIG = Path.home() / ".config/agent-ops-kit/work-push.json"
QUIET = 24 * 3600  # a checkout nobody touched for a day is finished
WAITING = 3600  # so is a worker's change that has waited an hour for review or approval
MAX_FILE = 20 * 1024 * 1024
# Other people, releases or the review service decide what lands on these.
SHARED = re.compile(r"(main|master|develop|development|staging|production|prod|old-main)$|(release|integration|backup)/|.*/main$")
NOTES = "company/notes"
# The fleet records checksums next to file names such as "access.md", which the default rules take for keys.
CHECKSUMS = """[extend]
useDefault = true
[[rules]]
id = "generic-api-key"
[[rules.allowlists]]
condition = "AND"
regexTarget = "secret"
paths = ['(^|/)(state|company-state|approvals|handoff-[0-9a-f]{40})\\.json$']
regexes = ['^[0-9a-f]{40}([0-9a-f]{24})?$']
"""
# Never copied, even when a project forgot to ignore them.
PRIVATE = (".env", ".env.*", "*.env", "*.pem", "*.key", "*.p8", "*.p12", "*.pfx", "*.jks", "*.keystore", "id_rsa*",
           "id_ed25519*", "credentials*.json", "service-account*.json", "google-services.json", "GoogleService-Info.plist",
           ".npmrc", ".netrc", "auth.json", "settings.local.json")
EXAMPLES = (".example", ".sample", ".template", ".tmpl")
FOLDER_FILES = (".md", ".json", ".py", ".sh", ".txt", ".csv", ".xlsx", ".toml", ".yml", ".yaml", "")


def git(root, *args, env=None, text=None, check=True, seconds=120):
    clean = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    result = subprocess.run(["git", "-C", str(root), "-c", "gc.auto=0", "-c", "core.hooksPath=/dev/null", *args],
                            input=text, capture_output=True, text=True, errors="surrogateescape", timeout=seconds,
                            env=dict(clean, GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", **(env or {})))
    if check and result.returncode:
        raise RuntimeError(f"git {args[0]} failed in {Path(root).name}: {result.stderr.strip()[-300:]}")
    return result.stdout


def private(path):
    name = Path(path).name
    return not name.endswith(EXAMPLES) and any(fnmatch.fnmatch(name, pattern) for pattern in PRIVATE)


def worktrees(repo):
    rows = git(repo, "worktree", "list", "--porcelain").split("\n\n")
    return [Path(row.splitlines()[0][9:]) for row in rows
            if row.startswith("worktree ") and os.path.isdir(row.splitlines()[0][9:])]


def unfinished(tree):
    """Files of a checkout that are not in a commit, without links to installed packages."""
    names = {n for args in (("ls-files", "-z", "--others", "--exclude-standard"), ("diff", "--name-only", "-z", "HEAD"))
             for n in git(tree, *args).split("\0") if n and Path(n).name != "node_modules"}
    keep = [n for n in names if not (private(n) or (tree / n).is_dir() and not (tree / n).is_symlink()
                                     or (tree / n).is_file() and (tree / n).stat().st_size > MAX_FILE)]
    return sorted(keep), sorted(names - set(keep))


def quiet(tree, names, now):
    """Whether nobody changed these files for a day."""
    return all(now - (tree / n).lstat().st_mtime > QUIET for n in names if os.path.lexists(tree / n))


def commit_files(tree, names, parent):
    """A commit with these files on top of `parent`. The checkout and its index stay as they are."""
    with tempfile.TemporaryDirectory() as temp:
        env = {"GIT_INDEX_FILE": temp + "/index"}
        own = Path(git(tree, "rev-parse", "--path-format=absolute", "--git-path", "index").strip())
        if own.exists():
            shutil.copyfile(own, temp + "/index")  # keeps file times, so nothing unchanged is read again
        git(tree, "read-tree", "HEAD", env=env)
        listed = Path(temp, "names")
        listed.write_bytes(b"\0".join(os.fsencode(":(top,literal)" + name) for name in names))
        git(tree, "add", "-A", f"--pathspec-from-file={listed}", "--pathspec-file-nul", env=env)
        content = git(tree, "write-tree", env=env).strip()
    if content == git(tree, "rev-parse", parent + "^{tree}").strip():
        return parent
    # The date comes from the parent, so a reviewed secret finding keeps its fingerprint.
    when = git(tree, "show", "-s", "--format=%cI", parent).strip()
    return git(tree, "commit-tree", content, "-p", parent, "-m", f"chore: save finished work of {tree.name}",
               env=dict(GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)).strip()


def waiting_workers(folder, now):
    """Branches of workers that finished and wait for review or approval. Other worker branches are not finished,
    or their work is already on the integration branch."""
    state = Path(folder).expanduser() / "state.json" if folder else None
    tasks = json.loads(state.read_text())["tasks"].values() if state and state.exists() else ()
    return {t["branch"] for t in tasks if t["state"] == "review" and t.get("branch") and now - t["updated"] > WAITING}


def pull_requests(url):
    """Names of branches with an open pull request, and the last commit of every merged one."""
    slug = url.removeprefix("https://github.com/").removesuffix(".git")
    rows = subprocess.run(["gh", "api", "--paginate", f"repos/{slug}/pulls?state=all&per_page=100", "-q",
                           ".[]|[.state,(.merged_at//\"\"),.head.sha,.head.ref]|@tsv"],
                          capture_output=True, text=True, check=True, timeout=120).stdout.splitlines()
    rows = [row.split("\t") for row in rows]
    return {r[3] for r in rows if r[0] == "open"}, {r[2] for r in rows if r[1]}


def merged(repo, sha, targets):
    """Whether merging this commit would change nothing, also after a squash merge."""
    for target in targets:
        result = subprocess.run(["git", "-C", str(repo), "merge-tree", "--write-tree", target, sha],
                                capture_output=True, text=True, timeout=120)
        if result.returncode == 0 and result.stdout.split()[0] == git(repo, "rev-parse", target + "^{tree}").strip():
            return True
    return False


def ancestor(repo, old, new):
    return subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", old, new],
                          capture_output=True, timeout=60).returncode == 0


def leaks(repo, scanner, args, rules):
    """Findings as (commit or file, rule). The values themselves are never kept."""
    with tempfile.TemporaryDirectory() as temp:
        report = Path(temp, "report.json")
        rule = ["--config", str(rules)] if rules else []
        result = subprocess.run([*scanner, *args, "--no-banner", "--redact", "--exit-code", "0", "--report-format", "json",
                                 "--report-path", str(report), *rule, "."], cwd=repo, capture_output=True, timeout=600)
        if result.returncode or not report.exists():
            raise RuntimeError("The secret scan failed, so nothing was pushed")
        return [(row.get("Commit") or row["File"], row["RuleID"], row["File"]) for row in json.loads(report.read_text())]


def copy_folder(source, target):
    """Notes and settings of a private project folder. Logs, locks and old copies stay behind."""
    for path in sorted(source.rglob("*")):
        inside = path.relative_to(source)
        if (path.is_symlink() or not path.is_file() or path.suffix not in FOLDER_FILES or private(path)
                or path.stat().st_size > MAX_FILE or path.name.startswith(".")
                or any(re.match(r"(before|backup|recovery)[-.]|bin$|__pycache__$|\.", part) for part in inside.parts[:-1])):
            continue
        (target / inside).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target / inside)


def github(url):
    match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:)([\w.-]+/[\w.-]+?)(?:\.git)?/?", url.strip())
    if not match:
        raise RuntimeError("Expected a GitHub remote")
    row = json.loads(subprocess.run(["gh", "api", "repos/" + match[1]], capture_output=True, text=True, check=True,
                                    timeout=60).stdout)
    if row["private"] is not True:
        raise RuntimeError("The repository is public. Work there would become visible to everyone")
    return "https://github.com/" + row["full_name"] + ".git"


def tree_of(repo, folder):
    """Write a plain folder as a Git tree without touching any checkout."""
    with tempfile.TemporaryDirectory() as temp:
        env = {"GIT_INDEX_FILE": temp + "/index"}
        store = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()
        subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "core.excludesFile=/dev/null", "--git-dir", store,
                        "--work-tree", str(folder), "add", "-A", "-f", "."],
                       cwd=folder, env=dict(os.environ, **env), check=True, capture_output=True, timeout=120)
        return git(repo, "write-tree", env=env).strip()


def finished(repo, row, remote, opened, merges, now):
    """Local branches whose finished work GitHub does not have, and what is left out with the reason."""
    heads = f"refs/remotes/{remote}/"
    there = dict(line.split(" ")[::-1] for line in git(
        repo, "for-each-ref", "--format=%(objectname) %(refname)", heads).splitlines())
    there = {name[len(heads):]: sha for name, sha in there.items()}
    there.pop("HEAD", None)
    default = git(repo, "rev-parse", "--abbrev-ref", remote + "/HEAD", check=False).strip().removeprefix(remote + "/")
    # A branch whose content is on one of these needs no branch of its own.
    targets = [heads + n for n in there if n == default or n == "main" or n.startswith("integration/")]
    trees = worktrees(repo)
    checkouts = {git(tree, "branch", "--show-current").strip(): tree for tree in trees}
    workers, tips, left = waiting_workers(row.get("folder"), now), {}, {}
    for line in git(repo, "for-each-ref", "--format=%(objectname) %(refname:short)", "refs/heads").splitlines():
        sha, name = line.split(" ", 1)
        if SHARED.match(name) or name == default or name.startswith("fleet/") and name not in workers:
            continue
        tree, files = checkouts.get(name), []
        if tree:
            files, stay = unfinished(tree)
            # The main checkout belongs to a person.
            if files and name not in workers and (tree == trees[0] or not quiet(tree, files, now)):
                left[name] = f"{len(files)} files still in work in {tree.name}"
                files = []
            elif files and stay:
                left[name] = "not pushed: " + ", ".join(stay[:5])
        if files:
            old = there.get(name)
            sha = commit_files(tree, files, old if old and ancestor(repo, sha, old) else sha)
        if sha == there.get(name):
            continue
        tips[name] = sha
    known = set(git(repo, "rev-list", "--stdin", text="".join(sha + "\n" for sha in tips.values()) + "".join(
        "^" + sha + "\n" for name, sha in there.items() if not name.startswith("backup/"))).split()) if tips else set()
    tips = {name: sha for name, sha in tips.items() if sha in known and sha not in merges}
    with ThreadPoolExecutor(3) as pool:
        for (name, sha), done in zip(list(tips.items()), pool.map(lambda sha: merged(repo, sha, targets), list(tips.values()))):
            old = there.get(name)
            if done:
                del tips[name]
            elif name in opened:
                left[name] = "has an open pull request, push it yourself"
                del tips[name]
            elif old and not ancestor(repo, old, sha):
                left[name] = "GitHub has other commits on this branch"
                del tips[name]
    return tips, left


def notes(repo, folder, remote, scanner):
    """The private project folder as one commit on its own branch. None when nothing changed."""
    with tempfile.TemporaryDirectory() as temp:
        copied, rules = Path(temp, "notes"), Path(temp, "rules.toml")
        copied.mkdir()
        copy_folder(Path(folder).expanduser().resolve(strict=True), copied)
        rules.write_text(CHECKSUMS)
        held = {"notes " + name: rule for _, rule, name in leaks(copied, scanner, ["dir"], rules)}
        for name in held:
            (copied / name[6:]).unlink(missing_ok=True)
        content = tree_of(repo, copied)
    old = git(repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/{remote}/{NOTES}", check=False).strip()
    if old and content == git(repo, "rev-parse", old + "^{tree}").strip():
        return None, held
    return git(repo, "commit-tree", content, *(["-p", old] if old else []), "-m", "docs: update company notes").strip(), held


def push(row, apply, scanner):
    repo, remote = Path(row["repo"]).expanduser().resolve(strict=True), row.get("remote", "origin")
    url = github(git(repo, "remote", "get-url", remote))
    git(repo, "fetch", "--quiet", "--no-tags", "--prune", remote, f"+refs/heads/*:refs/remotes/{remote}/*", seconds=300)
    tips, left = finished(repo, row, remote, *pull_requests(url), time.time())
    rules, held = next((p for p in (repo / ".gitleaks.toml",) if p.is_file()), None), {}
    since = ["--not", f"--exclude={remote}/backup/*", f"--remotes={remote}"]
    # Drop every branch that carries a finding, until the rest is clean.
    found = {commit: rule for commit, rule, _ in leaks(
        repo, scanner, ["git", "--log-opts=" + " ".join([*sorted(set(tips.values())), *since])], rules)} if tips else {}
    for name, sha in list(tips.items()) if found else ():
        reached = set(git(repo, "rev-list", sha, *since).split()) & found.keys()
        if reached:
            held[name] = sorted({found[c] for c in reached})
            del tips[name]
    if row.get("folder"):
        commit, more = notes(repo, row["folder"], remote, scanner)
        held.update(more)
        if commit:
            tips[NOTES] = commit
    result = dict(repo=repo.name, branches=sorted(tips), held=held, left=left)
    if not tips:
        return dict(result, status="nothing to push")
    if not apply:
        return dict(result, status="preview")
    # No force: GitHub refuses a branch that got other commits in the meantime.
    git(repo, "push", "--quiet", "--no-follow-tags", url, *(f"{sha}:refs/heads/{name}" for name, sha in tips.items()),
        seconds=900)
    there = dict(line.split("\t")[::-1] for line in git(repo, "ls-remote", "--heads", url).splitlines())
    missing = [name for name, sha in tips.items() if there.get("refs/heads/" + name) != sha]
    if missing:
        raise RuntimeError("GitHub does not show " + ", ".join(missing))
    for name, sha in tips.items():
        git(repo, "update-ref", f"refs/remotes/{remote}/{name}", sha)
    return dict(result, status="pushed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="push; without it only show what would be pushed")
    parser.add_argument("--only", help="one repository folder name")
    args = parser.parse_args()
    os.umask(0o077)
    if not CONFIG.exists():
        raise SystemExit(f"List your repositories in {CONFIG}. See docs/work-push.md")
    settings = json.loads(CONFIG.read_text())
    scanner = shutil.which(os.path.expanduser(settings.get("gitleaks", "gitleaks")))
    if not scanner:
        raise SystemExit("Install gitleaks or set its path in work-push.json")
    scanner = [scanner]
    if settings.get("reviewed"):  # findings the owner looked at, one gitleaks fingerprint per line
        scanner += ["--gitleaks-ignore-path", str(Path(settings["reviewed"]).expanduser().resolve(strict=True))]
    failed = 0
    with CONFIG.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for row in settings["repositories"]:
            if args.only and Path(row["repo"]).name != args.only:
                continue
            try:
                result = push(row, args.apply, scanner)
            except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
                failed += 1
                result = dict(repo=Path(row["repo"]).name, status="failed", why=str(error)[:400])
            print(json.dumps(result), flush=True)
    return bool(failed)


if __name__ == "__main__":
    sys.exit(main())
