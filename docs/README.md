# Documentation

The root `README.md` is the fast path. These pages hold the detail.

[First chat](../README.md#work-from-orca) · [Updates](install.md#updating) · [Public release checklist](public-release.md)

## The stack

| Page | What it covers |
|------|----------------|
| [install.md](install.md) | Prerequisites, Orca setup, what each step creates, updating |
| [hermes.md](hermes.md) | The Hermes orchestrator: config layout, models, Discord, cron, delegation |
| [honcho.md](honcho.md) | Long-term memory: what Honcho does, how it is wired, peers and workspaces |
| [proxies.md](proxies.md) | ChatGPT and Claude Max subscriptions as OpenAI-compatible APIs |
| [browser-use.md](browser-use.md) | Browser automation: local Chromium vs Browser Use Cloud, rules |
| [browseros-neo.md](browseros-neo.md) | Pilot: BrowserOS neo in Docker, noVNC viewer over SSH (real-account login NO-GO), Hermes MCP, pause/resume, opt-in `hermes-enable`, preferred-browser skill |
| [marketing-video.md](marketing-video.md) | Marketing videos: pinned local HyperFrames default, explicit legacy Remotion lane (no fallback), claims/rights/project-asset gates, QA, `make marketing-video-*` |
| [optional-tools.md](optional-tools.md) | `make optional-tools` prints the on-demand skill manager, GitContribute, Flameox, social previews, reverse engineering, Understand Anything, Caveman, OpenMontage and REA guide |
| [tool-pilots.md](tool-pilots.md) | Fresh machine: `make tool-pilots-check`, opt-in `TOOL_PILOTS_ALLOW_DOWNLOADS=1 make tool-pilots-install` (project-local `npm ci --ignore-scripts`), `make ui-audit-project PROJECT=` on your own static pages |
| [../tools/ui-audit-pilot/README.md](../tools/ui-audit-pilot/README.md) | Pilot: axe-core, Lighthouse CI (filesystem upload only) and the Impeccable detector (advisory) on owned 127.0.0.1 fixtures or your own static pages; `make ui-audit`, `make ui-audit-project` |
| [company.md](company.md) | Run a project as a company: one mission, roles that decide between themselves, what still comes to you, `make company`, `make company-status`, `make fleet-approve` |
| [self-improvement.md](self-improvement.md) | Improve the kit from its own failures: count them, make a case, compare two revisions, files only the owner may change; `make kit-incidents`, `make kit-eval`, `make kit-protected` |
| [agent-tools-review.md](agent-tools-review.md) | Outside agent tools we reviewed: the one part each inspired, where it lives, what we left out and why |
| [work-push.md](work-push.md) | Push finished local work to GitHub every hour, each branch under its own name |
| [company-backup.md](company-backup.md) | Back up company notes and the Paperclip board to one private repository every day |
| [disk-care.md](disk-care.md) | Trim Docker's build cache and leftover volumes every night, and get a message only when the disk needs a decision |
| [resource-limits.md](resource-limits.md) | Keep the desktop usable while agents build and test: CPU weights, a limit for unwritten file changes, and a message when the computer stays overloaded |
| [owner-messages.md](owner-messages.md) | Get a message in Orca when Docker, a site, a timer or a project stops; checked every five minutes without a model; `make kit-watch`, `make kit-watch-install` |
| [profiles-and-teams.md](profiles-and-teams.md) | Specialist agents with their own knowledge, and Kanban teams |
| [discord-kanban-workflow.md](discord-kanban-workflow.md) | The standard engineering path: Discord request → Kanban → the coordinator writes and pushes an exact SHA (Claude Opus/Fable) → Mac/Windows peers test it and return evidence → automatic fix/retest rounds → independent review → report in the same thread; setup and runbook |
| [engineering-completion.md](engineering-completion.md) | The coordinator owns a task until it is complete: stages and criteria, source-bound evidence, bounded recovery and genuine blocks, implementation handoff vs final completion, ledger metrics; the current milestone and deferred backlog |
| [mobile-validation.md](mobile-validation.md) | iOS/iPad-first staged validation (`--mobile ios`): coordinator SHA → Mac iPhone + iPad simulators (build, test, install, launch, evidence) → BrowserStack real devices (disabled, fail-closed until activated; API-verified pass only); Windows deferred; activation steps |
| [dev-test-removal.md](dev-test-removal.md) | Current state: Dev-test-mode and its typed database-test tool are removed (runner, installer, runtime patch, settings). What the old settings do now (every workflow command except `release` refuses until they are deleted) and the live cleanup steps. |
| [hermes-autonomous-development.md](hermes-autonomous-development.md) | (Historical; superseded by the native board transport on the official runtime.) Case study (illustrative ids) of autonomous Kanban development on an Ubuntu dev VM: incident root causes, the supervised worker terminal and the three Hermes runtime patches, repository leases + competing-writer classification + change manifests (`repo_lease.py`), headless approvals, threat boundaries, tests, rollout and remaining gates |
| [capability-registry.md](capability-registry.md) | Source-only capability catalog: registry, upstream lock, schemas, company/project manifests, computed readiness, read-only `make capability-plan`; what is and is not claimed |
| [capability-activation.md](capability-activation.md) | Milestone E proposal (not applied): exact selected-file manifest, inert bundle, rehearsal-only apply/rollback, installed-Hermes compatibility, activation gates |
| [knowledge-reference-migration-plan.md](knowledge-reference-migration-plan.md) | Plan (not applied) for moving profile knowledge references to the configured canonical store with identity checks and rollback |
| [specialist-routing.md](specialist-routing.md) | Pilot: deterministic per-task routing to the book-backed profiles, readiness, `make specialist-route` dry-run, `make specialist-status`/`-install`/`-enable` activation |
| [knowledge-refresh.md](knowledge-refresh.md) | After adding books: `make knowledge-refresh`, the report, `/learn`, Discord prompt |
| [knowledge-learn.md](knowledge-learn.md) | Headless, resumable `/learn` into `<profile>-knowledge`, one book per run: `make knowledge-learn`, `make knowledge-learn-status`, timeouts, logs, raw vs. learned |
| [knowledge-classify.md](knowledge-classify.md) | AI-proposed profiles for new books (already-staged copies detected by content), privacy gate and `/mnt/books` exemption, review checks, `APPLY=1`, `make knowledge-reconcile`, Discord prompt |
| [document-conversion.md](document-conversion.md) | Copy-only EPUB/PDF to Markdown for profile knowledge (`document-converter` skill) |
| [troubleshooting.md](troubleshooting.md) | Symptoms, causes, fixes |
| [make-output-coverage.md](make-output-coverage.md) | `make` output colour, target by target: colour rule and per-stream policies, log-target stream policies, protected machine streams, what is covered (verified by `make test-make-ui`; doc2md colour by `make test-document-converter`) and the remaining gaps |
