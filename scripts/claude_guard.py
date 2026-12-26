#!/usr/bin/env python3
"""Claude Code PreToolUse hook: refuse the shell commands Hermes refuses in unattended runs.

Run it with the Hermes venv Python. It reads the operator's command_allowlist and fails closed.
"""
import json
import os
from pathlib import Path
import sys


def reason(command, home):
    sys.path.insert(0, str(home / "hermes-agent"))
    import yaml
    from approval.detection.patterns import detect_dangerous_command, detect_hardline_command

    hard = detect_hardline_command(command)
    if hard[0]:
        return str(hard[-1])
    found = detect_dangerous_command(command)
    if not found[0]:
        return None
    allowed = (yaml.safe_load((home / "config.yaml").read_text()) or {}).get("command_allowlist") or []
    return None if {str(part) for part in found[1:]} & set(allowed) else str(found[-1])


def main():
    try:
        event = json.load(sys.stdin)
        if event["tool_name"] != "Bash":
            return 0
        why = reason(event["tool_input"]["command"], Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes"))
    except Exception as exc:  # exit 2 blocks the call; any other failure would let it through
        why = f"guard unavailable ({type(exc).__name__})"
    if why:
        print(f"Refused in unattended runs: {why}. Report it to the owner instead of working around it.",
              file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
