"""Reject tracked operator data even if added with git add -f. Paths only."""
import subprocess
import sys
from pathlib import PurePosixPath


def private(name):
    path = PurePosixPath(name)
    if path.name == ".env" or (
        path.name.startswith(".env.") and path.name != ".env.example"
    ):
        return True
    if path.parts[0] == "data" and name != "data/knowledge/README.md":
        return True
    if name.startswith("hermes/profiles/") and "knowledge" in path.parts:
        return True
    return path.suffix.lower() in {".epub", ".mobi", ".pdf", ".key", ".p12"}


if __name__ == "__main__":
    tracked = subprocess.check_output(["git", "ls-files", "-z"]).split(b"\0")
    blocked = [name for name in tracked if name and private(name.decode(errors="replace"))]
    for name in blocked:
        print(f"Review private file before publishing: {name!r}", file=sys.stderr)
    sys.exit(bool(blocked))
