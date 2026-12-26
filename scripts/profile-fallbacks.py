#!/usr/bin/env python3
"""Take the full-shell Claude proxy out of the fallback chain of advisory Hermes profiles.

claude-max-proxy (port 3456) starts Claude Code with its own shell and no approvals. An adviser that falls back to
it gets tools nobody gave it. Removes only that entry from the top-level fallback_providers; delegation, the default
profile, `coder` and `fleet-*` stay as they are. Previews unless --apply, which first saves a copy of each file.

Usage: profile-fallbacks.py [--apply] [--home ~/.hermes] [--profile NAME]
"""
import argparse
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time

import yaml

SEEDS = Path(__file__).resolve().parents[1] / "hermes/profiles"
KEY = "fallback_providers"


def full_shell(entry, port):
    if not isinstance(entry, dict):
        return False
    return (str(entry.get("provider")) in ("claude-max", "custom:claude-max")
            or bool(re.match(rf"https?://(127\.0\.0\.1|localhost|\[::1\]):{port}(/|$)", str(entry.get("base_url")))))


def last_line(node):
    """The line an entry really ends on. PyYAML ends a block at the next one, after comments in between."""
    if isinstance(node, yaml.ScalarNode):
        return node.end_mark.line
    parts = [part for pair in node.value for part in (pair if isinstance(pair, tuple) else (pair,))]
    return max([node.start_mark.line, *map(last_line, parts)])


def without_full_shell(text, port):
    """(new text, number of entries removed). Every other line stays as it is."""
    data = yaml.safe_load(text)
    chain = data.get(KEY) if isinstance(data, dict) else None
    drop = [i for i, entry in enumerate(chain) if full_shell(entry, port)] if isinstance(chain, list) else []
    if not drop:
        return text, 0
    key, node = next((k, v) for k, v in yaml.compose(text, Loader=yaml.SafeLoader).value if k.value == KEY)
    if node.flow_style:
        raise ValueError(f"{KEY} is written on one line; edit it by hand")
    lines = text.splitlines(keepends=True)
    for i in reversed(drop):
        del lines[node.value[i].start_mark.line:last_line(node.value[i]) + 1]
    if len(drop) == len(chain):
        lines[key.start_mark.line] = re.sub(rf"^{KEY}:", f"{KEY}: []", lines[key.start_mark.line])
    new = "".join(lines)
    if yaml.safe_load(new) != dict(data, **{KEY: [entry for i, entry in enumerate(chain) if i not in drop]}):
        raise ValueError("unexpected layout; edit it by hand")
    return new, len(drop)


def save(path, text):
    backup = path.with_name(f"{path.name}.bak.fallbacks.{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}")
    shutil.copy2(path, backup)
    handle, temporary = tempfile.mkstemp(dir=path.parent)
    with os.fdopen(handle, "w", encoding="utf-8") as output:
        output.write(text)
    shutil.copymode(path, temporary)
    os.replace(temporary, path)
    return backup.name


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--home", type=Path, default=Path.home() / ".hermes")
    parser.add_argument("--profile", help="only this profile")
    parser.add_argument("--port", type=int, default=int(os.getenv("CLAUDE_MAX_PROXY_PORT") or 3456))
    args = parser.parse_args()
    found = failed = 0
    for path in sorted((args.home / "profiles").glob("[!.]*/config.yaml")):
        name = path.parent.name
        if args.profile and name != args.profile or name == "coder" or name.startswith("fleet-"):
            continue
        try:
            text = path.read_text(encoding="utf-8")
            new, removed = without_full_shell(text, args.port)
        except (ValueError, AttributeError, yaml.YAMLError) as error:
            failed += 1
            print(f"FAILED   {name}: {str(error).splitlines()[0]}", file=sys.stderr)
            continue
        if not removed:
            continue
        if not args.profile and not (SEEDS / name).is_dir():
            print(f"left     {name}: not a profile of this kit (use --profile {name})")
            continue
        found += 1
        print(f"updated  {name} (copy: {save(path, new)})" if args.apply else f"would update  {name}")
    print("profile fallbacks: " + (f"{found} {'updated' if args.apply else 'to update. Add APPLY=1 to write.'}"
                                   if found else "nothing to change"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
