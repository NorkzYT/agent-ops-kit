"""Offline private Orca diagnostics. Never fall back to the public Hermes home."""
from collections import deque
from contextlib import closing
from datetime import datetime
import re
from pathlib import Path
import sqlite3
import sys

import yaml

HOME = Path.home() / ".local/share/agent-ops-kit/orca-local/state/.hermes"
KIT = Path(__file__).resolve().parents[2] / "hermes/profiles"
NAMES = {p.parent.name for p in KIT.glob("*/SOUL.md")} - {"coder"}
NAMES.update(p.name for p in (HOME / "profiles").glob("*")
             if re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", p.name)
             and (p / "skills/knowledge" / (p.name + "-knowledge") / "SKILL.md").is_file())


def status():
    cfg = yaml.safe_load((HOME / "config.yaml").read_text())
    plugins = cfg.get("plugins", {})
    tools = cfg.get("platform_toolsets", {}).get("acp", cfg.get("toolsets", []))
    enabled = set(plugins.get("enabled", [])) - set(plugins.get("disabled", []))
    plugin = HOME / "plugins/local-specialist"
    configured = ("local-specialist" in enabled and "local_specialist" in tools
                  and (plugin / "plugin.yaml").is_file() and (plugin / "__init__.py").is_file())
    print("Private ACP local_specialist:", "configured" if configured else "not configured")
    print("model-router plugin enabled:", "yes" if "model-router" in enabled else "no")
    automatic = configured and all((plugin / file).is_file() for file in ("router.py", "task_intent.py"))
    print("Private automatic selection:", "installed" if automatic else "not installed")
    installed = []
    books = 0
    for name in sorted(NAMES):
        profile = HOME / "profiles" / name
        skill = profile / "skills/knowledge" / (name + "-knowledge") / "SKILL.md"
        if (profile / "config.yaml").is_file() and skill.is_file() and (profile / "SOUL.md").is_file():
            installed.append(name)
            books += sum(1 for _ in skill.parent.glob("books/*/1.md"))
    print("Installed specialist profiles:", ", ".join(installed) or "none")
    print("Indexed book files:", books)


def selections():
    path = HOME / "local-specialists.log"
    if not path.is_file() or path.is_symlink():
        return
    with path.open(errors="replace") as log:
        for line in reversed(deque(log, maxlen=20)):
            fields = line.split()
            if len(fields) != 3 or not re.fullmatch(r"[0-9]{10}", fields[0]):
                continue
            stamp, outcome, names = fields
            if outcome not in ("selected", "none", "classifier-failed"):
                continue
            if names != "-" and not set(names.split(",")) <= NAMES:
                continue
            print(datetime.fromtimestamp(int(stamp)), "route", outcome, names)


def history():
    selections()
    # Only project the profile name and fixed outcome from the tool's response
    # envelope. Never select arguments, advice text, chat IDs or error messages.
    with closing(sqlite3.connect((HOME / "state.db").as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        rows = db.execute("""
            SELECT datetime(timestamp, 'unixepoch', 'localtime'),
                   CASE WHEN json_valid(content) THEN json_extract(content, '$.profile') END,
                   CASE WHEN NOT json_valid(content) THEN 'unknown'
                        WHEN json_type(content, '$.error') IS NOT NULL THEN 'error'
                        WHEN json_type(content, '$.advice') = 'text'
                         AND length(json_extract(content, '$.advice')) > 0 THEN 'advice returned'
                        ELSE 'unknown' END
              FROM messages WHERE role='tool' AND tool_name='local_specialist'
             ORDER BY id DESC LIMIT 20
        """).fetchall()
    if not rows:
        print("No saved local_specialist results found.")
    for stamp, profile, outcome in rows:
        print(stamp or "-", profile if profile in NAMES else "-", outcome)


if __name__ == "__main__":
    try:
        {"status": status, "history": history}[sys.argv[1]]()
    except (OSError, sqlite3.Error, yaml.YAMLError, TypeError, ValueError, AttributeError):
        sys.exit("Cannot read private Orca specialist data. Check the installation and account.")
