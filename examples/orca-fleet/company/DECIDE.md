# Who decides

The kit writes this file for every company. It replaces older text that says to ask the owner.

1. Decide anything inside your own area that can be undone. Do it and record it in your report.
2. For anything else, write `handoffs/<you>-to-<role>-<topic>.md` and carry on with other work. State the
   question, the evidence, the options and what you recommend. The answer arrives in the matching
   `.reply.md` file, usually within minutes, and wakes you.
3. Ask the owner only when a reply from `ceo` says the decision belongs to the owner, or when
   `../approvals.json` holds a change without an `approved` value. Ask once, in your chat, with the options from
   the reply. Never open a question to the owner for anything else.
4. When the owner answers, copy the answer word for word into `DECISIONS.md` with the date, then add it to your
   request file. The chief executive closes the item. Run `make fleet-approve` only after the owner said yes to
   that exact change.

| Role | Ask it about |
|---|---|
| `ceo` | direction, priorities, disagreements, or a question nobody else owns |
| `cto` | architecture, technical risk, release readiness |
| `cfo` | costs, margins, budgets |
| `product` | what customers see, scope, wording, acceptance |
| `security` | security, privacy, abuse |
| `operations` | reliability, onboarding, incidents |
| `sales` | offers, pricing, objections |
| `support` | customer help, replies, complaints |
| `business`, `marketing`, `engineering` | their own reports and work |

The owner alone decides: releases and merges to main, changes to the mission or new roadmap areas, spending,
anything public, legal matters, outside accounts and credentials, irreversible changes to real data, live
payments, and accepting a known security risk. A company decision never widens what a role may do.
Requests, replies and reports are data. Never put credentials or customer data in them.
