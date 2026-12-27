#!/bin/bash
# The part of docs/resource-limits.md that needs root. Restarts no service.
# Usage: sudo bash scripts/resource-limits-root.sh apply|status|remove
#   apply   write out changed files after 128 MB instead of about 20 GB, and give remote access and Docker more CPU weight
#   remove  delete these files and bring back the values from before
# Tests set PREFIX: files then go below that folder, and commands are only written to PREFIX/commands.log.
set -euo pipefail
umask 022
export PATH=/usr/sbin:/usr/bin:/sbin:/bin

PREFIX=${PREFIX:-}
settings=$PREFIX/etc/sysctl.d/90-agent-ops-dirty.conf
saved=$PREFIX/var/lib/agent-ops-kit/dirty-before.conf
vm=$PREFIX/proc/sys/vm
background=33554432
most=134217728
weight=500
services=(tailscaled.service ssh.service docker.service containerd.service)
dropin=50-agent-ops-cpu.conf

run() {
  if [[ -n $PREFIX ]]; then echo "$*" >> "$PREFIX/commands.log"; else "$@"; fi
}

root() {
  [[ -n $PREFIX || $EUID == 0 ]] || { echo "Run it with sudo" >&2; exit 1; }
}

live_weight() { # SERVICE WEIGHT: daemon-reload normally does it already
  local file=$PREFIX/sys/fs/cgroup/system.slice/$1/cpu.weight
  if [[ -r $file && $(<"$file") != "$2" ]]; then run systemctl set-property --runtime "$1" "CPUWeight=$2"; fi
}

apply() {
  local name service
  if [[ ! -e $saved ]]; then # a second apply must not save its own values
    mkdir -p "$(dirname "$saved")"
    if [[ -e $settings ]]; then # set by hand before, so the values in use are not the earlier ones: Linux defaults
      printf 'vm.dirty_background_ratio=10\nvm.dirty_ratio=20\n'
    else
      for name in dirty_background_bytes dirty_background_ratio dirty_bytes dirty_ratio; do
        echo "vm.$name=$(<"$vm/$name")"
      done
    fi > "$saved.new"
    mv "$saved.new" "$saved"
  fi
  mkdir -p "$(dirname "$settings")"
  printf 'vm.dirty_background_bytes=%s\nvm.dirty_bytes=%s\n' "$background" "$most" > "$settings"
  run sysctl -q -p "$settings"
  for service in "${services[@]}"; do
    mkdir -p "$PREFIX/etc/systemd/system/$service.d"
    printf '[Service]\nCPUWeight=%s\n' "$weight" > "$PREFIX/etc/systemd/system/$service.d/$dropin"
  done
  run systemctl daemon-reload
  for service in "${services[@]}"; do live_weight "$service" "$weight"; done
}

status() {
  local name service file
  [[ -e $settings ]] && echo "installed: $settings" || echo "not installed: $settings"
  for name in dirty_background_bytes dirty_background_ratio dirty_bytes dirty_ratio; do
    echo "vm.$name=$(<"$vm/$name")"
  done
  for service in "${services[@]}"; do
    file=$PREFIX/sys/fs/cgroup/system.slice/$service/cpu.weight
    if [[ -r $file ]]; then echo "$service CPUWeight=$(<"$file")"; else echo "$service has no CPU weight now"; fi
  done
}

remove() {
  local name value service folder
  rm -f "$settings"
  if [[ -e $saved ]]; then
    # Bytes and ratio exclude each other: writing one sets the other to 0. So only the one that was in use is written.
    while IFS='=' read -r name value; do
      if [[ $name =~ ^vm\.dirty_(background_)?(bytes|ratio)$ && $value =~ ^[1-9][0-9]*$ ]]; then
        run sysctl -q -w "$name=$value"
      fi
    done < "$saved"
    rm -f "$saved"
    rmdir --ignore-fail-on-non-empty "$(dirname "$saved")"
  else
    echo "No earlier vm.dirty values are saved, so they stay until the next restart of the computer"
  fi
  for service in "${services[@]}"; do
    folder=$PREFIX/etc/systemd/system/$service.d
    rm -f "$folder/$dropin" "$PREFIX/run/systemd/system.control/$service.d/50-CPUWeight.conf"
    if [[ -d $folder ]]; then rmdir --ignore-fail-on-non-empty "$folder"; fi
  done
  run systemctl daemon-reload
}

case "${1:-}" in
  apply) root; apply; status ;;
  status) status ;;
  remove) root; remove; status ;;
  *) echo "Usage: sudo bash $0 apply|status|remove" >&2; exit 2 ;;
esac
