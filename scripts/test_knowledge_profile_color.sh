#!/usr/bin/env bash
# test_knowledge_profile_color.sh — offline check of terminal colour in the
# profile-ready block (hermes-profile.sh) and the staging summary
# (knowledge-stage.sh), and that knowledge-refresh.sh captures stay plain.
#
# Real entrypoints only, against a stub `hermes`, temp HERMES_HOME, temp book
# library and temp knowledge root. A pseudo-terminal comes from util-linux
# `script`; without it each PTY group prints a SKIP line and the final line
# says how many groups were skipped (skipped is not counted as passed).
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
fail=0 skipped=0
ok()   { echo "  ok   $*"; }
bad()  { echo "  FAIL $*"; fail=1; }
skip() { echo "  SKIP $*"; skipped=$((skipped + 1)); }

unset HERMES_HOME HERMES_BIN PROFILES_DIR KNOWLEDGE_SYNC_MODE KNOWLEDGE_MANIFEST KNOWLEDGE_ASSIGNMENTS \
      BOOKS_ROOT KNOWLEDGE_ROOT KNOWLEDGE_IGNORE DOC2MD COLOR NO_COLOR
while IFS= read -r _var; do unset "$_var"; done < <(compgen -v PROFILE_ || true)
unset _var
export TERM=xterm KNOWLEDGE_CONVERT=0 KNOWLEDGE_MATCH=0

tmp="$(mktemp -d "${TMPDIR:-/tmp}/kcolor.XXXXXX")"; trap 'rm -rf "$tmp"' EXIT
export TMPDIR="$tmp"
ESC=$'\033'
strip() { sed -e 's/\x1b\[[0-9;]*m//g' -e 's/\r$//' "$@"; }
has_pty=0; command -v script >/dev/null 2>&1 && has_pty=1
# copy_plain FILE CMD: every line of FILE whose stripped text contains CMD has
# CMD byte-for-byte in the raw line, no SGR state open where CMD starts (no
# escape before it, or the last one is a reset) and no escape from CMD to the
# end of the line. At least one such line must exist.
copy_plain() {
  python3 -I - "$1" "$2" <<'PY'
import re, sys
path, cmd = sys.argv[1], sys.argv[2]
sgr = re.compile(r"\x1b\[[0-9;]*m")
seen = 0
for raw in open(path, encoding="utf-8", errors="replace").read().split("\n"):
    raw = raw.rstrip("\r")
    if cmd not in sgr.sub("", raw):
        continue
    seen += 1
    i = raw.find(cmd)
    if i < 0 or "\x1b" in raw[i:]:
        sys.exit(1)
    before = sgr.findall(raw[:i])
    if before and before[-1] not in ("\x1b[0m", "\x1b[m"):
        sys.exit(1)
sys.exit(0 if seen else 1)
PY
}
# on_pty OUT CMD...: run CMD under a pseudo-terminal, transcript to OUT, keep its exit.
on_pty() {
  local out="$1"; shift
  script -qefc "$(printf '%q ' "$@")" /dev/null > "$out" 2>&1 < /dev/null
}

# ---- fixtures ----------------------------------------------------------------
home="$tmp/home"; mkdir -p "$home/.local/bin"
cat > "$home/.local/bin/hermes" <<'STUB'
#!/usr/bin/env bash
if [[ "${1:-} ${2:-}" == "profile create" ]]; then mkdir -p "$HERMES_HOME/profiles/${3:?}"; fi
exit 0
STUB
chmod +x "$home/.local/bin/hermes"
envf="$tmp/env"
{ echo "CLIPROXY_API_KEY=test-key"; echo "HERMES_HOME=$home/.hermes"; } > "$envf"
kroot="$tmp/knowledge"; mkdir -p "$kroot/strategy"
printf 'good strategy\n' > "$kroot/strategy/good-strategy.md"

books="$tmp/books"; mkdir -p "$books/edu/Alpha" "$books/edu/Beta"
printf 'alpha\n' > "$books/edu/Alpha/alpha.md"
printf 'beta\n'  > "$books/edu/Beta/beta.txt"
printf '%%PDF\n' > "$books/edu/Beta/beta.pdf"
pdirs="$tmp/profiles"; mkdir -p "$pdirs/good" "$pdirs/gap" "$pdirs/broken"
printf 'edu/Alpha\nedu/Beta\n' > "$pdirs/good/knowledge-sources.txt"
printf 'edu/Alpha\nedu/Nowhere\n' > "$pdirs/gap/knowledge-sources.txt"
printf 'edu/Alpha\nedu\n'         > "$pdirs/broken/knowledge-sources.txt"   # no <collection>/<path>: stage dies

# Plain ready block exactly as the pre-colour heredoc printed it.
expected_ready() {
  local name=strategy pdir="$home/.hermes/profiles/strategy" KNOWLEDGE_ROOT="$kroot"
  cat <<MSG

Profile '$name' is ready.
  Chat:        $name chat        (or: hermes -p $name chat)
  Knowledge:   books sync from ${KNOWLEDGE_ROOT:-$ROOT/data/knowledge}/$name into
               $pdir/knowledge/ on each run (refs/*.ref.md point at the shared
               canonical copy). Then: make knowledge-learn NAME=$name
  Kanban:      hermes kanban create "<task>" --assignee $name
  Own Discord: PROFILE_DISCORD_BOT_TOKEN=<token> make hermes-profile NAME=$name && $name gateway install
MSG
}
expected_ready > "$tmp/ready.expected"
prof() { env HOME="$home" ENV_FILE="$envf" KNOWLEDGE_ROOT="$kroot" "$@" bash "$ROOT/scripts/hermes-profile.sh" strategy; }

echo "hermes-profile.sh ready block"
rc=0; prof COLOR=0 > "$tmp/p.plain" 2>"$tmp/p.err" || rc=$?
[[ $rc -eq 0 ]] && ok "COLOR=0 run exits 0" || bad "COLOR=0 run exit $rc"
! grep -q "$ESC" "$tmp/p.plain" && ok "COLOR=0 stdout has no escapes" || bad "COLOR=0 stdout has escapes"
tail -n 8 "$tmp/p.plain" | cmp -s - "$tmp/ready.expected" && ok "plain ready block byte-for-byte unchanged" \
  || { bad "plain ready block differs"; tail -n 8 "$tmp/p.plain" | diff "$tmp/ready.expected" - | head; }
rc=0; prof NO_COLOR= > "$tmp/p.pipe" 2>/dev/null || rc=$?
! grep -q "$ESC" "$tmp/p.pipe" && ok "piped stdout (no COLOR) stays plain" || bad "piped stdout has escapes"

if [[ $has_pty -eq 1 ]]; then
  rc=0; on_pty "$tmp/p.pty" env HOME="$home" ENV_FILE="$envf" KNOWLEDGE_ROOT="$kroot" \
    bash "$ROOT/scripts/hermes-profile.sh" strategy || rc=$?
  [[ $rc -eq 0 ]] && ok "PTY run exits 0" || bad "PTY run exit $rc"
  grep -qF "${ESC}[1;32mProfile 'strategy' is ready.${ESC}[0m" "$tmp/p.pty" && ok "PTY heading painted" || bad "PTY heading not painted"
  for l in "Chat:        " "Knowledge:   " "Kanban:      " "Own Discord: "; do
    grep -qF "  ${ESC}[1;36m${l}${ESC}[0m" "$tmp/p.pty" && ok "PTY label '${l%% *}' padded then painted" || bad "PTY label '$l' not painted as padded cell"
  done
  strip "$tmp/p.pty" | tail -n 8 | cmp -s - "$tmp/ready.expected" && ok "PTY block strips to the plain block" \
    || { bad "PTY block strip differs"; strip "$tmp/p.pty" | tail -n 8 | diff "$tmp/ready.expected" - | head; }
  for c in 'strategy chat        (or: hermes -p strategy chat)' 'make knowledge-learn NAME=strategy' \
           'hermes kanban create "<task>" --assignee strategy' \
           'PROFILE_DISCORD_BOT_TOKEN=<token> make hermes-profile NAME=strategy && strategy gateway install'; do
    copy_plain "$tmp/p.pty" "$c" && ok "PTY copyable command plain: $c" || bad "PTY copyable command painted or missing: $c"
  done
else
  skip "hermes-profile.sh PTY cases (util-linux script not found)"
fi

# Forced colour into a file: the captured floor plan is re-printed plain.
printf 'model:\n  default: gpt-5.6-luna\n' > "$home/.hermes/profiles/strategy/config.yaml"
rc=0; prof COLOR=1 > "$tmp/p.forced" 2>&1 || rc=$?
[[ $rc -eq 0 ]] && ok "COLOR=1 stale-model run exits 0" || bad "COLOR=1 stale-model run exit $rc"
grep -q 'model.default: gpt-5.6-luna -> gpt-6.1-terra' "$tmp/p.forced" && ok "floor plan reported under COLOR=1" || bad "floor plan missing under COLOR=1"
! grep -E 'gpt-5.6-luna|plan digest|model floor' "$tmp/p.forced" | grep -q "$ESC" \
  && ok "captured floor plan has no escapes under COLOR=1" || bad "floor plan leaked escapes under COLOR=1"
grep -qF "${ESC}[1;36mChat:        ${ESC}[0m" "$tmp/p.forced" && ok "COLOR=1 forces ready labels (lib.sh rule)" || bad "COLOR=1 did not force labels"
printf 'model:\n  default: gpt-6.1-terra\n' > "$home/.hermes/profiles/strategy/config.yaml"
rc=0; env HOME="$home" ENV_FILE="$envf" bash "$ROOT/scripts/hermes-profile.sh" >/dev/null 2>&1 || rc=$?
[[ $rc -eq 1 ]] && ok "usage error still exits 1" || bad "usage error exit $rc"

echo "knowledge-stage.sh summary"
stage() { env BOOKS_ROOT="$books" KNOWLEDGE_ROOT="$tmp/stage" PROFILES_DIR="$pdirs" "$@"; }
legacy_counts="[agent-ops-kit] staged 'good' from 2 book entries: 2 text copied, 0 up to date, 1 EPUB/PDF waiting for conversion, 0 with problems, 0 canonical (referenced, not copied)"
legacy_next="[agent-ops-kit] next: make hermes-profile NAME=good   then /learn in that profile's chat"
rc=0; stage COLOR=1 bash "$ROOT/scripts/knowledge-stage.sh" good > "$tmp/s.forced" 2>&1 || rc=$?
[[ $rc -eq 0 ]] && ok "COLOR=1 piped stage exits 0" || bad "COLOR=1 piped stage exit $rc"
grep 'staged\|next:' "$tmp/s.forced" | sed 's/^.*\[agent-ops-kit\]\x1b\[0m//' | grep -q "$ESC" \
  && bad "counts/next painted into a pipe under COLOR=1" || ok "counts/next stay plain in a pipe under COLOR=1"
strip "$tmp/s.forced" | grep -qxF "$legacy_counts" && strip "$tmp/s.forced" | grep -qxF "$legacy_next" \
  && ok "summary words unchanged" || { bad "summary words changed"; strip "$tmp/s.forced"; }
if [[ $has_pty -eq 1 ]]; then
  rm -rf "$tmp/stage"
  rc=0; on_pty "$tmp/s.pty" env BOOKS_ROOT="$books" KNOWLEDGE_ROOT="$tmp/stage" PROFILES_DIR="$pdirs" \
    bash "$ROOT/scripts/knowledge-stage.sh" good || rc=$?
  [[ $rc -eq 0 ]] && ok "PTY stage exits 0" || bad "PTY stage exit $rc"
  grep -qF "${ESC}[1;32m2 text copied${ESC}[0m" "$tmp/s.pty" && grep -qF "${ESC}[33m1 EPUB/PDF waiting for conversion${ESC}[0m" "$tmp/s.pty" \
    && grep -qF "${ESC}[32m0 with problems${ESC}[0m" "$tmp/s.pty" && ok "PTY counts painted" || bad "PTY counts not painted"
  grep -qF "${ESC}[1;36mnext:${ESC}[0m make hermes-profile NAME=good   then" "$tmp/s.pty" \
    && ok "PTY next: label painted" || bad "PTY next line wrong"
  copy_plain "$tmp/s.pty" "make hermes-profile NAME=good   then /learn in that profile's chat" \
    && ok "PTY copyable next command plain" || bad "PTY next command painted or missing"
  strip "$tmp/s.pty" | grep -qxF "$legacy_counts" && strip "$tmp/s.pty" | grep -qxF "$legacy_next" \
    && ok "PTY summary strips to the plain words" || bad "PTY summary strip differs"
  rc=0; on_pty "$tmp/s3.pty" env BOOKS_ROOT="$books" KNOWLEDGE_ROOT="$tmp/stage" PROFILES_DIR="$pdirs" \
    bash "$ROOT/scripts/knowledge-stage.sh" gap || rc=$?
  [[ $rc -eq 3 ]] && ok "PTY stage with a missing book exits 3" || bad "PTY missing-book exit $rc"
  grep -qF "${ESC}[1;31m1 with problems${ESC}[0m" "$tmp/s3.pty" && ok "PTY problems count red" || bad "PTY problems count not red"
else
  skip "knowledge-stage.sh PTY cases (util-linux script not found)"
fi
rc=0; stage bash "$ROOT/scripts/knowledge-stage.sh" gap > /dev/null 2>&1 || rc=$?
[[ $rc -eq 3 ]] && ok "piped stage with a missing book exits 3" || bad "piped missing-book exit $rc"
rc=0; stage bash "$ROOT/scripts/knowledge-stage.sh" 'bad/name' > /dev/null 2>&1 || rc=$?
[[ $rc -eq 1 ]] && ok "invalid profile still exits 1" || bad "invalid profile exit $rc"

echo "knowledge-refresh.sh captures under COLOR=1"
hh="$tmp/hh"; mkdir -p "$hh/profiles/good"
refresh() { env COLOR=1 HERMES_HOME="$hh" BOOKS_ROOT="$books" KNOWLEDGE_ROOT="$tmp/kr" PROFILES_DIR="$pdirs" \
  KNOWLEDGE_IGNORE="$tmp/none" bash "$ROOT/scripts/knowledge-refresh.sh" "$@"; }
rc=0; refresh good gap > "$tmp/r.out" 2>&1 || rc=$?
[[ $rc -eq 3 ]] && ok "missing book keeps exit 3" || bad "refresh exit $rc (want 3)"
logs="$(sed -n 's/^Logs: //p' "$tmp/r.out")"
[[ -f "$logs/good.log" && -f "$logs/gap.log" ]] && ok "per-profile logs written" || bad "logs missing ($logs)"
! cat "$logs"/*.log 2>/dev/null | grep -q "$ESC" && ok "stage+sync logs plain under COLOR=1" || bad "logs carry escapes under COLOR=1"
grep -q 'staged .good. from 2 book entries' "$logs/good.log" && grep -q 'knowledge: good' "$logs/good.log" \
  && ok "logs keep stage and sync text" || bad "log text missing"
grep -qE '^good +updated +2 file' "$tmp/r.out" && grep -qE '^gap +not-installed +some books missing' "$tmp/r.out" \
  && ok "report statuses and notes intact" || bad "report rows wrong"
# The script's own progress tag follows lib.sh (COLOR=1 forces it); everything
# else in the file (report, notes from captured children) must be plain.
notag() { grep -v "^${ESC}\[36m\[agent-ops-kit\]${ESC}\[0m " "$1"; }
! notag "$tmp/r.out" | grep -q "$ESC" && ok "report body has no escapes under COLOR=1" || bad "report body has escapes"
grep -qF "  hermes -p good chat      then:   /learn $hh/profiles/good/knowledge" "$tmp/r.out" \
  && ok "copyable /learn line intact" || bad "/learn line changed"
copy_plain "$tmp/r.out" "hermes -p good chat      then:   /learn $hh/profiles/good/knowledge" \
  && ok "copyable /learn line plain under COLOR=1" || bad "/learn line painted under COLOR=1"

rc=0; refresh broken > "$tmp/rb.out" 2>&1 || rc=$?
[[ $rc -eq 1 ]] && ok "stage error keeps exit 1" || bad "broken refresh exit $rc (want 1)"
grep -qE '^broken +error +knowledge-stage.sh exit 1: \[agent-ops-kit\]\[error\] manifest path needs' "$tmp/rb.out" \
  && ok "error note is the plain [error] line" || { bad "error note wrong"; grep '^broken' "$tmp/rb.out"; }
! notag "$tmp/rb.out" | grep -q "$ESC" && ok "error report has no escapes under COLOR=1" || bad "error report has escapes"

echo "knowledge-refresh.sh STATUS colour: partial stage vs healthy vs hard failure"
# Fresh, isolated HERMES_HOME + knowledge root per run; good and gap installed.
# gap stages with exit 3 (edu/Nowhere missing), so its updated/current cell is
# yellow, never green; good stays green; broken (stage error) and a sync
# failure after a partial stage stay red. Words, padding and exit unchanged.
fresh() { rm -rf "${tmp:?}/${1:?}"; mkdir -p "$tmp/$1/hh/profiles/good" "$tmp/$1/hh/profiles/gap" "$tmp/$1/hh/profiles/broken"; }
krun() { local d="$1"; shift; env HERMES_HOME="$tmp/$d/hh" BOOKS_ROOT="$books" KNOWLEDGE_ROOT="$tmp/$d/kr" \
  PROFILES_DIR="$pdirs" KNOWLEDGE_IGNORE="$tmp/none" "$@"; }
kr="$ROOT/scripts/knowledge-refresh.sh"
pad() { printf '%-14s' "$1"; }
# row FILE PROFILE: the report row for PROFILE with SGR stripped and CR dropped.
row() { strip "$1" | grep -E "^$2 +(updated|current|error|not-installed) " ; }
want_upd_good="$(printf '%-28s %-14s %s' good updated '2 file(s) new/changed in the profile')"
want_upd_gap="$(printf '%-28s %-14s %s' gap updated '1 file(s) new/changed in the profile; some books missing or not converted (see log)')"
want_cur_good="$(printf '%-28s %-14s %s' good current '')"
want_cur_gap="$(printf '%-28s %-14s %s' gap current 'some books missing or not converted (see log)')"

fresh kp; rc=0; krun kp COLOR=1 bash "$kr" good gap > "$tmp/kp.out" 2>&1 || rc=$?
[[ $rc -eq 3 ]] && ok "COLOR=1 pipe: partial run exits 3" || bad "COLOR=1 pipe partial exit $rc (want 3)"
! notag "$tmp/kp.out" | grep -q "$ESC" && ok "COLOR=1 pipe: report body plain" || bad "COLOR=1 pipe: report has escapes"
[[ "$(grep -E '^good ' "$tmp/kp.out")" == "$want_upd_good" && "$(grep -E '^gap ' "$tmp/kp.out")" == "$want_upd_gap" ]] \
  && ok "COLOR=1 pipe: rows byte-identical (words, padding, notes)" || { bad "COLOR=1 pipe rows differ"; grep -E '^(good|gap) ' "$tmp/kp.out" | cat -A; }
kplogs="$(sed -n 's/^Logs: //p' "$tmp/kp.out")"
[[ -f "$kplogs/good.log" && -f "$kplogs/gap.log" ]] && ! cat "$kplogs"/*.log | grep -q "$ESC" \
  && grep -q 'Nowhere' "$kplogs/gap.log" && ok "COLOR=1 pipe: saved logs present, plain, name the missing book" || bad "COLOR=1 pipe: logs wrong ($kplogs)"
copy_plain "$tmp/kp.out" "hermes -p gap chat      then:   /learn $tmp/kp/hh/profiles/gap/knowledge" \
  && ok "COLOR=1 pipe: partial profile /learn line plain" || bad "COLOR=1 pipe: gap /learn line wrong"
# Same run without COLOR: report bytes identical to the COLOR=1 pipe (minus the temp Logs path).
fresh kq; rc=0; krun kq bash "$kr" good gap 2>/dev/null | grep -v '^Logs: ' | sed "s#$tmp/kq/#ROOT/#g" > "$tmp/kq.out"
notag "$tmp/kp.out" | grep -v '^Logs: \|^\[' | sed "s#$tmp/kp/#ROOT/#g" > "$tmp/kp.cmp"
grep -v '^\[' "$tmp/kq.out" | cmp -s - "$tmp/kp.cmp" && ok "report bytes identical with and without COLOR=1 in a pipe" \
  || { bad "report bytes differ under COLOR=1"; grep -v '^\[' "$tmp/kq.out" | diff - "$tmp/kp.cmp" | head; }

if [[ $has_pty -eq 1 ]]; then
  fresh kt; rc=0; on_pty "$tmp/kt1.pty" env HERMES_HOME="$tmp/kt/hh" BOOKS_ROOT="$books" KNOWLEDGE_ROOT="$tmp/kt/kr" \
    PROFILES_DIR="$pdirs" KNOWLEDGE_IGNORE="$tmp/none" bash "$kr" good gap || rc=$?
  [[ $rc -eq 3 ]] && ok "PTY partial run exits 3" || bad "PTY partial exit $rc (want 3)"
  grep -qF "good                         ${ESC}[1;32m$(pad updated)${ESC}[0m 2 file(s)" "$tmp/kt1.pty" \
    && ok "PTY healthy updated stays bold green" || bad "PTY healthy updated not green"
  grep -qF "gap                          ${ESC}[1;33m$(pad updated)${ESC}[0m 1 file(s)" "$tmp/kt1.pty" \
    && ok "PTY partial updated is bold yellow" || bad "PTY partial updated not yellow"
  ! grep -F "gap  " "$tmp/kt1.pty" | grep -qF "${ESC}[1;32m" && ok "PTY partial row has no green" || bad "PTY partial row painted green"
  [[ "$(row "$tmp/kt1.pty" good)" == "$want_upd_good" && "$(row "$tmp/kt1.pty" gap)" == "$want_upd_gap" ]] \
    && ok "PTY updated rows strip to the plain rows" || { bad "PTY updated rows strip differs"; row "$tmp/kt1.pty" gap | cat -A; }
  copy_plain "$tmp/kt1.pty" "hermes -p gap chat      then:   /learn $tmp/kt/hh/profiles/gap/knowledge" \
    && ok "PTY partial profile /learn line plain" || bad "PTY gap /learn line painted or missing"
  ktlogs="$(strip "$tmp/kt1.pty" | sed -n 's/^Logs: //p')"
  [[ -f "$ktlogs/gap.log" ]] && ! grep -q "$ESC" "$ktlogs/gap.log" && ok "PTY run saved plain gap log" || bad "PTY gap log missing or painted ($ktlogs)"

  rc=0; on_pty "$tmp/kt2.pty" env HERMES_HOME="$tmp/kt/hh" BOOKS_ROOT="$books" KNOWLEDGE_ROOT="$tmp/kt/kr" \
    PROFILES_DIR="$pdirs" KNOWLEDGE_IGNORE="$tmp/none" bash "$kr" good gap || rc=$?
  [[ $rc -eq 3 ]] && ok "PTY partial rerun exits 3" || bad "PTY partial rerun exit $rc (want 3)"
  grep -qF "good                         ${ESC}[32m$(pad current)${ESC}[0m " "$tmp/kt2.pty" \
    && ok "PTY healthy current stays green" || bad "PTY healthy current not green"
  grep -qF "gap                          ${ESC}[33m$(pad current)${ESC}[0m some books missing" "$tmp/kt2.pty" \
    && ok "PTY partial current is yellow" || bad "PTY partial current not yellow"
  [[ "$(row "$tmp/kt2.pty" good)" == "$want_cur_good" && "$(row "$tmp/kt2.pty" gap)" == "$want_cur_gap" ]] \
    && ok "PTY current rows strip to the plain rows" || { bad "PTY current rows strip differs"; row "$tmp/kt2.pty" good | cat -A; }

  fresh ke; rc=0; on_pty "$tmp/ke.pty" env HERMES_HOME="$tmp/ke/hh" BOOKS_ROOT="$books" KNOWLEDGE_ROOT="$tmp/ke/kr" \
    PROFILES_DIR="$pdirs" KNOWLEDGE_IGNORE="$tmp/none" bash "$kr" gap broken || rc=$?
  [[ $rc -eq 1 ]] && ok "PTY partial + hard failure exits 1" || bad "PTY partial+error exit $rc (want 1)"
  grep -qF "broken                       ${ESC}[1;31m$(pad error)${ESC}[0m knowledge-stage.sh exit 1" "$tmp/ke.pty" \
    && ok "PTY hard failure stays bold red" || bad "PTY hard failure not red"
  grep -qF "gap                          ${ESC}[1;33m$(pad updated)${ESC}[0m " "$tmp/ke.pty" \
    && ok "PTY partial beside a failure is yellow" || bad "PTY partial beside failure not yellow"

  # Partial stage, then the sync itself fails: real red is not masked by yellow.
  fresh ks; printf 'not a dir\n' > "$tmp/ks/hh/profiles/gap/knowledge"
  rc=0; on_pty "$tmp/ks.pty" env HERMES_HOME="$tmp/ks/hh" BOOKS_ROOT="$books" KNOWLEDGE_ROOT="$tmp/ks/kr" \
    PROFILES_DIR="$pdirs" KNOWLEDGE_IGNORE="$tmp/none" bash "$kr" gap || rc=$?
  [[ $rc -eq 1 ]] && ok "PTY partial stage + sync failure exits 1" || bad "PTY partial+sync failure exit $rc (want 1)"
  grep -qF "gap                          ${ESC}[1;31m$(pad error)${ESC}[0m knowledge-sync.sh failed (see log)" "$tmp/ks.pty" \
    && ok "PTY sync failure after partial stage stays red" || { bad "PTY sync failure after partial not red"; grep -a '^gap ' "$tmp/ks.pty" | cat -A; }
else
  skip "knowledge-refresh.sh STATUS PTY cases (util-linux script not found)"
fi

if [[ $fail -ne 0 ]]; then echo "test_knowledge_profile_color: FAILED"
elif [[ $skipped -gt 0 ]]; then echo "test_knowledge_profile_color: passed, $skipped PTY group(s) SKIPPED (not verified)"
else echo "test_knowledge_profile_color: all passed"; fi
exit "$fail"
