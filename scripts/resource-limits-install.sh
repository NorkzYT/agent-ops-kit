#!/bin/bash
# Let the desktop server and the gateway go first when agent commands want every CPU: docs/resource-limits.md
# Usage: resource-limits-install.sh [--render-only DIR | --remove]
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."

fail() { echo "resource-limits: $1" >&2; exit 2; }
whole() { # NAME LOW HIGH
  [[ ${!1} =~ ^[1-9][0-9]{0,4}$ ]] && ((${!1} >= $2 && ${!1} <= $3)) || fail "$1 must be a whole number from $2 to $3"
}

AGENTS_CPU_WEIGHT=${AGENTS_CPU_WEIGHT:-30}      # all agent commands together; everything else in app.slice has 100
SANDBOX_CPU_WEIGHT=${SANDBOX_CPU_WEIGHT:-20}    # all test machines together, against 100 for each agent command
SANDBOX_CPUS=${SANDBOX_CPUS:-12}                # the most CPUs that all test machines together may use
DESKTOP_CPU_WEIGHT=${DESKTOP_CPU_WEIGHT:-500}   # desktop server and gateway, against 100 for each other service
RESOURCE_WATCH_TRACE=${RESOURCE_WATCH_TRACE:-}  # optional trace file of the desktop server
whole AGENTS_CPU_WEIGHT 1 99
whole SANDBOX_CPU_WEIGHT 1 99
whole SANDBOX_CPUS 4 1024
whole DESKTOP_CPU_WEIGHT 101 10000
[[ $RESOURCE_WATCH_TRACE =~ ^(/[a-zA-Z0-9._/-]+)?$ ]] || fail "RESOURCE_WATCH_TRACE must be a plain absolute path"
[[ $PWD =~ ^/[a-zA-Z0-9._/-]+$ ]] || fail "the path of this checkout has unusual characters"

units="$HOME/.config/systemd/user" mode=install
case "${1:-}" in
  "") (($# == 0)) || fail "empty argument" ;;
  --remove) (($# == 1)) || fail "--remove takes no argument"; mode=remove ;;
  --render-only) [[ $# == 2 && -n $2 ]] || fail "--render-only needs a folder"; mode=render units=$2 ;;
  *) fail "unknown option $1" ;;
esac

timer=agent-ops-resource-watch.timer
dropin=50-agent-ops-cpu.conf
desktop=(orca-serve.service hermes-gateway.service)
# A folder that ends with "-" applies to every unit whose name starts like that.
commands=(hermes-fg-.scope hermes-worker-.scope)
windows=('app-orca\x2dide-.scope')

live_weight() { # UNIT WEIGHT: a running unit normally takes the new weight from daemon-reload
  local group
  group=$(systemctl --user show -P ControlGroup "$1") || return 0
  [[ -n $group && -r /sys/fs/cgroup$group/cpu.weight ]] || return 0
  [[ $(<"/sys/fs/cgroup$group/cpu.weight") == "$2" ]] || systemctl --user set-property --runtime "$1" "CPUWeight=$2"
}

if [[ $mode == remove ]]; then
  systemctl --user disable --now "$timer" || true
  rm -f "$units/agents.slice" "$units/agents-sandbox.slice" "$units/$timer" "$units/${timer%.timer}.service"
  for unit in "${commands[@]}" "${windows[@]}" "${desktop[@]}"; do
    rm -f "$units/$unit.d/$dropin"
    rmdir --ignore-fail-on-non-empty "$units/$unit.d" 2>/dev/null || true
  done
  for unit in "${desktop[@]}"; do # what live_weight may have set
    rm -f "${XDG_RUNTIME_DIR:-/run/user/$UID}/systemd/user.control/$unit.d/50-CPUWeight.conf"
  done
  systemctl --user revert agents-sandbox.slice || true # the lower quota that the watch may have set
  systemctl --user daemon-reload
  for unit in "${desktop[@]}"; do live_weight "$unit" 100; done
  echo "Removed. Commands that run now keep their place until they end."
  exit 0
fi

put() { # FILE, text from stdin
  mkdir -p "$(dirname "$units/$1")"
  cat > "$units/$1"
}

put agents.slice <<UNIT
[Unit]
Description=Commands of agents
[Slice]
# No quota: idle CPUs stay usable, the weight counts only when CPUs are short.
CPUWeight=$AGENTS_CPU_WEIGHT
UNIT
put agents-sandbox.slice <<UNIT
[Unit]
Description=Test machines of agents
[Slice]
CPUWeight=$SANDBOX_CPU_WEIGHT
CPUQuota=$((SANDBOX_CPUS * 100))%
UNIT
for unit in "${commands[@]}"; do
  put "$unit.d/$dropin" <<UNIT
[Scope]
Slice=agents.slice
UNIT
done
for unit in "${desktop[@]}" "${windows[@]}"; do
  section=Service
  [[ $unit == *.scope ]] && section=Scope
  put "$unit.d/$dropin" <<UNIT
[$section]
CPUWeight=$DESKTOP_CPU_WEIGHT
UNIT
done
put "${timer%.timer}.service" <<UNIT
[Unit]
Description=Note how busy the computer is, and tell the owner when it stays overloaded
[Service]
Type=oneshot
WorkingDirectory=$PWD
UMask=0077
Environment=PATH=/usr/local/bin:/usr/bin:/bin SANDBOX_CPUS=$SANDBOX_CPUS RESOURCE_WATCH_TRACE=$RESOURCE_WATCH_TRACE
ExecStart=/bin/bash -o pipefail -c '/usr/bin/python3 -B scripts/resource_watch.py | /usr/bin/python3 -B scripts/kit_watch.py tell'
TimeoutStartSec=50
# Without this the journal gets two lines a minute.
LogLevelMax=notice
UNIT
put "$timer" <<UNIT
[Unit]
Description=Note every minute how busy the computer is
[Timer]
OnCalendar=minutely
AccuracySec=15s
[Install]
WantedBy=timers.target
UNIT
[[ $mode == install ]] || exit 0

mkdir -p "$HOME/.config/agent-ops-kit"
systemctl --user daemon-reload
for unit in "${desktop[@]}"; do live_weight "$unit" "$DESKTOP_CPU_WEIGHT"; done
# An earlier run of the watch may have lowered the quota until the next restart. Start from the new value.
systemctl --user set-property --runtime agents-sandbox.slice "CPUQuota=$((SANDBOX_CPUS * 100))%"
systemctl --user enable --now "$timer"
echo "New agent commands now run in agents.slice. Numbers: ~/.config/agent-ops-kit/resource-watch.log"
echo "The limit for disk writes needs root: sudo bash scripts/resource-limits-root.sh apply"
