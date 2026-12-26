#!/usr/bin/env bash
# Update only the kit checkout. Never alter installed services or local config.
set -euo pipefail
cd "$(dirname "$0")/.."

refuse() { printf 'Kit update stopped. %s\n' "$1" >&2; exit 1; }
branch=$(git symbolic-ref --short -q HEAD) || refuse "Check out a tracking branch first."
upstream=$(git rev-parse --abbrev-ref --symbolic-full-name '@{upstream}' 2>/dev/null) ||
  refuse "No upstream configured for $branch."
remote=$(git config --get "branch.$branch.remote")
changes=$(git status --porcelain --untracked-files=normal)
[[ -z "$changes" ]] || refuse "Review local changes with git status first."
git fetch --no-tags -- "$remote"
target=$(git rev-parse --verify '@{upstream}^{commit}')
printf '%s -> %s (%s)\n' "$branch" "$upstream" "$target"
git merge-base --is-ancestor HEAD "$target" || refuse "Local commits exist. Review the branch manually."
if [[ $(git rev-parse HEAD) == "$target" ]]; then
  echo "Kit already current."
  exit 0
fi
git diff --stat HEAD "$target"
if [[ -z ${REV:-} ]]; then
  printf 'Review with git diff HEAD %s\nApply with make kit-update REV=%s\n' "$target" "$target"
  exit 0
fi
[[ "$REV" == "$target" ]] || refuse "Revision mismatch. Preview again with make kit-update."
git merge --ff-only --no-overwrite-ignore "$target"
echo "Checkout updated. See docs/install.md#updating for service and config changes."
