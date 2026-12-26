"""Project-scoped Paperclip task access for regular local Hermes."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler, Request

URL = "http://127.0.0.1:3141"
ROOT = Path.home() / ".config/agent-ops-kit/paperclip"
client = build_opener(ProxyHandler({}))


def api(path, body=None, token=None, method=None, timeout=30):
    headers = {"Content-Type": "application/json", "Origin": URL}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = json.dumps(body).encode() if body is not None else None
    request = Request(URL + "/api/" + path, data=data, headers=headers, method=method)
    with client.open(request, timeout=timeout) as response:
        return json.loads(response.read() or b"null")


def ensure(path, name, **fields):
    matches = [row for row in api(path) if row["name"] == name]
    if len(matches) > 1:
        raise ValueError("Ambiguous name " + name)
    return matches[0] if matches else api(path, dict(name=name, **fields))


def save(path, data):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        json.dump(data, f)
    os.replace(f.name, path)


def parent(base, project, agent, name):
    title = name + " workstream"
    path = base + "/issues"
    for row in api(path):
        if row["title"] == title and row["projectId"] == project and row["assigneeAgentId"] == agent:
            return row["id"]
    return api(path, dict(projectId=project, title=title, status="backlog", assigneeAgentId=agent))["id"]


def setup(project, roles):
    import yaml

    model = yaml.safe_load((Path.home() / ".hermes/config.yaml").read_text())["model"]
    command = shutil.which("hermes")
    if not command:
        raise ValueError("Install regular Hermes before creating agents")
    folder = ROOT / project
    folder.mkdir(parents=True, exist_ok=True)
    company = ensure("companies", project)
    base = "companies/" + company["id"]
    board = ensure(base + "/projects", project, status="in_progress")
    for role in roles:
        path = folder / (role + ".json")
        name = project + " " + role
        if path.exists():
            info = json.loads(path.read_text())
            me = api("agents/me", token=info["token"])
            if me["id"] != info["agent"] or board["id"] != info["project"]:
                raise ValueError("Check existing project registration")
            if info.get("parent"):
                continue
            info["parent"] = parent(base, board["id"], info["agent"], name)
            save(path, info)
            continue
        workspace = folder / role
        workspace.mkdir(exist_ok=True)
        agent = ensure(base + "/agents", name, adapterType="hermes_local",
                       adapterConfig=dict(hermesCommand=command, cwd=str(workspace), model=model["default"],
                                          provider=model["provider"], quiet=True, timeoutSec=7200, maxTurnsPerRun=150),
                       runtimeConfig=dict(heartbeat=dict(enabled=False, wakeOnDemand=False)))
        if agent["adapterType"] != "hermes_local":
            raise ValueError("Agent name in use")
        task = parent(base, board["id"], agent["id"], name)
        key = api("agents/" + agent["id"] + "/keys",
                  dict(name="Hermes task bridge", scope=dict(kind="task_bridge", projectId=board["id"])))
        save(path, dict(agent=agent["id"], company=company["id"], project=board["id"], token=key["token"], parent=task))
    print(URL, project, *roles)


def slug(value):
    if not re.fullmatch("[a-z0-9][a-z0-9-]{0,62}", value):
        raise argparse.ArgumentTypeError("Use a lowercase slug")
    return value


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("project", type=slug)
    parser.add_argument("role", type=slug)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("setup").add_argument("roles", nargs="*", type=slug)
    actions.add_parser("list")
    actions.add_parser("create").add_argument("title")
    update = actions.add_parser("update")
    update.add_argument("issue")
    update.add_argument("status", choices=["todo", "in_progress", "in_review", "blocked", "done"])
    args = parser.parse_args()
    if args.action == "setup":
        ROOT.mkdir(parents=True, exist_ok=True)
        with (ROOT / ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return setup(args.project, [args.role, *args.roles])
    info = json.loads((ROOT / args.project / (args.role + ".json")).read_text())
    helper = (Path.home() / ".local/share/agent-ops-kit/paperclip/node_modules/"
              "@paperclipai/hermes-paperclip-adapter/skills/paperclip-task-bridge/paperclip-task.mjs")
    if args.action == "list":
        command = ["list-assigned"]
    elif args.action == "create":
        command = ["create-task", "--parent-id", info["parent"], "--title", args.title,
                   "--status", "todo", "--description-file", "-"]
    else:
        if not re.fullmatch("[a-zA-Z0-9-]+", args.issue):
            parser.error("Invalid issue ID")
        issue = api("issues/" + args.issue)
        if (issue["companyId"] != info["company"] or issue["projectId"] != info["project"]
                or issue["assigneeAgentId"] != info["agent"] or issue["parentId"] != info["parent"]):
            parser.error("Issue outside this manager's workstream")
        evidence = sys.stdin.read().strip()
        if not evidence:
            parser.error("Provide an update on stdin")
        row = api("issues/" + issue["id"], dict(status=args.status, comment=evidence), method="PATCH")
        print(row["identifier"], row["status"], "(local board user)")
        return
    env = dict(PATH=os.environ["PATH"], HOME=str(Path.home()), PAPERCLIP_API_URL=URL,
               PAPERCLIP_BRIDGE_API_KEY=info["token"], PAPERCLIP_COMPANY_ID=info["company"],
               PAPERCLIP_AGENT_ID=info["agent"])
    os.execvpe("node", ["node", str(helper), *command], env)


if __name__ == "__main__":
    try:
        main()
    except HTTPError as error:
        sys.exit(f"Paperclip HTTP {error.code} on {error.url}")
