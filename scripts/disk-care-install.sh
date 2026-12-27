#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
[[ $PWD$HOME =~ ^/[a-zA-Z0-9._/-]+$ ]] || exit 2
units="$HOME/.config/systemd/user"
docker=$(command -v docker) || { echo "Install Docker first" >&2; exit 1; }
path=$(dirname "$docker"):/usr/local/bin:/usr/bin:/bin
job=disk-care-check
mkdir -p "$units" "$HOME/.config/agent-ops-kit" "$HOME/.hermes/scripts"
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
# Hermes may run scripts with another home folder, so the wrapper names the real one.
cat > "$HOME/.hermes/scripts/$job.sh" <<SCRIPT
#!/bin/bash
export HOME=$HOME PATH=$path
exec nice -n 15 ionice -c 3 /usr/bin/python3 -B $PWD/scripts/disk_care.py check
SCRIPT
systemctl --user daemon-reload
systemctl --user enable --now agent-ops-disk-care.timer
if hermes cron list --all 2>/dev/null | grep -E "Name: +$job\$" >/dev/null; then
  echo "Hermes already has the job $job"
else
  echo "Now create the daily check:"
  echo "hermes cron create '30 8 * * *' --name $job --no-agent --script $job.sh --deliver discord --no-wrap-response"
fi
