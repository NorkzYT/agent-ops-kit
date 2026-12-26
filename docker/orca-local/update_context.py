"""Update only stock context settings and the idle private Ollama relay."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile

import yaml

from enable_host import idle
from enable_neo import HERE, HOME, ROOT, agent_has_mount, compose, replace
from prepare import BASE, context_settings

PREVIOUS_RELAY = "64056047475393aa8db40485f3d29b711f2091a1c1e2b742e874087dfa3a074c"
STATIC_RELAY = "d49e58143c394f322050dc07b45eecf20145654ab3b02ff6cd57de70ebe6edad"
RESULT_LIMIT_RELAY = "bca6671a66d497ca35987ebbfdc3d056a903598c28ac974c1147262109b8ef62"


def updated(raw):
    cfg = yaml.safe_load(raw)
    if (cfg["model"]["base_url"] != BASE or cfg["model"]["context_length"] != 65536
            or cfg["fallback_providers"] or cfg["delegation"]["fallback_providers"]
            or cfg["auxiliary"]["allow_cloud_fallback"] or cfg["auxiliary"]["compression"]["base_url"] != BASE):
        raise SystemExit("Expected an isolated 64K Ollama profile")
    for name, settings in context_settings().items():
        if cfg.setdefault(name, settings) != settings:
            raise SystemExit(f"Review custom {name} settings before updating")
    return raw if cfg == yaml.safe_load(raw) else yaml.safe_dump(cfg).encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--activate", action="store_true")
    args = parser.parse_args()
    for key in list(os.environ):
        if key.startswith("COMPOSE_") or key in ("OLLAMA_BASE_URL", "CHAT_MODELS", "EMBED_MODEL"):
            del os.environ[key]
    if (ROOT.resolve() != ROOT or ROOT.stat().st_uid != os.getuid() or ROOT.stat().st_mode & 0o077
            or (ROOT / "compose.yaml").read_bytes() != (HERE / "compose.yaml").read_bytes()):
        raise SystemExit("Expected a private kit installation")
    relay = ROOT / "relay.py"
    changes = {}
    for path in [HOME / "config.yaml", *HOME.glob("profiles/*/config.yaml"), relay]:
        if path.resolve(strict=True) != path:
            raise SystemExit("Refusing linked configuration")
        raw = path.read_bytes()
        new = (HERE / "relay.py").read_bytes() if path == relay else updated(raw)
        if new != raw:
            if path == relay and hashlib.sha256(raw).hexdigest() not in (PREVIOUS_RELAY, RESULT_LIMIT_RELAY, STATIC_RELAY):
                raise SystemExit("Review custom relay before updating")
            changes[path] = (raw, new)
    agent_has_mount()
    idle(relay_only=not changes.keys() - {relay})
    cid = compose("ps", "-q", "relay")
    threads = subprocess.check_output(["docker", "top", cid, "-eo", "pid,nlwp"], text=True)
    if [row.split()[1] for row in threads.splitlines()[1:]] != ["1"]:
        raise SystemExit("Wait for the private relay to be idle")
    if not args.activate or not changes:
        print(f"Preflight passed. {len(changes)} files would change.")
        return
    backup = Path(tempfile.mkdtemp(prefix="before-context-", dir=ROOT))
    print("Previous files saved in", backup, flush=True)
    for path, (raw, new) in changes.items():
        if path.read_bytes() != raw:
            raise SystemExit(f"File changed during preflight: {path}")
        replace(backup / path.relative_to(ROOT), raw)
        replace(path, new)
        if path == relay:
            path.chmod(0o644)  # Readable by the relay container's service UID.
            compose("up", "-d", "--no-deps", "--force-recreate", "--pull", "never", "--wait", "relay")


if __name__ == "__main__":
    main()
