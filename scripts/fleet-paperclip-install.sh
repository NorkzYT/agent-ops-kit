#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
[[ ${PROJECT:-} =~ ^[a-z0-9][a-z0-9-]*$ && $PWD =~ ^/[a-zA-Z0-9._/-]+$ ]] || exit 2
units="$HOME/.config/systemd/user"
name="agent-ops-roadmap-$PROJECT"
mkdir -p "$units"
python3 -B scripts/fleet_paperclip.py "$PROJECT"
for ext in service timer; do
    if [[ -f $units/$name.$ext ]]; then
        cp -p "$units/$name.$ext" "$units/$name.$ext.bak.$(date +%s)"
    fi
done
cat > "$units/$name.service" <<UNIT
[Unit]
Description=Sync local fleet roadmap for $PROJECT
After=agent-ops-paperclip.service
[Service]
Type=oneshot
WorkingDirectory=$PWD
UMask=0077
ExecStart=/usr/bin/python3 -B scripts/fleet_paperclip.py $PROJECT --apply
UNIT
cat > "$units/$name.timer" <<UNIT
[Unit]
Description=Refresh roadmap for $PROJECT
[Timer]
OnActiveSec=10s
OnUnitInactiveSec=5min
AccuracySec=10s
[Install]
WantedBy=timers.target
UNIT
systemctl --user daemon-reload
systemctl --user enable --now "$name.timer"
