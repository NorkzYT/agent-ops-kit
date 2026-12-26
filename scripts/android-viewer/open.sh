#!/usr/bin/env bash
# Launch a transient, loopback-only viewer from the paired Linux workspace.
set -euo pipefail
replace=0
if [[ "${1:-}" == --replace ]]; then
    replace=1
    shift
fi
serial="${1:?Usage: open.sh [--replace] emulator-PORT [worktree path]}"
[[ "$serial" =~ ^emulator-[0-9]+$ ]] || { echo "Expected an emulator serial" >&2; exit 2; }
workspace="$(git -C "${2:-$PWD}" rev-parse --show-toplevel)"
cli="${ORCA_CLI_COMMAND:-orca-ide}"
here="$(cd "$(dirname "$0")" && pwd)"
unit="kit-android-$serial"
umask 077
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
[[ -d "$XDG_RUNTIME_DIR" && -O "$XDG_RUNTIME_DIR" ]] || { echo "Run as the signed-in Linux user" >&2; exit 1; }
url_file="$(mktemp "$XDG_RUNTIME_DIR/android-view.XXXXXXXX")"
trap 'unlink "$url_file"' EXIT
if systemctl --user is-active --quiet "$unit"; then
    if (( !replace )); then
        echo "Viewer already running. Use --replace to open a fresh pane." >&2
        exit 1
    fi
    systemctl --user stop "$unit"
fi
systemd-run --user --collect --quiet --unit="$unit" --property="StandardOutput=file:$url_file" \
    --setenv="ANDROID_HOME=${ANDROID_HOME:-$HOME/Android/Sdk}" \
    --setenv="PATH=$PATH" --property=NoNewPrivileges=yes \
    python3 -IB "$here/viewer.py" "$serial"
for ((i=0;i<200;i++)); do
    if read -r url <"$url_file" && [[ "$url" =~ ^http://127\.0\.0\.1:[0-9]+/#[A-Za-z0-9_-]+$ ]]; then
        if [[ -n "${VIEWER_PAGE:-}" ]]; then
            args=(goto --page "$VIEWER_PAGE")
        else
            args=(tab create --worktree "path:$workspace" --split right --focus)
        fi
        if "$cli" "${args[@]}" --environment local --url "$url" --json >/dev/null; then
            echo "Viewer opened for $serial. Stop with systemctl --user stop $unit"
            exit 0
        fi
        break
    fi
    systemctl --user is-active --quiet "$unit" || break
    sleep 0.1
done
systemctl --user stop "$unit" 2>/dev/null || true
echo "Could not open the viewer. Check the ADB serial and connected Orca desktop." >&2
exit 1
