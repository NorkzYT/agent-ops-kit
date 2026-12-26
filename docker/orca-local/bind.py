"""Switch only the user launcher. Do not modify the installed Hermes checkout."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile


def update_launcher(path):
    previous = "ba60d6ff30d2021f0bcc92df12d2e5770d4a78b0ecbdf4fcece1e3318681884f"
    source = Path(__file__).with_name("hermes")
    old = path.read_bytes()
    if old == source.read_bytes():
        return
    if hashlib.sha256(old).hexdigest() not in (
            "09e1f8fac9671b25e432e3f87fcedb9df0cecbb4ed704544f152331468312a2d",
            "6fb9dc9e2568c7c46f56a8359ba1c1029e7934ebc515c3efcc852fbf9f211839",
            "53680494bf3776528182a57334bb09c7d6ab252c5558d0acfb486845f5c24a4b",
            "0ecb5d8fdeba28adb80520ed41ea9b5c3a3477150b850a83e4bf7746e7bb86be",
            "61eec405360fb720348773895e6b75ba9c5b0cb55b8c347c42613bcf0269e9ea",
            "546272c0cefe193e8e194f84a768d6ed091756e1279799d40b94ea1d700f1846",
            "f6577b22cb4625a7ffcb90e77983e2e20dc1663391948c0ee435b0d6eb09c2e8",
            "98d3bc2e04d2f74eea6f6af3f87d1691034d0696ff05461bf068e589d9539e52",
            previous, "014247ef78dcc1af1fade4d2363699104970560278bfcee04d953ff7cead242b",
            "7339ec1b1a75c787624156280530fbff4551333d60216aa9e111e3a6bdab43e3"):
        raise SystemExit("Review custom launcher before updating")
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        candidate = Path(tmp) / "hermes"
        shutil.copyfile(source, candidate)
        candidate.chmod(0o700)
        backup = Path(tempfile.mkdtemp(prefix="before-picker-", dir=path.parent)) / "hermes"
        shutil.copy2(path, backup)
        if backup.read_bytes() != old or path.read_bytes() != old:
            raise SystemExit("Launcher changed during update")
        candidate.replace(path)
        print("Previous launcher saved in", backup)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("action", choices=["activate", "restore", "update-launcher"])
    args = parser.parse_args()
    root, action = args.root, args.action
    root = root.resolve(strict=True)
    current = Path.home() / ".local/bin/hermes"
    new = root / "hermes"
    old = root / "original-hermes"
    if root.stat().st_mode & 0o077 or root.stat().st_uid != current.parent.stat().st_uid:
        raise SystemExit("Expected a private, user-owned staging directory")
    active = current.is_symlink() and current.resolve() == new
    if action == "activate":
        if not active and (current.is_symlink() or old.read_bytes() != current.read_bytes()):
            raise SystemExit("Launcher changed since staging")
        for name in ("hermes", "relay.py", "compose.yaml"):
            if (root / name).read_bytes() != Path(__file__).with_name(name).read_bytes():
                raise SystemExit(f"Staged {name} differs from kit")
        statuses = subprocess.check_output(
            ["docker", "compose", "ps", "--format", "json"], cwd=root, text=True)
        services = {s["Service"]: s for s in map(json.loads, statuses.splitlines())}
        if set(services) != {"agent", "memory", "deriver", "db", "cache", "relay"} or any(
                s["State"] != "running" or s["Health"] not in ("", "healthy")
                or any(entry["PublishedPort"] for entry in s.get("Publishers") or []) for s in services.values()):
            raise SystemExit("Check the local stack before binding")
        if active:
            return
    elif not active:
        raise SystemExit("This stack does not own the current launcher")
    elif action == "update-launcher":
        return update_launcher(new)
    with tempfile.TemporaryDirectory(dir=current.parent) as tmp:
        candidate = Path(tmp) / "hermes"
        if action == "activate":
            candidate.symlink_to(new)
        else:
            shutil.copy2(old, candidate)
        candidate.replace(current)


if __name__ == "__main__":
    main()
