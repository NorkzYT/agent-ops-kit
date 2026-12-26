"""Manage the unpacked Linux Orca desktop build used by the user service."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time

HOME = Path.home()
ROOT = HOME / ".local/share/agent-ops-kit/orca-desktop"
CLI = HOME / ".local/bin/orca-ide"
UNIT = "orca-serve.service"
FILES = (HOME / ".config/systemd/user/orca-serve.service.d/30-browser.conf",
         HOME / ".local/bin/orca", HOME / ".config/orca/linux-orca-cli-shim/orca")
BIN = "Orca/resources/bin/orca-ide"
REPO = "stablyai/orca"
CURL = ["curl", "-q", "-fsSL", "--proto", "=https", "--retry", "2", "--max-time", "600"]


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def run(*args, timeout=45):
    env = {k: v for k, v in os.environ.items() if not k.startswith("ORCA_")}
    return subprocess.check_output(args, text=True, env=env, timeout=timeout).strip()


def version(value):
    require(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value), "Unexpected release version")
    return tuple(map(int, value.split(".")))


def release():
    data = json.loads(run(*CURL, f"https://api.github.com/repos/{REPO}/releases/latest"))
    tag = data["tag_name"]
    new = tag.removeprefix("v")
    version(new)
    require(not data["draft"] and not data["prerelease"], "Expected a stable release")
    arch = {"x86_64": "amd64", "aarch64": "arm64"}[platform.machine()]
    name = f"orca-ide_{new}_{arch}.deb"
    url = f"https://github.com/{REPO}/releases/download/{tag}/{name}"
    asset = next((a for a in data["assets"] if a["browser_download_url"] == url), None)
    require(asset and re.fullmatch("sha256:[a-f0-9]{64}", asset.get("digest") or ""),
            "Missing Linux package or GitHub SHA-256 digest")
    return new, url, asset["digest"][7:]


def stage(folder, new, url, digest, sandbox):
    package = folder / "orca.deb"
    subprocess.run([*CURL, "-o", package, url], check=True)
    with package.open("rb") as stream:
        require(hashlib.file_digest(stream, "sha256").hexdigest() == digest, "Package digest mismatch")
    run("dpkg-deb", "-x", package, folder / "unpacked")
    build = folder / new
    build.mkdir()
    (folder / "unpacked/opt/Orca").rename(build / "Orca")
    helper = build / "Orca/chrome-sandbox"
    helper.rename(helper.with_suffix(".packaged"))
    helper.symlink_to(sandbox)
    require(run(build / BIN, "--version") == new, "Unexpected package version")
    return build


def live(build):
    cli = build / BIN
    status = json.loads(run(cli, "serve", "service", "status", "--json"))["result"]
    pid = run("systemctl", "--user", "show", UNIT, "-p", "MainPID", "--value")
    require(status["verdict"] == "live" and str(status["pid"]) == pid
            and Path(f"/proc/{pid}/exe").resolve() == build / "Orca/orca-ide",
            "Running Orca service differs from selected build")


def idle(build):
    live(build)
    states = run("systemctl", "--user", "show", "*", "-p", "NeedDaemonReload", "--value")
    require(set(states.split()) == {"no"}, "Resolve pending user service edits first")
    data = json.loads(run(build / BIN, "agent", "list", "--environment", "local", "--json"))
    info = data["result"]
    require(data["ok"] and info["truncated"] is False and info["hostScope"]["hostIds"] == ["local"]
            and isinstance(info["agents"], list) and all(a["state"] == "done" for a in info["agents"]),
            "Orca has unfinished work or incomplete status. Retry when idle.")


def replace(path, content):
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        candidate = Path(tmp) / path.name
        if isinstance(content, Path):
            candidate.symlink_to(content)
        else:
            candidate.write_bytes(content)
            candidate.chmod(path.stat().st_mode & 0o777)
        candidate.replace(path)


def restart(build):
    run("systemctl", "--user", "daemon-reload")
    # Killing systemctl does not cancel its job. Let systemd enforce the
    # unit's stop/start timeouts before deciding whether to roll back.
    print("Waiting for systemd to restart Orca. Shutdown can take 90 seconds.", flush=True)
    run("systemctl", "--user", "restart", UNIT, timeout=None)
    for attempt in range(15):
        try:
            live(build)
            return
        except (RuntimeError, subprocess.CalledProcessError, ValueError, KeyError):
            if attempt == 14:
                raise
            time.sleep(2)


def switch(old, new):
    source, target = old / BIN, new / BIN
    require(CLI.is_symlink() and CLI.readlink() == source and run(target, "--version") == new.name,
            "Launcher or target changed")
    originals = {p: p.read_bytes() for p in FILES}
    for path, data in originals.items():
        require(not path.is_symlink() and data.count(bytes(source)) == 1,
                f"Review unexpected launcher path in {path}")
    idle(old)
    backup = Path(tempfile.mkdtemp(prefix="before-", dir=ROOT))
    for i, path in enumerate(FILES):
        shutil.copy2(path, backup / str(i))
    (backup / "versions").write_text(f"{old.name} {new.name}\n")
    print("Launcher backup", backup)
    require(all(p.read_bytes() == data for p, data in originals.items()) and CLI.readlink() == source,
            "Launcher changed during preflight")
    try:
        for path, data in originals.items():
            replace(path, data.replace(bytes(source), bytes(target)))
        replace(CLI, target)
        restart(new)
        replace(ROOT / "previous", backup)
    except BaseException:
        print("Switch failed. Restoring", old.name)
        for path, data in originals.items():
            replace(path, data)
        replace(CLI, source)
        restart(old)
        raise
    print("Verified live Orca server", new.name)


def main(action):
    old = CLI.resolve(strict=True).parents[3]
    require(old.parent == ROOT and old / BIN == CLI.resolve(), "Unsupported Orca layout")
    current = version(old.name)
    live(old)
    print("Running Orca server", old.name)
    if action in ("rollback", "preview-rollback"):
        marker = ROOT / "previous/versions"
        require(marker.is_file(), "No previous upgrade recorded")
        previous, expected = marker.read_text().split()
        version(previous)
        require(expected == old.name, "Rollback record does not match current version")
        print("Restore", previous)
        if action == "rollback":
            switch(old, ROOT / previous)
        return
    new, url, digest = release()
    print("Latest stable", new)
    if version(new) <= current:
        print("No upgrade needed")
        return
    if action == "check":
        print("When idle, run make orca-upgrade APPLY=1 from a separate terminal")
        return
    require(action == "upgrade", "Unknown action")
    idle(old)
    sandbox = (old / "Orca/chrome-sandbox").resolve(strict=True)
    require(sandbox.stat().st_uid == 0 and sandbox.stat().st_mode & 0o4000,
            "Expected the existing system sandbox helper")
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        build = stage(Path(tmp), new, url, digest, sandbox)
        target = ROOT / new
        if target.exists():
            run("diff", "-qr", "--no-dereference", build, target)
        else:
            build.rename(target)
        switch(old, target)


if __name__ == "__main__":
    try:
        action = sys.argv[1]
        if action in ("upgrade", "rollback"):
            require(not (os.getenv("ORCA_PANE_KEY") or os.getenv("ORCA_TERMINAL_HANDLE")),
                    "Run this from a terminal outside Orca")
        with (ROOT / ".upgrade.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            main(action)
    except (RuntimeError, OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        sys.exit(f"Orca: {exc}")
