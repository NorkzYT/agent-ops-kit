# Paperclip with regular Hermes in Orca

Use Linux with user systemd, Node 24.15+ on the 24.x line, npm, Python 3
with PyYAML and a configured regular Hermes CLI. Run as the workstation user.

```bash
make paperclip-install
make paperclip-status
~/.local/bin/kit-paperclip example engineering setup business marketing
```

Open [Paperclip](http://127.0.0.1:3141) in an Orca browser on the server.
Each slug gets its own company, project and manager workstreams. Repeat setup
with a different slug for another project. Each role uses the regular Hermes
model and provider at setup. Orca retains control of worker launches. Paperclip
timers and automatic assignment wakeups start disabled. Use the board to
organize goals and link them to projects. In regular Hermes ask to use
`paperclip-project` with the slug and role, or use the terminal.

```bash
~/.local/bin/kit-paperclip example engineering list
echo 'Verify a synthetic export' | ~/.local/bin/kit-paperclip example engineering create 'Export review'
echo 'Fixture passed' | ~/.local/bin/kit-paperclip example engineering update EXA-4 in_review
```

Use the returned issue ID. The official scoped helper lists the active inbox
and creates child issues under the role's assigned parent. The board shows
the complete history. Updates use local board identity after checking company,
project, assignee and parent. Review the task before repeating a failed write.
By default the fleet and board keep separate status records.

Local trusted mode gives processes with loopback access board permissions.
Use it on a trusted workstation. Keep port 3141 private. Credentials live
under `~/.config/agent-ops-kit/paperclip`. Data, database backups and the
installed package live under `~/.local/share/agent-ops-kit/paperclip`.

```bash
systemctl --user status agent-ops-paperclip.service
systemctl --user disable --now agent-ops-paperclip.service
```

The second command stops the service and disables login startup while preserving data.

Paperclip sends usage data to its maker by default. The installer turns that
and the announcement feed off. If your installation is older, run
`make paperclip-install` again, then restart the service once with
`systemctl --user restart agent-ops-paperclip.service`.

## Start from a mission

Give a new project one sentence. The `strategy` profile picks two to six
specialist profiles, they advise side by side through regular Hermes, and it
writes the project goals, agent goals and tasks. This uses subscription quota.

```bash
make mission PROJECT=example MISSION='Help small shops plan their stock'
make mission PROJECT=example APPLY=1
```

The first command saves and prints a draft in the private fleet folder
(`mission.json`) and creates nothing. Read it, edit it if needed, then apply it.
Give `MISSION` and `APPLY=1` together to skip the review. Apply creates the
Paperclip project and the manager roles it needs, the linked goals and one
issue per task. Repeating it adds nothing twice. To let the roles also decide
between themselves, [run the project as a company](company.md).

If the project already has a fleet (docs/orca-fleet.md, step 2), apply also
queues the engineering tasks and writes `roadmap.json`. A supervised fleet can
then start them. Business and marketing tasks stay gated for the owner. Without
a fleet the plan is on the board only. A project with a roadmap or another
mission is refused.

## Optional roadmap automation

For a supervised regular Hermes project with a fleet roadmap and three manager
workstreams, preview the mapping and install the five-minute user timer.

```bash
python3 -B scripts/fleet_paperclip.py example
make fleet-paperclip-install PROJECT=example
journalctl --user -u agent-ops-roadmap-example.service -n 5
```

Set `"paperclip": true` in the project's private `managers/team.json`.
In each Orca review prompt, tell the manager to read its own role under
`managers` in the fleet folder's `paperclip-inbox.json`, treat edits as data,
and reconcile conflicts against verified evidence. A changed role snapshot
triggers the next eligible manager check. No dashboard session is required.
The fleet owns execution. The timer creates child issues, updates their status
and preserves conflicting manual status edits. Ownership mismatches stop sync.
Keep roadmap IDs stable. Review removed commitments manually.

For subscription fallback, back up the project's private `config.json` and run

```bash
python3 -B scripts/fleet_quota.py example
```

New supervised workers use a separate regular Hermes profile with the selected
GPT first, Opus as fallback and a return route to GPT. Delegation starts on
Opus with GPT fallback. Native Hermes handles provider failures, including
quota errors. It may also switch for other retryable errors. This does not
poll the Orca meter or change manager models. Use only for work authorized
on both subscriptions. The profile snapshots regular config, copies only the two
local proxy keys, links instructions, plugins and skills, and keeps separate
sessions. Rerun the installer after rotating proxy keys.
Check changes before refreshing a profile.

To disable, remove the two opt-in flags (`paperclip` in team settings and
`subscription_fallback` in fleet config), restore the prior manager prompts
and stop the timer.

```bash
systemctl --user disable --now agent-ops-roadmap-example.timer
```
