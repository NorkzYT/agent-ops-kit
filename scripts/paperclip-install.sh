#!/usr/bin/env bash
set -euo pipefail
umask 077
root="$HOME/.local/share/agent-ops-kit/paperclip"
units="$HOME/.config/systemd/user"
unit=agent-ops-paperclip.service
version=2026.1221.0
node_dir=$(dirname "$(readlink -f "$(command -v node)")")
node -e 'const [major, minor] = process.versions.node.split(".").map(Number); if (major !== 24 || minor < 15) throw Error("Use Node 24.15 or newer in the 24.x series")'
mkdir -p "$root" "$units"
if [[ ! -x "$root/node_modules/.bin/paperclipai" ]]; then
  npm install --prefix "$root" --no-audit --no-fund --save-exact "paperclipai@$version"
fi
[[ $(node -p 'require(process.argv[1]).version' "$root/node_modules/paperclipai/package.json") == "$version" ]]
if ! systemctl --user is-active --quiet "$unit"; then
  python3 -c 'import socket; socket.socket().bind(("127.0.0.1",3141))'
fi
cat > "$root/start" <<'LAUNCH'
#!/usr/bin/env bash
set -euo pipefail
if [[ -f "$PAPERCLIP_HOME/instances/default/config.json" ]]; then
  exec node node_modules/paperclipai/dist/index.js run
fi
exec node node_modules/paperclipai/dist/index.js onboard --yes --no-install-service
LAUNCH
chmod 700 "$root/start"
cat > "$root/$unit" <<UNIT
[Unit]
Description=Agent Ops Paperclip
After=network.target

[Service]
WorkingDirectory=%h/.local/share/agent-ops-kit/paperclip
Environment="PATH=$node_dir:%h/.local/bin:/usr/local/bin:/usr/bin:/bin"
Environment=PAPERCLIP_HOME=%h/.local/share/agent-ops-kit/paperclip/data
Environment=HOST=127.0.0.1 PORT=3141 HEARTBEAT_SCHEDULER_ENABLED=false
Environment=PAPERCLIP_TELEMETRY_DISABLED=1 PAPERCLIP_ANNOUNCEMENTS_ENABLED=false
UMask=0077
ExecStart=%h/.local/share/agent-ops-kit/paperclip/start
Restart=on-failure
RestartSec=15
TimeoutStopSec=60

[Install]
WantedBy=default.target
UNIT
install -m 600 "$root/$unit" "$units/$unit"
systemctl --user daemon-reload
systemctl --user enable --now "$unit"
curl --noproxy '*' --retry 120 --retry-delay 2 --retry-connrefused -fsS http://127.0.0.1:3141/api/health
kit=$(cd "$(dirname "$0")/.." && pwd)
skill="$HOME/.hermes/skills/agent-ops-kit/paperclip-project"
mkdir -p "$HOME/.local/bin" "$skill"
install -m 600 "$kit/hermes/skills/paperclip-project/SKILL.md" "$skill/SKILL.md"
install -m 600 "$kit/scripts/paperclip_bridge.py" "$root/bridge.py"
cat > "$HOME/.local/bin/kit-paperclip" <<WRAPPER
#!/usr/bin/env bash
export PATH="$node_dir:\$PATH"
exec python3 -IB "$root/bridge.py" "\$@"
WRAPPER
chmod 700 "$HOME/.local/bin/kit-paperclip"
