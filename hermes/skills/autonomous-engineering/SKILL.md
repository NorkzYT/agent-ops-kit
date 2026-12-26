---
name: autonomous-engineering
description: Use for authorized coding tasks that need unattended implementation and verification.
version: 2.3.2
metadata:
  hermes:
    tags: [engineering, workflow, git, verification]
    category: devops
    requires_toolsets: [terminal, file]
---

# Autonomous engineering

Use this workflow for unattended engineering from Orca, cron or Kanban.
Answer questions and handle routine setup and connection checks directly.

## Session state (three-file pattern)

For multi-session work keep `${HERMES_HOME:-~/.hermes}/context/<repo>/<task>/`,
outside the repo so it is never committed: `plan.md` (architecture, rarely
changes), `context.md` (learnings, gotchas), `tasks.md` (granular checklist,
updated often).

Record a recurring correction in `context.md` with the check that would catch it.
For an unfinished task, record the missing decision, capability or evidence
and what would make a retry useful in `tasks.md`. Read both notes when resuming.
Close resolved entries. Keep private data out of these notes.

## Choose the checks

- Define success from the request. For a fix, reproduce the failure before
  changing code. For a new integration, test the handoff most likely to fail
  first. A model listed in a picker still needs to answer a real request.
- When two approaches are plausible, try the smallest reversible experiment
  that would settle the choice. Keep prototypes separate from release evidence.
- Ask what could still be broken if every check passed. Test that case and
  rerun affected checks after the last edit. Give an independent reviewer the
  acceptance criteria and evidence when the workflow calls for review.
- For a critical check, confirm it catches a known failure in a disposable
  fixture. Retest the final candidate after the last change. Use the configured
  coding model and effort for the task. Reserve extra workers for independent
  work or review that warrants the cost.
- For long goals, run one focused verification after each repair. Keep the
  command consistent so the router can recognize a repeat failure or a pass.
  Reuse completed results for the same revision. Wait for active jobs and
  review their final output once. Avoid spending turns polling unchanged state.
- For UI work, use `prototype-review` when available. Follow the project's `DESIGN.md` when present. Walk the main
  flow as a new user on a phone and desktop viewport. Check keyboard access,
  empty and error states, and long content with synthetic data.

## The loop

1. **Accept** the task; restate goal and acceptance criteria.
2. **Branch**: `feat/<slug>`, `fix/<slug>` or `chore/<slug>`. Never `main`.
3. **Plan** (3-10 lines): files, dependencies, risks.
4. **Implement**: read before writing, follow repo patterns, smallest change.
5. **Build** with the repo's build command (`TOOLS.md`, `Makefile`, `package.json`).
6. **Run locally** (`yarn dev`, `make up`, `docker compose up`) when the change touches a running service.
7. **Test**: run the suite; for UI changes, open the flow with the browser tools.
8. **Commit**: Conventional Commits, no `Co-Authored-By`, no `--amend`, no force push.
9. **Publish** the branch and PR only within the authorized scope.
10. **Report**: files changed, test counts, branch, remaining work. Pushing is implementation
    handoff, not completion: when validation lanes or a review follow, the task is complete
    only after they pass on the exact pushed SHA (docs/engineering-completion.md).

## Quality Principles to Apply

• Modularity  
• Abstraction & Encapsulation  
• Separation of Concerns  
• SOLID (Single-responsibility, Open/Closed, Liskov, Interface-segregation, Dependency-inversion)  
• DRY (Don’t Repeat Yourself)  
• KISS (Keep It Simple, Stupid)

## Error recovery

- Test failure: diagnose, patch, re-verify until it passes. Each new attempt needs a changed
  diagnosis or approach (never the identical failing command again); the bound is the
  task's budget and, on a `kanban-workflow` card, `workflow.py completion recover`
  (bounded per stage, then `recovery-exhausted:` with the work preserved). A failing test
  is never a reason to stop early or to report a partial result as done.
- Transient network error: wait 30 s, retry the unchanged command once; then diagnose.
- Git conflict: report it; never force-resolve.
- Check the current screen and session before requesting a login. The operator
  handles existing credentials, MFA and human checks. For authorized synthetic
  staging signup, the coordinator can generate disposable credentials and
  verify the account through an isolated test inbox. Check for an existing
  submission before retrying. Match the recipient, purpose and current attempt.
  Respect consent limits and continue independent checks while waiting.

## Timed follow-ups

Promise a check-in only after `hermes cron create` succeeds, and quote the job id.

## Browser rules

- Capture evidence before and after interactions. Skip screenshots of secrets,
  verification codes or personal data.
- Read-only on external sites unless the task says otherwise.
- Re-snapshot after navigation; element refs go stale.
- Two to five seconds between page loads; 30 s page timeout, then report.

## API discovery pattern

Inspect network traffic while walking the target flow. Document endpoints,
auth header names and pagination in `context.md`. Omit credentials, cookies,
tokens and verification links. Generate a typed client
and test only GET requests against the live API. Never send POST/PUT/DELETE to
an external API without explicit approval.

## Report template

```
Task: <description>
Branch: <name>
Status: Complete | Partial | Failed
Changes: <n> files
Tests: <pass>/<total>
Commits: <n>
Remaining: <what is left>
```
