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

## Your part

```bash
make company-status PROJECT=sample            # what needs you, release state, roadmap ideas
make fleet-approve PROJECT=sample ID=task-id  # accept one waiting change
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

## Settings

`managers/company.json` holds `enabled`, `provider`, `model` and `timezone`. The
default is `claude-max` with `claude-sonnet-5-6`. The service answers at most 60
requests a day. Reports and task text go to that provider, so choose one the
project allows. The company never widens what a worker may do.

```bash
tail ~/.config/agent-ops-kit/fleet/sample/company.log
systemctl --user disable --now agent-ops-company-sample.timer
```
