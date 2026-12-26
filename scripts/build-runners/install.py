"""Review and enable the local queue. No Hermes runtime or gateway changes."""

import argparse
import json
import os
import shutil
import ssl
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SKILL = HERE.parents[1] / "hermes/skills/kanban-workflow"
sys.path.insert(0, str(SKILL / "scripts"))
import build_queue as queue
from build_runner import digest, require

UNIT = "kit-build-queue.service"
BIN = Path.home() / ".local/share/agent-ops-kit/builds"


def host():
    state = json.loads(subprocess.check_output(["tailscale", "status", "--json"]))
    return state["Self"]["TailscaleIPs"][0], {
        p["HostName"].lower(): p for p in state["Peer"].values()
    }


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("--mac", required=True)
    parser.add_argument("--recipes", type=Path, default=queue.ROOT / "recipes.json")
    parser.add_argument("--windows")
    parser.add_argument("--dotnet", type=Path)
    parser.add_argument("--activate", action="store_true")
    args = parser.parse_args()
    bind, peers = host()
    allowed = {}
    projects = {}
    for lane, name, system in (
        ("mac", args.mac, "macOS"),
        ("windows", args.windows, "windows"),
    ):
        if name:
            peer = peers[name.lower()]
            require(peer["OS"].lower() == system.lower(), "Unexpected worker OS")
            allowed[peer["TailscaleIPs"][0]] = lane
    recipes = queue.mac_recipes(args.recipes)
    apps = {key: row["apps"] for key, row in recipes.items()}
    source = (SKILL / "scripts/build_runner.py").read_text()
    require(source.count("APPS = {}") == 1, "Missing worker allowlist placeholder")
    worker = source.replace("APPS = {}", f"APPS = {apps!r}")
    paths = {key: Path(row["path"]) for key, row in recipes.items()}
    if args.dotnet:
        paths["dotnet"] = args.dotnet
    for key, path in paths.items():
        lane = "windows" if key == "dotnet" else "mac"
        require(lane in allowed.values(), "Missing worker")
        repo = queue.canonical(
            queue.git(path, "remote", "get-url", "origin").decode().strip()
        )
        projects[key] = {"repo": repo, "path": str(path.resolve()), "lane": lane}
    require(projects, "No projects selected")
    root = queue.ROOT
    if queue.REGISTRY.exists():
        require(
            all(projects.get(k) == v for k, v in queue.registry().items()),
            "Existing registry differs",
        )
        previous = json.loads((root / "server.json").read_text())
        require(
            all(allowed.get(k) == v for k, v in previous["peers"].items()),
            "Existing peer differs",
        )
    print("Projects:", ", ".join(projects), "Workers:", ", ".join(allowed.values()))
    if not args.activate:
        return
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    BIN.mkdir(parents=True, exist_ok=True)
    if not (root / "cert.pem").exists():
        subprocess.run(
            [
                "openssl",
                "req",
                "-newkey",
                "rsa:3072",
                "-nodes",
                "-x509",
                "-days",
                "365",
                "-subj",
                "/CN=kit-build",
                "-keyout",
                str(root / "key.pem"),
                "-out",
                str(root / "cert.pem"),
            ],
            stderr=subprocess.DEVNULL,
            check=True,
        )
    config = {"bind": bind, "peers": allowed, "pairing_until": int(time.time()) + 3600}
    (root / "server.json").write_text(json.dumps(config))
    for src in (
        HERE / "server.py",
        SKILL / "scripts/build_queue.py",
    ):
        shutil.copy2(src, BIN / src.name)
    if args.recipes.resolve() != (root / "recipes.json").resolve():
        (root / "recipes.json").write_text(json.dumps(recipes, indent=2))
    (BIN / "build_runner.py").write_text(worker)
    units = Path.home() / ".config/systemd/user"
    units.mkdir(exist_ok=True, parents=True)
    shutil.copy2(HERE / UNIT, units / UNIT)
    for cmd in (
        ["daemon-reload"],
        ["enable", UNIT],
        ["restart", UNIT],
        ["is-active", UNIT],
    ):
        subprocess.run(["systemctl", "--user", *cmd], check=True)
    queue.REGISTRY.write_text(json.dumps(projects, indent=2))
    pin = digest(ssl.PEM_cert_to_DER_cert((root / "cert.pem").read_text()))
    sha = digest((BIN / "build_runner.py").read_bytes())
    print("Mac setup within one hour, from a dedicated standard user account:")
    print(
        f'(d=$(mktemp -d) && cd "$d" && curl -kfSs https://{bind}:9447/setup -o runner.py && '
        f'echo "{sha}  runner.py" | shasum -a 256 -c - && python3 -IB runner.py install {bind} {pin})'
    )
    if args.windows:
        print(
            "Windows PowerShell setup within one hour, from a dedicated standard account:"
        )
        print(
            f'$p = Join-Path $env:TEMP "runner-$([guid]::NewGuid()).py"; '
            f"curl.exe -kfSs https://{bind}:9447/setup -o $p; "
            f'if ((Get-FileHash $p).Hash -eq "{sha}") {{ py -3 -IB $p install {bind} {pin} }}'
        )


if __name__ == "__main__":
    main()
