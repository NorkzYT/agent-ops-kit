#!/usr/bin/env bash
# ui-audit-project.sh — run the layout check, axe, Lighthouse CI and Impeccable on your own static
# pages (make ui-audit-project). All guards live in
# tools/ui-audit-pilot/scripts/lib/project.mjs and run before a browser starts.
#   PROJECT=/abs/dir  PAGES=index.html,docs/a.html (default index.html)  OUT=dir
# Reports: <OUT>/<run-id>/ (default tools/ui-audit-pilot/reports/project-<name>-<hash>/<run-id>/).
# Exit: 1 if any tool errored or refused, else 2 if layout/axe/LHCI found failures, else 0.
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$here/lib.sh"
dir="$(cd "$here/.." && pwd)/tools/ui-audit-pilot"

# Usage error: the lib.sh `die` prefix and stream, but exit 2.
[[ -n "${PROJECT:-}" ]] || { { ui_paint 2 '1;31' '[agent-ops-kit][error]'; printf ' %s\n' 'PROJECT=/absolute/path/to/static/site is required'; } >&2; exit 2; }
[[ -d "$dir/node_modules" ]] || die "UI-audit deps not installed: TOOL_PILOTS_ALLOW_DOWNLOADS=1 TOOLS=ui-audit make tool-pilots-install"
args=(--project "$PROJECT")
if [[ -n "${PAGES:-}" ]]; then
  IFS=',' read -r -a pages <<<"$PAGES"
  for p in "${pages[@]}"; do args+=(--page-path "$p"); done
fi
# Relative OUT is taken from the caller's directory, not the tool dir.
[[ -n "${OUT:-}" ]] && { [[ "$OUT" == /* ]] || OUT="$PWD/$OUT"; args+=(--out "$OUT"); }

# One shared run id: the four runners write into the same new directory
# <OUT>/<run-id>/ and never delete or overwrite existing reports.
run_id="$(date -u +%Y%m%dT%H%M%SZ)-$$"
args+=(--run-id "$run_id")

cd "$dir"
rc=0
for s in layout axe lhci impeccable; do
  node "scripts/run-$s.mjs" "${args[@]}" && r=0 || r=$?
  if (( r == 1 || (r != 0 && r != 2) )); then rc=1; elif (( r == 2 && rc == 0 )); then rc=2; fi
done
log "run id $run_id (reports in <OUT>/$run_id/)"
exit "$rc"
