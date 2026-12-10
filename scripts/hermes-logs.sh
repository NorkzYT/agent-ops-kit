#!/usr/bin/env bash
# hermes-logs.sh — make hermes-logs: last 200 lines of the Hermes gateway log, then follow.
# Reads: HERMES_HOME (default $HOME/.hermes; exits 2 if both are unset/empty).
# The log file is only ever read.
# Colour off (pipe, redirect, COLOR=0, non-empty NO_COLOR, TERM=dumb; same rule
# as `make help`, decided for stdout): tail is exec'd and writes straight to
# stdout — the bytes, partial lines, exit status and Ctrl-C handling are tail's.
# Colour on (a terminal, or COLOR=1): tail's output passes through the display
# stage scripts/router-log-colour.py --hermes, which paints Hermes record
# headers, writes complete lines at once and an unterminated line after at most
# a short hold; pipefail keeps tail's exit status as this script's.
set -euo pipefail

here="$(dirname -- "${BASH_SOURCE[0]}")"
# shellcheck source=lib.sh
. "$here/lib.sh"
home="${HERMES_HOME:-${HOME:+$HOME/.hermes}}"
if [ -z "$home" ]; then
  echo "hermes-logs: neither HERMES_HOME nor HOME is set; set HERMES_HOME=<dir>" >&2
  exit 2
fi
log="$home/logs/gateway.log"

if ui_color 1; then
  tail -n 200 -f "$log" | python3 "$here/router-log-colour.py" --hermes
else
  exec tail -n 200 -f "$log"
fi
