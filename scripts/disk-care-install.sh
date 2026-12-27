#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
[[ $PWD$HOME =~ ^/[a-zA-Z0-9._/-]+$ ]] || exit 2
units="$HOME/.config/systemd/user"
docker=$(command -v docker) || { echo "Install Docker first" >&2; exit 1; }
path=$(dirname "$docker"):/usr/local/bin:/usr/bin:/bin
job=disk-care-check
mkdir -p "$units" "$HOME/.config/agent-ops-kit"
cat > "$units/agent-ops-disk-care.service" <<UNIT
[Unit]
Description=Trim the Docker build cache and delete leftover volumes
[Service]
Type=oneshot
WorkingDirectory=$PWD
UMask=0077
Nice=15
IOSchedulingClass=idle
Environment=PATH=$path
ExecStart=/usr/bin/python3 -B scripts/disk_care.py clean --apply
TimeoutStartSec=2h
StandardOutput=append:%h/.config/agent-ops-kit/disk-care.log
StandardError=inherit
UNIT
cat > "$units/agent-ops-disk-care.timer" <<UNIT
[Unit]
Description=Trim the Docker build cache and delete leftover volumes every night
[Timer]
OnCalendar=*-*-* 03:30
Persistent=true
AccuracySec=1min
[Install]
WantedBy=timers.target
UNIT
cat > "$units/agent-ops-disk-check.service" <<UNIT
[Unit]
Description=Check the disk and leave a message for the owner when something needs a decision
[Service]
Type=oneshot
WorkingDirectory=$PWD
UMask=0077
Nice=15
IOSchedulingClass=idle
Environment=PATH=$path
ExecStart=/bin/bash -o pipefail -c '(timeout -v 1h /usr/bin/python3 -B scripts/disk_care.py check || { echo "The daily disk check failed. The reason is in ~/.config/agent-ops-kit/disk-care.log"; exit 1; }) | /usr/bin/python3 -B scripts/kit_watch.py tell'
StandardError=append:%h/.config/agent-ops-kit/disk-care.log
UNIT
cat > "$units/agent-ops-disk-check.timer" <<UNIT
[Unit]
Description=Check the disk every morning
[Timer]
OnCalendar=*-*-* 08:30
Persistent=true
AccuracySec=1min
[Install]
WantedBy=timers.target
UNIT
systemctl --user daemon-reload
systemctl --user enable --now agent-ops-disk-care.timer agent-ops-disk-check.timer
echo "Cleanup at 03:30, check at 08:30. Its messages reach you in Orca: docs/owner-messages.md"
if hermes cron list --all 2>/dev/null | grep -E "Name: +$job\$" >/dev/null; then
  echo "The old Hermes job $job can still take a message to Discord first. Remove it with:"
  echo "hermes cron remove $job && rm -f ~/.hermes/scripts/$job.sh"
fi
