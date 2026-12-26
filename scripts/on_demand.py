"""Versioned opt-in tools for the regular host Hermes. No runtime hooks."""
import hashlib
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

SOURCE = Path(__file__).resolve().parents[1] / "tools/on-demand"
HOME = Path.home()
ROOT = HOME / ".local/share/agent-ops-kit/optional/on-demand"
SKILLS = HOME / ".hermes/skills"
VERSIONS = {"gitcontribute": "3.0.2", "flameox": "0.2.10",
            "social-preview": "1", "re-reference": "1"}
BUILDS = {
    "x86_64": ("amd64", "a3ca00474f127fcfce82b3d861cef500a749a1012a2f3699188f55b24106e745"),
    "aarch64": ("arm64", "b3f0590187a2629e5cb826456844c8501b6c8f4d2632954440a48a4f42eb3169"),
}


def gitcontribute(stage, version):
    if platform.system() != "Linux" or platform.machine() not in BUILDS:
        raise SystemExit("GitContribute requires Linux x86_64 or aarch64")
    arch, digest = BUILDS[platform.machine()]
    url = (f"https://github.com/morluto/gitcontribute/releases/download/v{version}/"
           f"gitcontribute_{version}_linux_{arch}.tar.gz")
    with tempfile.TemporaryFile() as archive:
        with urllib.request.urlopen(url, timeout=90) as response:
            shutil.copyfileobj(response, archive)
        archive.seek(0)
        if hashlib.file_digest(archive, "sha256").hexdigest() != digest:
            raise SystemExit("GitContribute checksum mismatch")
        archive.seek(0)
        with tarfile.open(fileobj=archive) as files:
            for name in ("gitcontribute", "LICENSE"):
                member = files.getmember(name)
                if not member.isfile():
                    raise SystemExit("Unexpected archive entry")
                with files.extractfile(member) as src, (stage / name).open("wb") as out:
                    shutil.copyfileobj(src, out)
    (stage / "gitcontribute").chmod(0o700)
    return Path("gitcontribute")


def flameox(stage, version):
    env = stage / "venv"
    subprocess.run(["uv", "--no-config", "venv", "--relocatable", "--python", "3.12", env],
                   check=True)
    subprocess.run(["uv", "--no-config", "pip", "install", "--python", env / "bin/python",
                    "--require-hashes", "--only-binary", ":all:", "-r", SOURCE / "flameox.lock"],
                   check=True)
    cli = Path("venv/bin/flameox")
    if subprocess.check_output([stage / cli, "--version"], text=True).strip() != version:
        raise SystemExit("Flameox version mismatch")
    return cli


BUILD = {"gitcontribute": gitcontribute, "flameox": flameox}


def release(tool):
    # A changed prompt or dependency lock also requires a new installation.
    digest = hashlib.sha256((SOURCE / f"{tool}.md").read_bytes())
    if tool == "flameox":
        digest.update((SOURCE / "flameox.lock").read_bytes())
    return ROOT / tool / (VERSIONS[tool] + "-" + digest.hexdigest()[:12])


def install(tool, dest):
    if dest.exists() or dest.is_symlink():
        if not ready(tool, dest):
            raise SystemExit("Unexpected installation path. Inspect it before continuing.")
        return
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        stage = Path(tmp) / "release"
        skill = stage / "skill"
        skill.mkdir(parents=True)
        shutil.copyfile(SOURCE / f"{tool}.md", skill / "SKILL.md")
        if tool in BUILD:
            cli = BUILD[tool](stage, VERSIONS[tool])
            (skill / "cli").symlink_to(Path("..") / cli)
            subprocess.run([stage / cli, "--help"], check=True, stdout=subprocess.DEVNULL)
        (stage / ".kit").write_text(tool)
        stage.rename(dest)


def ready(tool, dest):
    return (not dest.is_symlink() and (dest / ".kit").is_file()
            and (dest / ".kit").read_text() == tool and (dest / "skill/SKILL.md").is_file()
            and (tool not in BUILD or os.access(dest / "skill/cli", os.X_OK)))


def prompt(tool, dest):
    text = (dest / "skill/SKILL.md").read_text()
    binary = (dest / "skill/cli").relative_to(HOME)
    text = text.replace(f".hermes/skills/kit-{tool}/cli", str(binary))
    return text + f"\n<!-- kit-release {dest.name} -->\n"


def active(tool, folder):
    if not folder.is_symlink() and not folder.exists():
        return None
    file = folder / "SKILL.md"
    if (not folder.is_symlink() and not file.is_symlink() and file.is_file()
            and list(folder.iterdir()) == [file]):
        text = file.read_text()
        pin = text.rstrip().rpartition("<!-- kit-release ")[2].removesuffix(" -->")
        if pin and Path(pin).name == pin and pin != "..":
            dest = ROOT / tool / pin
            if ready(tool, dest) and text == prompt(tool, dest):
                return dest
    raise SystemExit(f"Unmanaged, modified or broken skill. Review {folder} manually.")


def publish(tool, dest, folder, current):
    SKILLS.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=SKILLS) as tmp:
        stage = Path(tmp) / "skill"
        stage.mkdir()
        file = stage / "SKILL.md"
        file.write_text(prompt(tool, dest))
        if current:
            file.replace(folder / "SKILL.md")
        else:
            stage.rename(folder)


def manage(action, tool, apply=False):
    if tool not in VERSIONS:
        raise SystemExit("Choose TOOL from make tools-list")
    dest = release(tool)
    folder = SKILLS / ("kit-" + tool)
    current = active(tool, folder)
    if action == "install":
        install(tool, dest)
    elif action == "update":
        if not apply:
            print(f"Preview {tool}: {current or 'disabled'} -> {dest}. Use APPLY=1 to install.")
            return
        install(tool, dest)
        if current and current != dest:
            publish(tool, dest, folder, current)
    elif action == "doctor":
        if not ready(tool, dest) or (current and current != dest):
            raise SystemExit(f"{tool} missing or outdated. Check make tools-status.")
        if (dest / "skill/SKILL.md").read_bytes() != (SOURCE / f"{tool}.md").read_bytes():
            raise SystemExit(f"{tool} skill differs from the kit")
        if tool in BUILD:
            subprocess.run([dest / "skill/cli", "--help"], check=True, timeout=30,
                           stdout=subprocess.DEVNULL)
    elif action == "enable":
        if not ready(tool, dest) or (current and current != dest):
            raise SystemExit("Install or update the kit pin first")
        if not current:
            publish(tool, dest, folder, current)
    elif action == "disable":
        if current:
            (folder / "SKILL.md").unlink()
            folder.rmdir()
    elif action == "remove":
        if current:
            raise SystemExit("Disable the skill first")
        if ready(tool, dest):
            shutil.rmtree(dest)
    elif action != "status":
        raise SystemExit("Unknown action")
    current = active(tool, folder)
    state = "installed" if ready(tool, dest) else "absent"
    enabled = f"enabled {current.name}" if current else "disabled"
    print(f"{tool} {dest.name}: {state}, {enabled}")


def main(action):
    tool = os.environ.get("TOOL")
    if action == "list":
        for name, version in VERSIONS.items():
            print(name, version, "CLI + skill" if name in BUILD else "kit skill")
    elif action in ("status", "doctor") and not tool:
        for name in VERSIONS:
            if action == "doctor" and not release(name).exists():
                if active(name, SKILLS / ("kit-" + name)):
                    raise SystemExit(f"{name} is using an older kit pin")
                print(f"{name} absent, skipped")
                continue
            manage(action, name)
    else:
        manage(action, tool, os.environ.get("APPLY") == "1")


if __name__ == "__main__":
    try:
        main(sys.argv[1].removeprefix("tools-"))
    except (OSError, subprocess.SubprocessError, tarfile.TarError) as error:
        raise SystemExit(str(error))
