#!/usr/bin/env python3
"""Give every specialist profile the named model connections of the default Hermes config.

A specialist follows the model picked for the chat (`hermes -p <profile>
--provider custom:<name> -m <model>`), and Hermes looks <name> up in the
profile's own config. Writes only a marked `providers:` block; a profile with its
own `providers:` or without the kit's main model is left alone. Keys stay in .env
(`key_env`); a connection with an inline key is refused.

Usage: profile-providers.py [--check] [--home ~/.hermes]
"""
import argparse
import os
from pathlib import Path
import shutil
import sys
import tempfile

import yaml

OPEN = "# >>> agent-ops-kit providers (scripts/profile-providers.py)\n"
CLOSE = "# <<< agent-ops-kit providers\n"


class Plain(yaml.SafeDumper):
    def ignore_aliases(self, data):
        return True


def render(root):
    providers = root.get("providers") or {}
    for name, row in providers.items():
        if row.get("api_key"):
            raise SystemExit(f"provider {name}: use key_env, not an inline api_key")
    return OPEN + yaml.dump({"providers": providers}, Dumper=Plain, sort_keys=False, width=1000) + CLOSE


def update(text, block):
    """The new text, or None when this profile is not ours to change."""
    data = yaml.safe_load(text) or {}
    if OPEN in text:
        head, rest = text.split(OPEN, 1)
        if CLOSE not in rest:
            raise ValueError("unfinished providers block")
        text = head + rest.split(CLOSE, 1)[1]
    elif data.get("providers") or (data.get("model") or {}).get("provider") != "custom":
        return None
    new = text.rstrip("\n") + "\n" + block
    before = yaml.safe_load(text) or {}
    after = yaml.safe_load(new)
    after.pop("providers")
    if before != after:
        raise ValueError("unexpected change")
    return new


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="report only; exit 1 when a profile is behind")
    parser.add_argument("--home", type=Path, default=Path.home() / ".hermes")
    args = parser.parse_args()
    block = render(yaml.safe_load((args.home / "config.yaml").read_text()) or {})
    behind = 0
    for path in sorted((args.home / "profiles").glob("[!.]*/config.yaml")):
        name, text = path.parent.name, path.read_text()
        new = update(text, block)
        if new is None or new == text:
            continue
        behind += 1
        if args.check:
            print(f"behind   {name}")
            continue
        shutil.copy2(path, path.with_name("config.yaml.bak.providers"))
        fd, tmp = tempfile.mkstemp(dir=path.parent)
        with os.fdopen(fd, "w") as out:
            out.write(new)
        shutil.copymode(path, tmp)
        os.replace(tmp, path)
        print(f"updated  {name}")
    print(f"profile providers: {behind or 'nothing'} {'behind' if args.check and behind else 'changed' if behind else 'to change'}")
    return 1 if args.check and behind else 0


if __name__ == "__main__":
    sys.exit(main())
