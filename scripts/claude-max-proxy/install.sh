#!/usr/bin/env bash
# install.sh — run claude-max-proxy on this host as a systemd user service.
#
#   1. Node.js 24+ and the Claude Code CLI (installed to ~/.local/bin if missing)
#   2. sources: the vendored tree at vendor/claude-max-api-proxy (committed to this
#      repo; refreshed from upstream only by `make claude-proxy-update`), npm ci, npm run build
#   3. data/claude-max-proxy/proxy.env rendered from .env
#   4. ~/.config/systemd/user/claude-max-proxy.service rendered from the template,
#      enabled, (re)started, then /health is polled; the same for
#      claude-hermes-bridge.service (Claude as a model for Hermes)
#   5. fleet.env and claude-hermes-bridge-fleet.service: the same bridge again for
#      fleet workers, with its own port, turn limit and key. Written here, and only
#      started by --fleet-bridge
#
# Idempotent: `make claude-proxy-install` again after editing .env. Newer proxy
# sources: `make claude-proxy-update` (or `make update`, which also pulls the
# Docker images); it falls back to the vendored copy when upstream is gone.
#
# Usage: install.sh [--deps-only | --render-only | --fleet-bridge]
#   --deps-only     step 1 only (used by make auth-claude-proxy before login)
#   --render-only   steps 3-5 without systemd (CI / dry run). It also makes the empty folder
#                   ~/.local/share/agent-ops-kit/no-github-sign-in, and stops if a file is in it
#   --fleet-bridge  step 5 only, then start that one service (make fleet-bridge-install)
# KIT_CHECKOUT=/full/path lets a read-only copy of the kit do this for the checkout with .env and data/.
# The services then run the copy's code (docs/proxies.md).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
# shellcheck source=../lib.sh
. "$ROOT/scripts/lib.sh"

MODE="${1:-}"
# From a read-only copy of the kit, KIT_CHECKOUT names the checkout that has .env, data/ and the built proxy.
CHECKOUT="${KIT_CHECKOUT:-$ROOT}"
[[ "$CHECKOUT" == /* ]] || die "KIT_CHECKOUT must be a full path"
[[ -f "$CHECKOUT/.env" ]] || die "$CHECKOUT/.env not found. Run: make init"
# The secrets go into its data/, so another folder with some .env will not do. checkout() in fleet_coder.py asks for the same.
[[ -f "$CHECKOUT/scripts/claude-max-proxy/install.sh" ]] \
  && grep -qE '^[[:space:]]*(export[[:space:]]+)?CLAUDE_MAX_PROXY_API_KEY=' "$CHECKOUT/.env" \
  || die "$CHECKOUT is not your kit checkout: it needs the kit's scripts and a .env with CLAUDE_MAX_PROXY_API_KEY (make init)"
getenv() { env_file_get "$1" "$CHECKOUT/.env" 2>/dev/null || printf '%s' "${2:-}"; }

export PATH="$HOME/.local/bin:$PATH"
PROXY_DIR="$(getenv CLAUDE_MAX_PROXY_DIR ./vendor/claude-max-api-proxy)"
case "$PROXY_DIR" in /*) ;; *) PROXY_DIR="$CHECKOUT/${PROXY_DIR#./}" ;; esac
DATA_DIR="$CHECKOUT/data/claude-max-proxy"
ENV_FILE="$DATA_DIR/proxy.env"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
UNIT="$UNIT_DIR/claude-max-proxy.service"
BRIDGE_UNIT="$UNIT_DIR/claude-hermes-bridge.service"
FLEET_ENV_FILE="$DATA_DIR/fleet.env"
FLEET_UNIT="$UNIT_DIR/claude-hermes-bridge-fleet.service"
FLEET_SOCKET="$HOME/.local/share/agent-ops-kit/fleet-bridge/bridge.sock"
PORT="$(getenv CLAUDE_MAX_PROXY_PORT 3456)"

# ------------------------------------------------------------- 1. deps ---
ensure_deps() {
  if [[ "$MODE" == "--render-only" ]]; then return 0; fi
  if have node; then
    major="$(node -v | sed 's/^v//; s/\..*//')"
    # Node 24+: the proxy's store uses node:sqlite (DatabaseSync), which is
    # available without the --experimental-sqlite flag from Node 24 on. It is
    # still flagged experimental and emits an ExperimentalWarning at runtime.
    [[ "$major" -ge 24 ]] || die "node $(node -v) found; the proxy needs Node.js 24+ (node:sqlite). Install: https://nodejs.org/en/download (NodeSource or fnm), then re-run"
    log "node $(node -v)"
  else
    die "node not found; the proxy needs Node.js 24+ (node:sqlite). Ubuntu/Debian: curl -fsSL https://deb.nodesource.com/setup_24.x | sudo -E bash - && sudo apt-get install -y nodejs"
  fi
  have npm || die "npm not found (comes with Node.js)"
  if ! have claude; then
    log "installing the Claude Code CLI to ~/.local/bin"
    curl -fsSL https://claude.ai/install.sh | bash
    export PATH="$HOME/.local/bin:$PATH"
    have claude || die "claude still not on PATH after install; open a new shell and re-run"
  fi
  log "claude $(claude --version 2>/dev/null | head -n1 || echo present)"
}

# ---------------------------------------------------------- 2. sources ---
build_sources() {
  # Report only (current / newer upstream / unreachable); never modifies the tree.
  CLAUDE_MAX_PROXY_REPO="$(getenv CLAUDE_MAX_PROXY_REPO)" \
  CLAUDE_MAX_PROXY_REF="$(getenv CLAUDE_MAX_PROXY_REF)" \
    bash scripts/claude-max-proxy/sync-upstream.sh --check "$PROXY_DIR"
  [[ -f "$PROXY_DIR/package.json" ]] || die "proxy sources missing at $PROXY_DIR"
  local rev stamp
  rev="$(env_file_get commit "$PROXY_DIR/UPSTREAM" 2>/dev/null | cut -c1-7 || echo local)"
  # Rebuild when any source file changed, whatever changed it.
  stamp="$(cd "$PROXY_DIR" && find src package.json package-lock.json tsconfig.json -type f -print0 | sort -z | xargs -0 sha256sum | sha256sum | cut -c1-16)"
  if [[ -f "$PROXY_DIR/dist/server/standalone.js" && "$(cat "$PROXY_DIR/.agent-ops-kit-built" 2>/dev/null)" == "$stamp" ]]; then
    log "proxy already built (upstream $rev)"
  else
    log "building the proxy (npm ci && npm run build, upstream $rev)"
    (cd "$PROXY_DIR" && npm ci --no-audit --no-fund --loglevel=error && npm run build --silent)
    printf '%s\n' "$stamp" > "$PROXY_DIR/.agent-ops-kit-built"
    log "built (upstream $rev)"
  fi
}

# ------------------------------------------------------- 3. proxy.env ---
render_env() {
  mkdir -p "$DATA_DIR/claude" "$DATA_DIR/data"
  local tmp; tmp="$(mktemp)"
  cat > "$tmp" <<ENV
# Rendered from .env by scripts/claude-max-proxy/install.sh. Do not edit.
# Per-service bind (defaults loopback). A non-loopback HOST requires
# CLAUDE_MAX_PROXY_API_KEY below or the proxy refuses to start.
HOST=$(getenv CLAUDE_MAX_PROXY_BIND 127.0.0.1)
CLAUDE_MAX_PROXY_PORT=$PORT
# Second service: Claude as a model for Hermes (hermes_bridge.py), loopback only.
CLAUDE_HERMES_BRIDGE_PORT=$(getenv CLAUDE_HERMES_BRIDGE_PORT 3457)
# The only claude version that the bridge starts (make claude-bridge-check, docs/proxies.md).
CLAUDE_BIN=$(getenv CLAUDE_BIN)
CLAUDE_BIN_VERSION=$(getenv CLAUDE_BIN_VERSION)
# Bearer secret required on /v1/* and admin/ops mutations (generated by make init).
CLAUDE_MAX_PROXY_API_KEY=$(getenv CLAUDE_MAX_PROXY_API_KEY)
# Claude CLI state private to the proxy, never shared with your own \`claude\`.
CLAUDE_CONFIG_DIR=$DATA_DIR/claude
DB_PATH=$DATA_DIR/data/conversations.db
SESSION_FILE=$DATA_DIR/data/sessions.json
CLAUDE_CODE_OAUTH_TOKEN=$(getenv CLAUDE_CODE_OAUTH_TOKEN)
DEFAULT_THINKING_BUDGET=$(getenv DEFAULT_THINKING_BUDGET)
CLAUDE_PROXY_ENABLE_ADMIN_API=true
CLAUDE_PROXY_SAME_CONVERSATION_POLICY=queue
CLAUDE_PROXY_MAX_CONCURRENT_REQUESTS=$(getenv CLAUDE_PROXY_MAX_CONCURRENT_REQUESTS 3)
CLAUDE_PROXY_MAX_UPTIME_HOURS=$(getenv CLAUDE_PROXY_MAX_UPTIME_HOURS 12)
ENV
  install -m 600 "$tmp" "$ENV_FILE"; rm -f "$tmp"
  log "wrote $ENV_FILE"
}

# ------------------------------------------------------------ 4. unit ---
unit_settings() {
  local cpus mem tasks
  cpus="$(getenv CLAUDE_MAX_PROXY_CPUS 4)"
  mem="$(getenv CLAUDE_MAX_PROXY_MEM_LIMIT 12G | tr '[:lower:]' '[:upper:]')"
  tasks="$(getenv CLAUDE_MAX_PROXY_TASKS_MAX 4096)"
  # systemd: 1 CPU = 100%. Accepts 8, 2.0, 0.5.
  export CPU_QUOTA; CPU_QUOTA="$(awk -v c="$cpus" 'BEGIN { printf "%d%%", c * 100 }')"
  export MEMORY_MAX="$mem" TASKS_MAX="$tasks"
  export REPOS_DIR; REPOS_DIR="$(getenv REPOS_DIR /opt/repos)"
  export ENV_FILE RUN_SH="$ROOT/scripts/claude-max-proxy/run.sh" PROXY_DIR
  # Prepend ~/.local/bin (claude, hermes); % is a systemd specifier, escape it.
  export SERVICE_PATH; SERVICE_PATH="${PATH//%/%%}"
  case ":$PATH:" in *":$HOME/.local/bin:"*) ;; *) SERVICE_PATH="$HOME/.local/bin:$SERVICE_PATH" ;; esac
  mkdir -p "$UNIT_DIR" "$REPOS_DIR" 2>/dev/null || true
  [[ -d "$REPOS_DIR" ]] || die "REPOS_DIR=$REPOS_DIR does not exist and could not be created"
  export BRIDGE_PY="$ROOT/scripts/claude-max-proxy/hermes_bridge.py"
  python3 -IB "$ROOT/scripts/git_sign_in.py"  # the empty folder that both bridges give to gh
}

render_unit() {
  unit_settings
  render_template scripts/claude-max-proxy/claude-max-proxy.service.tmpl "$UNIT"
  render_template scripts/claude-max-proxy/claude-hermes-bridge.service.tmpl "$BRIDGE_UNIT"
  log "wrote $BRIDGE_UNIT"
  log "wrote $UNIT (CPUQuota=$CPU_QUOTA MemoryMax=$MEMORY_MAX TasksMax=$TASKS_MAX, cwd $REPOS_DIR)"
}

# ---------------------------------------------------- 5. fleet bridge ---
# Workers get a key of their own: the main key also opens claude-max-proxy, which has a full shell.
render_fleet() {
  local main key tmp
  main="$(getenv CLAUDE_MAX_PROXY_API_KEY)"
  if [[ -z "$main" ]]; then
    [[ "$MODE" != "--fleet-bridge" ]] || die "CLAUDE_MAX_PROXY_API_KEY is empty. Run: make init"
    warn "CLAUDE_MAX_PROXY_API_KEY is empty: skipped the fleet bridge"; return 0
  fi
  if [[ -z "$(getenv CLAUDE_BIN)" || -z "$(getenv CLAUDE_BIN_VERSION)" ]]; then
    local missing="CLAUDE_BIN and CLAUDE_BIN_VERSION must name one tested claude for the workers' bridge. See docs/proxies.md"
    [[ "$MODE" != "--fleet-bridge" ]] || die "$missing"
    warn "$missing"
  fi
  key="$(printf 'claude-hermes-bridge-fleet:%s' "$main" | sha256sum | cut -d' ' -f1)"  # fleet_key() in scripts/fleet_session.py
  mkdir -p "$DATA_DIR/claude"
  tmp="$(mktemp)"
  cat > "$tmp" <<ENV
# Rendered from .env by scripts/claude-max-proxy/install.sh. Do not edit.
CLAUDE_HERMES_BRIDGE_PORT=$(getenv CLAUDE_FLEET_BRIDGE_PORT 3458)
CLAUDE_HERMES_BRIDGE_MAX_TURNS=$(getenv CLAUDE_FLEET_BRIDGE_MAX_TURNS 24)
# The workers' sandbox has no network. It shows this folder: BRIDGE in scripts/fleet_session.py.
CLAUDE_HERMES_BRIDGE_SOCKET=$FLEET_SOCKET
# The only claude version that the bridge starts (make claude-bridge-check, docs/proxies.md).
CLAUDE_BIN=$(getenv CLAUDE_BIN)
CLAUDE_BIN_VERSION=$(getenv CLAUDE_BIN_VERSION)
# Made from the main key and good for this service only.
CLAUDE_MAX_PROXY_API_KEY=$key
CLAUDE_CONFIG_DIR=$DATA_DIR/claude
CLAUDE_CODE_OAUTH_TOKEN=$(getenv CLAUDE_CODE_OAUTH_TOKEN)
ENV
  install -m 600 "$tmp" "$FLEET_ENV_FILE"; rm -f "$tmp"
  ENV_FILE="$FLEET_ENV_FILE" render_template scripts/claude-max-proxy/claude-hermes-bridge.service.tmpl "$FLEET_UNIT"
  log "wrote $FLEET_UNIT (start it with: make fleet-bridge-install)"
}

start_fleet() {
  have curl || die "curl not found. It asks the new bridge whether it works, so nothing was started"
  systemctl --user daemon-reload
  systemctl --user enable claude-hermes-bridge-fleet.service
  systemctl --user restart claude-hermes-bridge-fleet.service
  local logs="Logs: journalctl --user -u claude-hermes-bridge-fleet.service"
  for _ in $(seq 90); do  # it asks claude for its version first, and waits up to 60 seconds for that
    # The socket that the workers use. Another program could answer on the port.
    if curl -fsS -m 3 --noproxy '*' --unix-socket "$FLEET_SOCKET" http://bridge/health >/dev/null 2>&1; then
      log "fleet bridge started. $logs"; return 0
    fi
    sleep 1
  done
  die "the fleet bridge does not answer. $logs
Its unit is still enabled and may still run. To stop it: systemctl --user disable --now claude-hermes-bridge-fleet.service"
}

start_unit() {
  if ! have systemctl || ! systemctl --user show-environment >/dev/null 2>&1; then
    warn "no systemd user session; start the proxy by hand:"
    warn "  set -a; . $ENV_FILE; set +a; cd $(getenv REPOS_DIR /opt/repos) && bash $ROOT/scripts/claude-max-proxy/run.sh $PROXY_DIR"
    return 0
  fi
  systemctl --user daemon-reload
  systemctl --user enable --now claude-max-proxy.service >/dev/null 2>&1 || systemctl --user enable claude-max-proxy.service
  systemctl --user restart claude-max-proxy.service
  systemctl --user enable claude-hermes-bridge.service >/dev/null 2>&1
  systemctl --user restart claude-hermes-bridge.service
  if have loginctl; then
    loginctl show-user "$USER" -p Linger 2>/dev/null | grep -q 'Linger=yes' || \
      warn "run once so the proxy starts at boot without a login:  sudo loginctl enable-linger $USER"
  fi
  if [[ -z "$(getenv CLAUDE_CODE_OAUTH_TOKEN)" ]]; then
    warn "no CLAUDE_CODE_OAUTH_TOKEN yet: the service is up but idle. Next: make auth-claude-proxy"
    return 0
  fi
  # Same prefix as log() (lib.sh rule on stdout), then the partial line the dots extend.
  ui_paint 1 36 '[agent-ops-kit]'; printf ' waiting for http://127.0.0.1:%s/health ' "$PORT"
  for _ in $(seq 1 40); do
    if curl -fsS -m 3 "http://127.0.0.1:${PORT}/health" >/dev/null 2>&1; then
      echo; log "claude-max-proxy is up. Models: make models   Logs: make claude-proxy-logs"
      return 0
    fi
    printf '.'; sleep 3
  done
  echo
  warn "not healthy yet (first start probes every model, ~1 min). Check: make claude-proxy-logs"
}

case "$MODE" in
  --deps-only)   ensure_deps ;;
  --render-only) render_env; render_unit; render_fleet ;;
  --fleet-bridge) unit_settings; render_fleet; start_fleet ;;
  "")            ensure_deps; build_sources; render_env; render_unit; render_fleet; start_unit ;;
  *)             die "usage: install.sh [--deps-only | --render-only | --fleet-bridge]" ;;
esac
