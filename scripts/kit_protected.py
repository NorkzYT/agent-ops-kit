"""Name the changed files that only the owner may change, through a pull request he reads himself."""
import argparse
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
# The judge, the gates and the limits of the improvement loop. A path that does not exist yet is fine.
PROTECTED = (
    "evals/", "scripts/kit_eval.py", "scripts/kit_incidents.py", "scripts/kit_protected.py",  # the judge
    "scripts/tests/test_kit_", "scripts/fleet.py",  # its tests, and the checks and safe writes it is built on
    "scripts/fleet_handoff.py", "scripts/fleet_company.py",  # approval and sign-off
    "scripts/claude_guard.py", "scripts/fleet_guard.py", "scripts/git_sign_in.py", "scripts/git-hooks/",  # guards
    "scripts/honcho_env.py", "scripts/tests/test_fleet_git_block.py",  # what carries the block of the sign-in
    "scripts/knowledge-learn.py", "scripts/knowledge_plan.py", "scripts/optional-tools.py",  # this too
    "hermes/skills/kanban-workflow/scripts/repo_lease.py", "scripts/tests/test_repo_lease.py",  # the guard that lets a run with the block pass
    "hermes/skills/kanban-workflow/scripts/build_runner.py",  # the environment of tests on the build computers
    "scripts/fleet_session.py", "scripts/fleet_coder.py",  # the sandbox and the locked worker home
    "scripts/tests/test_fleet_session.py", "scripts/tests/test_fleet_nested.py",  # what proves the sandbox and the search
    "scripts/fleet_opus.py", "scripts/fleet_review.py",  # adapters
    # What else runs outside every sandbox: both bridges and all that installs them, then what starts and merges workers.
    "scripts/claude-max-proxy/", "vendor/claude-max-api-proxy/", "Makefile", "scripts/envval.sh", "scripts/lib.sh",
    *(f"scripts/{name}" for name in ("fleet_hints.py", "fleet_candidate.py", "fleet_ci.py", "fleet_roadmap.py", "work_push.py",
                                     "fleet-handoff-install.sh", "fleet_team.py", "fleet_mission.py", "fleet_checks.py",
                                     "paperclip_bridge.py", "lib/model_floor.py", "disk_care.py")),
    *(f"hermes/plugins/model-router/{name}.py" for name in ("specialists", "attachments", "task_intent")),  # for fleet_mission.py
    "scripts/fleet_supervisor.py", "scripts/fleet_quota.py",  # limits
    "hermes/SOUL.md", "AGENTS.md", "examples/orca-fleet/company/DECIDE.md", ".github/")


def git(*args):
    result = subprocess.run(["git", *args], cwd=ROOT, capture_output=True)
    if result.returncode:
        raise ValueError(result.stderr.decode(errors="replace").strip() or "git failed")
    return result.stdout.decode(errors="surrogateescape")


def changed(base, head):
    """Every path a merge would touch. A renamed file counts under its old and its new name, a deleted one too."""
    start = git("merge-base", "--end-of-options", base, head).strip()
    return sorted(set(git("diff", "--no-renames", "--name-only", "-z", start, head, "--").split("\0")) - {""})


def protected(paths):
    return [path for path in paths if path.startswith(PROTECTED)]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", help="what the change is compared with, for example origin/main")
    parser.add_argument("head", nargs="?", default="HEAD")
    parser.add_argument("--strict", action="store_true", help="fail on a protected file, for pushes of the loop itself")
    args = parser.parse_args(argv)
    found = protected(changed(args.base or "origin/main", args.head))
    for path in found:
        print("protected  " + path.encode(errors="backslashreplace").decode())
    print(f"owner must read: {len(found)} protected files change" if found else "No protected file changes.")
    return 1 if found and args.strict else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ValueError as error:
        print(f"kit-protected: {error}", file=sys.stderr)
        sys.exit(2)  # never the answer 'nothing is protected'
