"""Install an opt-in hosted ACP service alongside the isolated Ollama project."""
import argparse
import http.client
import ipaddress
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile

import yaml

import bind
from install import ROOT
from prepare import HERE, KIT, REVISION, CONTINUITY, profiles
from refuseless_proxy import HOST, credential
from relay import target

KEY = Path.home() / ".config/agent-ops-kit/refuseless.env"
BASE = "http://hosted:8080/v1"
ROLES = ("DEFAULT", "CODING", "ROUTINE", "REVIEW", "REASONING")
PROJECT = "orca-hermes-refuseless"


def value(key, path=KIT / ".env"):
    return subprocess.check_output(["bash", KIT / "scripts/envval.sh", key, path], text=True).strip()


def settings():
    required = dict(ENABLED="true", BASE_URL=f"https://{HOST}/v1", AUTOMATIC_FALLBACK="false",
                    LOCAL_MEMORY="true", LOCAL_EMBEDDINGS="true")
    for name, expected in required.items():
        if value("REFUSELESS_" + name) != expected:
            raise SystemExit(f"Expected REFUSELESS_{name}={expected}")
    if value("REFUSELESS_API_KEY") or KEY.resolve() != KEY or not KEY.is_file() or (
            KEY.stat().st_mode & 0o077 or KEY.stat().st_uid != os.getuid()):
        raise SystemExit("Use only the owner-only credential file outside the kit")
    models = [value(f"REFUSELESS_{r}_MODEL") for r in ROLES]
    effort = value("REFUSELESS_REASONING_EFFORT")
    conn = http.client.HTTPSConnection(HOST, timeout=15)
    try:
        conn.request("GET", "/v1/models", headers={"Authorization": "Bearer " + credential(KEY)})
        response = conn.getresponse()
        if response.status != 200:
            raise SystemExit(f"Refuseless catalog unavailable (HTTP {response.status})")
        catalog = {row["id"]: row for row in json.load(response)["data"]}
    finally:
        conn.close()
    for model in models:
        if (model not in catalog or "-abliterated" not in model or
                effort not in catalog[model].get("reasoning_efforts", ["low", "high", "max"])):
            raise SystemExit("Unsupported hosted model or effort")
    return dict(zip(ROLES, models)), effort


def compose(key, pool=""):
    spec = yaml.safe_load((HERE / "compose.yaml").read_text())
    spec["name"] = PROJECT
    services = spec["services"]
    agent = services["agent"]
    # Reuse only read-only runtime mounts. All state, queues and networks are project-specific.
    for name in ("python", "upstream", "deps"):
        old = next(v for v in agent["volumes"] if isinstance(v, str) and v.startswith(f"./{name}:"))
        agent["volumes"][agent["volumes"].index(old)] = "." + old
    agent["networks"] = ["private", "inference"]
    spec["networks"]["inference"] = dict(internal=True)
    spec["networks"]["provider"] = {}
    if pool:
        subnet = ipaddress.IPv4Network(pool)
        if subnet.prefixlen != 26 or not subnet.is_private or subnet.is_loopback:
            raise ValueError("Expected a private /26 for the four hosted networks")
        for name, part in zip(sorted(spec["networks"]), subnet.subnets(new_prefix=28), strict=True):
            spec["networks"][name]["ipam"] = dict(config=[dict(subnet=str(part))])
    services["hosted"] = dict(
        image=services["relay"]["image"], restart="unless-stopped", read_only=True,
        user=agent["user"], cap_drop=["ALL"], networks=["inference", "provider"],
        entrypoint=["/app/.venv/bin/python", "-IB", "/bridge.py"],
        volumes=["./refuseless_proxy.py:/bridge.py:ro", f"{key}:/run/secrets/provider:ro"],
        environment=dict(HOSTED_MODELS="${HOSTED_MODELS:?}", HOSTED_EFFORT="${HOSTED_EFFORT:?}"),
        healthcheck=dict(test=["CMD", "/app/.venv/bin/python", "-c",
                               "import socket; socket.create_connection(('127.0.0.1',8080),2)"],
                         interval="5s", retries=6))
    agent["depends_on"]["hosted"] = dict(condition="service_healthy")
    return spec


def configure(cfg, roles, effort):
    default = roles["DEFAULT"]
    cfg["model"] = dict(provider="custom:refuseless", default=default, base_url=BASE,
                        api_key="bridge", context_length=65536)
    cfg["providers"] = {"refuseless": dict(name="Refuseless", base_url=BASE,
        transport="chat_completions", default_model=default, api_key="bridge",
        discover_models=False, models=list(dict.fromkeys(roles.values())))}
    cfg["agent"]["reasoning_effort"] = effort
    cfg["delegation"].update(base_url=BASE, api_key="bridge", model=roles["CODING"])
    # Dispatched Kanban jobs and automatic rescues are separate from interactive ACP.
    cfg["kanban"]["dispatch_in_gateway"] = False
    cfg["plugins"]["enabled"].remove("task-recovery")
    cfg["toolsets"].remove("kanban")
    for tools in cfg["platform_toolsets"].values():
        if "kanban" in tools:
            tools.remove("kanban")


def stage(dest, roles, effort):
    local = json.loads((ROOT / "models.json").read_text())
    url = value("OLLAMA_BASE_URL", ROOT / ".env")
    target(url)
    profiles(dest, local, Path.home() / ".hermes", ROOT / "state/.hermes/plugins/honcho")
    home = dest / "state/.hermes"
    cfg = yaml.safe_load((home / "config.yaml").read_text())
    configure(cfg, roles, effort)
    (home / "config.yaml").write_text(yaml.safe_dump(cfg))
    (home / "SOUL.md").write_text(
        "You are in a separate hosted Refuseless chat. Prompts, tool results and delegated coding "
        "go to Refuseless. Keep credentials out of prompts. Local specialists, memory and compression "
        "use Ollama. Never open other Hermes homes. Ask before destructive changes.\n" + CONTINUITY)
    for src in (HERE / "refuseless_proxy.py", HERE / "relay.py", HERE.parent / "honcho/init.sql",
                HERE.parent / "honcho/entrypoint.sh"):
        shutil.copyfile(src, dest / src.name)
        (dest / src.name).chmod(0o644)  # Individual binds read by service UIDs under our private root.
    shutil.copytree(ROOT / "tokens", dest / "tokens")
    (dest / "compose.yaml").write_text(yaml.safe_dump(compose(KEY, value("REFUSELESS_NETWORK_POOL"))))
    workspace = (ROOT / "workspace").read_text().strip()
    (dest / ".env").write_text(
        f"LOCAL_WORKSPACE={workspace}\nLOCAL_UID={os.getuid()}\nLOCAL_GID={os.getgid()}\n"
        f"DB_PASSWORD={secrets.token_hex(32)}\nCHAT_MODELS='{json.dumps(local)}'\n"
        f"LOCAL_MODEL={local[0]}\nOLLAMA_BASE_URL={url}\nEMBED_MODEL=qwen3-embedding:8b\n"
        f"HOSTED_MODELS='{json.dumps(list(dict.fromkeys(roles.values())))}'\nHOSTED_EFFORT={effort}\n")
    (dest / "settings.json").write_text(json.dumps([roles, effort]))


def run(root, *args):
    subprocess.run(["docker", "compose", *args], check=True, cwd=root,
                   env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home())})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--activate", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    if (ROOT / "runtime-revision").read_text().strip() != REVISION:
        raise SystemExit("Private runtime revision mismatch")
    roles, effort = settings()
    choices = list(dict.fromkeys(roles.values()))
    print("Verified hosted catalog:", ", ".join(choices), "effort", effort)
    if not args.activate:
        return
    dest = ROOT / "refuseless"
    if not dest.exists():
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            candidate = Path(tmp) / "refuseless"
            candidate.mkdir()
            stage(candidate, roles, effort)
            run(candidate, "config", "-q")
            candidate.rename(dest)
    if (dest.is_symlink() or json.loads((dest / "settings.json").read_text()) != [roles, effort]
            or (dest / "refuseless_proxy.py").read_bytes() != (HERE / "refuseless_proxy.py").read_bytes()):
        raise SystemExit("Existing hosted installation differs. Review before replacing it.")
    run(dest, "up", "-d", "--no-recreate", "--wait", "--wait-timeout", "240")
    bind.update_launcher(ROOT / "hermes")
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        catalog = Path(tmp) / "refuseless.json"
        catalog.write_text(json.dumps(choices))
        catalog.replace(ROOT / catalog.name)
    print("Hosted choices enabled for new Orca chats")


if __name__ == "__main__":
    main()
