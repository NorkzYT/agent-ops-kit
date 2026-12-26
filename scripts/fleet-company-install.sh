#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
[[ ${PROJECT:-} =~ ^[a-z0-9][a-z0-9-]*$ && $PWD =~ ^/[a-zA-Z0-9._/-]+$ ]] || exit 2
units="$HOME/.config/systemd/user"
name="agent-ops-company-$PROJECT"
[[ -f $HOME/.config/agent-ops-kit/fleet/$PROJECT/managers/company.json ]] || { echo "Run make company first" >&2; exit 1; }
hermes=$(command -v hermes) || { echo "Install Hermes first" >&2; exit 1; }
mkdir -p "$units"
cat > "$units/$name.service" <<UNIT
[Unit]
Description=Answer decisions between company roles for $PROJECT
[Service]
Type=oneshot
WorkingDirectory=$PWD
UMask=0077
Environment=PATH=$(dirname "$hermes"):/usr/local/bin:/usr/bin:/bin
ExecStart=/usr/bin/python3 -B scripts/fleet_company.py $PROJECT
TimeoutStartSec=1h
StandardOutput=append:%h/.config/agent-ops-kit/fleet/$PROJECT/company.log
StandardError=inherit
UNIT
cat > "$units/$name.timer" <<UNIT
[Unit]
Description=Check for company decisions for $PROJECT
[Timer]
OnActiveSec=20s
OnUnitInactiveSec=3min
AccuracySec=10s
[Install]
WantedBy=timers.target
UNIT
systemctl --user daemon-reload
systemctl --user enable --now "$name.timer"
