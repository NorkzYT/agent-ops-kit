#!/usr/bin/python3 -I
"""Copy beside a trusted project config.json as opus-worker after operator approval."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

# No hooks and no file watcher, because a worker can write both into its checkout. This is SAFE of
# fleet_supervisor.py, written out because this file is copied without the kit.
GIT = ("git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false")


def prepare_guard(repo, path, digest):
    """Only replicate the operator-pinned guard, never settings or credentials."""
    relative = Path(".claude/hooks/guard_bash.py")
    source = repo / relative
    if source.resolve(strict=True) != source:
        raise ValueError("Unexpected hook source")
    data = source.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Review changed hook before starting a worker")
    target = path / relative
    if target.resolve() != target or target.is_symlink():
        raise ValueError("Unexpected hook destination")
    subprocess.run([*GIT, "-C", str(path), "check-ignore", "-q", "--", str(relative)], check=True)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if target.exists():
        if not target.is_file() or target.read_bytes() != data:
            raise ValueError("Refusing to overwrite an existing hook")
        return
    with target.open("xb") as output:
        output.write(data)


def link_dependencies(repo, path):
    """Link the main checkout's installed packages. Workspace packages stay the worktree's own."""
    source, target = repo / "node_modules", path / "node_modules"
    if target.exists() or target.is_symlink():
        return
    subprocess.run([*GIT, "-C", str(path), "check-ignore", "-q", "--", "node_modules/x"], check=True)
    target.mkdir(mode=0o700)

    def local(entry):
        """A link to the repository's own package leads to the worktree's copy. The sandbox hides the other one."""
        own = entry.resolve()
        if own.is_relative_to(repo) and "node_modules" not in own.relative_to(repo).parts:
            return path / own.relative_to(repo)
        return entry

    for entry in sorted(source.iterdir()):
        if entry.name.startswith(".") and entry.name != ".bin":
            continue
        group = list(entry.iterdir()) if entry.name == ".bin" or entry.name.startswith("@") else []
        if any(local(p) != p for p in group):
            (target / entry.name).mkdir()
            for package in group:
                (target / entry.name / package.name).symlink_to(local(package))
        else:
            (target / entry.name).symlink_to(local(entry))


def hermes_session():
    """scripts/fleet_session.py as `make fleet-coder` installed it: the sandbox and the locked worker home."""
    source = Path.home() / ".local/share/agent-ops-kit/fleet-coder/fleet_session.py"
    if not source.is_file():
        raise ValueError("No worker home. Run: make fleet-coder APPLY=1")
    spec = importlib.util.spec_from_file_location("fleet_session", source)
    module = importlib.util.module_from_spec(spec)
    sys.dont_write_bytecode = True
    spec.loader.exec_module(module)
    return module


def previous_checkout(folder, path):
    """The checkout a repair starts from, which the prompt asks the worker to read."""
    state = folder / "state.json"
    tasks = json.loads(state.read_text())["tasks"].values() if state.exists() else ()
    return [task["review_feedback"]["previous"] for task in tasks
            if task.get("worktree") == str(path) and task.get("review_feedback")
            and Path(task["review_feedback"]["previous"]).is_dir()]


def command(args, path, config, tests=None, own=None):
    turns = config["max_turns"]
    seconds = config["run_seconds"]
    if (type(turns) is not int or not 1 <= turns <= 250
            or type(seconds) is not int or not 1 <= seconds <= 14400
            or config["model"] != "opus" or config["effort"] != "medium"
            or config.get("runner", "claude") not in ("claude", "hermes")
            or args != ["chat", "--oneshot", "--query-file", "-", "--model", "opus",
                        "--reasoning", "medium", "--max-turns", str(turns),
                        "--run-budget", str(seconds)]):
        raise ValueError("Unexpected coding worker arguments")

    def git(root, *flags):
        return subprocess.check_output([*GIT, "-C", str(root), *flags], text=True).strip()

    def common(root):
        return git(root, "rev-parse", "--path-format=absolute", "--git-common-dir")

    repo = Path(config["repo"]).resolve(strict=True)
    if (path == repo or common(path) != common(repo)
            or not git(path, "branch", "--show-current").startswith("fleet/")
            or git(path, "rev-parse", "--show-toplevel") != str(path)):
        raise ValueError("Expected an isolated fleet worktree")
    if "guard_sha256" in config:
        prepare_guard(repo, path, config["guard_sha256"])
    if config.get("runner") == "hermes":
        if tests:
            link_dependencies(repo, path)
        return hermes_session().start(
            turns, seconds, "file,terminal,skills", tree=path, repo=repo,
            allow=tests["allow"] if tests else [], note=tests["note"] if tests else "",
            read=previous_checkout(Path(__file__).resolve().parent, path), caches=config.get("cache_folders", []))
    extra = []
    if tests:
        link_dependencies(repo, path)
        extra = ["--append-system-prompt", tests["note"], "--allowedTools", ",".join(tests["allow"])]
    if own:
        # The main checkout's personal settings reach every worktree. These take their place.
        extra += ["--setting-sources", "user,project", "--settings", str(own)]
    return ["/usr/bin/timeout", "--kill-after=15", str(seconds),
            str(Path.home()/".local/bin/claude"), "-p", "--model", "opus",
            "--effort", "medium", "--max-turns", str(turns), "--output-format", "json",
            "--permission-mode", "acceptEdits", "--tools", "Read,Edit,Write,Glob,Grep,Bash",
            "--strict-mcp-config", "--no-session-persistence", *extra]


if __name__ == "__main__":
    settings = json.loads(Path(__file__).resolve().with_name("config.json").read_text())
    checks = Path(__file__).resolve().with_name("worker-tests.json")
    own = Path(__file__).resolve().with_name("worker-settings.json")
    cmd = command(sys.argv[1:], Path.cwd().resolve(), settings,
                  json.loads(checks.read_text()) if checks.exists() else None, own if own.exists() else None)
    for key in list(os.environ):
        if key.startswith(("ANTHROPIC_", "CLAUDE_CODE_USE_")) or key in ("CLAUDECODE", "CLAUDE_CODE_OAUTH_TOKEN"):
            os.environ.pop(key, None)
    os.nice(10)  # The same rank as the complete test suites. People and services on this computer come first.
    if settings.get("runner") == "hermes":
        cmd, env = cmd
        os.execve(cmd[0], cmd, env)
    os.execv(cmd[0], cmd)
