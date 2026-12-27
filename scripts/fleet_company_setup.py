"""Give a project a company: roles, decision rules, org chart, schedules and the answering service."""
import argparse
import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import sys
from urllib.error import URLError

import fleet
import fleet_company as company
import fleet_supervisor as supervisor
import fleet_team as team
from fleet import require, save
import paperclip_bridge as board

KIT = Path(__file__).resolve().parents[1]
FILES = KIT / "examples/orca-fleet/company"
# Paperclip role, title and manager for the org chart.
CHART = {
    "ceo": ("ceo", "Chief Executive", None),
    "cto": ("cto", "Chief Technology Officer", "ceo"),
    "cfo": ("cfo", "Chief Financial Officer", "ceo"),
    "product": ("pm", "Head of Product", "ceo"),
    "operations": ("devops", "Head of Operations", "ceo"),
    "marketing": ("cmo", "Marketing", "ceo"),
    "business": ("general", "Business", "cfo"),
    "sales": ("general", "Head of Sales", "marketing"),
    "support": ("general", "Head of Support", "operations"),
    "security": ("security", "Head of Security", "cto"),
    "engineering": ("engineer", "Engineering", "cto"),
}
FIRST = ("First read ~/.config/agent-ops-kit/fleet/{}/managers/DECIDE.md. It says who decides what, and it replaces "
         "any text below that sends a question or a decision to the owner.\n\n")
MINUTES = dict(engineering="*/15 * * * *", marketing="5,20,35,50 * * * *", business="10,25,40,55 * * * *")


def create(path, body, mode=0o600):
    """Never replace a file the project already has."""
    if path.exists():
        return False
    path.write_text(body)
    path.chmod(mode)
    return True


def orca_cli():
    return os.getenv("ORCA_CLI_COMMAND") or shutil.which("orca-ide") or str(
        Path.home() / ".config/orca/linux-orca-cli-shim/orca")


def files(project, folder, repo, base, mission):
    (folder / "managers/handoffs").mkdir(parents=True, exist_ok=True)
    for path in (folder, folder / "managers", folder / "managers/handoffs"):
        path.chmod(0o700)
    values = dict(__PROJECT__=project, __KIT__=str(KIT), __REPO__=repo, __BASE__=base)

    def render(name):
        text = (FILES / name).read_text()
        for key, value in values.items():
            text = text.replace(key, value)
        return text

    title = project.replace("-", " ").title()
    config = folder / "config.json"
    if not config.exists():
        require(repo and base and Path(repo).is_absolute() and Path(repo, ".git").exists(),
                "Give REPO (absolute path) and BASE (the branch workers start from)")
        save(config, dict(repo=repo, base=base, agent="hermes", model="opus", effort="medium", limit=3, supervise=True,
                          bot=title + " Engineering Manager", cli=orca_cli(), hermes=str(folder / "opus-worker"),
                          max_turns=150, run_seconds=7200, recover_budget=True, stale_minutes=90,
                          daily_workers="unlimited", daily_managers="unlimited"))
        create(folder / "opus-worker", (KIT / "scripts/fleet_opus.py").read_text(), 0o700)
    require(mission or (folder / "MISSION.md").exists(), 'Give MISSION="..." in one sentence')
    if mission:
        create(folder / "MISSION.md", mission + "\n")
    create(folder / "state.json", json.dumps(dict(paused=False, tasks={})))
    create(folder / "COORDINATOR.md", render("COORDINATOR.md"))
    create(folder / "ROADMAP.md", f"# {title} roadmap\n\nSee MISSION.md. Evidence and next steps go here.\n")
    for name in ("TEAM.md", "DECISIONS.md", "HANDOFF.md"):
        create(folder / "managers" / name, render(name))
    company.write(folder / "managers/DECIDE.md", render("DECIDE.md"))  # the kit owns this one
    create(folder / "managers/team.json", json.dumps(dict(
        enabled=True, timezone=company.SETTINGS["timezone"], dispatch_verified=False)))
    create(folder / "managers/company.json", json.dumps(dict(company.SETTINGS, enabled=True)))


def chart(project):
    """Create the roles in Paperclip and their reporting lines."""
    board.ROOT.mkdir(parents=True, exist_ok=True)
    board.setup(project, list(CHART))
    ids = {role: json.loads((board.ROOT / project / (role + ".json")).read_text()) for role in CHART}
    rows = {row["id"]: row for row in board.api("companies/" + ids["ceo"]["company"] + "/agents")}
    for role, (kind, title, manager) in CHART.items():
        want = dict(role=kind, title=title, reportsTo=ids[manager]["agent"] if manager else None)
        row = rows[ids[role]["agent"]]
        if any(row.get(key) != value for key, value in want.items()):
            board.api("agents/" + row["id"], want, method="PATCH")


def schedules(project, config, folder):
    """Point existing manager schedules at the decision rules and add the missing ones. Return bots to create."""
    names = {"engineering": config["bot"]}
    settings = company.read(folder / "managers/team.json", {})
    names.update({role: settings[role] for role in ("business", "marketing") if settings.get(role)})
    known = {row["name"]: row["id"] for row in supervisor.orca(config, "bot", "list")["bots"]}
    rows = supervisor.orca(config, "automations", "list")["automations"]
    examples = KIT / "examples/orca-fleet"
    missing = []
    for role, name in names.items():
        if name not in known:
            missing.append(name)
            continue
        found = [row for row in rows if (row.get("bot") or {}).get("botId") == known[name]
                 and project in (row.get("precheck") or {}).get("command", "")]
        for row in found:
            if "DECIDE.md" not in row["prompt"]:
                supervisor.orca(config, "automations", "edit", row["id"], "--prompt", FIRST.format(project) + row["prompt"])
        if not found:
            prompt = (examples / "team-review.md").read_text().replace("ROLE", role)
            if role == "engineering":
                prompt += "\n" + (examples / "supervision.md").read_text().replace("KIT_PATH", shlex.quote(str(KIT)))
            check = f"PROJECT={project} /usr/bin/python3 -B {shlex.quote(str(KIT / 'scripts/fleet_team.py'))} {role} --reserve"
            supervisor.orca(config, "automations", "create", "--bot", name, "--name", f"{role.title()} review {project}",
                            "--runs-in", "new", "--results-to", "chat", "--trigger", MINUTES[role], "--precheck", check,
                            "--prompt", FIRST.format(project) + prompt.replace("PROJECT_SLUG", project), "--enabled")
    return missing


def adapters(folder):
    """Operator files the automatic review and merge service still needs."""
    need = {"handoff.json": 0o600, "integration.json": 0o600, "roadmap.json": 0o600, "check-patch": 0o700,
            "staging-runner": 0o700, "publish.py": 0o600, "review-patch": 0o700}
    return [name for name, mode in need.items() if not (folder / name).is_file()
            or stat.S_IMODE((folder / name).stat().st_mode) & 0o700 != mode]


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=fleet.slug)
    args = parser.parse_args()
    folder = company.ROOT / args.project
    folder.mkdir(parents=True, exist_ok=True)
    files(args.project, folder, os.getenv("REPO", ""), os.getenv("BASE", ""), os.getenv("MISSION", "").strip())
    config = json.loads((folder / "config.json").read_text())
    try:
        chart(args.project)
    except (URLError, OSError) as error:
        print(f"Org chart skipped, Paperclip did not answer ({error}). Run make paperclip-install, then repeat.")
    missing = schedules(args.project, config, folder)
    subprocess.run(["bash", str(KIT / "scripts/fleet-company-install.sh")], check=True,
                   env=dict(os.environ, PROJECT=args.project))
    print(f"{args.project}: the company is running. See it with make company-status PROJECT={args.project}")
    for name in missing:
        print(f"- In Orca choose Bots, +, New bot. Name it exactly: {name}. Then repeat this command.")
    if lacking := adapters(folder):
        print("- Automatic review, merge and staging are off until these exist: " + ", ".join(lacking)
              + ". See docs/orca-fleet.md, Automate review and integration.")


if __name__ == "__main__":
    try:
        main()
    except ValueError as error:
        sys.exit(f"company: {error}")
