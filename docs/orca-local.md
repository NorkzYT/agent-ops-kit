# Private Ollama chats in Orca

## Install once on the Orca host

Use the Linux x86-64 account that runs Orca and Hermes. Start with the
[kit installation](install.md) and the [Orca server](orca-hermes.md). This
optional stack needs no Discord account. It expects the stock shell launcher
at `~/.local/bin/hermes` pointing to `~/.hermes/hermes-agent/.hermes/bin/hermes`,
Python 3.10+ with PyYAML, Git, tar, uv, Docker Engine
28+ with Compose v2 and BuildKit, and internet access during installation.
Use a local Docker daemon. The installer leaves the public gateway running.

Use a trusted Ollama server reachable **from Docker** at a private IPv4
address on port 11434. A host loopback URL points into the relay container.
The kit's small embeddings container is separate. Use a server capable of
running the chat model with a 65,536-token context. Install each chat tag
and `qwen3-embedding:8b` on that server. The default tag needs tool support.

For a new kit install set these fields in the kit's `.env` before
`make hermes-install`. Substitute the actual IP and installed tags.
The three roles can use one tag. Extras are optional pinned choices.

After installing a trusted model on the server, open a fresh Hermes chat in
Orca. The launcher queries the relay for local GGUF tags with the completion
capability. Discovery reads metadata only. It does not check model quality
or tool support. Discovery runs alongside Hermes startup with two retries. While waiting,
the launcher uses the last successful local tag list in `picker-tags.json`
or the pinned list on first use. A late result updates the picker until the
first prompt or private selection. The relay still verifies local models.
Orca bot settings use a temporary Hermes session to discover models and effort.
The launcher caches the successful listing in the private stack directory as
`orca-listing.json` for 15 minutes. The first lookup after expiry or a settings
change can still take a full Hermes startup. Delete that cache file to force
a fresh lookup. Only Orca's disposable listing folders can use cached models.
Real chats still initialize live Hermes and use its session options.

```dotenv
OLLAMA_BASE_URL=http://192.168.1.50:11434/v1
OLLAMA_AGENT_MODEL=orcarouter/Qwen4-35B-A3B-abliterated:latest
OLLAMA_ROUTINE_MODEL=orcarouter/Qwen4-35B-A3B-abliterated:latest
OLLAMA_FALLBACK_MODEL=orcarouter/Qwen4-35B-A3B-abliterated:latest
OLLAMA_EXTRA_CHAT_MODELS=robit/qwen4-35b-a3b-obliterated:latest
```

For existing installs check [the named Ollama provider](orca-hermes.md#choose-an-ollama-model)
in `~/.hermes/config.yaml`. The installer reads that provider and leaves the
public config untouched. Verify every picker tag exists on the server.

Run from the kit checkout. Choose the smallest trusted folder that includes
the projects you want Hermes to edit. Use a path without spaces under
`/opt`, `/home`, `/srv`, `/mnt` or `/work`. The default is the kit checkout.
The example grants read/write access to **all** of `/opt/repos`.

```bash
make local-models
make orca-local-install ORCA_WORKSPACE=/opt/repos
```

The command checks Ollama tags, fetches pinned Hermes and Honcho plugin
sources, verifies Python and tokenizer downloads, builds the agent image,
starts six private services and tests workspace access, imports, embeddings
and chat. It switches the launcher after checks pass. Existing installs can
rerun the command to check or start the same stack. It preserves private
state and refuses a conflicting project, launcher, workspace or provider.
A mismatch requires review before replacing any running services.

## Check or update both Hermes installations

The kit and Hermes have different Git histories. The initial private installation pin
is the full upstream Hermes commit in `docker/orca-local/prepare.py`
(`REVISION`). A maintainer advances it in a reviewed kit change after
compatibility testing. An operator can also select a verified stable release
for this machine with the upgrade command below.

To receive published changes on your current tracking branch, review
`git status` first and preserve local assignment edits. From the kit run

```bash
git pull --ff-only
git rev-parse --short HEAD
```

The second command prints the kit commit. Host `hermes update` updates
regular Hermes. The kit's `make update` refreshes container images and
the proxy and can interrupt services. Neither advances the private pin.
Compare both installations with the latest stable release on GitHub
and test the candidate before upgrading.

```bash
make hermes-upgrade-check
```

This check requires the private installation, its cached source, Docker,
uv and GitHub access. It checks the regular checkout revision and whether
the latest regular pre-update snapshot includes `state.db`. A missing
database means that snapshot cannot restore session history. To capture
current regular state, run `hermes backup --quick` and verify that the
new snapshot includes the database.

The command checks private profile routes and downloads the exact tagged
source to the kit cache. A change in Python or the selected dependency
set requires separate review. With matching dependencies it tests the
candidate in a disposable container with networking disabled, a copy
of the private interpreter and packages, kit plugins and synthetic
profiles. It exercises ACP initialization and simulated specialist
routing. It leaves both gateways running and never activates changes,
even with `APPLY=1`. Extracting and comparing the cached archive can
take a minute on a busy disk.

### Apply a stable release

After installation approval, close idle private chat clients and keep
new work paused until verification finishes. From an operator terminal
outside Hermes run

```bash
make hermes-upgrade APPLY=1
```

Without `APPLY=1`, or with `DRY_RUN=1`, this runs the check only. Apply
skips installations already at the selected commit. A changed installation
must be idle. Active leases and running Kanban work block its update.
The private agent also refuses attached clients or unfinished admissions.
Regular Hermes handles queued work through its native update procedure.
Check active tasks before retrying. Never clear a queue to force an update.

For regular Hermes, the command first takes a separate SQLite backup,
checks its integrity and requests a full backup from the native stable
updater. The native updater can restart regular services. The command
verifies the checkout and gateway before proceeding. If the release
changes, stop and rerun the check. A completed regular upgrade stays in
place if the private step fails.

For private Hermes, the command stops only the idle agent, copies its
state excluding live sockets, verifies the session database and installs
the exact runtime tested in isolation. It starts the same container and
checks gateway health, profile routes, embeddings and a synthetic Ollama
chat. A failed check triggers private rollback while idle. If new work
prevents rollback, preserve it and review the printed backup directory.
Keep both backups confidential. The remote Ollama server and separate
Honcho services continue running throughout.

For an offline comparison against the kit installation pin run

```bash
make hermes-private-update
```

The offline updater protects an operator-selected stable release from
replacement with a different kit pin. A missing archive, a source
mismatch or a changed dependency set needs review before activation.

For a busy session database, allow the other writer to finish. Check
which changes landed before asking the chat to continue. Repeating an
action with external effects can duplicate it. Repeated contention calls
for investigating overlapping writers and transaction duration.

## Recover a regular chat after a provider limit

If the regular gateway falls back to a known Ollama model, the launcher
labels the fallback in the picker. When quota returns, reselect the public
GPT model in the same conversation. An older open tab may need to be closed
and reopened from chat history to load an updated launcher. Wait for the
public model confirmation, then send a status check. Rejected messages
are never replayed. A restored public identity reported by the gateway
also clears the fallback automatically when no selection is pending.
Private and hosted bindings remain separate.

## Optional hosted Refuseless chats

Use this only for work you intend to send to Refuseless. The hosted service
can read the same project files. Prompts, retrieved context, tool results and
coding delegation can leave the workstation. Its sessions, Honcho database
and networks are separate. Honcho processing, embeddings, compression and
book specialists use Ollama. There is no automatic fallback between routes.

After installing the private stack, copy the Refuseless section from
`.env.example` into the kit's `.env` and set `REFUSELESS_ENABLED=true`.
If Docker has exhausted automatic networks, specify an unused private /26 in
`REFUSELESS_NETWORK_POOL`. Create a file containing just
`REFUSELESS_API_KEY=...` outside the repository.

```bash
mkdir -p ~/.config/agent-ops-kit
touch ~/.config/agent-ops-kit/refuseless.env
chmod 600 ~/.config/agent-ops-kit/refuseless.env
nano ~/.config/agent-ops-kit/refuseless.env
make orca-refuseless
make orca-refuseless APPLY=1
```

The check reads the provider catalog. Installation starts a dedicated
Compose project and backs up the launcher. In a **new Hermes chat** search
for **Refuseless (hosted)** before sending the first message. Pick the model
manually. The coding role sets the delegation model and the proxy applies
the configured reasoning effort.

In an idle Ollama chat you can also select **Refuseless (hosted)** in the
same tab. The first switch starts a separate session in the same workspace.
Only new messages go to that session. Give it the task and any context you
want to share. Switching back restores the previous Ollama session. Each
provider retains its own history across reconnects. Both can read changes in
the checkout. A failed switch leaves the previous route in place and blocks
submission until you reselect a model or reopen the chat.

The hosted service takes a snapshot of book profiles at installation and
shares the read-only runtime. Stop it before replacing the private runtime.

To disable hosted access when idle, hide the catalog and stop only this
project. Existing hosted chats will refuse to reopen while disabled.

```bash
cd ~/.local/share/agent-ops-kit/orca-local
mv refuseless.json refuseless.json.disabled
docker compose --project-directory refuseless stop
```

## Run a task

Start a **new Hermes Chat** and choose the Ollama tag before sending a
message. Use Orcarouter for text and tools. Choose Robit when attaching an
image. The first installed vision tag also handles the vision tool. Both
of these builds advertise thinking. Leave effort at None for quick replies.
Select High in the Orca effort picker or send `/reasoning high` in the
private chat to enable thinking. The relay sends Ollama a boolean.
None and Minimal turn thinking off. Low, Medium and High all turn it on
with the same setting. Send `/reasoning none` to turn it off again.

Try a small check first. Ask Hermes to use the terminal to print the working
directory and read a known file. Ollama runs inference on the model server.
Private Hermes runs in Docker on the Orca host. By default it runs shell
commands there too. With the [host terminal](#use-the-workstation-terminal)
enabled, the terminal runs workstation binaries. Both modes use the same
checkout. Edits, commits and deletions affect the host immediately.
Projects outside the mount start in `/tmp` and retain
access to the mounted root. Orca's edit mode carries over when you choose
the model. [Orca Full access](https://orca.dev/docs/agents/hermes) answers
requests for approval from Hermes. Orca does not start Hermes with
`--yolo`. The launcher honors an explicit `--yolo` or `HERMES_YOLO_MODE=1`.

To start regular Hermes ACP sessions with automatic command approval on
this workstation, enable the preference in the installed kit launcher.
Commands can change host files without review. The preference stays local
to regular ACP and does not follow a switch to a private or hosted model.

```bash
install -m 600 /dev/null ~/.local/share/agent-ops-kit/orca-local/regular-acp-yolo
```

Start a fresh chat. The launcher also selects Hermes's **Don't Ask** edit
mode when offered. Sensitive paths can still prompt. Explicit editor mode
changes take precedence. Existing sessions can retain their previous policy.
An explicit `HERMES_YOLO_MODE=0` overrides this preference. To restore
the normal launch policy for future chats, remove the marker.

```bash
rm -f ~/.local/share/agent-ops-kit/orca-local/regular-acp-yolo
```

On a [Remote Orca Server](https://orca.dev/docs/remote-servers), leave the
chat open on the server. Once the task has started, you can quit the client
app. A normal task can keep running without a card. Keep the server,
private stack and Ollama host awake. Closing the chat itself or pressing
**Stop** cancels its turn. Full access can answer tool prompts while
the server chat is running. It cannot renew a login or guarantee a result
by morning. For browser tasks, finish sign-in and confirm that Hermes can
read the intended account before leaving. Ask it to save checkpoints in
the project, test the result and report any blocked steps.

### Resume after a full context window

For automatic recovery on new tool-using requests,
[enable the host supervisor](orca-hermes.md#recover-interrupted-engineering-tasks).
The private coordinator uses hybrid Honcho recall with a 1,200-token budget.
It can still search explicitly. Private workers and specialists retain
tool-based recall and use the same private memory service.

The private relay requests `num_ctx=65536` on each chat call, even when
the server default is 32,768. On new private coordinator instances the
`kit-window` engine can prune older tool results at 32,768 tokens and
requests compaction at 40,960. It keeps instructions, the latest checklist
exchange and recent complete tool groups together. When this frees at least
15% of the estimated history, Hermes rolls the working context forward
without asking a model to summarize it. Hermes owns the transcript archive.
Focused compaction and smaller reductions use the native compressor.
Private worker profiles retain the 40,960 prune and 49,152 compression
thresholds. The relay also
limits individual tool text to 16 KiB. Above 40 KiB of combined tool
text it replaces older results with notices in batches, even if the
summary fails.

Tool calls also consume space, especially generated code. Above 32 complete
tool exchanges or 24 KiB of serialized calls, the relay omits older calls
with their results in batches. It keeps the newest exchange, user messages,
summaries and system instructions. A batch with at least eight likely
inspections in the last twelve exchanges of the current request gets a
progress reminder. This is a hint. The relay cannot tell whether a shell
command changed files. The relay changes only the outgoing model view. Large prompts,
images or a single oversized call can still exhaust the window.

Fresh installs include these settings. To upgrade the previous stock
pane-enabled release, wait for private chats and jobs to finish. Run
the preview, then apply it on the Orca host with operator approval.

```bash
python3 docker/orca-local/update_context.py
python3 docker/orca-local/update_context.py --activate
make orca-local-install
```

The updater backs up changed files under the private install and recreates
only the relay. Use the [recovery installer](orca-hermes.md#recover-interrupted-engineering-tasks)
to add the context engine to an existing coordinator. The install command checks the private path with a chat
and an embedding. Reopen the same private chat, confirm the Ollama tag
and check the branch, working tree, test results and previous effects before
resuming. The supervisor skips turns already underway at first activation.
If Hermes reports a session auto-reset, check for a replay or active worker
first. The next turn may have no previous transcript. In the same private
route, supply the original requirements and restrictions once, plus the last
confirmed checkpoint. Verify the branch, running jobs and prior effects.
Do not depend on Honcho to reconstruct exact instructions.
If the chat still reports a full window without a reset, wait for the turn to end and send
`/compact` on its own in that Orca chat. Orca reserves Hermes' `/compress`
command for internal use. Wait for confirmation, then ask for a small,
locally testable milestone and verify a diff or a test result before leaving
the task unattended. Compaction by itself does not resume a failed task.

### Which actions need approval?

Private Hermes uses smart approvals by default. These examples describe
the pinned runtime. A command that triggers review may be approved by the
local model, sent to the chat for a decision or denied.

| Action | What to expect |
| --- | --- |
| Read files, inspect a diff, run normal tests, stage files, make a local commit | Usually runs without a command prompt. File edits also follow the chat's edit mode. |
| Recursive deletion, a hard reset, cleaning untracked files, a force push, restarting a system service or making files world-writable | Triggers command review. |
| Use a Neo tool, including reading a snapshot | The untrusted MCP policy checks permission even for reads. Full access can answer requests sent to that chat. |
| Supply credentials, complete MFA or authorize a destructive action | A tool permission cannot provide these decisions for you. Keep real accounts out of Neo. |

Full access cannot grant Linux permissions, install missing dependencies,
restore network access or override a hard block. A separately dispatched
Kanban worker has no Orca chat to answer requests. The default unattended
policy denies actions that still need approval. Before leaving a long task,
test the tools it will need and check that the first command succeeds.

### Dispatch a separate job

For a separate job you can check from another chat, ask Hermes to dispatch
a private Kanban card to **coder**. Include the absolute directory, goal
and a concrete check. Confirm the card is running before closing the chat.

> Create and dispatch a private Kanban card for coder in dir:/opt/repos/my-project.
> Fix the failing parser test, run the parser suite and record the test
> result on the card. Give me the card ID.

Check progress from a new private chat or the host terminal.

```bash
LOCAL="$HOME/.local/share/agent-ops-kit/orca-local"
(cd "$LOCAL" && docker compose exec -T agent hermes kanban list)
(cd "$LOCAL" && docker compose logs --tail 10 relay)
```

The relay has a 30-second connection and metadata check, with no inference
read cutoff. Specialist calls have no fixed subprocess timer. The private
gateway has no turn inactivity cap. Individual Hermes model reads and
terminal commands default to 24 hours. Tools can set shorter limits. Power loss, service
restarts and model errors can still interrupt work. The relay logs model
IDs, token counts and milliseconds spent loading, reading and generating.

## Privacy and tools

Orca uses the public account to populate the picker. The launcher switches
to a private ACP session before forwarding a local prompt. Start a new chat
to move between the regular account and the private stack. The two isolated
providers in that stack can share an Orca tab as described above.
Only the selected model decides which account a chat uses.
A private fork or failed switch is refused. Keep
`routes/` and private state together for reopen. Check the launcher after
Hermes upgrades. A provider entry by itself leaves public memory in use.

```bash
readlink -f "$HOME/.local/bin/hermes"
# Expected suffix /agent-ops-kit/orca-local/hermes
```

The private account has its own Honcho database, Redis, deriver, board,
worker and profiles. The selected model handles chat. The default local
tag handles coding, specialists, compression and Honcho reasoning.
Embeddings use `qwen3-embedding:8b` at 1,536 dimensions.

### Private specialist routing

The private `local-specialist` plugin selects up to two installed advisors
for a substantive Orca turn. It sends only the current task text (up to
4,000 characters) and profile names through the private Ollama relay. Coding
requests matching the engineering rule include `software-engineering` even
if classification times out. A failed classifier cannot switch to the public
router. Greetings, simple status checks, recovery notifications, child agents
and requests specifying “no specialists” skip automatic selection.

As in regular Hermes, selection adds instructions for the main model. The
model calls `local_specialist` for advice and can add other domains as needed.
It can request each profile once per turn, up to six total. The private
Kanban `coder` remains a separate worker. A selection alone cannot establish
that the model consulted a profile or used a book.

### Sync after adding or updating books

Fresh private installs include the snapshot. After refreshing knowledge and
running `/learn` on regular Hermes, preview the sync from the kit checkout.
Run the second command after reviewing the counts and approving installation.

```bash
make orca-local-specialist-sync
make orca-local-specialist-sync APPLY=1 WAIT=1
```

The sync copies the specialist SOUL, learned knowledge skill and references,
and indexes original text in numbered sections accessible through
`skill_view` via `references/kit-books.md`. Canonical references must match
the content hash in the configured kit store. Credentials, memory, sessions
and public provider settings stay separate. The sync is additive. It does
not prune previously installed profiles or books. Replaced files are backed
up under `before-specialists-*` in the private install directory.

With `WAIT=1`, the command can add new book files and publish the plugin
while a turn runs. It waits for idle before changing existing learned content,
testing with a synthetic request and reloading private plugins. Keep the
command running until it reports a successful reload. Without `WAIT=1`, a
busy account stops activation. Neither command restarts the gateway.

The synthetic check retries the classifier up to twice on fresh test
turns. If files copied but verification failed, check Ollama availability
and rerun only the private step. Zero changes still runs the test and reload.

```bash
make orca-local-specialist-sync APPLY=1 WAIT=1
```

### Check private specialists

Run these in your own terminal. Both work offline.

```bash
make orca-local-specialists
make orca-local-specialist-logs
```

The first checks files on disk and counts indexed sources without opening
chat history. The public `model-router` should remain disabled in this account.
The second shows up to 20 private routing decisions and 20 saved tool results
across chats. Only local time, recognized profile names and fixed outcomes
are printed. A missing record can mean an in-flight call or a discarded
result. `make specialist-logs` covers the public account by default.

For a controlled test in a fresh private chat, ask for a regression test plan
for a parser that mishandles empty input. Compare the two kinds of records.

- `route selected software-engineering` shows a routing choice.
- `route classifier-failed software-engineering` shows the engineering rule
  still applied when local classification failed.
- `software-engineering advice returned` shows the tool returned advice.
  Ask for a citation to verify which reference informed the answer.

### Network isolation

Only the relay has an outbound route. It accepts pinned or discovered local GGUF tags and
contacts one trusted Ollama endpoint over HTTP. No ports are published.
No host home, public board, Docker socket or cloud workers are mounted.
Browser access is off by default. The optional
[Orca pane](#enable-visible-orca-panes) and Neo connections allow website
traffic through those browsers. Before leaving a
task unattended, have the agent run a small test that exercises the project's
dependencies and report any missing tools. The terminal includes Python,
Git, make, curl and ripgrep. It cannot download dependencies. Workspace
files, including secrets and Unix sockets there, are accessible.
Edits can affect later host builds and Git
hooks. Keep credentials and sensitive projects outside the shared root.
Orca's own storage, other ACP commands and public chats remain separate.

For a local MCP server, use an ACP stdio entry named with the `local_`
prefix, command `python3`, a single absolute Python script path inside the
workspace and an empty environment. This prefix reserves the server for
private chats. The launcher runs it with the container interpreter. Host
HTTP servers, tokens and arbitrary editor commands are excluded.

## Use the workstation terminal

Optional for Linux x86-64 with systemd user services, seccomp, Landlock
ABI 6 or later, and the private workspace set to `/opt/repos`. The checks
refuse hosts where the required restrictions are unavailable. Run as the
owner of the private stack. Finish chats and running cards first.

```bash
python3 docker/orca-local/enable_host.py
# After approval for the terminal service and reloading the idle private agent
python3 docker/orca-local/enable_host.py --activate
```

The installer saves replaced profile files under `before-host-*`, registers
the workstation terminal for private Hermes and coder, and tests both.
After the first installation, reload the idle private agent from the host.

```bash
LOCAL="$HOME/.local/share/agent-ops-kit/orca-local"
(cd "$LOCAL" && docker compose restart --no-deps agent)
```

Open a new Ollama chat. Ask Hermes to run `pwd` and `which git` in your
project. The terminal uses the host's Bash, system Python and tools under
`/usr` including `/usr/local`. It starts with a clean environment. Its own
home and temporary directory are `/var/tmp/orca-host-<uid>`. Your login
home, credentials stored there, user-installed tools, Docker socket and
network connections are unavailable. Tests that need localhost sockets
or downloads will fail. Browser connections are separate from the terminal.

The terminal retains Hermes command checks. All code in the private
agent with access to the socket can invoke the same restricted runner.
Treat the shared checkout and scratch directory as trusted. Workspace files
may contain secrets and can affect later builds outside the runner. Keep
untrusted code and private credentials out of the shared workspace.

To stop host execution, run `systemctl --user disable --now orca-local-host.socket`.
The workstation backend fails closed until you re-enable the socket. To
return to container commands, restore the two saved profile configurations
and SOUL files after checking for subsequent edits, then reload the idle
private agent. This leaves the Ollama relay and private Honcho intact.

## Run commands on one Tailscale SSH peer

This optional bridge uses the Linux workstation's Tailscale connection.
The private coordinator gets a shell on one remote account. Its normal
terminal stays offline. Use a dedicated, least-privileged account. Any
process with access to the private agent's socket can run commands as
that account, including access to its files and network. Restrict onward
connections on the remote machine if needed. The bridge pins the first
hop only. Never use it to send private work to cloud models.

Run these commands in the kit checkout on the Linux workstation as the
private stack owner, without sudo. An Orca terminal on that workstation
works too. If the shell omits `XDG_RUNTIME_DIR`, the installer uses the
current user's existing `/run/user/<uid>` directory.

For initial setup, verify the peer and non-root account. Replace
the example values. Complete any [Tailscale SSH check](https://tailscale.com/docs/features/tailscale-ssh)
in your own browser. Review the preview and get installation approval
before applying.

```bash
export SSH_IP=100.64.8.9 SSH_USER=operator
tailscale ssh "$SSH_USER@$SSH_IP" 'hostname; id -un'
make orca-local-ssh
make orca-local-ssh APPLY=1
```

The installer pins the Tailscale IPv4 address, account and Ed25519 host
key outside the container, backs up changed profile files and tests
`id -un` through the private MCP server. Repeating the preview checks the
saved peer. A changed key or destination requires operator review. No
gateway restart is needed.

In a fresh private Orca chat, ask Hermes to use `mcp__tail_ssh__run`
to run `hostname; id -un`. Approve the tool in Orca if prompted. Each
call runs a new noninteractive shell with a five-minute limit and 16 KiB
of combined output. Check remote effects before retrying an interrupted
command. If Tailscale requires reauthentication, run the direct SSH
check again from the workstation. Keep login links out of chat.

To revoke access, stop the socket. Reapply with the same peer to enable it.

```bash
systemctl --user disable --now orca-local-ssh.socket
```

### Allow the hosted coordinator to use the same peer

This is a separate opt-in after installing both the Ollama SSH bridge and
Refuseless. Commands run as the pinned remote user and can access that
account's files and network. Tool output can reach Refuseless. Keep secrets
and private data out of the output. The hosted agent gets its own socket,
with no direct network route to the tailnet. Install from the workstation.

```bash
make orca-refuseless-ssh
make orca-refuseless-ssh APPLY=1
```

The installer checks the saved account, address and host key, then verifies
the identity through both the MCP server and the terminal client. Use
`mcp__tail_ssh__run` in a fresh hosted chat. An already-open chat can run
the following in its container terminal immediately.

```bash
python3 -IB /state/pi.py 'hostname; id -un'
```

Each socket is independent. To revoke hosted access only, run

```bash
systemctl --user disable --now orca-refuseless-ssh.socket
```

## Enable visible Orca panes

Install the [full Orca build](orca-hermes.md#browser-panes-on-a-remote-server)
on the workstation. This optional systemd user socket needs the kit's
private stack and a working `~/.local/bin/orca-ide`. Test as its owner.
For an older stack, review the changes to the kit's private launcher and
relay. Confirm the installed files have no local edits. After approval,
with all private chats and workers idle, back them up and update them.

```bash
LOCAL="$HOME/.local/share/agent-ops-kit/orca-local"
cp -pn "$LOCAL/hermes" "$LOCAL/hermes.before-panes"
cp -pn "$LOCAL/relay.py" "$LOCAL/relay.before-panes.py"
install -m 0700 docker/orca-local/hermes "$LOCAL/hermes"
install -m 0644 docker/orca-local/relay.py "$LOCAL/relay.py"
(cd "$LOCAL" && docker compose up -d --no-deps --force-recreate --pull never --wait relay)
```

For a current stack, start here.

```bash
python3 docker/orca-local/enable_pane.py
# After approval for the new browser connection
python3 docker/orca-local/enable_pane.py --activate
```

In a new Ollama chat in an Orca worktree, ask "Open the browser, go to
https://example.com and read the title." Expect a visible tab and
"Example Domain". The launcher appends a workspace note to private
browser requests so Hermes has the worktree path and tool name. This
note can appear in chat history. With both connections available, the relay
offers the main profile only the pane browser by default. Say "Use Neo"
in the current request to choose the pilot. The choice resets each turn.
Keep pane actions in the main chat. Background delegates cannot rely on
Orca for approval. The private Kanban coder has no pane tool in its profile.

Each open creates an isolated, persistent Orca profile. Use the actual
public HTTPS hostname for each site, such as your Grafana workspace.
Use separate panes for Grafana and Sentry. Let Hermes finish its turn
before you sign in directly and complete MFA. Return to the requested
host in the same tab and tell Hermes to continue. Specify the account,
project and authorized changes. Verify saved settings before signing out.
Sign out and remove the corresponding Private Hermes profile when finished.

The bridge accepts open, snapshot, same-host navigation, click and fill.
It checks a random handle, tab, worktree and profile on reuse. A new
popup or different host needs human attention. Common login paths pause
the tool. This cannot detect all login screens. A page can redirect,
load resources or submit data elsewhere. This is a browser, with access
to the workstation network. Browser traffic leaves the private stack.
Treat the workspace and all code running inside private Hermes as trusted.
A process with socket access and the handle can operate the signed-in tab.
Snapshots and tool arguments can persist in private history. Keep secrets
out of chat. To block bridge access during manual entry and then resume,
run these commands on the host on either side of the sign-in.

```bash
systemctl --user stop orca-local-pane.socket
# Sign in yourself, then return to the intended page.
systemctl --user start orca-local-pane.socket
```

To disconnect, disable the socket with `systemctl --user disable --now orca-local-pane.socket`. To revert the instructions and MCP registration,
compare the current private files with the saved `before-pane-*` copies
and undo only the pane changes. Open a fresh chat.

## Connect BrowserOS Neo

Optional on a Linux host with systemd user services. Review the
[Neo pilot and login limits](browseros-neo.md) first. Use public pages
or disposable test data. Neo shares tabs and cookies across clients and
records tool arguments and screenshots. Keep real accounts, credentials,
private prompts and project data out of the browser.

After installing the private stack and starting the approved Neo pilot
with `make browseros-neo-up`, check the default gate at `127.0.0.1:19010`.
Close private chats and finish active jobs before activation.

```bash
python3 docker/orca-local/enable_neo.py
# After approval for the user service and private agent recreation
python3 docker/orca-local/enable_neo.py --activate
```

Activation saves the original profile files, enables a user socket and
mounts its directory read-only in the private agent. The main profile
and coder get Neo tools. Open a new Ollama chat and ask it to open a
blank Neo tab, report its URL and close only that tab. Browser actions
can require approval. The gate limits available tools even for processes
that use the socket directly. Treat all workspace code as having access
to that browser while connected. Model and memory routing stay local.

Use `make browseros-neo-access` for the SSH tunnel and viewer on a computer
or a phone with local SSH forwarding. Open `http://127.0.0.1:16080/` on
the device running the tunnel. Orca browser panes show a separate browser.

The socket persists across chats while the user service manager runs.
Neo's containers have automatic restarts disabled. After rebooting the
**workstation running Docker and Neo**, run `make browseros-neo-up` and
check `make browseros-neo-status`. Closing the Orca client or rebooting
the separate Ollama machine does not stop Neo. A model server restart
can interrupt inference.
`make browseros-neo-pause` stops agent access through the gate. Follow
[Neo's resume procedure](browseros-neo.md#hand-the-browser-to-a-human-then-back)
to restore it. To disconnect only the private bridge or reconnect it, run
the corresponding command below. Start a new chat after reconnecting.

```bash
systemctl --user disable --now orca-local-neo.socket
systemctl --user enable --now orca-local-neo.socket
```

## Roll back

Close private chats and finish running cards. If you enabled panes, Neo or the
host terminal, disable their private sockets as described above. Restore the original launcher
and stop only this stack. This keeps private state and volumes. Future
Ollama picks on the public launcher will share its memory and routing.

```bash
LOCAL="$HOME/.local/share/agent-ops-kit/orca-local"
python3 docker/orca-local/bind.py "$LOCAL" restore
(cd "$LOCAL" && docker compose stop)
```
