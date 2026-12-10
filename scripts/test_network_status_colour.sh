#!/usr/bin/env bash
# test_network_status_colour.sh — offline check of terminal colour on the safety
# status words of `scripts/browseros-neo.sh status` and
# `scripts/windows-vm-network.sh status`.
#
# Real entrypoints only, against a stub `docker` / `tailscale` / `curl` and an
# isolated profile/state fixture in a temp folder. Every case runs three ways:
# a plain pipe, a pipe with COLOR=1, and a pseudo-terminal (util-linux
# `script`; without it the PTY checks print SKIP and the last line counts them).
# For each case it asserts:
#   - the exit code is identical in every mode, and equals the safety verdict;
#   - with escapes stripped, the coloured output is byte-for-byte the plain one;
#   - a plain pipe (and COLOR=0 / NO_COLOR / TERM=dumb on a terminal) has no escape;
#   - the status word carries its meaning: red for EXPOSED / INCONSISTENT /
#     UNKNOWN / wrong target / another pilot gate WARNING, yellow for
#     not-drained and missing pieces, green for
#     drained CLOSED and [OK], cyan for the OPEN agent path;
#   - copyable commands are byte-for-byte outside any colour span;
#   - status stays read-only: the pause record is unchanged and the stubs saw
#     no container/serve write, no sudo and no other privileged or network tool.
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BNEO="$ROOT/scripts/browseros-neo.sh"
WVM="$ROOT/scripts/windows-vm-network.sh"
pass=0 fail=0 skipped=0
ok()   { echo "  ok   $*"; pass=$((pass + 1)); }
bad()  { echo "  FAIL $*"; fail=$((fail + 1)); }
skip() { echo "  SKIP $*"; skipped=$((skipped + 1)); }
check() { local label="$1"; shift; if "$@"; then ok "$label"; else bad "$label"; fi; }

unset COLOR NO_COLOR DOCKER_HOST
export TERM=xterm
tmp="$(mktemp -d "${TMPDIR:-/tmp}/netcolour.XXXXXX")"; [[ -d "$tmp" && "$tmp" != / ]] || exit 1
tmp="$(realpath -- "$tmp")"; trap 'rm -rf "$tmp"' EXIT
ESC=$'\033'
has_pty=0; command -v script >/dev/null 2>&1 && has_pty=1

strip() { sed -e 's/\x1b\[[0-9;]*m//g' -e 's/\r$//' "$1"; }
same_stripped() { cmp -s <(strip "$1") "$2"; }
no_esc() { ! grep -q "$ESC" "$1"; }
# painted FILE SGR WORD: WORD appears wrapped exactly in SGR ... reset.
painted() { grep -qF "${ESC}[$2m$3${ESC}[0m" "$1"; }
# sgr_check MODE FILE TEXT: parse each line's SGR escapes into the colour state
# active at every visible character, then for every line whose stripped text
# contains TEXT:
#   uncoloured  every character of every TEXT occurrence is drawn with no
#               colour active (state reset by ESC[m / ESC[0m, or never set);
#   copy        as uncoloured, plus TEXT is byte-for-byte in the raw line (no
#               escape inside it) and no colour is active anywhere from TEXT to
#               the end of the line.
# Fails when TEXT never appears. Any non-SGR escape counts as colour-active.
sgr_check() {
  python3 -I - "$@" <<'PY'
import re, sys
mode, path, text = sys.argv[1], sys.argv[2], sys.argv[3]
tok = re.compile(r"\x1b\[([0-9;]*)m|(\x1b)|(.)", re.S)
def parse(raw):
    """Return (visible chars, active-colour flag per char, trailing state)."""
    vis, act, on = [], [], False
    for m in tok.finditer(raw):
        if m.group(3) is not None:
            vis.append(m.group(3)); act.append(on)
        elif m.group(2) is not None:
            on = True  # unknown escape: treat as unsafe
        else:
            params = [x for x in m.group(1).split(";")]
            # SGR is cumulative: walk the parameters; 0 or empty resets, anything else sets.
            for x in params:
                on = False if x in ("", "0") else True
    return "".join(vis), act, on
seen = 0
for raw in open(path, encoding="utf-8", errors="replace").read().split("\n"):
    raw = raw.rstrip("\r")
    vis, act, _ = parse(raw)
    i = vis.find(text)
    if i < 0:
        continue
    while i >= 0:
        seen += 1
        if any(act[i:i + len(text)]):
            sys.exit(1)
        if mode == "copy" and (any(act[i:]) or text not in raw):
            sys.exit(1)
        i = vis.find(text, i + 1)
sys.exit(0 if seen else 1)
PY
}
copy_plain() { sgr_check copy "$1" "$2"; }
uncoloured() { sgr_check uncoloured "$1" "$2"; }
on_pty() {  # on_pty OUT CMD...: run CMD on a pseudo-terminal, transcript to OUT, keep its exit
  local out="$1"; shift
  script -qefc "$(printf '%q ' "$@")" /dev/null > "$out" 2>&1 < /dev/null
}

# ---- stubs -------------------------------------------------------------------
BIN="$tmp/bin"; mkdir -p "$BIN"; LOG="$tmp/calls.log"; export STUB_LOG="$LOG"
# Any of these being called at all is a failure: status must stay read-only and offline.
for t in sudo systemctl iptables ip6tables nft ufw ip ss wget nc ssh; do
  printf '#!/bin/sh\necho "FORBIDDEN %s $*" >> "$STUB_LOG"\nexit 99\n' "$t" > "$BIN/$t"; chmod +x "$BIN/$t"
done
# docker: answers only the read-only queries `status` makes; anything else is logged FORBIDDEN.
cat > "$BIN/docker" <<'EOF'
#!/usr/bin/env bash
echo "docker $*" >> "$STUB_LOG"
if [[ "$1" == compose ]]; then
  while [[ $# -gt 0 && "$1" != ps ]]; do
    case "$1" in up|down|stop|start|restart|rm|kill|pull|run|exec|create) echo "FORBIDDEN docker compose $1" >> "$STUB_LOG"; exit 99;; esac
    shift
  done
  [[ "${1:-}" == ps ]] || { echo "FORBIDDEN docker compose (no ps)" >> "$STUB_LOG"; exit 99; }
  shift
  [[ "${FAKE_PS_FAIL:-0}" == 1 ]] && { echo "Cannot connect to the Docker daemon" >&2; exit 1; }
  if [[ "${1:-}" != -q ]]; then echo "NAME   IMAGE   SERVICE   STATUS"; echo "neo-1  neo     neo       Up"; exit 0; fi
  if [[ "${2:-}" == --status ]]; then [[ "${FAKE_GATE:-0}" == 1 ]] && echo gateid; exit 0; fi
  echo neoid; [[ "${FAKE_GATE:-0}" == 1 ]] && echo gateid; exit 0
fi
case "$1" in
  inspect)
    echo "neo 6081/tcp=${FAKE_NEO_BIND:-127.0.0.1}:$FAKE_VNC"
    [[ "${FAKE_GATE:-0}" == 1 ]] && echo "mcp-gate 9010/tcp=127.0.0.1:$FAKE_MCP"
    exit 0;;
  ps) [[ -n "${FAKE_FOREIGN:-}" ]] && echo "$FAKE_FOREIGN"; exit 0;;
esac
echo "FORBIDDEN docker $*" >> "$STUB_LOG"; exit 99
EOF
chmod +x "$BIN/docker"
# tailscale: read-only status/serve status from a fixture; any write is FORBIDDEN.
cat > "$BIN/tailscale" <<'EOF'
#!/usr/bin/env bash
echo "tailscale $*" >> "$STUB_LOG"
[[ "$1" == status ]] && { echo '{"BackendState":"Running"}'; exit 0; }
[[ "$1 ${2:-}" == "serve status" ]] && { cat "$STUB_SERVE_JSON"; exit 0; }
echo "FORBIDDEN tailscale $*" >> "$STUB_LOG"; exit 99
EOF
chmod +x "$BIN/tailscale"
# curl: only loopback probes are allowed.
cat > "$BIN/curl" <<'EOF'
#!/usr/bin/env bash
echo "curl $*" >> "$STUB_LOG"
for a in "$@"; do case "$a" in http://*) [[ "$a" == http://127.0.0.1:* ]] || { echo "FORBIDDEN curl $a" >> "$STUB_LOG"; exit 99; };; esac; done
exit "${STUB_CURL_RC:-0}"
EOF
chmod +x "$BIN/curl"
export PATH="$BIN:$PATH"

free_port() { python3 -I -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])'; }
FAKE_MCP="$(free_port)"; FAKE_VNC="$(free_port)"
while [[ "$FAKE_VNC" == "$FAKE_MCP" ]]; do FAKE_VNC="$(free_port)"; done
export FAKE_MCP FAKE_VNC

# ---- runner ------------------------------------------------------------------
# run_case LABEL WANT_RC -- ENV... -- CMD...: runs pipe / COLOR=1 pipe / PTY,
# leaving $tmp/plain, $tmp/forced, $tmp/pty; returns 0 when the shared checks pass.
run_case() {
  local label="$1" want="$2"; shift 3
  local envs=(); while [[ "$1" != -- ]]; do envs+=("$1"); shift; done; shift
  local rp=0 rf=0 rt=0 rn=0
  : > "$LOG"
  env "${envs[@]}" "$@" > "$tmp/plain" 2>&1 || rp=$?
  env "${envs[@]}" COLOR=1 "$@" > "$tmp/forced" 2>&1 || rf=$?
  check "$label: exit $want on a pipe" test "$rp" -eq "$want"
  check "$label: same exit with COLOR=1" test "$rf" -eq "$rp"
  check "$label: plain pipe has no escape" no_esc "$tmp/plain"
  check "$label: COLOR=1 output stripped == plain bytes" same_stripped "$tmp/forced" "$tmp/plain"
  if (( has_pty )); then
    on_pty "$tmp/pty" env "${envs[@]}" "$@" || rt=$?
    on_pty "$tmp/pty0" env "${envs[@]}" COLOR=0 "$@" || rn=$?
    check "$label: same exit on a terminal" test "$rt" -eq "$rp"
    check "$label: terminal output stripped == plain bytes" same_stripped "$tmp/pty" "$tmp/plain"
    check "$label: COLOR=0 on a terminal is plain (exit $rn)" eval 'no_esc "$tmp/pty0" && (( rn == rp ))'
    rn=0; on_pty "$tmp/pty0" env "${envs[@]}" NO_COLOR=1 "$@" || rn=$?
    check "$label: NO_COLOR on a terminal is plain" eval 'no_esc "$tmp/pty0" && (( rn == rp ))'
    rn=0; on_pty "$tmp/pty0" env "${envs[@]}" TERM=dumb "$@" || rn=$?
    check "$label: TERM=dumb on a terminal is plain" eval 'no_esc "$tmp/pty0" && (( rn == rp ))'
  else
    skip "$label: terminal checks (no util-linux script)"
    cp "$tmp/forced" "$tmp/pty"
  fi
  check "$label: no write, privileged or network call" eval '! grep -q FORBIDDEN "$LOG"'
}
# word LABEL SGR WORD: WORD painted SGR on the terminal and with COLOR=1.
word() { check "$1: $3 painted $2 (terminal)" painted "$tmp/pty" "$2" "$3"
         check "$1: $3 painted $2 (COLOR=1)" painted "$tmp/forced" "$2" "$3"; }
# unpainted LABEL TEXT: TEXT present and drawn with no colour active (terminal + COLOR=1).
unpainted() { check "$1: '$2' not painted (terminal)" uncoloured "$tmp/pty" "$2"
              check "$1: '$2' not painted (COLOR=1)" uncoloured "$tmp/forced" "$2"; }

# ---- parser self-test --------------------------------------------------------
# Synthetic positive and negative cases so sgr_check cannot pass vacuously.
echo "sgr_check self-test"
syn() { printf '%b' "$1" > "$tmp/syn"; }
yes_() { syn "$2"; check "parser accepts: $1" sgr_check "$3" "$tmp/syn" "$4"; }
not_() { ! "$@"; }
no_()  { syn "$2"; check "parser rejects: $1" not_ sgr_check "$3" "$tmp/syn" "$4"; }
yes_ "plain line"                 'a: CLOSED alone ok\n'                         uncoloured 'CLOSED alone'
yes_ "after reset"                '\e[1;32mCLOSED\e[0m alone ok\n'               uncoloured 'alone ok'
yes_ "after bare ESC[m reset"     '\e[1;31mX\e[m run cmd here\n'                 copy 'run cmd here'
yes_ "colour before, reset, cmd"  '\e[1;31mEXPOSED\e[0m: down --approve-down\n'  copy 'down --approve-down'
no_  "span still open at text" '\e[1;33mCLOSED alone\n'  uncoloured 'CLOSED alone'
no_  "span opened earlier, other escape after" '\e[1;31mCLOSED alone \e[0m\n'    uncoloured 'CLOSED alone'
no_  "span opened mid-text"       'CLOSED \e[1;33malone\e[0m\n'                  uncoloured 'CLOSED alone'
no_  "reset then re-coloured"     '\e[0m\e[1;36mOPEN at x\e[0m\n'                uncoloured 'OPEN at'
no_  "combined 0;31 sets colour"  '\e[0;31mOPEN at x\n'                          uncoloured 'OPEN at'
no_  "escape inside cmd"          'run \e[0mcmd here\n'                          copy 'run cmd here'
no_  "colour after cmd on line"   'run cmd here \e[1;31mX\e[0m\n'                copy 'run cmd here'
no_  "non-SGR escape treated unsafe" '\e]0;t\a run cmd\n'                        uncoloured 'run cmd'
no_  "second occurrence coloured" 'OPEN at a\n\e[1;31mOPEN at b\e[0m\n'           uncoloured 'OPEN at'
no_  "text absent"                'nothing here\n'                               uncoloured 'OPEN at'

# ---- browseros-neo status ----------------------------------------------------
echo "browseros-neo.sh status"
DATA="$tmp/neo/data"; mkdir -p "$DATA"; chmod 700 "$DATA"
STATE="$tmp/neo/state-bneo-colour"; mkdir -p "$STATE"
B=(BROWSEROS_NEO_DOCKER="$BIN/docker" BROWSEROS_NEO_DATA="$DATA" BROWSEROS_NEO_PROJECT=bneo-colour
   BROWSEROS_NEO_MCP_PORT="$FAKE_MCP" BROWSEROS_NEO_VNC_PORT="$FAKE_VNC")
set_state() { rm -f "$STATE/agent-paused"; [[ -z "$1" ]] || printf '%b' "$1" > "$STATE/agent-paused"; }
state_sum() { sha256sum "$STATE/agent-paused" 2>/dev/null || echo absent; }
bneo() {  # bneo LABEL WANT STATE ENV... : run status, and prove the pause record is untouched
  local label="$1" want="$2" st="$3"; shift 3
  set_state "$st"; local before; before="$(state_sum)"
  run_case "$label" "$want" -- "${B[@]}" "$@" -- bash "$BNEO" status
  check "$label: pause record unchanged" test "$(state_sum)" == "$before"
}

bneo "open" 0 "" FAKE_GATE=1
word open '1;36' OPEN
check "open: line text kept" grep -qF "agent path: OPEN at http://127.0.0.1:$FAKE_MCP/mcp" "$tmp/plain"
check "open: MCP URL copyable" copy_plain "$tmp/pty" "http://127.0.0.1:$FAKE_MCP/mcp"

bneo "drained" 0 'state=CLOSED\nclosed_at=1700000000\n'
word drained '1;32' CLOSED
check "drained: handoff caveat still plain" grep -qF 'CLOSED alone is not handoff success' "$tmp/plain"
unpainted drained 'CLOSED alone'

bneo "not drained" 0 ""
word "not drained" '1;33' 'CLOSED but not drained'

bneo "opening" 0 'state=OPENING\nsince=1700000000\n'
word opening '1;33' 'CLOSED but not drained'

bneo "draining" 0 'state=DRAINING\nsince=1700000000\ndeadline=1700000065\n'
word draining '1;33' DRAINING

bneo "inconsistent" 1 'state=CLOSED\nclosed_at=1700000000\n' FAKE_GATE=1
word inconsistent '1;31' INCONSISTENT
unpainted inconsistent 'OPEN at'

bneo "exposed" 1 "" FAKE_NEO_BIND=0.0.0.0
word exposed '1;31' EXPOSED
DOWN="BROWSEROS_NEO_PROJECT=bneo-colour BROWSEROS_NEO_DATA=$DATA scripts/browseros-neo.sh down --approve-down"
check "exposed: approved down command copyable" copy_plain "$tmp/pty" "$DOWN"
check "exposed: no OPEN/CLOSED verdict" eval '! grep -qE "agent path: (OPEN|CLOSED)" "$tmp/plain"'

bneo "docker unknown" 1 "" FAKE_PS_FAIL=1
word "docker unknown" '1;31' UNKNOWN

bneo "bad record" 1 'state=BOGUS\n'
word "bad record" '1;31' UNKNOWN

IMG="$(sed -n 's/^IMAGE="\(.*\)"$/\1/p' "$BNEO")"
bneo "foreign gate" 1 'state=CLOSED\nclosed_at=1700000000\n' FAKE_FOREIGN="other-gate-1 otherproj $IMG"
word "foreign gate" '1;31' WARNING
check "foreign gate: names the other gate" grep -qF 'another pilot gate is running: other-gate-1 (project otherproj)' "$tmp/plain"

# ---- windows-vm-network status -----------------------------------------------
echo "windows-vm-network.sh status"
printf 'CLIPROXY_BIND_ADDR=127.0.0.1\nHONCHO_BIND_ADDR=127.0.0.1\n' > "$tmp/w.env"
mkjson() { printf '{"TCP":{"8317":{"TCPForward":"%s"},"8000":{"TCPForward":"%s"}}}\n' "$1" "$2" > "$tmp/serve.json"; }
W=(ENV_FILE="$tmp/w.env" TAILSCALE_BIN="$BIN/tailscale" CURL_BIN="$BIN/curl" SUDO_BIN="$BIN/sudo"
   STUB_SERVE_JSON="$tmp/serve.json" CLIPROXY_PORT=8317 HONCHO_PORT=8000)
wvm() { local label="$1" want="$2"; shift 2; run_case "$label" "$want" -- "${W[@]}" "$@" -- bash "$WVM" status
        check "$label: no serve write or sudo" eval '! grep -qE "^tailscale serve --|^tailscale serve [^s]|FORBIDDEN" "$LOG"'; }

mkjson 127.0.0.1:8317 127.0.0.1:8000
wvm "all ok" 0
word "all ok" 32 '[OK]'
word "all ok" '1;32' OK
check "all ok: six [OK] lines" test "$(grep -c '^  \[OK\]   ' "$tmp/plain")" -eq 6

mkjson 127.0.0.1:8317 ""
wvm "missing forward" 1
word "missing forward" '1;33' '[FAIL]'
check "missing forward: fix command copyable" copy_plain "$tmp/pty" "make windows-vm-network"
check "missing forward: warn line kept on stderr text" grep -qF 'has problems (see [FAIL] above)' "$tmp/plain"

mkjson 127.0.0.1:8317 100.64.0.9:8000
wvm "wrong target" 1
word "wrong target" '1;31' '[FAIL]'
check "wrong target: names both targets" grep -qF 'forwards :8000 → 100.64.0.9:8000, expected 127.0.0.1:8000' "$tmp/plain"

mkjson 127.0.0.1:8317 127.0.0.1:8000
wvm "not answering" 1 STUB_CURL_RC=7
word "not answering" '1;33' '[FAIL]'

printf 'CLIPROXY_BIND_ADDR=0.0.0.0\n' > "$tmp/w.env"
wvm "exposed bind refused" 1
check "exposed bind refused: names the variable" grep -qF 'CLIPROXY_BIND_ADDR=0.0.0.0 is not loopback' "$tmp/plain"
check "exposed bind refused: nothing probed" eval '! grep -qE "^(curl|tailscale)" "$LOG"'

echo "network status colour: $pass passed, $fail failed, $skipped skipped"
(( fail == 0 ))
