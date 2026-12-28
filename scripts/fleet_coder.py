#!/usr/bin/env python3
"""Build the locked worker home `fleet-coder` from the software-engineering profile. Previews unless --apply.

Coding workers and the reviewer of a fleet project run in it when that project sets "runner": "hermes".
Running it again only repairs what differs. Sessions in runs/ stay for 30 days.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import fleet_session  # noqa: E402

MODEL = "claude-opus-5-6"


def config(port, version):
    url, key = f"http://127.0.0.1:{port}/v1", fleet_session.KEY_NAME
    return {
        "_config_version": version,
        "model": {"provider": "custom", "default": MODEL, "base_url": url, "api_key": "${%s}" % key,
                  "api_mode": "chat_completions"},
        # The same connection by name. Hermes keeps a key_env variable away from the commands it runs.
        "providers": {"claude-hermes-fleet": {"base_url": url, "key_env": key, "transport": "chat_completions",
                                              "default_model": MODEL, "discover_models": False, "models": [MODEL]}},
        "fallback_providers": [],
        "delegation": {"fallback_providers": []},
        "toolsets": ["file", "terminal", "skills"],
        "platform_toolsets": {"cli": ["file", "terminal", "skills"]},
        "agent": {"reasoning_effort": "medium",
                  "disabled_toolsets": ["delegation", "memory", "session_search", "code_execution", "cronjob", "web"]},
        "terminal": {"backend": "local", "timeout": 600, "auto_source_bashrc": False},
        "memory": {"memory_enabled": False, "user_profile_enabled": False, "provider": ""},
        "skills": {"write_approval": True, "project_discovery": False, "inline_shell": False},
        "curator": {"enabled": False},
        "lsp": {"enabled": False},  # It would download a language server into every run and start it.
        "auxiliary": {"background_review": {"enabled": False}, "title_generation": {"enabled": False}},
        "mcp_servers": {},
        "plugins": {"enabled": []},
        "gateway": {"standalone": True},
        "sessions": {"auto_prune": False, "retention_days": 3650},
        "hooks": fleet_session.HOOKS,
        "hooks_auto_accept": True,
    }


def bridge_port(env):
    found = re.findall(r"(?m)^CLAUDE_FLEET_BRIDGE_PORT=(\d+)\s*$", env.read_text()) if env.is_file() else []
    return int(found[-1]) if found else 3458


def checkout():
    """The folder with the kit's .env and data/, which no session may see. A copy of the kit has neither, so KIT_CHECKOUT
    names it there. install.sh asks for the same signs of it."""
    named = os.getenv("KIT_CHECKOUT") or str(ROOT)
    root, env = Path(named), Path(named, ".env")
    if not (root.is_absolute() and (root / "scripts/claude-max-proxy/install.sh").is_file() and env.is_file()
            and re.search(r"(?m)^\s*(export\s+)?CLAUDE_MAX_PROXY_API_KEY=", env.read_text())):
        raise SystemExit(f"{named} is not your kit checkout: it needs a full path, the kit's scripts and a .env with "
                         "CLAUDE_MAX_PROXY_API_KEY (make init). In a copy of the kit, name yours with KIT_CHECKOUT. Nothing was changed.")
    return root.resolve()


def files(hermes, kit_root):
    """What the home holds: file contents by name."""
    port = bridge_port(kit_root / ".env")
    source = (hermes / "hermes-agent/hermes_cli/config_defaults.py").read_text()
    version = int(re.search(r'"_config_version": (\d+)', source)[1])
    settings = (json.dumps(config(port, version), indent=2) + "\n").encode()
    guard = (ROOT / "scripts/fleet_guard.py").read_bytes()
    kit = dict(format=1, root=str(kit_root), guard_sha256=hashlib.sha256(guard).hexdigest(),
               config_sha256=hashlib.sha256(settings).hexdigest())
    return {"config.yaml": settings, "fleet_guard.py": guard, "kit.json": (json.dumps(kit, indent=2) + "\n").encode(),
            "SOUL.md": (ROOT / "hermes/profiles/software-engineering/SOUL.md").read_bytes()
            + (ROOT / "hermes/fleet-coder.md").read_bytes(),
            "fleet_session.py": (ROOT / "scripts/fleet_session.py").read_bytes(),
            "git_sign_in.py": (ROOT / "scripts/git_sign_in.py").read_bytes(), ".no-bundled-skills": b""}


def build(hermes, kit_root, apply):
    home, source = fleet_session.CODER, hermes / "profiles/software-engineering"
    if home.exists() and any(home.iterdir()) and not (home / "kit.json").is_file():
        raise SystemExit(f"{home} exists and was not built by this command. Nothing was changed.")
    changes = []

    def change(name, action):
        changes.append(name)
        if apply:
            (home / name).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            action(home / name)

    def write(content):
        def action(path):
            handle, temporary = tempfile.mkstemp(dir=path.parent)  # mode 0600
            with os.fdopen(handle, "wb") as output:
                output.write(content)
            os.replace(temporary, path)
        return action

    def link(target):
        def action(path):
            path.unlink(missing_ok=True)
            path.symlink_to(target)
        return action

    if not home.is_dir():
        change(".", lambda path: path.mkdir(mode=0o700))
    for name in ("knowledge", "skills/knowledge"):
        path, target = home / name, source / name
        if not target.is_dir():
            print(f"note     software-engineering has no {name}")
        elif not path.is_symlink() or os.readlink(path) != str(target):
            change(name, link(target))
    if not (home / "refusals.jsonl").exists():
        change("refusals.jsonl", write(b""))
    for name, content in files(hermes, kit_root).items():
        if not (home / name).is_file() or (home / name).read_bytes() != content:
            change(name, write(content))
    return changes


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    hermes = Path.home() / ".hermes"
    changes = build(hermes, checkout(), args.apply)
    for name in changes:
        print(f"{'wrote' if args.apply else 'would write'}  {fleet_session.CODER / name}")
    print("fleet-coder: " + ("nothing to change" if not changes else "ready" if args.apply else
                             "preview only. Add APPLY=1 to write."))


if __name__ == "__main__":
    os.umask(0o077)
    main()
