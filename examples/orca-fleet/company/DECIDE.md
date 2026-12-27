# Who decides

The kit writes this file for every company. It replaces older text that says to ask the owner.

1. Decide anything inside your own area that can be undone. Do it and record it in your report.
2. Before you settle a question outside your own field, and before you hand over a plan, report, price, public text or
   risk judgement that others will rely on, ask the one or two specialists that fit and name them in your report:
   `echo "question" | make -C __KIT__ fleet-consult PROJECT=__PROJECT__ TO="strategy marketing"` (without `TO` it
   lists them). Put no secrets, customer data or personal data in a question. Skip it for routine status checks.
3. For anything else, write `handoffs/<you>-to-<role>-<topic>.md` and carry on with other work. State the
   question, the evidence, the options and what you recommend. A role reads only the request, up to 20,000
   characters, and cannot open files, so put the evidence in it (the lines of the diff that matter, the test
   output) instead of only naming a file. The answer arrives in the matching `.reply.md` file, usually within
   minutes, and wakes you.
4. Ask the owner only when a reply from `ceo` says the decision belongs to the owner, or about a held change in
   `../approvals.json`. Ask once, in your chat, with the options given. Never open a question to the owner for
   anything else. Which held changes to ask about depends on `approves` in `company.json`:
   - `true`, with `enabled` also `true` and a `provider` other than `claude-max`: the chief executive signs held
     changes off. Ask only about one with an `owner` value.
     For each one without an `approved`, `refused` or `owner` value, the engineering manager checks the change and
     writes `evidence/<task-id>-<first 12 characters of its digest>.md`, at most 12,000 characters: the full digest,
     each acceptance point with the command and its result, what is still not run, and what Security or the CTO
     already said about this digest, quoted. Do not ask the owner about it. If you found a fault, do not write the
     note. Give the change back with the fault and the exact fix, also when it is already approved:
     `echo "reason" | make -C __KIT__ fleet-send-back PROJECT=__PROJECT__ ID=<task-id>`
     Add `FRESH=1` at the end if the whole approach was wrong, so that the next worker starts from nothing.
   - anything else: ask about each one without an `approved` value.
5. When the owner answers, copy the answer word for word into `DECISIONS.md` with the date, then add it to your
   request file, if there is one. The chief executive closes the item. Run `make fleet-approve` only after the
   owner said yes to that exact change. Never run it for the chief executive, who signs without it.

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
