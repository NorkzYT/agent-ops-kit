# Run a project as a company

One sentence becomes a company of agents for a project. They decide between
themselves and build. You keep direction, releases, spending and anything public.

```bash
make company PROJECT=sample REPO=/srv/sample BASE=integration/sample \
  MISSION='Help small shops plan their stock'
make mission PROJECT=sample MISSION='Help small shops plan their stock' APPLY=1
make company-status PROJECT=sample
```

The first command creates the private project folder, the org chart in
[Paperclip](paperclip.md), the Orca schedules and a service that answers
decisions every three minutes. The second lets specialist profiles turn the
mission into goals and tasks. Repeating either adds nothing twice and keeps your
files. `REPO`, `BASE` and `MISSION` are needed the first time only. `BASE` is an
existing branch, and workers start from it.

The command prints what is left for you:

- **Bots to create.** Orca only lets you create a bot by hand. One Engineering
  Manager is enough. Add Business and Marketing bots if you want to chat with
  them, and name them in `managers/team.json`.
- **Missing adapters.** Automatic review, merge and staging start once the
  [operator files](orca-fleet.md#automate-review-and-integration) exist. Until
  then the company plans and decides, and you integrate.

## Who decides

| Role | Hermes profile | Decides or advises on |
|---|---|---|
| Chief Executive | `strategy` | priorities, disagreements, anything nobody else owns |
| Chief Technology Officer | `software-engineering` | architecture, technical risk, release readiness |
| Chief Financial Officer | `business` | costs, margins, budgets |
| Product | `strategy` | what customers see, scope, wording |
| Security | `security-reviewer` | security, privacy, abuse |
| Operations | `leadership-teamwork` | reliability, onboarding, incidents |
| Sales, Support | `offers-sales`, `negotiation-communication` | offers and objections, customer help |
| Engineering, Business, Marketing | your Orca bots | their own work |

A role without a bot is answered by the service, so you do not need a bot per
role. A question to the chief executive goes to up to four departments first.
Then the chief executive rules, and the sender's manager wakes with the answer.
Install the profiles with [Profiles and teams](profiles-and-teams.md).

These always come to you: releases and merges to main, a change of mission or a
new roadmap area, spending, anything public, legal matters, outside accounts and
credentials, irreversible changes to real data, live payments, and accepting a
known security risk. The manager asks once, with options and a recommendation.
The question also appears as an issue on the Paperclip board.

## Specialists

Before a role answers, advises or judges a change, it may ask up to three specialist profiles of any
department one narrow question each. They see only that question and cannot act or ask others. The role
still decides, the reply names who was asked, and a specialist that does not answer never holds it up.

Your Orca bots ask with:

```bash
make fleet-consult PROJECT=sample                          # who there is
echo "Is a yearly plan worth it?" | make fleet-consult PROJECT=sample TO="strategy offers-sales"
```

A bot's question has at most 2,000 characters, and a project can ask 20 a day. Every installed profile
the chat router offers can be asked, except workers, reviewers, `fleet-*`, `local-*` and `*-private`
profiles, and those that still have the default `SOUL.md`.

## Your part

```bash
make company-status PROJECT=sample            # what needs you, release state, roadmap ideas
make fleet-approve PROJECT=sample ID=task-id  # accept one change that waits for you
make fleet-pause PROJECT=sample               # stop all launches and answers
```

After 08:00 each day the chief executive reviews the project. It gives at most
three directions and rewrites `managers/OWNER.md`. What needs you is updated on
every pass. Roadmap ideas come weekly, each with its evidence. Decisions are kept in `managers/COMPANY.md`, your own
answers word for word in `managers/DECISIONS.md`.

Put what every role must know in `managers/BACKGROUND.md`: what is live, what was
learned, what must wait and what may never be public. Up to 6,000 characters are read.

## Changes that wait for you

List path prefixes in `handoff.json`. A reviewed change that touches one is held
until you approve that exact change. An edit afterwards needs a new approval.

```json
{"approval":["migrations/","src/payments/"]}
```

To let the chief executive do this, add `"approves": true` to
`managers/company.json`. The technology and security heads then each judge the
exact change, and the chief executive rules:

- **Approve**, only if both accept. The change merges into the integration branch
  after the full checks. That is not a release.
- **Return.** The worker gets the reason, like after a rejected review.
- **Ask you**, if the merge itself would lose real data, start live payments, cost
  money, publish something or accept a known security risk. You also get a change
  the company could not decide in three tries.

Before that, the engineering manager checks the change and writes what was run to a note in `managers/evidence/`.
Nobody judges a change without the note for exactly that version, and your page names the missing file.
A note over 12,000 characters, or with a possible secret, counts as missing, and the page says why.
The secret scan is the one of [work-push](work-push.md#set-up), so this needs gitleaks. Write a checksum
as `sha256:<value>` if the scan takes it for a key.
All three see the task, the diff, the reason of the independent review, this note and the end of the worker's own
report. Both count as claims and not as proof.
They read the exact text that the merge service saved with its review. The sign-off starts no Git, because a worker's
repository can name programs in its settings. The merge service compares the worktree with that text again before it
merges. After a kit update, a held change waits until the running service has saved its text.
Your page then lists only the changes sent to you. Each outcome is in
`managers/COMPANY.md` and on the board. You can still approve any held change yourself.
Repeat `make company PROJECT=sample` once, so the managers get the current rules.

This works only if `provider` is not `claude-max`. That provider gives a role a full shell, and a role that
judges a change reads text nobody has checked yet. With it, every held change waits for you as before.
The setting alone does not close that shell: the profile must not fall back to `claude-max` either (see [Settings](#settings)).

## Signed-out checks

The company can watch that private addresses stay closed to strangers. List the hosts in
`managers/company.json`, for example `"check_hosts": ["api.example.com"]`. Only you set
this, and without it nothing is checked. The roles keep the list in `managers/checks.json`:

```json
[{"name": "customers", "url": "https://api.example.com/customers", "expect": 401, "why": "customer data"}]
```

Each of up to 10 checks is one plain GET every six hours, without signing in and without
following redirects. Only the status is kept, in `managers/CHECKS.md`. Trouble seen on two
passes in a row, a wrong status or no answer, goes to the chief executive once until it recovers.
Only `https`, a listed host and a plain path are allowed: no port, query or sign-in.

## What the board shows

In [Paperclip](paperclip.md) an agent's instructions page shows the prompt its role really gets, the
profile and model that answer, and the files to edit. For a role with an Orca bot it shows the prompt of
the scheduled review. The kit writes these pages, up to three per pass, when something changed. An edit
on the board changes nothing. If the board or Orca does not answer, a later pass tries again.

## Settings

`managers/company.json` holds `enabled`, `provider`, `model`, `timezone`,
`approves`, `check_hosts` and the optional `daily_answers`.
The default is `claude-hermes` with `claude-sonnet-5-6`, and `approves` is off.
`claude-hermes` gives a role only the tools Hermes offers it, `claude-max` a full shell. A company made before
this default still names `claude-max`, so change it there. Also take the claude-max proxy (port 3456) out of
`fallback_providers` in the Hermes profiles of all roles and specialists, or Hermes uses it when
`claude-hermes` is busy.
The service gives at most 150 answers per project and day. Set `daily_answers` to a whole number from 1 to 1000
to change that for one project: a higher number counts as 1000, any other value as 150.
When the limit stops an answer, your page says so and how many
notes wait, until midnight in `timezone`. With [kit watch](owner-messages.md) you also get this once a day in Orca.
Sign-offs of held changes do not count, each exact change gets three tries instead. Reports and task text
go to that provider, with `approves` also the full diff, worker's report and evidence
note of held changes, so choose one the project allows. The company never widens what
a worker may do.

```bash
tail ~/.config/agent-ops-kit/fleet/sample/company.log
systemctl --user disable --now agent-ops-company-sample.timer
```
