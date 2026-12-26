"""Check or replace only a stopped private agent's kit-pinned runtime."""
import argparse
import filecmp
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from time import monotonic

from install import CACHE, HERE, PROJECT, ROOT, REVISION, archive, prepare_runtime

# Earlier installs predate runtime-revision. Always verify against the archive.
LEGACY = "1432f26bd6df5474ce36fb3c77acf4555de283c7"
PARTS = ("upstream", "python", "deps", "runtime-revision")


def matches(actual, expected, progress=None):
    if progress is not None and monotonic() - progress[0] >= 10:
        print("Still comparing installed files with the archived source…", flush=True)
        progress[0] = monotonic()
    if actual.is_symlink() or expected.is_symlink():
        return (actual.is_symlink() and expected.is_symlink()
                and actual.readlink() == expected.readlink())
    if expected.is_file():
        return actual.is_file() and filecmp.cmp(actual, expected, shallow=False)
    if not actual.is_dir() or not expected.is_dir():
        return False
    return (set(os.listdir(actual)) == set(os.listdir(expected))
            and all(matches(actual / p.name, p, progress) for p in expected.iterdir()))


def stopped():
    ids = subprocess.check_output([
        "docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={PROJECT}",
        "--filter", "label=com.docker.compose.service=agent",
    ], text=True).split()
    if len(ids) != 1:
        raise SystemExit("Expected one private agent container")
    status = subprocess.check_output([
        "docker", "inspect", "-f",
        '{{index .Config.Labels "com.docker.compose.project.working_dir"}} {{.State.Status}}',
        ids[0]], text=True).strip()
    if status != f"{ROOT} exited":
        raise SystemExit("Wait for idle work and stop the private agent before activation")


def publish(stage, root, backup, parts=PARTS):
    moved, added = [], []
    try:
        for name in parts:
            if (root / name).exists():
                (root / name).rename(backup / name)
                moved.append(name)
            (stage / name).rename(root / name)
            added.append(name)
    except OSError:
        for name in reversed(added):
            (root / name).rename(stage / name)
        for name in reversed(moved):
            (backup / name).rename(root / name)
        raise


def verify_installed():
    if ROOT.resolve() != ROOT or ROOT.stat().st_uid != os.getuid() or ROOT.stat().st_mode & 0o077:
        raise SystemExit("Expected a private, user-owned installation")
    if any((ROOT / name).is_symlink() for name in PARTS + ("state",)):
        raise SystemExit("Refusing linked runtime or state")
    marker = ROOT / "runtime-revision"
    installed = marker.read_text().strip() if marker.exists() else LEGACY
    if not re.fullmatch("[0-9a-f]{40}", installed):
        raise SystemExit("Invalid installed revision")
    print("Private Hermes", installed)
    print("Kit installation pin", REVISION)
    print("Extracting cached source for comparison…", flush=True)
    # Preview is offline. Never substitute a branch or the public checkout.
    subprocess.run(["git", "-C", CACHE / "hermes.git", "cat-file", "-e",
                    installed + "^{commit}"], check=True)
    with tempfile.TemporaryDirectory() as tmp:
        expected = Path(tmp) / "expected"
        archive("NousResearch/hermes-agent", installed, expected)
        print("Comparing all installed source files…", flush=True)
        if not matches(ROOT / "upstream", expected, [monotonic()]):
            raise SystemExit("Private source differs from the cached pin. Review before updating.")
    return installed


def verify_stack():
    for name in ("hermes", "compose.yaml", "relay.py"):
        if (ROOT / name).is_symlink() or (ROOT / name).read_bytes() != (HERE / name).read_bytes():
            raise SystemExit("Review the separate stack changes before upgrading the runtime")


def copy_state(dest):
    # Unix sockets belong to the live bridges. They cannot be archived.
    def sockets(directory, names):
        return [name for name in names if (Path(directory) / name).is_socket()]

    shutil.copytree(ROOT / "state", dest, symlinks=True, ignore=sockets)


def update(activate):
    installed = verify_installed()
    if installed == REVISION:
        print("Private source matches the reviewed pin. No update required.")
        return
    if (ROOT / "operator-release").exists():
        print("Operator-selected stable release. Use make hermes-upgrade to check for a newer release.")
        if activate:
            raise SystemExit("Refusing to overwrite an operator-selected release with a different kit pin")
        return
    if not activate:
        print("A reviewed pin change is available. See docs/orca-local.md before activation.")
        return
    verify_stack()
    stopped()
    with tempfile.TemporaryDirectory(dir=ROOT) as temp:
        stage = Path(temp) / "new"
        stage.mkdir(mode=0o700)
        prepare_runtime(stage)
        stopped()
        backup = Path(tempfile.mkdtemp(prefix="before-runtime-", dir=ROOT))
        print("Private rollback directory", backup, flush=True)
        copy_state(backup / "state")
        stopped()
        publish(stage, ROOT, backup)
    print("Runtime replaced. Agent remains stopped. Run make orca-local-install to start and verify.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--activate", action="store_true")
    os.umask(0o022)
    update(parser.parse_args().activate)
