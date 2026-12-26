"""Prepare subscription fallback for one regular Hermes fleet profile."""
from copy import deepcopy
import json
import os
from pathlib import Path
import re
import sys
import tempfile

import yaml

from fleet import require, slug, save

sys.path.insert(0, str(Path(__file__).resolve().parent / "lib"))
import model_floor as mf  # noqa: E402  (GPT model floor: 6.1+, Terra or higher)

ROOT = Path.home() / ".config/agent-ops-kit/fleet"


class Plain(yaml.SafeDumper):
    """Write shared routes out in full. The model floor check refuses YAML aliases."""

    def ignore_aliases(self, data):
        return True


def render(source, model):
    config = deepcopy(source)
    first = config["model"]
    alternate = config["fallback_providers"][0]
    require(first["provider"] == alternate["provider"] == "custom"
            and first["api_key"] == "${CLIPROXY_API_KEY}"
            and alternate["key_env"] == "CLAUDE_MAX_PROXY_API_KEY"
            and alternate["model"] == "opus"
            and mf.eligible(model),
            "Expected regular subscription routes and a supported GPT worker")
    for route in (first, alternate):
        require(re.fullmatch(r"http://127\.0\.0\.1:\d+/v1/?", route["base_url"]),
                "Use local subscription proxies only")
    first["default"] = model
    gpt = dict(provider="custom", base_url=first["base_url"], model=model,
               key_env="CLIPROXY_API_KEY", api_mode="chat_completions")
    config["fallback_providers"] = [alternate, gpt]
    config["delegation"]["fallback_providers"] = [gpt, alternate]
    return config


def credentials(home, profile):
    names = {"CLIPROXY_API_KEY", "CLAUDE_MAX_PROXY_API_KEY"}
    lines = [line for line in (home / ".env").read_text().splitlines()
             if line.partition("=")[0] in names and line.partition("=")[2].strip()]
    require({line.partition("=")[0] for line in lines} == names, "Missing local proxy credentials")
    dest = profile / ".env"
    if dest.is_symlink():
        require(dest.readlink() == home / ".env", "Unexpected credential link")
    elif dest.exists():
        require(all(line.partition("=")[0] in names for line in dest.read_text().splitlines()),
                "Unexpected profile credentials")
    with tempfile.NamedTemporaryFile(mode="w", dir=profile, delete=False) as tmp:
        tmp.write("\n".join(lines) + "\n")
    os.replace(tmp.name, dest)


def install(project):
    folder = ROOT / slug(project)
    path = folder / "config.json"
    cfg = json.loads(path.read_text())
    require(cfg["agent"] == "hermes" and cfg["supervise"] is True, "Regular supervised fleet only")
    home = Path.home() / ".hermes"
    profile = home / "profiles" / ("fleet-" + project)
    config = render(yaml.safe_load((home / "config.yaml").read_text()), cfg["model"])
    profile.mkdir(mode=0o700, exist_ok=True)
    require(not profile.is_symlink(), "Unexpected profile link")
    target = profile / "config.yaml"
    data = yaml.dump(config, Dumper=Plain, sort_keys=False)
    require(not target.is_symlink() and (not target.exists() or target.read_text() == data),
            "Existing profile differs, review before replacing")
    credentials(home, profile)
    for name in ("SOUL.md", "plugins", "skills"):
        link = profile / name
        if not link.exists():
            link.symlink_to(home / name)
        require(link.is_symlink() and link.readlink() == home / name, "Unexpected profile file")
    if not target.exists():
        with target.open("x") as out:
            out.write(data)
    save(path, dict(cfg, subscription_fallback=True))


if __name__ == "__main__":
    os.umask(0o077)
    install(sys.argv[1])
