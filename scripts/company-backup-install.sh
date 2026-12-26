#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
[[ $PWD =~ ^/[a-zA-Z0-9._/-]+$ ]] || exit 2
units="$HOME/.config/systemd/user"
grep -qs '"backup"' "$HOME/.config/agent-ops-kit/work-push.json" || { echo "Add \"backup\" to work-push.json first. See docs/company-backup.md" >&2; exit 1; }
gh=$(command -v gh) || { echo "Install the GitHub CLI first" >&2; exit 1; }
mkdir -p "$units"
cat > "$units/agent-ops-company-backup.service" <<UNIT
[Unit]
Description=Back up company notes and the Paperclip board to a private repository
[Service]
Type=oneshot
WorkingDirectory=$PWD
UMask=0077
Nice=15
IOSchedulingClass=idle
Environment=PATH=$(dirname "$gh"):/usr/local/bin:/usr/bin:/bin
ExecStart=/usr/bin/python3 -B scripts/company_backup.py --apply
TimeoutStartSec=1h
StandardOutput=append:%h/.config/agent-ops-kit/company-backup.log
StandardError=inherit
UNIT
cat > "$units/agent-ops-company-backup.timer" <<UNIT
[Unit]
Description=Back up company notes and the Paperclip board every day
[Timer]
OnCalendar=*-*-* 04:30
Persistent=true
AccuracySec=5min
[Install]
WantedBy=timers.target
UNIT
systemctl --user daemon-reload
systemctl --user enable --now agent-ops-company-backup.timer
