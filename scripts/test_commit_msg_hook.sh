#!/usr/bin/env bash
# test_commit_msg_hook.sh — offline check of scripts/git-hooks/: installs the
# no-Co-Authored-By commit-msg hook into throwaway repositories (main checkout
# and a linked worktree, whose .git is a file), then makes real commits to prove
# accepted and rejected messages. Also proves the installer refuses an existing
# different hook and a set core.hooksPath. Never touches this checkout's hooks
# or the caller's global Git config.
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
HOOK="$ROOT/scripts/git-hooks/commit-msg-no-coauthors.sh"
INSTALL="$ROOT/scripts/git-hooks/install-commit-msg-hook.sh"
fail=0
ok()  { echo "  ok   $*"; }
bad() { echo "  FAIL $*"; fail=1; }

tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
export HOME="$tmp/home"; mkdir -p "$HOME"
export GIT_CONFIG_GLOBAL="$tmp/gitconfig" GIT_CONFIG_NOSYSTEM=1
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR
git config --global user.name test
git config --global user.email test@example.invalid
git config --global init.defaultBranch main

# commit <dir> <message> -> git commit exit status (hook runs; --no-verify never used)
commit() {
  local d="$1" msg="$2"
  date +%s%N >> "$d/f"
  git -C "$d" add f
  printf '%s\n' "$msg" > "$tmp/msg"
  git -C "$d" commit -q -F "$tmp/msg" >/dev/null 2>"$tmp/commit.err"
}
accepts() { if commit "$1" "$2"; then ok "$3 accepted"; else bad "$3 rejected: $(cat "$tmp/commit.err")"; fi; }
rejects() {
  if commit "$1" "$2"; then bad "$3 accepted"; git -C "$1" reset -q --soft HEAD~1
  elif grep -q 'Co-Authored-By trailer' "$tmp/commit.err"; then ok "$3 rejected"
  else bad "$3 failed for another reason: $(cat "$tmp/commit.err")"; fi
}
cases() {
  local d="$1" where="$2"
  accepts "$d" "feat: plain message" "$where: plain message"
  accepts "$d" $'fix: mention\n\nNot a trailer: Co-Authored-By: in prose' "$where: mid-line mention"
  rejects "$d" $'feat: x\n\nCo-Authored-By: Bot <b@example.invalid>' "$where: Co-Authored-By trailer"
  rejects "$d" $'feat: x\n\nco-authored-by: Bot <b@example.invalid>' "$where: lower-case trailer"
  rejects "$d" $'feat: x\n\n   Co-Authored-By: Bot <b@example.invalid>' "$where: indented trailer"
}

echo "hook script (direct)"
bash "$HOOK" && ok "no argument exits 0" || bad "no argument"
bash "$HOOK" "$tmp/missing" && ok "missing file exits 0" || bad "missing file"

echo "main checkout"
main="$tmp/main"; git init -q "$main"; commit "$main" "chore: init" || bad "initial commit"
out="$(bash "$INSTALL" "$main" 2>&1)" && ok "installs: $out" || bad "install: $out"
[[ -x "$main/.git/hooks/commit-msg" ]] && cmp -s "$HOOK" "$main/.git/hooks/commit-msg" \
  && ok "hook at .git/hooks/commit-msg, executable" || bad "hook not installed"
cases "$main" main
out="$(bash "$INSTALL" "$main" 2>&1)" && grep -q 'already installed' <<<"$out" \
  && ok "re-run with identical hook is a no-op" || bad "re-run: $out"

echo "linked worktree (fresh repo, installed from inside the worktree)"
base="$tmp/base"; git init -q "$base"; commit "$base" "chore: init" || bad "initial commit"
wt="$tmp/wt"; git -C "$base" worktree add -q -b wt "$wt" 2>/dev/null || bad "worktree add"
[[ -f "$wt/.git" ]] && ok "worktree .git is a file (no .git/hooks dir there)" || bad "worktree .git not a file"
out="$(cd "$wt" && bash "$INSTALL" 2>&1)" && ok "installs from worktree: $out" || bad "install from worktree: $out"
common_hook="$(git -C "$wt" rev-parse --path-format=absolute --git-common-dir)/hooks/commit-msg"
cmp -s "$HOOK" "$common_hook" && ok "hook landed in the common hooks dir" || bad "hook not at $common_hook"
cases "$wt" worktree
cases "$base" "main checkout of that repo"

echo "refusals"
ex="$tmp/existing"; git init -q "$ex"
printf '#!/bin/sh\nexit 0\n' > "$ex/.git/hooks/commit-msg"; chmod +x "$ex/.git/hooks/commit-msg"
before="$(md5sum < "$ex/.git/hooks/commit-msg")"
if out="$(bash "$INSTALL" "$ex" 2>&1)"; then bad "overwrote existing hook: $out"
else grep -q 'REFUSED' <<<"$out" && ok "existing different hook refused" || bad "existing hook: $out"; fi
[[ "$(md5sum < "$ex/.git/hooks/commit-msg")" == "$before" ]] && ok "existing hook unchanged" || bad "existing hook modified"

hp="$tmp/hookspath"; git init -q "$hp"; git -C "$hp" config core.hooksPath "$tmp/shared-hooks"
if out="$(bash "$INSTALL" "$hp" 2>&1)"; then bad "installed despite core.hooksPath: $out"
else grep -q 'core.hooksPath' <<<"$out" && ok "core.hooksPath refused" || bad "hooksPath: $out"; fi
[[ ! -e "$tmp/shared-hooks/commit-msg" && ! -e "$hp/.git/hooks/commit-msg" ]] \
  && ok "nothing written under core.hooksPath" || bad "hook written despite core.hooksPath"

mkdir -p "$tmp/plain"
if out="$(bash "$INSTALL" "$tmp/plain" 2>&1)"; then bad "installed outside a repo"
else ok "non-repository refused"; fi

[[ "$fail" -eq 0 ]] && echo "PASS" || echo "FAILED"
exit "$fail"
