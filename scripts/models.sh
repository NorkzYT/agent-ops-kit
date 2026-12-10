#!/usr/bin/env bash
# models.sh — list the models each proxy exposes, distinguishing "not reachable"
# (connection failed) from "reachable but zero models" (up, not authed yet).
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 1
# shellcheck source=lib.sh
. "$ROOT/scripts/lib.sh"
getenv() { env_file_get "$1" .env 2>/dev/null || printf '%s' "${2:-}"; }

# heading TEXT — a "== ..." section heading, bold on a coloured stdout (lib.sh
# ui_color rule: terminal only, COLOR=1 forces, COLOR=0/NO_COLOR/TERM=dumb off).
heading() { ui_paint 1 1 "== $1"; printf '\n'; }

# note SGR LABEL HINT — "  (LABEL: HINT)" with only LABEL painted; the hint is
# a command to copy, so it always stays plain.
note() { printf '  ('; ui_paint 1 "$1" "$2"; printf ': %s)\n' "$3"; }

# list URL BEARER HINT — print model ids, or a clear reachable/unreachable note.
# Model id lines are never painted (they are the machine-usable part).
list() {
  local url="$1" bearer="$2" hint="$3" out ids
  local -a auth=()
  [[ -n "$bearer" ]] && auth=(-H "Authorization: Bearer $bearer")
  if out="$(curl -fsS -m 10 "${auth[@]}" "$url" 2>/dev/null)"; then
    ids="$(printf '%s' "$out" | grep -o '"id":"[^"]*"' | sed 's/"id":"//; s/"$//')"
    if [[ -n "$ids" ]]; then printf '%s\n' "$ids" | sed 's/^/  /'
    else note 33 'reachable, but no models yet' "$hint"; fi
  else
    note '1;31' 'not reachable' "$hint"
  fi
}

cp_port="$(getenv CLIPROXY_PORT 8317)"
cm_port="$(getenv CLAUDE_MAX_PROXY_PORT 3456)"

heading "CLIProxyAPI (ChatGPT subscription) http://127.0.0.1:${cp_port}/v1"
list "http://127.0.0.1:${cp_port}/v1/models" "$(getenv CLIPROXY_API_KEY)" "make auth-codex"
echo
heading "claude-max-proxy (Claude Max) http://127.0.0.1:${cm_port}/v1"
list "http://127.0.0.1:${cm_port}/v1/models" "$(getenv CLAUDE_MAX_PROXY_API_KEY)" "make auth-claude-proxy"
