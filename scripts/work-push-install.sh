#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
[[ $PWD =~ ^/[a-zA-Z0-9._/-]+$ ]] || exit 2
units="$HOME/.config/systemd/user"
[[ -f $HOME/.config/agent-ops-kit/work-push.json ]] || { echo "Write work-push.json first. See docs/work-push.md" >&2; exit 1; }
gh=$(command -v gh) || { echo "Install the GitHub CLI first" >&2; exit 1; }
mkdir -p "$units"
cat > "$units/agent-ops-work-push.service" <<UNIT
[Unit]
Description=Push finished local work to its own branches on GitHub
[Service]
Type=oneshot
WorkingDirectory=$PWD
UMask=0077
Nice=15
IOSchedulingClass=idle
Environment=PATH=$(dirname "$gh"):/usr/local/bin:/usr/bin:/bin
ExecStart=/usr/bin/python3 -B scripts/work_push.py --apply
TimeoutStartSec=30min
StandardOutput=append:%h/.config/agent-ops-kit/work-push.log
StandardError=inherit
UNIT
cat > "$units/agent-ops-work-push.timer" <<UNIT
[Unit]
Description=Push finished local work every hour
[Timer]
OnActiveSec=2min
OnUnitInactiveSec=1h
AccuracySec=1min
[Install]
WantedBy=timers.target
UNIT
systemctl --user daemon-reload
systemctl --user enable --now agent-ops-work-push.timer
