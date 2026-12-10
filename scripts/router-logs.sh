#!/usr/bin/env bash
# router-logs.sh — model_router lines from the Hermes agent log.
#   snapshot (default)  last LINES (default 20) matching lines
#   follow              snapshot, then live follow; tail -F survives log rotation
# Scope (2nd arg):
#   all (default)       every line mentioning model_router
#   specialists         only the plugin logger's own specialist-routing records
#                       ("specialists task=<hash> ... source= routes= reason=" and
#                       "specialist routing skipped"). Anchored on the timestamp,
#                       level and logger name, so a message another component
#                       logs that merely quotes those words (task text) never shows.
# Reads: HERMES_HOME (default ~/.hermes), LINES (positive integer).
# Matching lines go to stdout as grep selected them; notes are scripts/make-ui.py
# status lines on stderr. Colour (rule as `make help`, decided for stdout: a
# terminal, or COLOR=1; COLOR=0, non-empty NO_COLOR, TERM=dumb turn it off) adds
# a display-only stage, scripts/router-log-colour.py, that paints recognised
# records line by line and passes anything else through; without colour the
# records are printed exactly as before. The log file is only ever read.
set -euo pipefail

here="$(dirname -- "${BASH_SOURCE[0]}")"
# shellcheck source=lib.sh
. "$here/lib.sh"
ui() { python3 "$here/make-ui.py" "$@"; }
# paint: the colour stage; only placed after grep when ui_color 1 holds, so the
# plain path is the unchanged printf / tail | grep.
paint() { python3 "$here/router-log-colour.py"; }

mode="${1:-snapshot}"
scope="${2:-all}"
lines="${LINES:-20}"
log="${HERMES_HOME:-$HOME/.hermes}/logs/agent.log"

case "$mode" in
  snapshot|follow) ;;
  *) echo "usage: router-logs.sh [snapshot|follow] [all|specialists]" >&2; exit 2 ;;
esac
case "$scope" in
  all) pattern="model_router"; match=(-F -- "$pattern") ;;
  specialists)
    pattern="specialist routing"
    match=(-E -- '^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9:,.]+ [A-Z]+ hermes\.plugin\.model_router: model_router: specialist(s task=| routing skipped)') ;;
  *) echo "usage: router-logs.sh [snapshot|follow] [all|specialists]" >&2; exit 2 ;;
esac
[[ "$lines" =~ ^[1-9][0-9]*$ ]] || { ui fail "LINES must be a positive integer (got '$lines')"; exit 2; }

if [[ -f "$log" ]]; then
  matches="$(grep "${match[@]}" "$log" | tail -n "$lines")" || true
  if [[ -n "$matches" ]]; then
    if ui_color 1; then printf '%s\n' "$matches" | paint; else printf '%s\n' "$matches"; fi
  else
    ui warn "No $pattern lines in $log yet."
  fi
else
  ui warn "No Hermes agent log at $log — is Hermes installed and has it run?"
  [[ "$mode" == "snapshot" ]] && exit 0
fi

if [[ "$mode" == "follow" ]]; then
  ui step "Following $log for new $pattern lines (Ctrl-C to stop)..."
  if ui_color 1; then
    tail -n 0 -F -- "$log" | grep --line-buffered "${match[@]}" | paint
  else
    tail -n 0 -F -- "$log" | grep --line-buffered "${match[@]}"
  fi
fi
