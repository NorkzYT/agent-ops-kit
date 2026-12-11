# Operate Hermes from Orca

[Orca](https://github.com/stablyai/orca) ([site](https://www.onorca.dev)) is
the recommended IDE for day-to-day work with this stack: you open the repo,
run Hermes in an Orca terminal and reach the same host from a desktop or
phone over your tailnet. Orca changes where you type. The stack behind it
stays the same: the same Hermes install, the same `~/.hermes` config and
profile, the same proxies, router and Honcho memory.

What Orca does **not** do:

- It does not replace the Discord gateway or the Discord → Kanban engineering
  workflow. Workflow cards still report to their Discord thread, and the
  existing bootstrap (`make hermes-install`, the gateway unit) is unchanged.
  Orca only makes Discord optional for your own day-to-day requests.
- It is not transport parity with Discord. An Orca terminal is a local
  interactive Hermes session; it is not a gateway, has no `@mention`,
  thread or home-channel semantics, and does not receive gateway deliveries.
- It does not change model routing or privacy. `#private` behaves exactly as
  described in [model-routing.md](model-routing.md) (it needs
  `MODEL_ROUTER_PRIVACY=true`); reaching the host over Tailscale is not a
  private-model guarantee.

Commands below use the server-only Orca CLI at `/opt/orca-server/bin/orca-ide`
(Orca 1.4.304 on the reference host). Use that full path: on Linux desktops
`orca` on `PATH` is usually the GNOME screen reader, not Orca, and the
service must point at a stable launcher, not a versioned one. Run everything
as the same user that owns `~/.hermes`; never with `sudo`.

```bash
ORCA=/opt/orca-server/bin/orca-ide
"$ORCA" --version
```

## Fresh host vs already installed

- **Fresh host.** Follow the [quick start](../README.md#quick-start) as
  written, including its Discord bot setup: the documented bootstrap and the
  Discord → Kanban engineering workflow use it. Then install the Orca
  server-only build per upstream so the launcher sits at a stable path, and
  continue at [Load the guards](#1-load-the-guards).
- **Hermes and Discord already running.** Change nothing in Hermes. No bot
  import, no second gateway, no new profile. If an Orca foreground server
  already runs, move it to a service with [steps 1-5](#1-load-the-guards).
  An already paired phone should keep working: the service runs as the same
  user with the same Orca profile. Confirm by reconnecting it; do not pair it
  again.

## 1. Load the guards

Work from a **separate** SSH session or console, logged in directly as the
user that owns `~/.hermes` (not via `su`/`sudo`, which leaves no user bus).
Leave the existing foreground `orca-ide serve` running in its own terminal.

Paste this block once into that bash shell. It changes nothing; it defines
checks that print `STOP: ...` and return non-zero when anything is off or
cannot be checked (no systemd user bus, an existing unit, pending unit
changes, a wrong or missing listener, no local Tailscale address).

```bash
ORCA=/opt/orca-server/bin/orca-ide
PORT=6768
UNIT=orca-serve.service
UNIT_FILE="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/$UNIT"

orca_stop() { echo "STOP: $*" >&2; return 1; }

# This host's Tailscale IPv4 (100.64.0.0/10), read at run time, never copied.
orca_ip() {
  ip=$(tailscale ip -4 2>/dev/null | head -n 1)
  if printf '%s\n' "$ip" | awk -F. 'NF==4 && $1==100 && $2>=64 && $2<=127 && $3<=255 && $4<=255 {ok=1} END {exit !ok}' \
     && ip -4 -o addr show | grep -qF " $ip/"; then
    return 0
  fi
  ip=
  orca_stop "no local Tailscale 100.64/10 address"
}

orca_bus() {
  systemctl --user show -p Version --value >/dev/null 2>&1 \
    || orca_stop "systemd user manager unreachable; log in directly as $(id -un)"
}

orca_no_unit() {
  local state
  state=$(systemctl --user show "$UNIT" -p LoadState --value 2>/dev/null) \
    || { orca_stop "cannot query $UNIT"; return 1; }
  [ "$state" = not-found ] && [ ! -e "$UNIT_FILE" ] \
    || orca_stop "$UNIT already exists (LoadState=${state:-?}); the owner decides first"
}

# Installing reloads the user manager, which would also apply any pending
# change to other user units. Those belong to their owner, not to this move.
orca_no_pending() {
  local out pending
  out=$(systemctl --user show '*' -p Id -p NeedDaemonReload 2>/dev/null) && [ -n "$out" ] \
    || { orca_stop "cannot list user units"; return 1; }
  pending=$(printf '%s\n' "$out" | awk 'BEGIN {RS=""} /NeedDaemonReload=yes/ {
    if (match($0, /Id=[^\n]*/)) print substr($0, RSTART + 3, RLENGTH - 3) }')
  [ -z "$pending" ] || orca_stop "pending user unit changes, owner must resolve: $(printf '%s' "$pending" | tr '\n' ' ')"
}

# orca_listener free|foreground|service
orca_listener() {
  local out n pid
  out=$(ss -Hltnp "sport = :$PORT") || { orca_stop "ss failed"; return 1; }
  if [ "$1" = free ]; then
    [ -z "$out" ] || orca_stop "port $PORT in use: $out"
    return
  fi
  n=$(printf '%s\n' "$out" | grep -c .)
  [ "$n" -eq 1 ] || { orca_stop "expected one listener on :$PORT, found $n"; return 1; }
  [ "$(printf '%s\n' "$out" | awk '{print $4}')" = "$ip:$PORT" ] \
    || { orca_stop "listener is not on $ip:$PORT: $out"; return 1; }
  pid=$(printf '%s\n' "$out" | sed -n 's/.*pid=\([0-9][0-9]*\).*/\1/p' | head -n 1)
  [ -n "$pid" ] && [ "$(stat -c %U "/proc/$pid" 2>/dev/null)" = "$(id -un)" ] \
    && tr '\0' ' ' <"/proc/$pid/cmdline" | grep -q '^/opt/orca-server/' \
    || { orca_stop "listener pid ${pid:-?} is not this user's Orca server"; return 1; }
  if [ "$1" = service ]; then
    local cg
    cg=$(systemctl --user show "$UNIT" -p ControlGroup --value 2>/dev/null)
    [ -n "$cg" ] && awk -F'::' -v cg="$cg" '$2 == cg || index($2, cg "/") == 1 {f=1} END {exit !f}' "/proc/$pid/cgroup" \
      || { orca_stop "listener pid $pid is not in $UNIT"; return 1; }
  fi
}

orca_wait_free() {
  local _
  for _ in $(seq 1 30); do orca_listener free 2>/dev/null && return 0; sleep 1; done
  orca_listener free
}

orca_before_stop()    { orca_ip && orca_bus && orca_no_unit && orca_no_pending && orca_listener foreground && echo "OK: foreground may be stopped"; }
orca_before_install() { orca_ip && orca_bus && orca_no_unit && orca_no_pending && orca_listener free && echo "OK: install may run"; }

orca_service_ok() {
  orca_ip && orca_bus || return 1
  "$ORCA" serve service status --json | grep -q '"verdict": *"live"' || { orca_stop "service is not live"; return 1; }
  [ "$(systemctl --user is-enabled "$UNIT" 2>/dev/null)" = enabled ] || { orca_stop "$UNIT not enabled"; return 1; }
  [ "$(systemctl --user is-active "$UNIT" 2>/dev/null)" = active ] || { orca_stop "$UNIT not active"; return 1; }
  orca_listener service && echo "OK: one listener on $ip:$PORT, owned by $UNIT"
}
```

Every later block runs its action only after a guard succeeds, joined with
`&&` or inside `if`, so a `STOP` ends the block there. Do not run an action
line on its own, and do not add `set -e` to an interactive shell (it closes
the session).

## 2. Preflight while the foreground server keeps running

```bash
orca_before_stop && /opt/orca-server/bin/orca-ide serve service install \
  --command /opt/orca-server/bin/orca-ide --port 6768 \
  --bind "$ip" --pairing-address "$ip" --refuse-public --dry-run
```

The dry run prints `~/.config/systemd/user/orca-serve.service` and writes
nothing. Its `ExecStart` is `orca-ide serve --supervise --no-pairing ...`
with your flags.

- **Pending changes.** If the guard lists pending user units (on the
  reference host: `dbus.service` and `dbus.socket`), stop here. Their owner
  reviews and resolves them; do not reload, restart or stop them as part of
  the Orca move. Re-run the block and continue only once it passes.
- **Service `PATH`.** The unit stores the `PATH` of the shell you install
  from. An Orca or editor terminal, an activated virtualenv or a per-shell
  version manager adds temporary directories to it. Install from a fresh
  login shell and check `hermes` resolves to the install you expect:

  ```bash
  command -v hermes && hermes --version
  ```

  After installing, confirm the same directory is in the unit:
  `systemctl --user show orca-serve.service -p Environment`.

## 3. Switch over

What to expect, and what is not verified:

- **Brief outage.** Between stopping the foreground server and the service
  listening, clients cannot connect and paired clients disconnect. They are
  expected to reconnect without pairing again (same user, same Orca profile
  and identity); confirm with one client.
- **Terminal continuity is not verified.** Whether terminals opened under the
  foreground server, including a running `hermes --tui`, survive the switch
  has not been tested. Finish or pause work in them first. Hermes' own state
  lives in `~/.hermes` and does not depend on Orca.
- **No firewall change.** The service listens only on the Tailscale address
  with `--refuse-public`, like the foreground server. Do not open ports or
  bind `0.0.0.0`; existing firewall rules apply unchanged.

Steps:

1. **Re-check immediately before stopping**, in the separate shell:

   ```bash
   orca_before_stop
   ```

   Go on only if it prints `OK: foreground may be stopped`.
2. In the foreground server's **own terminal**, press **Ctrl-C** once and let
   it exit. Stop only that process: no `kill`, `pkill`, `killall`, and no
   `systemctl stop` of any other unit. Keep that terminal open; it is where
   you resume the server if anything fails.
3. In the separate shell, wait for the port to free, re-check, then install.
   Install starts the service at once, so it must not run while anything
   still listens:

   ```bash
   if orca_wait_free && orca_before_install; then
     ORCA_INSTALL_ATTEMPTED=1
     /opt/orca-server/bin/orca-ide serve service install \
       --command /opt/orca-server/bin/orca-ide --port 6768 \
       --bind "$ip" --pairing-address "$ip" --refuse-public
     echo "install exit status: $?"
   else
     echo "Not installed. Resume the foreground server (step 4)." >&2
   fi
   ```

   If the port stays busy, find the owner in the `ss` output; do not kill it.
4. Verify, allowing up to a minute for the service to come up:

   ```bash
   for _ in $(seq 1 60); do orca_service_ok 2>/dev/null && break; sleep 1; done
   orca_service_ok && "$ORCA" serve service status
   ```

   Then reconnect one already paired desktop or phone without re-pairing.
   This shows the client reaches the server; it does not prove which
   terminal or Hermes session a client lands in.

## 4. Roll back

Failure means: the install guard stopped, install exited non-zero, or
`orca_service_ok` still fails after a minute (not live, not enabled or
active, no listener, listener on another address or outside the unit), or a
paired client cannot reconnect.

The supervisor restarts the server with growing delays and gives up after
repeated failures (the unit also sets `StartLimitBurst=5` in 900 s); it then
stays down and `serve service status` says why. Do not force restarts. Fix
the cause; reinstalling clears a give-up.

What state you are in decides what to undo:

| State | Undo |
| --- | --- |
| Guard stopped before install | Nothing was written. Resume the foreground server (b). |
| Install ran, unit written | Running or given up, and **enabled**, so it would start at the next boot or login. Do (a), (b), then (c). |

The install is the only thing that creates the unit, and preflight proved
none existed before, so `ORCA_INSTALL_ATTEMPTED` marks a unit this runbook
owns. If the separate shell was lost, set it by hand only if you know the
install ran from step 3.

(a) Stop only that unit, in the separate shell:

```bash
if [ "${ORCA_INSTALL_ATTEMPTED:-}" != 1 ]; then
  orca_stop "no install from step 3 in this shell; not touching any unit"
elif ! orca_bus; then
  false
elif [ "$(systemctl --user show "$UNIT" -p LoadState --value)" = not-found ] && [ ! -e "$UNIT_FILE" ]; then
  echo "no unit was written; nothing to stop"
else
  systemctl --user stop "$UNIT" && orca_wait_free && echo "OK: $UNIT stopped, port free"
fi
```

`stop` does not reload the user manager. The unit uses `KillMode=process`,
so a terminal daemon it started may keep running; leave it. Whether the
foreground server reattaches to it is not verified.

(b) Resume the foreground server in its old terminal: paste the step 1 block
there, then run it as the same user on the same fixed private bind with the
existing profile:

```bash
orca_ip && orca_listener free \
  && /opt/orca-server/bin/orca-ide serve --port 6768 --bind "$ip" \
       --pairing-address "$ip" --refuse-public --no-pairing
```

(c) Turn off start at boot, in the separate shell. `serve service uninstall`
runs `systemctl --user disable --now`, deletes the unit file and reloads the
user manager, so only use it when nothing is pending; otherwise disable
without a reload and leave the file until the owner resolves the pending
change:

```bash
if [ "${ORCA_INSTALL_ATTEMPTED:-}" != 1 ]; then
  orca_stop "no install from step 3 in this shell; not touching any unit"
elif ! orca_bus; then
  false
elif orca_no_pending; then
  "$ORCA" serve service uninstall && ! systemctl --user is-enabled "$UNIT"   # not-found
else
  systemctl --user disable --no-reload "$UNIT" \
    && echo "disabled without reload; uninstall once pending changes are resolved" >&2 \
    && ! systemctl --user is-enabled "$UNIT"   # disabled
fi
```

## 5. Start at boot

A Linux user service stops at logout unless lingering is on:

```bash
loginctl show-user "$USER" -p Linger   # Linger=yes: user units start at boot, before login
```

If it is `no`, ask the host owner to run `loginctl enable-linger <user>`
([loginctl](https://www.freedesktop.org/software/systemd/man/latest/loginctl.html)).
`is-enabled` + `Linger=yes` is the configuration for starting at boot; it is
not proof. Only a reboot followed by `orca_service_ok` (load the step 1
block first) verifies it.

## 6. Pair clients

The service runs with `--no-pairing` and never prints a link. An already
paired phone or desktop stays paired; do not pair it again. For a **new**
client, ask the running server for an offer (step 1 block loaded):

```bash
orca_ip && "$ORCA" pair --mobile --address "$ip"   # Orca Mobile: QR code + link
orca_ip && "$ORCA" pair --address "$ip"            # another Orca (Settings → Remote Orca Servers → Add Server)
"$ORCA" pair devices                               # list paired clients; `pair revoke <id>` removes one
```

Pairing links and codes are credentials. Run these in an interactive terminal
only; do not pipe them to files, logs, tickets, Discord or agent prompts.

## 7. Open the repo and run Hermes

Register the actual checkout once (check `repo list` first):

```bash
REPO=/opt/agent-ops-kit               # the checkout you installed from
"$ORCA" repo list
"$ORCA" repo add --path "$REPO" --kind git
```

Open a terminal in it from the Orca UI, or:

```bash
"$ORCA" terminal create --worktree path:"$REPO" --title hermes --command "hermes --tui" --focus
```

`hermes --tui` reads your existing `~/.hermes` config: the configured
account, provider and active profile, the same files the gateway reads. Do
not pass `--ignore-user-config`. It is a separate interactive session, not a
gateway session; which profile and session it uses follows that config and
has not been checked against how the gateway routes Discord threads. Hermes
slash commands work there.

**Optional: structured Chat.** Orca lists `hermes` among its agents
(`"$ORCA" agent installed`) and can open it as a Chat instead of a terminal
through Hermes' ACP adapter
([ACP docs](https://hermes-agent.nousresearch.com/docs/user-guide/features/acp)).
Check the adapter first:

```bash
hermes --version
hermes acp --check
"$ORCA" agent launch --agent hermes --worktree path:"$REPO" --surface chat --focus
```

If the check fails, or you need the full TUI and its slash commands, use the
terminal.

## Sources

- Orca: [repository](https://github.com/stablyai/orca), [site](https://www.onorca.dev),
  and `orca-ide <command> --help` for the installed version.
- Hermes: [docs](https://hermes-agent.nousresearch.com/docs), `hermes acp --help`.
- [Agent Client Protocol](https://agentclientprotocol.com).
- [Tailscale CLI](https://tailscale.com/kb/1080/cli) (`tailscale ip`).
- [loginctl](https://www.freedesktop.org/software/systemd/man/latest/loginctl.html) (lingering).
