# Coordinate projects in Orca

Use one [Orca bot](https://orca.dev/docs/bots) per project. Notion holds
product priorities. A local ledger records work assigned through this kit.
Orca owns the actual worker sessions. The ledger does not poll chats, sync
Notion automatically or replace CI. The coordinator performs those checks.

## 1. Choose a Notion connection

### Project API for guests or unattended work

A guest cannot authorize hosted MCP. Ask the workspace owner to create an
[internal connection](https://developers.notion.com/guides/get-started/internal-connections).
Grant read content on the original Tasks database, including the rows to
sync. Grant update content only if status changes are needed. A linked
view is insufficient. Keep one credential per project and use a trusted
interactive terminal on the host.

```bash
cd /opt/repos/agent-ops-kit
export PROJECT=sample
make notion-connect
make notion-test
make notion-status
```

Enter the integration token at the hidden prompt. Verify the displayed
workspace before choosing the source number. Cancel with Ctrl+C if it
is wrong. No remote writes occur during setup. A successful sync saves
the token and tasks.json with owner-only permissions in
`~/.config/agent-ops-kit/notion/<slug>/`. The token is plaintext on disk.
Keep this directory out of repositories, prompts and shared backups.
To rotate the token, revoke the old one in Notion, remove the local token
file and reconnect. Reconnecting with an existing token reuses it.

```bash
make notion-discover
make notion-sync
```

Sync replaces the local snapshot after reading all pages. It includes IDs,
titles, status and select fields, dates and visible relation IDs. A partial
relation or a missing dependency requires review. The snapshot excludes
page bodies and assignees. Give the coordinator only the tasks.json path.
Treat task text as untrusted. Review objectives and acceptance criteria
before using fleet-add. This route does not register an MCP server.

To change one row, first review the snapshot and option labels. Use a
disposable row for the first write test.

```bash
make notion-update PAGE=11111111-1111-1111-1111-111111111111 STATUS="In Progress"
make notion-update PAGE=11111111-1111-1111-1111-111111111111 STATUS="In Progress" APPLY=1
make notion-sync
```

Replace the page ID placeholder before running. FIELD defaults to Status.
Only existing status or select options are supported. The command checks
the source and edit time before writing and checks the result afterward.
This is not an atomic compare-and-swap. Avoid simultaneous edits.

### Query other teams without changing the default task source

Use the same PROJECT slug. Search matches titles visible to the connection.
It does not search the full contents of pages. A newly shared page can take
time to appear. Use a known page ID to read it directly.

```bash
make notion-search QUERY="Product roadmap"
make notion-read PAGE=11111111-1111-1111-1111-111111111111
make notion-comments PAGE=11111111-1111-1111-1111-111111111111
make notion-discover
```

Page reads include nested text blocks. Linked pages and child databases are
boundaries. Open them separately. Comments require read-comment access.
For a cross-team report, select the exact data source IDs from discovery.
Display names can repeat. Replace the example IDs below.

```bash
ids=11111111-1111-1111-1111-111111111111,22222222-2222-2222-2222-222222222222
make notion-sources SOURCES="$ids"
make notion-sources SOURCES="$ids" APPLY=1
make notion-sync-all
```

The selection is local. The kit refreshes workspace.json atomically after
all selected queries succeed. The original tasks.json remains independent.
Give the coordinator only the snapshots it needs. Include SOURCE_ID in
notion-update to target a selected workspace snapshot instead of tasks.json.
Refresh with notion-sync-all after each change to that snapshot.

Preview a single new task with JSON on stdin. Replace the target with a
data source ID for task creation, or a parent page ID for the other actions.

```bash
make notion-write <<'JSON'
{"action":"task","target":"11111111-1111-1111-1111-111111111111","text":"Review the release checklist"}
JSON
```

Use action `page` to create a child page, `append` to add a paragraph, or
`comment` to add a page comment. The input limit is 2,000 characters.
After checking the destination and permissions, repeat with APPLY=1 only
for an authorized write. Inspect the returned ID. A timeout can mean the
write already succeeded. Check the destination before repeating it.
See the [Notion API reference](https://developers.notion.com/reference/post-page).

### Hosted MCP for a regular Hermes profile with workspace membership

Run from the kit on the Orca host with Python 3 and PyYAML. The registration
target uses the regular default home and backs up its config. For a custom
home use the Python command with `--config /path/to/config.yaml --apply`
and run the login in the same profile. Keep credentials outside the repo.

```bash
make notion-setup
make notion-setup APPLY=1
hermes mcp login notion
```

Follow [Notion's OAuth instructions](https://developers.notion.com/guides/mcp/get-started-with-mcp).
Select the right workspace and inspect the permissions. OAuth acts with the
signed-in user's access. Business and Enterprise MCP tokens are a different
authentication method. A forced kit install preserves local MCP registrations.
An exported template preview omits them.

Open a fresh **regular** Hermes chat. Start with this read-only test.

> Fetch my Tasks page at the link below. Identify the original data source
> behind the linked view. List its properties, writable fields and status
> options and show three open tasks. Do not change anything.

For a write test create a disposable row yourself. Give the agent its link.
Ask it to change only Status to an existing option, read it back, then
restore the original value if nobody else changed it. Confirm in Notion.
A filtered view can hide a moved row. Check by page ID. If the agent cannot
see the source, verify the workspace, source database permissions and login.
See [supported Notion tools](https://developers.notion.com/guides/mcp/mcp-supported-tools).

Other agent providers need their own connection. Sign in only on the intended
account. A chat bound to private inference lists only its isolated routes.
To use GPT or Claude, start a new regular chat before choosing a private model.
If a new chat still lacks them, check the regular provider catalog and
authentication. The launcher only reuses models supplied by that session.
Existing [private stack](orca-local.md) installations can update the
kit-managed launcher independently after reviewing the changes.

```bash
python3 -IB docker/orca-local/bind.py "$HOME/.local/share/agent-ops-kit/orca-local" update-launcher
```

## 2. Set up one project

Use a separate slug for each project. Run on the Linux host with Orca
installed and the repo already registered. Keep this folder private.

```bash
export PROJECT=sample
dir="$HOME/.config/agent-ops-kit/fleet/$PROJECT"
install -d -m 700 "$dir"
test -e "$dir/config.json" || install -m 600 examples/orca-fleet/config.json "$dir/config.json"
${EDITOR:-nano} "$dir/config.json"
```

Choose the absolute checkout, base branch, Orca agent ID, model ID, effort
and limit yourself. Check the installed CLI's `agent installed --json` and
`worktree create --help`. Use an agent that supports the selected model
and effort. The CLI uses ORCA_CLI_COMMAND or orca-ide outside Orca.
Set the limit to two per project for four slots across two projects.
Limits are per ledger. Existing sessions and manually launched workers do
not count. There is no cross-project lock on devices or deployment targets.

In **Bots → + → New bot**, pick the host, provider, model and effort.
Give it [the coordinator instructions](../examples/orca-fleet/coordinator.md),
the absolute kit directory, project slug and original Notion source link.
Ask for a read-only audit of existing work before dispatch. If Hermes is
unavailable as a bot provider, use a regular Hermes chat for Notion and a
supported bot for workers. Keep the bot in preview until the first review.

## 3. Exercise the queue

The coordinator can run these commands from Orca. Use a stable ID per
task, for example a lowercase Notion page ID. Add dependencies first.
Use one lane per shared area. Priority P0 is highest. The kit serializes
each lane and holds dependents until their prerequisites reach done. A finished
change keeps its lane until it is integrated, but no longer uses a worker place.

```bash
export PROJECT=sample
make fleet-add <<'JSON'
{"id":"ui-1","priority":"P1","lane":"web","depends":[],"objective":"Fix the empty list state","acceptance":"Add a regression test and run the web suite"}
JSON
make fleet-backlog
make fleet-dispatch WORKERS=1
```

`fleet-add` also checks the form of the two texts, without a model. The task is added in any case. `check` in the
answer names what is unclear: a placeholder, an acceptance that repeats the objective or names no test or visible
result, a text under three words, or invisible characters. Tasks from a roadmap or from CI are not checked.

Preview starts nothing. To select models manually, leave the model setting blank.
Open one Orca worker per eligible ID in a separate worktree. Have each worker
claim its ID before editing, using its actual worktree handle and branch.
Stop on a failed claim. This records ownership locally without launching anything.

```bash
printf '%s\n' '{"id":"ui-1","state":"running","handle":"worker-a","evidence":"branch feat/ui-1"}' | make fleet-update
```

For automatic dispatch with a configured model, run the following to
create a worktree and start a real worker using your provider allowance.

```bash
make fleet-dispatch WORKERS=1 APPLY=1
make fleet-status
make fleet-pause
make fleet-resume
```

Pause stops future batches. Use Orca to stop a running worker. Resume
allows later batches. Check the worker's result in Orca. Record evidence
using the real commit and checks in place of these examples.

```bash
printf '%s\n' '{"id":"ui-1","state":"review","evidence":"Worker commit and test output"}' | make fleet-update
make fleet-review
printf '%s\n' '{"id":"ui-1","state":"done","evidence":"Reviewer verified the commit and CI checks"}' | make fleet-update
make fleet-report
```

Running and review slots stay reserved until done or blocked. An uncertain
or interrupted launch holds a slot. Inspect Orca for an existing worker and
set running if present. Only after confirming there is no active owner, set
blocked with the reason and then ready to retry. Never discard a worktree
just to release its slot. Keep one release owner. Verify the exact revision
on staging before closing any task whose criteria require deployment.

Take a queued task back with a reason. It becomes blocked and nothing restarts it.
Return it to ready with fleet-update. Withdraw the tasks that depend on it first.
When another finished task did the work of a blocked one, supersede it. It is then
done with the evidence of its replacement, and its dependents can start.
`revision` is optional.

```bash
printf '%s\n' '{"id":"ui-2","reason":"The new list replaces it"}' | make fleet-withdraw
printf '%s\n' '{"id":"ui-3","by":"ui-1","revision":"<full commit ID>"}' | make fleet-supersede
```

When you find a fault in a task in review, or a blocked task has used its automatic repair,
send it back. It becomes ready, and its next worker gets your reason and can read the previous
checkout. An approval ends with this, even if the worker hands in the same change again.

```bash
echo "The empty list still fails on a phone" | make fleet-send-back ID=ui-4
```

It refuses during a pass of the handoff service, which can take as long as your checks, and
while the task is in `handoff-pending.json`. Try again after the pass.

Add `FRESH=1` when you reject the whole approach. The next worker then starts from nothing, also in a
project where repairs [start with the earlier change](#automate-review-and-integration).

## 4. Connect alerts through n8n

Start with a test workflow per source and project. Authenticate incoming
requests using the sender's supported mechanism before processing them.
Use the [Code node example](../examples/orca-fleet/incident.js) after the
webhook. Set its source constant. Test against the sender's actual payload.
It accepts Sentry issue creation/regression, Grafana firing alerts and
Kuma down events. Discard recovery events until independently verified.
Use an authenticated transport to a fixed command on the workstation.
Pass the resulting JSON through stdin. Never interpolate raw webhook
values into a command, path, prompt or project name. For a local test:

```bash
printf '%s\n' '{"source":"sentry","fingerprint":"12345"}' | make fleet-alert PROJECT=sample
make fleet-backlog PROJECT=sample
```

Matching source and ID update one counter. A repeat after completion reopens
the incident. This adapter sends no raw logs. The coordinator needs separate
access to investigate the incident. Review and rate-limit incoming work
before enabling dispatch. No inbound server or credentials ship with the kit.

## 5. Automate from Orca

Create a [scheduled automation](https://orca.dev/docs/cli/automations) for the
bot with this precheck, substituting the kit's absolute path. The check exits
zero only when work can be dispatched. Manual runs may bypass the precheck.

```bash
PROJECT=sample python3 /absolute/path/to/kit/scripts/fleet.py precheck
```

> Check project ownership, read fleet-backlog and preview fleet-dispatch.
> Dispatch only eligible tasks within the agreed scope and cap when enabled.
> Follow the coordinator instructions. Do not deploy.

Use a separate daily review for running tasks, pending reviews, roadmap
changes and stale owners. The precheck cannot see Notion edits by itself.
Run each project's regression suites in its existing CI on changed code.
Use synthetic incidents and a non-production checkout for the first run.
Verify a single worker, a passing regression, a confirmed task update and
no second launch on duplicate input before enabling further automation.

## 6. Supervise regular Hermes workers from an Orca manager

Use this instead of the dispatch-only schedule above. Start with one bot,
one project and a trusted queue. Make a private backup of the project folder.
In its config.json keep repo, base and limit, and set these fields with
the actual local paths, exact bot name and chosen regular Hermes model.

```json
{
  "supervise": true,
  "bot": "Example Engineering Manager",
  "cli": "/absolute/path/to/orca-ide",
  "hermes": "/absolute/path/to/hermes",
  "agent": "hermes",
  "model": "choose-your-model",
  "effort": "medium",
  "daily_workers": 2,
  "daily_managers": 4,
  "stale_minutes": 90,
  "max_turns": 40,
  "run_seconds": 2700,
  "recover_budget": false
}
```

Use a private ROADMAP.md and COORDINATOR.md alongside config.json. Tell the bot
it may use only fleet-dispatch for automatic starts. Identify permitted tests,
the source of priorities and constraints on releases. Avoid conflicting manual
instructions. Preview from the kit checkout. Confirm that only eligible tasks
appear and no manual session already owns them.

```bash
export PROJECT=sample
make fleet-supervise
make fleet-dispatch
```

After approval, register one schedule in Orca. Substitute the exact bot name.
Check existing automations first. Do not register a second copy.

```bash
cli="${ORCA_CLI_COMMAND:-orca-ide}"
"$cli" automations list --json
prompt=$(sed "s/PROJECT_SLUG/$PROJECT/g" examples/orca-fleet/supervision.md | python3 -c 'import os,sys,shlex; print(sys.stdin.read().replace("KIT_PATH",shlex.quote(os.getcwd())))')
check=$(printf 'PROJECT=%q python3 -B %q reserve' "$PROJECT" "$PWD/scripts/fleet.py")
"$cli" automations create --bot "Example Engineering Manager" \
  --name "Engineering review $PROJECT" --runs-in chat --trigger '*/15 * * * *' \
  --precheck "$check" --prompt "$prompt" --disabled --json
"$cli" automations show "$ID" --json
"$cli" automations edit "$ID" --enabled --json
```

Set ID to the returned automation ID before the last two commands. Confirm the
host, bot, prompt and precheck. The precheck reserves one scheduled manager
wake under the ledger lock only for changed events, available dispatch or
stale work. A working manager, an incomplete session list or an unchanged
report skips the wake. A completed batch prompts planning even if the queue
is empty. The manager reports in Orca and independently reviews evidence.
Roadmap changes, external business decisions and checks in staging require
manager action. No automatic merge, deployment or external notification.

Supervised dispatch opens one Orca terminal per new branch, using regular
Hermes one-shot mode with explicit model and effort. The private log path
appears in fleet-report. Treat logs as sensitive. A successful command
moves to review. Failure moves to blocked. An uncertain attempt consumes
a start and retains its slot. Inspect the worktree, terminal and report
before recovery. Never start a second writer based on age alone. A retry
from ready gets a fresh worktree, so recover any needed changes first.

Daily UTC limits count reservations, including failed starts, not tokens,
cost, manual chats or other schedulers. Orca Run Now bypasses prechecks.
Use fleet-supervise for a read-only check. A failed manager delivery can
consume its wake. Inspect Orca run history and follow up in Home Chat if
needed. Pause with make fleet-pause. This leaves running jobs alone.
Disable the schedule in Orca before restoring backed-up settings. Preserve
the live ledger so newer claims and daily usage survive rollback.

### Change project limits

Check current limits, preview changes, then save. Omitted settings stay unchanged.
Use the project slug in place of sample.

```bash
make fleet-limits PROJECT=sample
make fleet-limits PROJECT=sample LIMIT=4 DAILY_WORKERS=unlimited DAILY_MANAGERS=unlimited
make fleet-limits PROJECT=sample LIMIT=4 DAILY_WORKERS=unlimited DAILY_MANAGERS=unlimited APPLY=1
make fleet-supervise PROJECT=sample
```

LIMIT allows 1–12 simultaneous ledger slots, including pending reviews and
uncertain launches. WORKERS can only lower that ceiling for one invocation.
Supervised projects accept 1–100 daily worker starts and 1–48 daily manager
wakes, or the literal unlimited for either. Counts keep accumulating until
UTC midnight even when uncapped. This does not change provider quotas,
worker runtime, schedule, task dependencies or pause settings. Lowering
limits leaves active jobs running. Keep bot instructions consistent with
the saved settings. To restore the original trial limits use

```bash
make fleet-limits PROJECT=sample LIMIT=2 DAILY_WORKERS=2 DAILY_MANAGERS=4 APPLY=1
```

### Configure the supervised worker budget

Each invocation accepts 1–250 turns and 1–14400 seconds. These limits are
independent of daily caps and do not change a running process.

```bash
make fleet-limits PROJECT=sample MAX_TURNS=150 RUN_SECONDS=7200 RECOVER_BUDGET=1
make fleet-limits PROJECT=sample MAX_TURNS=150 RUN_SECONDS=7200 RECOVER_BUDGET=1 APPLY=1
```

Recovery defaults off. Enable it only for isolated local work. After a
recognized Hermes iteration exit, Claude max-turn result or timeout exit 124,
the supervisor starts a focused implementation pass and, on success, a
verification pass. Each starts a fresh conversation on the same branch and
worktree, preserves changes and logs, and consumes another worker launch.
Each pass receives the full budget. One assignment can therefore use three
budgets. A second failure, pause, changed settings, lost ownership or exhausted
daily allowance stops the sequence. Review the task's logs and actual diff
before retrying. The manager should diagnose remaining blockers and separate
independent fixes into smaller tasks. No prior blocked tasks are reopened.

A number `"compute_dollars"` in `config.json` tells the worker how much compute
the task is worth. It is a sentence in the prompt and not a limit.

For an explicitly authorized Opus subscription, install a private copy of
`scripts/fleet_opus.py` as `opus-worker` beside the trusted project config, only
after approval. Set the absolute `hermes` path to that copy, model to `opus`,
effort to `medium` and both numeric budgets explicitly. The launcher checks the
repository, isolated fleet branch and arguments. The provider receives source
and tool context. Exclude secrets, customer information and private sessions.

Set `"runner": "hermes"` in the project's `config.json`. A worker is then Hermes as
the software-engineering profile on Claude Opus, in a sandbox and behind a command
guard ([setup](#run-coding-workers-as-hermes-sessions)). With any other value, or
without the key, no worker starts.

To let workers run JavaScript tests, add `worker-tests.json` beside the copy. The
launcher then links the main checkout's `node_modules` into each worktree and
allows only the listed commands. Workspace packages resolve to the worktree.

```json
{"allow": ["Bash(node_modules/.bin/vitest run:*)"], "note": "Run tests from the repository root with node_modules/.bin/vitest run --root apps/web <file>."}
```

Put no space before `:*`, or the command is refused. Queue one small task first
and read its log: a refused command is listed there.

### Run coding workers as Hermes sessions

A worker gets a fresh session in the locked home `~/.local/share/agent-ops-kit/fleet-coder`:
the software-engineering rules and books, Claude Opus through a bridge of its
own, no fallback, memory, MCP servers, plugins or helpers. `bwrap` starts it in a
sandbox that is empty at first and has no network. The session sees only what is
listed below, and reaches only the model. A hook asks `scripts/fleet_guard.py`
before every tool call. Without the sandbox, the hook or an unchanged guard, no
worker starts. Each start tests its own sandbox first: if Docker, a port of this
computer or a variable of the caller is in reach, it ends there.

**Allow the sandbox.** Ubuntu 24.04 blocks `bwrap` for normal users. Test it:

```bash
bwrap --ro-bind / / --unshare-pid --unshare-net --proc /proc true && echo works
```

On `Operation not permitted` or `Permission denied`, load the profile Ubuntu ships for it:

```bash
cd "$(mktemp -d)" && apt-get download apparmor-profiles && dpkg-deb -x ./*.deb .
sudo install -m 0644 usr/share/apparmor/extra-profiles/bwrap-userns-restrict /etc/apparmor.d/
sudo apparmor_parser -r /etc/apparmor.d/bwrap-userns-restrict
```

Do not install the whole package: it also switches on profiles for unrelated
services. To undo it, run `sudo apparmor_parser -R` on the same file and delete it.

It applies to every program that uses `bwrap`, so try your Flatpak apps once after it.

**Prepare the computer once.** Repeat `fleet-coder` after each kit or Hermes update.

```bash
make claude-bridge-check BIN=/full/path/of/claude   # then name it in .env, see proxies.md
make fleet-bridge-install       # port 3458, a socket for the sandbox, 24 turns; your own chats keep port 3457
make fleet-coder                # preview
make fleet-coder APPLY=1
```

**Switch one project.** Replace the launcher copy, then add two keys to `config.json`:

```bash
folder="$HOME/.config/agent-ops-kit/fleet/sample"
install -m 700 scripts/fleet_opus.py "$folder/opus-worker"
```

```json
{"runner": "hermes", "cache_folders": ["/home/me/.cache/go-build"]}
```

Copy the launcher again after each kit update that changes it. An older copy leaves out
newer settings.

`cache_folders` are existing folders below `~/.cache` that tests may write, none inside another. The
workers get a cache of their own in that place, kept in `fleet-coder/caches/`, so
the first run builds everything once.

**What a worker sees.** All of it is read-only, except its checkout, its cache and
its own session:

- its own checkout, and of the main checkout only `.git` and the root `node_modules`
- `~/go`, `~/.local/bin` and `~/.local/share/fnm`
- what `worker-tests.json` names: folders as `Read(//path/**)` and programs as `Bash(/path/program:*)`
- `/usr`, a few files of `/etc`, Hermes itself, its rules and its books

A reviewer sees only the last line. For any other folder, in the main checkout or
elsewhere, add a `Read` entry. It shows everything in that folder, `.env` files too.
An entry below `/run`, `/var`, `/srv`, `/boot`, `/root`, `/dev`, `/proc` or `/sys`
ends the start. So do all of `/tmp` or `/etc`, a folder that holds the kit's `.env`
or `data`, and a link in place of the checkout's `.claude`. Queue one small task and read its log before you leave it alone.

**No network, no Docker.** A test that needs one of them fails or skips itself.
Install new packages outside first. `/tmp` is memory. `$FLEET_TMP` is a folder on
the disk that goes after a day.

If the folder `~/.local/share/agent-ops-kit/box` exists, a worker sees it too, with
`/dev/kvm`. The box runs tests in a small virtual machine. The empty file
`/run/agent-ops-kit/session-sandbox` tells it that it already runs in a sandbox.

Every session stays in `fleet-coder/runs/<time>-<task>-<process>/` for 30 days.
`fleet-coder/refusals.jsonl` has one line per refused call.

Limits to know:

- All sessions share the kernel and the processors of this computer. The sandbox does
  not stop an attack on the kernel.
- Each session may use 8192 MB of memory, no swap, and 2048 processes and threads. Set
  other numbers with `session_memory_mb` and `session_tasks` in `config.json`. Reviewers
  always have the numbers above. The limit is for one session, so plan for as many as you
  run at once. A program that wants more memory is stopped, and the session goes on.
  `/tmp` counts too, so a session that fills it ends.
- The limits come from your own systemd (version 254 or later, `systemctl --user`). A
  session without them does not start. While it runs, it is `fleet-session-<number>.scope`
  in `agents.slice` ([resource limits](resource-limits.md)).
- Lingering must be on for your account ([how](proxies.md)). Without it your systemd ends
  when you log out, and every session ends with it.
- Test code can read the worker's bridge key and use the model with it. That key
  opens only the workers' bridge.
- A worker can read `.git/config`. Keep no token in the address of a remote. A socket
  in a folder you name stays in reach.
- `refusals.jsonl` is one file for all sessions, and each of them can change it.
- Workers share their cache, so one worker can spoil the tests of the next. The
  tests before a merge do not read it.
- Workers cannot commit. The handoff service collects their files.
- One command may take 30 minutes. Name the usual times in `worker-tests.json`, so
  the worker asks for enough: without a `timeout` a command ends after 10 minutes.
- Hermes only asks the model to finish when 80% of the time is used. The hard stop
  is the launcher's own time limit.

### Runs without your GitHub sign-in

The runs listed below get no GitHub sign-in through `git` or
`gh`. `scripts/git_sign_in.py` sets this for the one run and leaves your own settings alone:

- Git's list of sign-in helpers is emptied, for all addresses and for github.com. Your
  own `GIT_CONFIG_COUNT` entries stay, and these come after them.
- Git asks nobody: `GIT_TERMINAL_PROMPT=0`, an empty `GIT_ASKPASS`, no `SSH_ASKPASS`.
- Git over SSH fails, for every address: `GIT_SSH_COMMAND=false`. It wins over `GIT_SSH` and `core.sshCommand`.
  `SSH_AUTH_SOCK` is removed, so no program finds your SSH agent through it.
- `gh` gets an empty, read-only folder for its settings, no `GH_TOKEN`, `GITHUB_TOKEN`,
  `GH_ENTERPRISE_TOKEN` or `GITHUB_ENTERPRISE_TOKEN`, and no way to the desktop's
  keyring. These runs do not find the desktop's session bus by its address, so `systemctl --user` and
  `systemd-run --user` fail in them.

It covers coding workers, reviewers that use `fleet_review.py`, specialists, company roles, `check-patch`, all steps
of `staging-runner`, `make knowledge-learn`, `make understand-update`, `make kit-eval` and
the `claude` program that each of the two Claude bridges starts. `staging-runner` keeps the block that was built before its first step, also if
somebody fills the empty folder of `gh` meanwhile, so that the way back always runs.

**Run from a read-only copy.** An agent that may change your kit checkout could also
change what starts the next worker. So the operator can keep a clean copy that nobody
writes to, and install from it. `KIT_CHECKOUT` names the checkout with your `.env` and
`data/`, which the copy does not have.

First make the new copy beside the place where it will run. Name the commit you reviewed by its full ID:

```bash
copy="$HOME/.local/share/agent-ops-kit/kit-copy"
commit=0000000000000000000000000000000000000000     # the full ID of the commit you reviewed
ready=
git clone -q https://github.com/NorkzYT/agent-ops-kit.git "$copy.new" &&
  git -C "$copy.new" checkout -q --detach "$commit" &&
  [ "$(git -C "$copy.new" rev-parse HEAD)" = "$commit" ] &&
  git -C "$copy.new" log -1 &&
  chmod -R a-w "$copy.new" &&                       # nobody writes to it
  ready=yes && echo "The new copy is ready."
```

Go on only if it says that the copy is ready and shows the commit you reviewed. If not, nothing has changed for the
copy in use. Remove the new one with `chmod -R u+w "$copy.new"; rm -rf "$copy.new"`, correct `commit` and start again.

Then put it in place, in the same shell. This does nothing if the new copy is not ready. The old copy, if there is one,
is deleted only after the new one has its name:

```bash
if [ -n "$ready" ]; then
  ready=
  if [ -e "$copy" ]; then mv -T "$copy" "$copy.old"; fi &&
    { mv -T "$copy.new" "$copy" || mv -T "$copy.old" "$copy"; } &&
    if [ -e "$copy.old" ]; then chmod -R u+w "$copy.old" && rm -rf "$copy.old"; fi
  git -C "$copy" log -1                             # the copy that runs from now on
fi
```

Install from it:

```bash
export KIT_CHECKOUT=/full/path/of/your/checkout
make -C "$copy" fleet-bridge-install                # the workers' bridge runs the copy's code
make -C "$copy" fleet-coder APPLY=1                 # sandbox, guard and rules come from the copy
install -m 700 "$copy/scripts/fleet_opus.py" "$HOME/.config/agent-ops-kit/fleet/sample/opus-worker"
install -m 700 "$copy/scripts/fleet_review.py" "$HOME/.config/agent-ops-kit/fleet/sample/review-patch"
PROJECT=sample make -C "$copy" fleet-handoff-install
```

Both installs refuse a folder without the kit's scripts or without a `CLAUDE_MAX_PROXY_API_KEY`
line in its `.env`, so secrets do not go into a wrong one.

`make -C "$copy" claude-proxy-install` does the same for your own bridge. The full-shell
proxy itself stays in the checkout, because it is built there. A worker also starts
through whatever calls `fleet-dispatch`: a schedule, a bot or your own `make`. Use the
path of the copy there too, because the supervisor of that worker is the
`fleet_supervisor.py` beside it.

`fleet-bridge-install` says that the bridge started only after it answers. Otherwise it
fails and names the log.

**Before an update of the checkout** look for variables of the block in the `.env` files of Hermes, because jobs that
run from the checkout get the new code with the update, and specialists, company roles, `make knowledge-learn` and
`make understand-update` do not start with one of them. In the checkout, with the full ID of the new commit:

```bash
commit=0000000000000000000000000000000000000000     # the full ID of the commit you reviewed
git fetch -q origin
GIT_NO_REPLACE_OBJECTS=1 git show "$commit:scripts/git_sign_in.py" | python3 -I - --env-files
```

It looks at `.env` and `.op.env` in `~/.hermes` and in each profile, at `~/.hermes/hermes-agent/.env`, and at the `.env`
in `HERMES_AGENT_DIR` if that is set. It changes nothing and prints each file with the names it sets, never a value.
Only the line `No .env file of Hermes sets a variable of the block` counts as clean. No output or any other output,
for example because Git did not find the commit, is not a clean result. Remove the lines it names before you update.

**After an update of the kit** install again, or worker and reviewer sandboxes keep the old version and a
running bridge keeps the old code. A restart of a bridge ends the answers that are being written.

If you run from a read-only copy, renew the copy first. A plain `make` in your checkout would install from the
checkout again, which agents can change. So run the three blocks of "Run from a read-only copy" above again, with the ID
of the new commit.

Without a copy, run `make fleet-coder APPLY=1`, `make fleet-bridge-install` and `make claude-proxy-restart`.
If you use the Kanban workflow, run `make hermes-dev-workflow-apply` too: an older checkout lease
takes these runs for possible writers and refuses.

Before that, put `CLAUDE_BIN` and `CLAUDE_BIN_VERSION` into `.env` ([how](proxies.md)): without them the workers' bridge
does not start, also after a mere restart. Run `make fleet-pause` for each project and wait until no worker or reviewer
runs, because a session that starts while `fleet-coder` writes its files can fail. `make fleet-resume` ends the pause.

**Look at your own adapters first.** A step of `staging-runner` or `check-patch` can fail if it needs a
private fetch over HTTPS or any fetch over SSH, a user service over the session bus such as
`systemd-run --user`, rootless containers, or a sign-in that is kept in the desktop's keyring. Do that work in a job that is
approved to have the sign-in.

**This stops mistakes, not a program that wants the sign-in.**
This block is not a security boundary. Other sign-in routes stay open.
Agents can still sign in to GitHub by other ways. Outside the worker sandbox, a program
can remove these settings or read the files of your sign-in. It also does not cover:

- `~/.netrc`, a token in a remote's address, and SSH keys that a program other than `git` uses
- a token in `http.extraHeader` or an address rewritten by `url.<base>.insteadOf`, in any Git settings,
  also your own `~/.gitconfig`
- a run that unsets the `GIT_CONFIG_*` variables, for example with `unset $(git rev-parse --local-env-vars)`:
  a `store` or `cache` helper then answers again
- a token in a `.env` file of Hermes or in a startup file of your shell. Hermes reads `~/.hermes/.env` and
  `~/.hermes/hermes-agent/.env` after the start, and what is in there can win. With a profile it reads the `.env`
  in the folder of that profile in place of the first. Keep none of the four tokens in any of them. The worker and
  reviewer sandboxes do not start when they can see one of the first two, and they do not show the profiles.
  Specialists, company roles, `make knowledge-learn` and `make understand-update` do not start when a `.env` or
  `.op.env` that Hermes would read sets a variable of the block, also an empty one. The error has the name and no value.
  Specialists and company roles use only the
  profiles below `~/.hermes`, also if `HERMES_HOME` names another folder
- other files and variables with a sign-in, programs that do not use `git` or `gh`, and everything outside the
  runs listed above
- agents that Orca starts: your chats, automations, manager visits and `make fleet-dispatch`
- Claude Code sessions of the service from `make claude-proxy-install`
- jobs that may push: `publish.py`, `work_push.py` and the company backup keep their sign-in

If a start ends with `This folder must be empty`, look at what is in
`~/.local/share/agent-ops-kit/no-github-sign-in` and remove it.

### Optional manager handoffs

Use one Orca Home Chat per role. In the project's private fleet directory
create `managers/handoffs/`, `managers/TEAM.md` (role ownership),
`managers/DECISIONS.md` (owner decisions), `managers/HANDOFF.md` (request,
evidence, acceptance check and constraints) and `managers/team.json`.

```json
{"enabled":true,"business":"Example Business Manager","marketing":"Example Marketing Manager","timezone":"America/New_York"}
```

Whoever runs the services can write `operator-to-<role>-<topic>.md`. The role
answers it like any other request.

Engineering uses the existing fleet bot. Preview from the kit root.

```bash
make fleet-team-status PROJECT=sample
```

Back up the existing Engineering automation. In Orca, edit it in place and
create one automation each for Business and Marketing. Use the bot's own
model, run in Home Chat every 15 minutes and use a 60-second precheck
timeout. Stagger the three checks by five minutes. For each role use the
following precheck with its lowercase role, project and absolute kit path.

```bash
PROJECT=sample python3 -B /path/to/kit/scripts/fleet_team.py business --reserve
```

To run a schedule on Claude instead of the bot's own agent, edit it in place.
Each run starts a new conversation in the bot's folder and posts to its chat.

```bash
"$cli" automations edit <id> --agent claude --model claude-opus-5-6 --effort medium --runs-in new --results-to chat
```

Orca starts Claude without permission prompts. First add
`scripts/claude_guard.py` as a `PreToolUse` hook for `Bash` in the bot folder's
`.claude/settings.local.json`, run by the Hermes venv Python with `|| exit 2`.
It refuses the commands Hermes refuses in unattended runs. For the bot's chats,
pick `custom:claude-hermes:<model>`, the only Claude entry in the picker.

Use `examples/orca-fleet/team-review.md` with ROLE and PROJECT_SLUG replaced.
For Engineering append its existing supervision prompt. Verify all three
while disabled before enabling. Keep only one Engineering schedule.
Business and Marketing review once daily on the first available check from
09:00 in the configured time zone. Monday's Business review includes the
weekly summary. Engineering also revisits an empty queue once daily from 09:00.
All roles share the existing UTC manager cap, pause and supervision switches.

Use filenames such as `marketing-to-engineering-signup.md` and
`marketing-to-engineering-signup.reply.md`. A nonempty reply at least as
recent as the request acknowledges it. Changed content wakes the recipient
or returns a reply to the sender. Only hashes and filenames enter the ledger.
A reservation records delivery intent before Orca starts the chat. If delivery
fails, check the bot and its last reservation under `state.json` → `team`
and manually request the missed review once. Run Now bypasses prechecks.
Disable all three schedules before restoring the original Engineering schedule.

### Optional local staging integration

For projects that authorize staging, keep an operator-reviewed executable
`staging-runner` (mode 0700) and `integration.json` in the private fleet
directory. Keep both outside worker checkouts. The adapter runs with the
operator's permissions. Never generate its commands from tasks or handoffs.

```json
{"branch":"integration/example","worktree":"/absolute/path/to/integration"}
```

The coordinator verifies ownership, applies reviewed changes to the separate
integration branch and runs targeted tests before committing. Give that
coordinator a project-specific staging instruction in place of the default
no-deployment rule. Preserve worker restrictions. Preview with the full commit ID.

```bash
REVISION=$(git -C /absolute/path/to/integration rev-parse HEAD)
make fleet-candidate PROJECT=sample REVISION="$REVISION"
make fleet-candidate PROJECT=sample REVISION="$REVISION" APPLY=1
```

The adapter receives a step and the pinned commit ID in the integration
worktree. Implement `prepare` for regression tests, local image builds,
current-state inspection and recovery preflight without switching services.
Persist the exact recovery revision privately. Implement `switch` for the
local staging change, `verify` for image identity, health and browser tests,
and `recover` to restore and verify the previous deployment. Exit nonzero
on failure. Scope every command to local staging and reject environment drift.
The kit enforces branch, repository, cleanliness, pause and a per-project
lock. The adapter owns environment isolation and restoration.

Inspect `candidate.json` after each run. The team precheck reports terminal
results once per manager. Record evidence by roadmap ID, distinguishing
local tests, staging results and production release. The same verified SHA
is a no-op. Reconcile interrupted runs and recovery failures against actual
service state before archiving the receipt and retrying. Pausing prevents
new switches and does not interrupt an active recovery.

For an Opus project with an ignored `.claude/hooks/guard_bash.py`, review the
hook and set `guard_sha256` in the private config to its SHA-256 digest.
The adapter copies only the pinned guard into each isolated worktree before
Claude starts. A digest mismatch or conflicting destination stops launch.

## Reconcile a private roadmap

Use this optional check with the team Engineering precheck and a verified
integration worktree. Keep one dispatcher per task. If Hermes Kanban already
dispatches an item, leave it there. The fleet reads its own ledger only.

In the private project folder create an owner-only `roadmap.json` (mode 0600).
Use stable outcome IDs and existing ledger task IDs. For example,

```json
[
  {"id":"export","title":"Export results","owner":"engineering","tasks":["parser"],
   "next":{"id":"export-test","depends":["parser"],"lane":"reports","priority":"P1",
           "objective":"Add local export coverage","acceptance":"Round trip a synthetic file"}},
  {"id":"pilot","title":"Pilot interviews","owner":"business","gate":"Consent and interviews required"}
]
```

Preview before setting `"roadmap": true` in the project's private `config.json`.

```bash
make fleet-roadmap PROJECT=example
make fleet-team-status PROJECT=example
```

Only put reviewed local engineering assignments in `next`. List every prerequisite
in `depends`. The Engineering reservation adds that assignment once after all
prerequisites are done with recorded evidence. The manager still owns review and
dispatch. A dirty checkout or mismatch between the integration branch and the
verified staging receipt stops automatic additions and fleet dispatch. Record
the full `accepted_revision` and `evidence` on an outcome after review. Verification
applies to that revision only. Gates stay open until explicitly reconciled.
The report checks recorded evidence for presence. A reviewer must assess its quality.

Compare the revision, counts and eligible IDs in `team.engineering.reasons.roadmap`
from the reserved ledger snapshot with live `make fleet-roadmap` output.
Have the manager inspect missing worktrees,
record blockers and reconcile eligible successors. An unchanged review batch gets
two extra reminders after 30 and then 60 minutes, subject to normal caps and busy
checks. Investigate `exhausted` manually. No retry resets ownership or launches a
second copy. Disable the check by removing the config flag. Existing tasks remain.

### Launch eligible work at review time

For an existing supervised roadmap with automatic worker approval, set
`"dispatch_verified": true` in the private `managers/team.json`. The scheduled
Engineering precheck with `--reserve` can now launch eligible tasks before
the manager replies. The model, concurrency limit, daily caps and baseline
checks still apply. This may consume subscription usage. Preview calls and
other roles never dispatch. Remove the flag to return to manual dispatch.

Have Engineering read `review-now.json` in the fleet folder at each wake.
It records the observed Git tip, candidate and publication receipts, planned
work, launch results and outstanding states. Check current Git and ledger
state again before acting. Resolve any launch error against active terminals
before retrying. Only a reviewer may accept changes and close tasks.

### Automate review and integration

Use this option only with trusted supervised workers, an isolated integration
worktree and explicit approval for subscriptions, staging and branch publication.
The service executes tests with your workstation permissions. Keep the private
fleet folder outside Git and restrict it to your user. Set `dispatch_verified`
to false in `managers/team.json` and give Engineering ownership of planning,
blocker investigation and evidence. Remove competing publishers and launchers.

Create `handoff.json` alongside the existing integration and roadmap files.

```json
{"enabled":true,"prefixes":["src/"],"extensions":[".py"],"repair_once":true}
```

Provide three reviewed operator adapters in the same folder. Give them mode 0700.

- `review-patch` reads a JSON assignment and diff on stdin and emits JSON with
  boolean `accept` and a nonempty `reason`. Optional `context` in the policy maps
  task IDs to approved base file paths. `project_rules` holds the first 20,000 characters of the
  project's `AGENTS.md`, or else `CLAUDE.md`, as it was before the change. `hints` is a list
  that `scripts/fleet_hints.py` writes without a model: tests the change deletes, skips or takes an assertion
  from, invisible or direction-changing characters it adds, and a
  worker that ran no test after its last edit. The last one needs `"runner": "hermes"`, because the other
  runner keeps no session. It blocks nothing and can miss things. The example below asks the
  software-engineering profile on Opus in a fresh locked session that can read its
  books and nothing else. It needs the sandbox, bridge and home from
  [this setup](#run-coding-workers-as-hermes-sessions). A busy bridge or an
  unclear answer is an error, and the change is not accepted. To ask GPT when the
  Claude limit is reached, add `review.json` with `{"after_quota": "gpt-6.2-sol"}`,
  only where both cloud providers are authorized. A model favours work of its own family, so
  `{"judge": "gpt-6.2-sol"}` makes that GPT model the reviewer from the start, at medium effort through
  CLIProxyAPI. Claude is then never asked, and a failed judge is an error. On both
  GPT routes a cut-off answer, or one from another model, is an error too. Keep the previous
  `review-patch` under another name to go back.
- `check-patch` reads a JSON list of task IDs and runs focused tests against
  the staged integration tree. Require a nonzero exit on failure. The service's
  own commit skips the project's Git hooks, so run their checks here too.
- `publish.py` must check the verified candidate, repository and permitted draft
  branch, push only fast-forwards and verify the remote SHA before writing
  `published.json` with its `revision`. Make repeat calls idempotent.

```bash
folder="$HOME/.config/agent-ops-kit/fleet/sample"
install -m 700 scripts/fleet_review.py "$folder/review-patch"
make fleet-handoff-install PROJECT=sample
systemctl --user status agent-ops-handoff-sample.timer
tail "$folder/handoff.log"
```

Install `review-patch` again after a kit update. An older copy does not tell the reviewer what `project_rules` and
`hints` are. What a reviewer reads belongs to the approval, so a waiting change is reviewed again, and an approval
you gave before the update has to be given again.

The timer checks three minutes after each run. It preserves worker checkouts,
blocks unsupported patches, holds the lower priority one of two that share a file, keeps the files of a
held change reserved until it merges, caches review decisions and can
queue one repair for a rejection. It invokes the existing staging adapter,
retries failed preparation once and closes tasks only after verified publication.
The service then dispatches eligible tasks under the existing limits.
Inspect `handoff-status.json`, `handoff-pending.json` and `handoff-alert.json`.
After two unchanged failures the service waits for intervention. Reconcile
the live deployment and Git state before archiving an alert and retrying.
An interrupted switch or failed recovery needs operator investigation.

With `repair_once`, a failed `check-patch` returns a single change to its worker
once with the last lines of `handoff-check.log`. A second failure blocks the task. The last failed
check stays in `handoff-check.failed.log`.
When another release has since changed the same files, Git combines edits in
different places, and the review and all checks run on the combined change.
Only the files on disk in the worker's checkout count, not what its commits hold.
A checkout in which a worker left a second Git repository is refused before Git looks at its files, because that
repository's settings can name a program and Git would start it outside the sandbox. The reason names the folder. Look
at it yourself before you remove it. Submodules and bare repositories that the project itself has are no fault.
Some build tools leave clones in the checkout, for example CMake in `_deps`, SwiftPM in `.build`, Terraform in
`.terraform/modules` or pip in `src`. Such a checkout is refused too, also if Git ignores the folder. Let the tool work
in `$FLEET_TMP`, which is on the disk, or in a folder of `cache_folders`. Not in `/tmp`: that is memory and counts
against the limit of the session.
A checkout that cannot be searched is refused in the same way. If the search takes more than 15 seconds, or a Git call
takes too long, the task waits for the next pass and is refused the third time in a row. Other tasks go on.
Changes inside a submodule of the integration checkout are not seen, because Git would start what its settings name.
Edits that collide, and changes outside the allowed files, are never integrated
and get the same single correction. To allow exact extra
files for one task, list them in handoff.json as `"files": {"task-id": ["path"]}`.
A listed file may sit in a hidden folder, or stay executable if it already was.
It may also have up to 2,000,000 bytes instead of 512,000, but the patch limit stays at 120,000 bytes.
Every worker's prompt names the allowed file types, folders and extra files, read from the same settings, and
the limits of one change.
The prompt also says to stop and name what is missing or contradictory instead of guessing. Whether that sentence
helps is not yet measured.
A worker that changes no file is blocked. The evidence then ends with its own report, which nobody checked.
To hold sensitive changes for yourself, add `"approval": ["migrations/"]`. A
reviewed change under such a path waits until you run
`make fleet-approve PROJECT=sample ID=task-id`. A company can let its chief executive
sign these off. See [the company page](company.md#changes-that-wait-for-you).
If your adapters prove something other than staging and publication, name it in
`"verified": "the complete local test suites"`. The evidence then says so.
A failing batch is searched for the change that breaks it. That change returns
to its worker if it also fails alone, and the rest of the batch continues.
A worker that runs out of its turn or time budget is also continued once in a new
checkout that can read the previous one. After that it stays blocked for review.

A repair starts from the current files, and its worker makes the earlier change again. With `"carry": 0.5`
in handoff.json, half of the tasks start their repairs with that change already in the new checkout. The task
ID decides which half, so you can compare both. Use 1 for all tasks. Files the task may not change and agent
instructions such as `AGENTS.md` are left out, and a change that collides with a newer release is not placed.
`carried` in the ledger says what was placed, or why nothing was. A repair that hands in exactly what was
placed is blocked with its worker's report instead of being reviewed again, unless files were left out, the
earlier worker had not finished or your checks had refused the change. Checks can fail by chance, so they then
run a second time.

### Check what depends on a change

A change can break code in files it does not touch. Only the project knows its packages, so this belongs in its own
`check-patch`. A pnpm workspace, for example, can type-check each changed package and all packages that use it.
`...[HEAD]` selects them, because the reviewed change is staged on top of `HEAD` while the check runs:

```bash
pnpm --filter "...[HEAD]" --if-present run typecheck
```

Without such a tool, run the type check of the whole repository. The kit does not do this for you.

### Repair failed CI

The handoff service can watch CI for the commit it published. It needs an
authenticated `gh` with read access to Actions, or write access for `rerun`
below. Have `publish.py` include `at` (Unix seconds) in `published.json`, then
add `ci` to `handoff.json`.

```json
{"ci":{"repository":"example/sample","workflow":".github/workflows/ci.yml"}}
```

Each failing step queues one P0 repair in the `ci` lane. The worker reproduces
the step locally. The normal review, staging and publication steps still apply.
The prompt has the job and step names and up to five failing tests that the log of the job names, as data.
Nothing else of the log reaches it. A step gets two repairs until CI passes again. An unfinished or blocked repair prevents another.

CI also fails when only the machine is broken, for example because a port is
taken. Add `"rerun":true` inside `ci` to have GitHub repeat the failed jobs of a
run once before a repair is queued. It is off by default, because every second
try costs minutes on rented runners and delays the repair of a real failure. If
GitHub refuses, the repair is queued at once. `make kit-incidents` shows steps
that only pass on the second try as `flaky`, so a bad machine stays visible.

If CI takes longer than the gap between publications and the workflow cancels
superseded runs, no commit ever gets a result. Add `"hold":true` inside `ci` to
keep reviewed work back while CI runs on the published commit. The next
integration then batches everything that is ready. If CI fails, only changes in
the `ci` lane merge until it passes. An interrupted, stalled or unavailable run
holds nothing. Workers keep running meanwhile, but a change that waits keeps its
lane.

If the repair is blocked or its two tries are used up, nothing merges. To go on,
rerun the job on GitHub if the failure was a fluke, queue your own repair in the
`ci` lane, or set `hold` to false.

Inspect `ci-status.json`. Engineering wakes once for each new report of
`failed`, `interrupted` (jobs were cancelled or lost, none failed), `stalled`
(two hours without a result) or `unavailable` (five failed reads), and again when
a repair is blocked. Interrupted runs and exhausted repairs need an operator. The
service never edits a workflow, and repeats a run only with `rerun`. Make
`check-patch` run the same command as any CI step that staging does not cover, so
a repair is proven before publication.

```bash
make fleet-pause PROJECT=sample
systemctl --user disable --now agent-ops-handoff-sample.timer
```

Pausing prevents new launches. Let any active staging transaction finish.
