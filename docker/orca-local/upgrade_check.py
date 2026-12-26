"""Compare Hermes revisions and probe the stable release without activating it."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import urllib.request

import yaml

from install import HERE, KIT, PLUGIN, REVISION, ROOT, archive
from library import plugin_files
from prepare import write_profile
from sync_specialists import validate
from update_runtime import LEGACY, verify_installed, verify_stack

REPO = "NousResearch/hermes-agent"
API = f"https://api.github.com/repos/{REPO}"
PUBLIC = Path.home() / ".hermes"


def stable():
    with urllib.request.urlopen(f"{API}/releases/latest", timeout=20) as response:
        release = json.load(response)
    tag = release["tag_name"]
    if release["draft"] or release["prerelease"] or not re.fullmatch(r"v\d+\.\d+\.\d+", tag):
        raise SystemExit("Expected a stable Hermes release")
    # Resolve the tag to a commit, including annotated tags. target_commitish
    # can be a moving branch name and is never used as the archive selector.
    request = urllib.request.Request(f"{API}/commits/refs/tags/{tag}",
                                     headers={"Accept": "application/vnd.github.sha"})
    with urllib.request.urlopen(request, timeout=20) as response:
        sha = response.read(100).decode("ascii").strip()
    target = release["target_commitish"]
    if not re.fullmatch("[a-f0-9]{40}", sha) or (re.fullmatch("[a-f0-9]{40}", target) and target != sha):
        raise SystemExit("Cannot confirm the stable release tag")
    return tag, sha


def public_revision():
    revision = subprocess.check_output(
        ["git", "--no-optional-locks", "-C", PUBLIC / "hermes-agent", "rev-parse", "HEAD"],
        text=True).strip()
    return revision


def public_status():
    revision = public_revision()
    print("Regular Hermes", revision)
    snapshots = sorted((PUBLIC / "state-snapshots").glob("*-pre-update"))
    if (PUBLIC / "state.db").is_file() and (not snapshots or not (snapshots[-1] / "state.db").is_file()):
        print("WARNING: latest regular pre-update snapshot lacks state.db. Check backups before upgrading.")
        manual = [p for p in (PUBLIC / "state-snapshots").glob("*/state.db") if p.is_file()]
        if manual:
            print("Latest snapshot containing state.db", max(manual).parent.name)
    return revision


def check_launcher():
    verify_stack()
    if (Path.home() / ".local/bin/hermes").resolve(strict=True) != ROOT / "hermes":
        raise SystemExit("Review the active Hermes launcher before upgrading")
    print("Active launcher, Compose file and relay match the kit")


def private_routes(home):
    profiles = home / "profiles"
    if profiles.is_symlink() or not (profiles / "coder/config.yaml").is_file():
        raise SystemExit("Expected a private worker profile")
    paths = [home, *profiles.iterdir()]
    for path in paths:
        try:
            cfg = validate(path)
        except ValueError:
            raise SystemExit("Review private Ollama and Honcho routes before upgrading") from None
        if cfg["memory"]["provider"] != "honcho" or cfg["delegation"]["provider"] != "custom":
            raise SystemExit("Unexpected private memory or delegation provider")
    print(f"Private Ollama and Honcho routes checked for main and {len(paths)-1} profiles")


def dependencies(source, scratch):
    # Read only lock metadata with uv. Never build or install candidate packages.
    scratch.mkdir()
    for name in ("pyproject.toml", "uv.lock", "pm/lock.json"):
        path = source / name
        if path.resolve(strict=True) != path:
            raise SystemExit("Unexpected dependency metadata link")
        if name != "pm/lock.json":
            shutil.copyfile(path, scratch / name)
    python = json.loads((source / "pm/lock.json").read_bytes())["packages"]["python"]["artifacts"]["linux-x64"]
    packages = subprocess.check_output([
        "uv", "export", "--offline", "--no-config", "--no-python-downloads", "--frozen",
        "--no-emit-project", "--no-dev", "--extra", "acp", "--extra", "mcp", "--no-header",
    ], cwd=scratch, timeout=60, env={"PATH": os.environ["PATH"], "HOME": str(scratch)})
    return python, packages


def synthetic_home(tmp):
    plugin = tmp / "plugin"
    archive("plastic-labs/honcho", PLUGIN, plugin, ":hermes-plugin-honcho")
    home = tmp / "state/.hermes"
    name = "software-engineering"
    profile = home / "profiles" / name
    for path, role in ((home, "hermes"), (profile, name), (home / "profiles/coder", "coder")):
        write_profile(path, ["test-local"], role, plugin, None)
    (profile / "SOUL.md").write_text("Synthetic test profile.")
    skill = profile / "skills/knowledge" / (name + "-knowledge")
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("Synthetic reference.")
    for key in ("task-recovery", "kit-window"):
        shutil.copytree(KIT / "hermes/plugins" / key, home / "plugins" / key,
                        ignore=shutil.ignore_patterns("__pycache__"))
    specialist = home / "plugins/local-specialist"
    specialist.mkdir()
    for filename, path in plugin_files().items():
        shutil.copyfile(path, specialist / filename)


def probe(tmp, sha):
    print("Preparing isolated candidate and checking the private dependency set")
    archive(REPO, sha, tmp / "runtime")
    if dependencies(ROOT / "upstream", tmp / "installed") != dependencies(tmp / "runtime", tmp / "candidate"):
        raise SystemExit("Python or dependencies changed. Review a fresh isolated build before upgrading.")
    for part in ("python", "deps"):
        shutil.copytree(ROOT / part, tmp / part, symlinks=True)
    synthetic_home(tmp)
    print("Testing candidate in a disposable container with networking disabled")
    run_probe(tmp)


def run_probe(tmp):
    image = yaml.safe_load((HERE / "compose.yaml").read_bytes())["services"]["agent"]["image"]
    cmd = ["docker", "run", "--rm", "-i", "--init", "--pull=never", "--network=none",
           "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--pids-limit=128",
           "--user", f"{os.getuid()}:{os.getgid()}", "--workdir=/tmp", "--tmpfs=/tmp:size=256m",
           "-e", "HOME=/state", "-e", "HERMES_HOME=/state/.hermes", "-e", "HONCHO_API_KEY=local-placeholder",
           "-e", "PATH=/python/bin:/usr/local/bin:/usr/bin:/bin", "-e", "PYTHONDONTWRITEBYTECODE=1"]
    for part in ("runtime", "python", "deps", "state"):
        cmd += ["-v", f"{tmp / part}:/{part}:" + ("rw" if part == "state" else "ro")]
    subprocess.run([*cmd, image, "timeout", "-k", "5", "120", "python3", "-I", "-"],
                   input=(HERE / "upgrade_probe.py").read_bytes(), check=True, timeout=140)


def inspect_installations():
    public = public_status()
    print("Checking private source against its cached archive")
    installed = verify_installed()
    if installed not in (LEGACY, REVISION):
        receipt = ROOT / "operator-release"
        if receipt.is_symlink() or not receipt.is_file() or receipt.read_text().strip() != installed:
            raise SystemExit("Unknown private revision. Review the installed source before upgrading.")
    check_launcher()
    private_routes(ROOT / "state/.hermes")
    print("Resolving stable release on GitHub")
    tag, sha = stable()
    print(f"Upstream stable {tag} {sha}")
    print("Regular checkout matches stable" if public == sha else "Regular checkout differs from stable")
    return public, installed, sha


def main():
    public, installed, sha = inspect_installations()
    with tempfile.TemporaryDirectory() as temp:
        probe(Path(temp), sha)
    print("Isolated checks passed. Live inference and state migration remain untested.")
    if installed == public == sha:
        print("Both installations already match stable.")
    else:
        print("To update changed installations when idle, run make hermes-upgrade APPLY=1")
    print("No activation or restart performed.")


if __name__ == "__main__":
    try:
        main()
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError, yaml.YAMLError) as exc:
        raise SystemExit(f"Upgrade check incomplete ({type(exc).__name__}). Hold private upgrade.") from None
