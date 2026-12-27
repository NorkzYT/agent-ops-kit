#!/usr/bin/env bash
# doctor.sh — check the whole stack in one go. Exit 1 when something is broken.
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 1
# shellcheck source=lib.sh
. "$ROOT/scripts/lib.sh"

ERR=0; WARN=0
# Labels keep their plain-text width; color (terminal only, COLOR/NO_COLOR as in
# lib.sh ui_color) is added around them, never instead of them.
ok()   { printf '  '; ui_paint 1 32 '[OK]'; printf '   %s\n' "$*"; }
bad()  { printf '  '; ui_paint 1 '1;31' '[FAIL]'; printf ' %s\n' "$*"; ERR=$((ERR+1)); }
warn_() { printf '  '; ui_paint 1 33 '[WARN]'; printf ' %s\n' "$*"; WARN=$((WARN+1)); }
hdr()  { printf '\n'; ui_paint 1 '1;36' "== $* =="; printf '\n'; }
getenv() { env_file_get "$1" .env 2>/dev/null || printf '%s' "${2:-}"; }
export PATH="$HOME/.local/bin:$PATH"

# Diagnostics go to private files that mktemp creates fresh (mode 0600, unique
# name) under ${TMPDIR:-/tmp}, never to a fixed path: no symlink to follow, no
# clobbering between concurrent runs. Only files this run created are removed,
# on exit or signal; a file is kept only when a message names its path.
DOCTOR_TMPS=(); cerr=; hout=
# doctor_mktemp VAR NAME -> VAR = absolute path of a new private file; non-zero
# (VAR empty, nothing created or left behind) when it cannot be created.
doctor_mktemp() {
  local f
  printf -v "$1" '%s' ''
  f="$(umask 077 && mktemp "${TMPDIR:-/tmp}/$2.XXXXXXXXXX" 2>/dev/null)" || return 1
  [[ -n "$f" ]] || return 1
  [[ "$f" == /* ]] || f="$PWD/$f"
  DOCTOR_TMPS+=("$f")
  [[ -f "$f" && ! -L "$f" && -O "$f" ]] || { doctor_rm "$f"; return 1; }
  printf -v "$1" '%s' "$f"
}
# doctor_forget PATH -> stop tracking PATH (it is kept); doctor_rm also deletes it.
doctor_forget() {
  local f keep=()
  for f in ${DOCTOR_TMPS[@]+"${DOCTOR_TMPS[@]}"}; do [[ "$f" == "$1" ]] || keep+=("$f"); done
  DOCTOR_TMPS=(${keep[@]+"${keep[@]}"})
}
doctor_rm() { rm -f -- "$1"; doctor_forget "$1"; }
doctor_cleanup() {
  local f
  for f in ${DOCTOR_TMPS[@]+"${DOCTOR_TMPS[@]}"}; do rm -f -- "$f"; done
  DOCTOR_TMPS=()
}
trap doctor_cleanup EXIT
trap 'exit 129' HUP; trap 'exit 130' INT; trap 'exit 143' TERM

hdr "Files"
[[ -f .env ]] && ok ".env present" || { bad ".env missing (make init)"; }
[[ -f data/cliproxyapi/config.yaml ]] && ok "CLIProxyAPI config rendered" || bad "data/cliproxyapi/config.yaml missing (make init)"
for k in CLIPROXY_API_KEY HONCHO_DB_PASSWORD DISCORD_BOT_TOKEN DISCORD_ALLOWED_USERS; do
  [[ -n "$(getenv "$k")" ]] && ok "$k set" || warn_ "$k empty in .env"
done
repos="$(getenv REPOS_DIR /opt/repos)"
[[ -d "$repos" ]] && ok "REPOS_DIR $repos" || warn_ "REPOS_DIR $repos does not exist"

hdr "Docker"
if have docker; then
  ok "docker $(docker --version 2>/dev/null | sed 's/Docker version //')"
  docker ps >/dev/null 2>&1 && ok "docker usable without sudo (coding worker can run containers)" || warn_ "docker needs sudo for $USER (sudo usermod -aG docker $USER, then log out/in)"
  if docker compose version >/dev/null 2>&1; then
    ok "compose plugin"
    if ! doctor_mktemp cerr doctor-compose.err; then bad "docker-compose.yml not checked: cannot create a private temp file in ${TMPDIR:-/tmp}"
    elif docker compose config -q 2>"$cerr"; then ok "docker-compose.yml valid"
    else bad "docker-compose.yml invalid: $(head -n1 -- "$cerr")"; fi
    [[ -z "$cerr" ]] || doctor_rm "$cerr"
    for s in honcho-db honcho-redis ollama cliproxyapi honcho-api honcho-deriver; do
      # Compose may retain a prefixed container name after a recreation.
      if ! st="$(docker compose ps --all --format '{{.State}} {{.Health}}' "$s" 2>/dev/null)"; then
        bad "$s: cannot query compose status"
        continue
      fi
      case "$st" in
        "running healthy"|"running ") ok "$s: $st";;
        running*) warn_ "$s: $st";;
        "") bad "$s: not created (make up)";;
        *) bad "$s: $st";;
      esac
    done
  else bad "docker compose plugin missing"; fi
else
  bad "docker not installed"
fi

hdr "claude-max-proxy (host)"
proxy_dir="$(getenv CLAUDE_MAX_PROXY_DIR ./vendor/claude-max-api-proxy)"
if have node; then
  major="$(node -v | sed 's/^v//; s/\..*//')"
  [[ "$major" -ge 24 ]] && ok "node $(node -v)" || bad "node $(node -v); the proxy needs 24+ (node:sqlite)"
else bad "node not installed (make claude-proxy-install prints how)"; fi
have claude && ok "claude CLI $(claude --version 2>/dev/null | head -n1)" || bad "claude CLI missing (make claude-proxy-install)"
[[ -f "$proxy_dir/dist/server/standalone.js" ]] && ok "proxy built at $proxy_dir (upstream $(env_file_get commit "$proxy_dir/UPSTREAM" 2>/dev/null | cut -c1-7))" || bad "proxy not built (make claude-proxy-install)"
[[ -f data/claude-max-proxy/proxy.env ]] && ok "proxy.env rendered" || bad "data/claude-max-proxy/proxy.env missing (make claude-proxy-install)"
[[ -n "$(getenv CLAUDE_CODE_OAUTH_TOKEN)" ]] && ok "CLAUDE_CODE_OAUTH_TOKEN set" || warn_ "CLAUDE_CODE_OAUTH_TOKEN empty (make auth-claude-proxy)"
if have systemctl && systemctl --user show-environment >/dev/null 2>&1; then
  st="$(systemctl --user is-active claude-max-proxy.service 2>/dev/null || true)"
  if [[ "$st" == "active" ]]; then
    lim="$(systemctl --user show claude-max-proxy.service -p CPUQuotaPerSecUSec -p MemoryMax -p TasksMax 2>/dev/null | tr '\n' ' ')"
    ok "service active (${lim% })"
    systemctl --user is-enabled claude-max-proxy.service >/dev/null 2>&1 || warn_ "service not enabled at login (make claude-proxy-install)"
    loginctl show-user "$USER" -p Linger 2>/dev/null | grep -q 'Linger=yes' || warn_ "no linger: proxy and Hermes stop at logout (sudo loginctl enable-linger $USER)"
  else bad "service $st (make claude-proxy-install; logs: make claude-proxy-logs)"; fi
elif pgrep -f 'dist/server/standalone.js' >/dev/null 2>&1; then ok "proxy process running (no systemd user session)"
else bad "proxy not running and no systemd user session (see make claude-proxy-install output)"; fi

hdr "Endpoints"
cp_port="$(getenv CLIPROXY_PORT 8317)"; cm_port="$(getenv CLAUDE_MAX_PROXY_PORT 3456)"; h_port="$(getenv HONCHO_PORT 8000)"
if curl -fsS -m 5 http://127.0.0.1:"$h_port"/health >/dev/null 2>&1; then ok "Honcho API http://127.0.0.1:$h_port/health"; else bad "Honcho API not answering on :$h_port"; fi
if out="$(curl -fsS -m 10 -H "Authorization: Bearer $(getenv CLIPROXY_API_KEY)" http://127.0.0.1:"$cp_port"/v1/models 2>/dev/null)"; then
  n="$(grep -o '"id"' <<<"$out" | wc -l | tr -d ' ')"
  if [[ "$n" -gt 0 ]]; then ok "CLIProxyAPI :$cp_port exposes $n models"; else warn_ "CLIProxyAPI up but no models (make auth-codex)"; fi
else bad "CLIProxyAPI not answering on :$cp_port"; fi
if out="$(curl -fsS -m 10 -H "Authorization: Bearer $(getenv CLAUDE_MAX_PROXY_API_KEY)" http://127.0.0.1:"$cm_port"/v1/models 2>/dev/null)"; then
  n="$(grep -o '"id"' <<<"$out" | wc -l | tr -d ' ')"
  if [[ "$n" -gt 0 ]]; then ok "claude-max-proxy :$cm_port exposes $n models"; else warn_ "claude-max-proxy up but no models (make auth-claude-proxy)"; fi
elif [[ -z "$(getenv CLAUDE_CODE_OAUTH_TOKEN)" ]]; then warn_ "claude-max-proxy idle on :$cm_port, waiting for credentials (make auth-claude-proxy)"
else bad "claude-max-proxy not answering on :$cm_port (make claude-proxy-logs)"; fi
if have docker && docker exec ollama ollama list 2>/dev/null | grep -q "$(getenv HONCHO_EMBED_MODEL nomic-embed-text)"; then
  ok "Ollama has $(getenv HONCHO_EMBED_MODEL nomic-embed-text)"
else warn_ "Ollama embedding model not listed yet (first start pulls it; check: make logs S=ollama)"; fi

hdr "Hermes"
HERMES_HOME="$(getenv HERMES_HOME "$HOME/.hermes")"
if have hermes; then
  ok "hermes installed ($(hermes --version 2>/dev/null | head -n1 || echo version unknown))"
  [[ -f "$HERMES_HOME/config.yaml" ]] && ok "config.yaml" || bad "config.yaml missing (make hermes-install)"
  [[ -f "$HERMES_HOME/honcho.json" ]] && ok "honcho.json" || bad "honcho.json missing (make hermes-install)"
  grep -q "127.0.0.1:$cp_port" "$HERMES_HOME/config.yaml" 2>/dev/null && ok "model routed to CLIProxyAPI" || warn_ "config.yaml does not point at CLIProxyAPI"
  grep -q "127.0.0.1:$cm_port" "$HERMES_HOME/config.yaml" 2>/dev/null && ok "delegation routed to claude-max-proxy" || warn_ "delegation not pointed at claude-max-proxy"
  if have systemctl && systemctl --user is-active hermes-gateway >/dev/null 2>&1; then ok "gateway service active"
  elif pgrep -f 'hermes.*gateway' >/dev/null 2>&1; then ok "gateway process running"
  else warn_ "gateway not running (hermes gateway start)"; fi
  if ! doctor_mktemp hout hermes-doctor.out; then bad "hermes doctor not run: cannot create a private temp file in ${TMPDIR:-/tmp}"
  elif hermes doctor >"$hout" 2>&1; then ok "hermes doctor clean"; doctor_rm "$hout"
  else warn_ "hermes doctor reported issues: see $hout"; doctor_forget "$hout"; fi
else
  bad "hermes not installed (make hermes-install)"
fi

hdr "Owner messages"
looked="$(sed -n 's/.*"look": \([0-9]*\).*/\1/p' "$HOME/.config/agent-ops-kit/watch/state.json" 2>/dev/null)"
printf -v now '%(%s)T' -1
if [[ "${looked:-0}" == 0 ]]; then warn_ "kit watch not set up: nobody tells you in Orca when something stops (docs/owner-messages.md)"
elif (( now - looked > 1200 )); then warn_ "kit watch last looked at $(printf '%(%F %H:%M)T' "$looked"), is Orca running? (make kit-watch)"
else ok "kit watch looked at $(printf '%(%H:%M)T' "$looked")"; fi

summary="$ERR failure(s), $WARN warning(s)"; sgr=32
[[ "$WARN" -gt 0 ]] && sgr=33
[[ "$ERR" -gt 0 ]] && sgr='1;31'
printf '\n'; ui_paint 1 "$sgr" "$summary"; printf '\n'
[[ "$ERR" -eq 0 ]]
