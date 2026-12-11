#!/usr/bin/env bash
# install-commit-msg-hook (agent-ops-kit)
# Installs commit-msg-no-coauthors.sh as the commit-msg hook of the current
# repository. Works in the main checkout and in linked worktrees: the hook
# path comes from `git rev-parse --git-path hooks/commit-msg`, never from a
# hard-coded .git/ directory.
#
# Refuses (exit 1, nothing written) when:
#   - core.hooksPath is set (a shared/managed hooks directory; install by hand)
#   - a different commit-msg hook already exists (never overwritten)
# An identical hook already in place is a no-op (exit 0).
#
# Usage: scripts/git-hooks/install-commit-msg-hook.sh [repo-dir]
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/commit-msg-no-coauthors.sh"
REPO="${1:-.}"

if [[ ! -f "$SRC" ]]; then
  echo "ERROR: hook source not found: $SRC" >&2
  exit 1
fi
if ! git -C "$REPO" rev-parse --git-dir >/dev/null 2>&1; then
  echo "ERROR: not a git repository: $REPO" >&2
  exit 1
fi

hooks_path="$(git -C "$REPO" config --get core.hooksPath || true)"
if [[ -n "$hooks_path" ]]; then
  echo "REFUSED: core.hooksPath is set ($hooks_path); install $SRC there by hand as commit-msg." >&2
  exit 1
fi

dest="$(git -C "$REPO" rev-parse --path-format=absolute --git-path hooks/commit-msg)"

if [[ -e "$dest" || -L "$dest" ]]; then
  if [[ -f "$dest" ]] && cmp -s "$SRC" "$dest"; then
    echo "commit-msg hook already installed: $dest"
    exit 0
  fi
  echo "REFUSED: a different commit-msg hook already exists at $dest; not overwriting." >&2
  exit 1
fi

mkdir -p "$(dirname "$dest")"
install -m 0755 "$SRC" "$dest"
echo "installed commit-msg hook: $dest"
