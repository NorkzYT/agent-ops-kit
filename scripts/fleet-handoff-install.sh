#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
[[ ${PROJECT:-} =~ ^[a-z0-9][a-z0-9-]*$ && $PWD =~ ^/[a-zA-Z0-9._/-]+$ ]] || exit 2
units="$HOME/.config/systemd/user"
folder="$HOME/.config/agent-ops-kit/fleet/$PROJECT"
name="agent-ops-handoff-$PROJECT"
for file in handoff.json integration.json state.json config.json check-patch staging-runner publish.py review-patch; do
    [[ -f $folder/$file && -O $folder/$file && ! -L $folder/$file ]] || { echo "Check $file" >&2; exit 1; }
done
mkdir -p "$units"
for ext in service timer; do
    if [[ -f $units/$name.$ext ]]; then
        cp -p "$units/$name.$ext" "$units/$name.$ext.bak.$(date +%s%N)"
    fi
done
cat > "$units/$name.service" <<UNIT
[Unit]
Description=Review and advance supervised work for $PROJECT
[Service]
Type=oneshot
WorkingDirectory=$PWD
UMask=0077
ExecStart=/usr/bin/python3 -B scripts/fleet_handoff.py $PROJECT
TimeoutStartSec=infinity
# Merge checks come before the tests workers run for themselves.
CPUWeight=500
StandardOutput=append:%h/.config/agent-ops-kit/fleet/$PROJECT/handoff.log
StandardError=inherit
UNIT
cat > "$units/$name.timer" <<UNIT
[Unit]
Description=Check supervised handoffs for $PROJECT
[Timer]
OnActiveSec=15s
OnUnitInactiveSec=3min
AccuracySec=10s
[Install]
WantedBy=timers.target
UNIT
systemctl --user daemon-reload
systemctl --user enable --now "$name.timer"
