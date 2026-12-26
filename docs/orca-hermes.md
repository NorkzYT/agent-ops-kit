# Operate Hermes from Orca

[Orca Chat](https://orca.dev/docs/agents/hermes) runs `hermes acp` on the host.
It uses the same Hermes profile as the terminal. Chat works without Discord.

## Control GPT effort in a Hermes chat

Leave the default public endpoint selected for automatic routing. Send
`/reasoning low` as a separate message to cap GPT effort for this session.
Check with `/reasoning` and clear the override with `/reasoning reset`.
For one routine task put `#low` alone on the first line. For Astra at low
effort, set the session cap first and put `#astra` alone above the task.
The picker sets a starting model. The [router](model-routing.md) picks the
model per task. Delegates and auxiliary calls have separate settings.

If a GPT selection reports `custom:ollama` in `/model`, start a fresh
chat after updating the isolated launcher. A public GPT selection should
report provider `custom`. On an existing kit installation, after review
and approval, update only the launcher with

```bash
python3 docker/orca-local/bind.py "$HOME/.local/share/agent-ops-kit/orca-local" update-launcher
```

This backs up the previous stock launcher and leaves open processes alone.
New installations already include the fix. Reopen existing tabs to use
the new launcher. With [hosted inference](orca-local.md#optional-hosted-refuseless-chats)
installed, idle chats can switch between Ollama and Refuseless. Each keeps its
own history. Start a new chat when crossing to or from the regular account.

## Choose a Claude model

Search the picker for `opus` and choose `claude-opus-5-6` under **Claude with
Hermes tools** (`custom:claude-hermes:claude-opus-5-6`) before your first message.
It uses the Claude subscription, and Hermes keeps its tools, skills, specialists,
memory and approvals. The same id under **Claude Max** answers with Claude Code's
own tools instead; keep it for delegation ([proxies](proxies.md)). Rows named
`Anthropic · …` are Hermes's own provider and bypass the proxy. For harder work
send `/reasoning xhigh` in the chat. The proxy maps every id to its family, so an
id does not pin a version. After `make claude-cli-update` changes a version,
update `models` in `hermes/config.yaml.tmpl` and the same block in
`~/.hermes/config.yaml`. New chats read the file. No gateway restart is needed.

## Choose an Ollama model

Open a new Chat, choose Hermes, then search the model picker for the
Ollama tag before your first message. Orca can show the tag alone, such as
`qwen3.8:27b`. The default for other chats stays the same. If the list is
stale, start a fresh Hermes chat and check the active profile on that host.

The kit renders a [named provider](https://hermesagent.com/docs/integrations/providers)
under `providers.ollama` in `config.yaml`. Hermes reports each distinct agent,
routine and fallback tag as `custom:ollama:<tag>`. Add other installed chat
tags to `OLLAMA_EXTRA_CHAT_MODELS` in the kit's `.env` separated by commas.
This list leaves routing unchanged and keeps embedding models out of Chat.
Verify tags with `make local-models`. Follow the [config instructions](install.md)
to apply changes. A full forced render also replaces other profile settings.

The named provider alone changes the main model and can leave
cloud-backed services active. With the [isolated launcher](orca-local.md)
installed, choose Ollama before the first message in a new Hermes Chat to use
separate local memory, compression and specialist profiles. Check the launcher
after upgrades. See [model routing](model-routing.md) for other entry points.

## Recover interrupted engineering tasks

On a Linux Orca host with systemd user services, install Hermes and any
[private Ollama stack](orca-local.md) first. Use the account that owns
Orca and Hermes. The preview checks the existing setup. After approval
run the activation command. Repeat after adding a private account.

```bash
python3 -m unittest discover -s scripts/tests -p 'test_orca*.py'
python3 scripts/orca-recovery/install.py
python3 scripts/orca-recovery/install.py --activate
```

Activation backs up changed files, updates both installed coordinators,
reloads plugin hooks without restarting the gateways and enables a user
timer. Custom coordinator files require review. New sessions pick up
the updated instructions. Existing work at first activation is excluded.

Use an ordinary Hermes chat in an Orca Git worktree. Keep the server and
user services running. Recovery watches for failures automatically. A
normal reply ends the turn even if the checklist still has open items.

For work that should continue across replies, send a [Hermes goal](hermes.md)
in the same chat. Start the message with `/goal` and include the checks
and scope. For example, send this as one message.

```text
/goal Reproduce the reported form bug and fix it on the current feature branch.
Verification: Show a failing regression test, then run it and the related suite on the final revision.
Boundaries: Use isolated fixtures. Leave live services and held cards alone.
Stop when: No independent authorized work remains. Report any missing evidence.
```

Check for the goal acknowledgement and turn budget. Use `/goal status`
to check progress, `/goal pause` to pause and `/goal resume` to continue
a paused goal. A parked goal can still have a running worker. Wait for
delivery before assigning the same job again. The judge can stop on a blocker. The turn budget also
limits the run. Give each writer its own checkout.

With task recovery enabled, two similar automatic goal replies in a row
without tool use prompt Hermes to try another authorized step. If the third
reply repeats the same status, the next automatic turn parks for up to
three minutes for a running worker or background process. Otherwise it
pauses the goal. Check `/goal status` and resolve the blocker before
`/goal resume`. A user message, tool action or new result breaks the streak.
Existing approvals apply only to their original scope. Tool checks still run.

Every 30 seconds the timer records progress for new tool-using requests.
It stores turn and message IDs, counts, timestamps, retry state and up to
12 recent milestone references per turn under
`~/.local/state/agent-ops-kit/recovery/{regular,private}/`. The checklist,
edits, commands and results stay in the respective Hermes transcripts.
Keep these records together. A checkpoint cannot restore deleted history.
When upgrading from the original supervisor, activation starts a new
eligibility boundary so old failed prompts stay untouched. By default activation requires both
accounts to be idle. Add `--wait` to update each account when it becomes
idle, then update the shared supervisor.

To see aggregate private counts and the timer state without opening chat or
memory databases, run this from the kit checkout.

```bash
make orca-private-recovery-status
```

Counts refer to recorded turns. Edits and tests are tool signals. Verify
results in the project. An unconfirmed delivery requires manual inspection.

During a turn the plugin checks each model request for repeated inspections
(8 of 12 results), consecutive tool failures (3), or 30 minutes without
an observed edit or test. It suggests a change of approach. After 24 reads
in 30 results or 6 consecutive failures it asks Hermes to identify the
blocker and continue independent work. These are estimates. A test command
alone cannot prove a pass. A warning never sends a message or starts a job.

Above 96 KiB of tool text the plugin omits older outputs from the outgoing
request, preserving the latest two results and all tool IDs. The private
relay applies its own limits afterward. For manual compaction, send
`/compact` alone in an idle Orca chat and wait for confirmation.

For a confirmed context failure or a retryable timeout, overload, server
error, empty reply or gateway connection failure, the supervisor waits
one minute and checks that the same chat is done. It requests continuation
in that chat. Hermes rechecks the failed turn and keeps user instructions,
summaries and new work while omitting old tool exchanges from the recovery
request. A second failure gets one more attempt after two minutes. After
an ambiguous delivery, inspect the chat before resuming manually.

The timer defers to active or paused goals, turn leases and pending child
results. A generic `admitted_turn_failed` cannot authorize a retry. A typed
preflight failure still needs an identifiable original user row and tool
activity in the same live session. The timer skips stops, approval waits,
changed or ended sessions, unmatched model
routes and failures over an hour old. It cannot infer a failure from silence, revive a missing server,
or restart work whose outcome is unknown. It depends on the local Orca
and Hermes database formats. Check after upgrades.

```bash
systemctl --user list-timers hermes-task-recovery.timer
journalctl --user -u hermes-task-recovery.service -n 10
```

To disable automatic continuation and stop future polling, run

```bash
systemctl --user disable --now hermes-task-recovery.timer
```

This leaves current chats running. Use Stop in Orca to cancel an active turn.

## Browser panes on a remote server

[Orca browser panes](https://orca.dev/docs/browser/overview) need the full
desktop build on the server. The smaller server-only package omits them.
Use the matching Linux desktop package, its `orca-ide` launcher and
`ORCA_SERVE_RUNTIME=electron` for the user service. Keep the same user,
profile, address, port and pairing flags. Test with a separate profile
on loopback first. Switch only while idle. Clients briefly disconnect.
The full build needs a working Chromium sandbox and Xvfb on a headless host.
Keep the original service command available for rollback.

Check `orca-ide serve service status --json` and open a browser tab in the
workspace. On a [paired phone](https://orca.dev/docs/mobile), open the
same workspace and choose the browser tab. The Web / Mobile control selects
the viewport. These tabs belong to Orca. To watch the separate Neo browser,
use the [Neo viewer](browseros-neo.md#reach-the-viewer-private-authenticated).

For new host Hermes chats the kit's SOUL directs ordinary browser requests
to a visible tab in the current Orca worktree. Name Neo to request it instead.
This is an instruction to the model. Private Ollama chats need the
[restricted pane connection](orca-local.md#enable-visible-orca-panes).
To check the pane directly, run the
following from the worktree and use the returned page ID for later actions.

```bash
orca-ide tab create --worktree "path:$PWD" --url https://example.com --focus --json
```

On the reference workstation the full build lives under
`~/.local/share/agent-ops-kit/orca-desktop/1.4.304/Orca` and uses the
system Chrome sandbox helper. The `30-browser.conf` user service override
selects its `resources/bin/orca-ide` launcher. The original server-only
unit remains in place. To roll back this specific switch when idle, move
the override out of the unit directory, reload the user manager, restart
`orca-serve.service` and repeat the service check below. A service restart
can interrupt active chats.

## Update the Linux browser server

Run the check from the kit. For changes, finish active turns and use a
separate Linux terminal or SSH session as the workstation user. Save any
terminal work first. Orca reports agent states and cannot detect every
background job. A restart disconnects clients. Let systemd finish even if shutdown takes
the full 90 seconds. Interrupting the CLI can leave a restart in progress.

```bash
make orca-upgrade-check
make orca-upgrade APPLY=1
```

The updater verifies the stable GitHub Debian package against the published
SHA-256 digest and extracts it without root. It retains the system sandbox,
service arguments, previous build and launcher backups. It refuses incomplete
agent status, unfinished agents or pending user unit edits. A failed service
check triggers a switch back. Reconnect and verify a browser pane.

To switch back to the last build while idle, run

```bash
make orca-rollback
```

This switches binaries only. It does not restore or downgrade profile data.
Use `DRY_RUN=1` to preview either operation. These commands leave the original
server-only installation, remote desktop clients and Hermes installations alone.

## Server setup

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
