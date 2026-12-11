<p align="center">
  <img src="docs/assets/agent-ops-kit-icon.png" alt="agent-ops-kit icon" width="160">
</p>

<h1 align="center">agent-ops-kit</h1>

<p align="center">
  <b>One controller, operated from Orca. No API keys.</b><br>
  Run a team of AI agents from your IDE on the ChatGPT and Claude Max subscriptions you already pay for.
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#work-from-orca">Orca</a> ·
  <a href="#what-it-can-do">What it can do</a> ·
  <a href="#capability-skills-gstack-and-pm-methods">gstack + PM skills</a> ·
  <a href="#engineering-workflow">Engineering workflow</a> ·
  <a href="#media-and-pilots">Media + pilots</a> ·
  <a href="docs/README.md">Docs</a>
</p>

---

agent-ops-kit turns one Linux host into an agent estate.
[Hermes](https://hermes-agent.nousresearch.com/docs) is the single controller,
and [Orca](https://github.com/stablyai/orca) is where you operate it: open the
repo, run `hermes --tui` in an Orca terminal, and reach the same host from a
desktop or phone over Tailscale.

Behind that one session, Hermes keeps long-term memory in Honcho, browses with
Browser Use, hands coding to Claude Code, sends desktop and device work to Mac
and Windows workers, and asks book-trained specialist agents for advice on a
Kanban board. Two local proxies turn your ChatGPT and Claude Max subscriptions
into OpenAI-compatible APIs, so nothing needs a paid API key.

```mermaid
flowchart LR
  I[Orca IDE<br/>terminal · desktop · phone] --> H[Hermes<br/>orchestrator, on the host]
  G[Discord gateway, optional<br/>documented full setup · workflow reports] -.-> H
  H --> R{model-router<br/>tiers · privacy · specialists · skills}
  H --> M[(Honcho<br/>memory)]
  H --> B[Browser Use]
  H --> C[Claude Code subagents<br/>via claude-max-proxy]
  H --> K[Kanban board<br/>specialist profiles · reviews]
  H -. exact SHA .-> W[Mac / Windows workers<br/>build, test, evidence]
  H --> P[CLIProxyAPI<br/>ChatGPT subscription]
  H --> O[Ollama<br/>local turns · private when enabled]
  M --> P
  W --> P
```

## What it can do

| Area | What you get |
|------|--------------|
| **IDE control** | Orca runs `hermes --tui` on the host, reachable from desktop or phone over a private Tailscale bind. |
| **Model routing** | Per-task model tiers, `#sol` / `#max` / `#opus` / `#fable` overrides, `#private` turns kept on local Ollama when privacy routing is enabled. |
| **Coding** | Claude Code (Opus, Fable) writes on a feature branch, tests, commits and pushes. |
| **Engineering workflow** | Kanban → one writer → Mac/Windows/BrowserStack evidence on an exact SHA → independent review → report. |
| **Product + design methods** | Twelve capability skills adapted from [gstack](https://github.com/garrytan/gstack) and [PM Skills](https://github.com/phuryn/pm-skills). |
| **Specialists** | 20+ book-backed profiles that learn from your books and answer with citations. |
| **Knowledge pipeline** | EPUB/PDF → Markdown, AI-proposed profile placement, reviewed apply, `/learn`. |
| **Memory** | Self-hosted Honcho keeps what it learns about you across sessions. |
| **Desktop + devices** | A Windows worker with computer use, a Mac worker for Xcode and simulators. |
| **Media + audits** | Gated marketing videos, interactive visual explainers, opt-in UI audits, a BrowserOS pilot. |
| **Claude Code kit** | `.claude/` hooks, agents and skills that make Claude Code a careful worker in any repo. |

## Quick start

On a Linux host with Docker:

```bash
git clone https://github.com/NorkzYT/agent-ops-kit.git /opt/agent-ops-kit
cd /opt/agent-ops-kit
make init                 # .env with secrets, CLIProxyAPI config
make up                   # Honcho + Ollama + CLIProxyAPI (Docker)
make auth-codex           # sign in with the ChatGPT account
make claude-proxy-install # claude-max-proxy as a systemd user service
make auth-claude-proxy    # sign in with the Claude Max account (token stored in .env)
$EDITOR .env              # full setup: DISCORD_* gateway settings; see docs/install.md
make hermes-install       # install Hermes, render its config; gateway only if a Discord token is set
make doctor
```

Then set up Orca: [Work from Orca](#work-from-orca).

**Prerequisites and caveats.** The steps assume Docker, systemd user
services, and your own ChatGPT and Claude Max accounts. The Hermes terminal
session you run in Orca does not go through Discord. The currently documented
full setup in [docs/install.md](docs/install.md#prerequisites) also creates a
Discord bot for the Hermes gateway, which the
[engineering workflow](#engineering-workflow) uses to start cards and post
reports; `make hermes-install` installs that gateway only when a Discord
token is set. Other setups may need
changes; `make doctor` and [docs/troubleshooting.md](docs/troubleshooting.md)
show what is missing. The optional pilots are not installed.

`make help` lists every target by area. Colour rules and log targets:
[docs/make-output-coverage.md](docs/make-output-coverage.md).

## Work from Orca

Orca changes where you type, not the stack: the same Hermes install,
`~/.hermes` config, proxies, router and memory.

1. Install Orca on the host and start its server, then pair your desktop or
   phone over Tailscale. Follow upstream's
   [Remote Orca Servers](https://www.onorca.dev/docs/remote-servers) guide.
2. Register the repo once and run `hermes --tui` in an Orca terminal.
3. Optional: once a foreground `orca-ide serve` is running, hand it over to a
   systemd user service bound to the Tailscale address with
   [docs/orca-hermes.md](docs/orca-hermes.md). That runbook covers only the
   handover (guards, preflight, rollback); it does not install Orca. If
   Hermes is already running, change nothing in Hermes.

What Orca does not do: it is not a gateway, it does not replace the
workflow's thread reports, and it does not change model routing or privacy.
See [docs/orca-hermes.md](docs/orca-hermes.md) for the details.

## Update and configure

`.env` in the checkout is the source of truth; `~/.hermes` is rendered from
it. Run these from your own terminal at a quiet moment, not from inside a
Hermes turn: `hermes-config-apply` replaces the installed `model-router`
plugin and `hermes-restart` interrupts running turns.

```bash
# Update
git pull
make update               # newer images, restart containers, rebuild claude-max-proxy
make hermes-config-apply  # re-render ~/.hermes, refresh skills and plugins (no restart)
make hermes-restart       # load the new config, skills and router
make doctor

# Change a setting
$EDITOR .env
bash scripts/hermes-install.sh --render-only /tmp/hermes-next.yaml   # preview; nothing written
diff ~/.hermes/config.yaml /tmp/hermes-next.yaml
make hermes-config-apply      # writes config.yaml, SOUL.md, honcho.json (keeps .bak)
make local-route-readback     # live config matches the render
make hermes-restart
make router-logs LINES=5      # "model_router registered (...)"
```

Details: [docs/install.md](docs/install.md#change-a-setting).

## Model routing

Routing lives in the `model-router` plugin and `.env`. Full rules:
[docs/model-routing.md](docs/model-routing.md).

| Route | Default |
|-------|---------|
| Orchestrator (CLIProxyAPI) | `HERMES_MODEL` (`gpt-6.1-terra`); hard work or `#sol` → newest eligible Sol; `#max`/`#astra` → Astra. Never below the GPT floor (6.1+, Terra or higher): a missing model is refused, not swapped. |
| Coding subagents (claude-max-proxy) | `opus`; `fable` for hard engineering; a leading `#opus`/`#fable` forces one. |
| Specialists | `ai` mode on by default: a classifier picks up to `MODEL_ROUTER_SPECIALIST_MAX=6` profiles; no fallback ([docs/specialist-routing.md](docs/specialist-routing.md)). |
| Compression, titles | CLIProxyAPI `gpt-6.1-terra`; titles use the main route. |
| Privacy | `#private`/`#privacy` keeps that turn on local Ollama or refuses it, **only with `MODEL_ROUTER_PRIVACY=true`**. `.env.example` ships `false`; even then compression refuses marked payloads and they never reach the specialist classifier. |

Existing installs below the model floor:
`python3 scripts/model-floor-migrate.py --env-file .env` (dry run).
`make hermes-restart` refuses until they are migrated.

## Capability skills (gstack and PM methods)

Twelve Hermes skills bring product, design and engineering methods into the
same session. Once activated, Hermes picks one from a plain request; you do
not name it.

| Skill | Use it when |
|-------|-------------|
| `problem-definition` | a vague problem needs an evidenced decision brief |
| `pm-product-discovery` | an accepted problem needs ideas, risks and tests |
| `pm-lean-prd` | an accepted opportunity needs a lean, testable PRD |
| `pm-competitor-research` | you need cited, dated competitor and market comparisons |
| `gstack-office-hours` | you want to test demand, users and approach before a PRD |
| `gstack-spec` | accepted requirements or a bug need a spec |
| `gstack-plan-eng-review` | a PRD or spec needs an engineering review before build |
| `gstack-plan-design-review` | a UI plan needs a designer's review before build |
| `gstack-design-consultation` | an accepted brief needs a design system and an offline preview |
| `gstack-design-review` | a design or existing UI needs an evidence-bound audit |
| `gstack-review` | an exact diff needs an independent pre-landing audit |
| `gstack-qa` | a feature needs functional QA with replayable evidence |

They adapt methods from pinned, hash-verified upstream files; no gstack
script, binary, hook, browser, telemetry or `ship` step runs. Artifacts
separate facts from assumptions and are validated; audits report findings and
never edit, file or publish. Upstream licenses ship with each skill.

`make hermes-install` does not copy these skills: activation is gated
([docs/capability-activation.md](docs/capability-activation.md)). The
registry is described in [docs/capability-registry.md](docs/capability-registry.md).

```bash
make capability-validate   # registry, lock, schemas, synthetic manifests
make capability-compat     # read-only: skills vs the installed Hermes
make test-capabilities
```

## Engineering workflow

Work that a Mac or Windows machine must build or test follows one path, with
every step as a Kanban card so it survives restarts:

1. The coordinator (Claude Opus or Fable) writes the code, pushes a feature
   branch and records the exact 40-character SHA.
2. Mac and Windows workers check out that SHA, build, test, install, launch
   and return evidence. They never edit, commit or push.
3. A failed lane starts the next fix round. When every lane passes, an
   independent reviewer checks the exact diff and the evidence.
4. The report goes back to the originating chat thread. Workers and cards
   never merge, release or submit to a store; those steps wait for your
   approval, or Hermes carries out the ones you explicitly authorized, subject
   to the gates.

iOS and iPad apps add simulator, BrowserStack and real-device stages.

```bash
make workflow-status ID=t_xxxx   # every card, round, SHA, lane evidence, review
make workflow-gate ID=t_xxxx     # exit 0 only if the final SHA passed every lane and review
```

This workflow is started from and reports to the Discord gateway; see
[docs/discord-kanban-workflow.md](docs/discord-kanban-workflow.md),
[docs/mobile-validation.md](docs/mobile-validation.md) and
[docs/engineering-completion.md](docs/engineering-completion.md).

## Specialist agents

Each profile is a folder with a `SOUL.md` and a `knowledge/` directory. Feed
it books as `.md` or `.txt`, run `/learn`, and it answers from them with
citations. Teams are pipelines on the Kanban board: research, draft,
critique, revise, final.

```bash
make hermes-profile NAME=marketing
hermes kanban create "Positioning for the new plan" --assignee marketing
```

To add books from `/mnt/books`: inventory, classify (dry run), approve, learn.

```bash
make knowledge-inventory     # read-only: uncategorized, imported, missing sources
make knowledge-classify      # AI proposals + reviewed plan (dry run)
make knowledge-apply PLAN=plan-<report>.json APPROVE=1
make knowledge-learn-status
```

More: [docs/profiles-and-teams.md](docs/profiles-and-teams.md),
[docs/knowledge-apply.md](docs/knowledge-apply.md),
[docs/knowledge-classify.md](docs/knowledge-classify.md),
[docs/knowledge-refresh.md](docs/knowledge-refresh.md),
[docs/document-conversion.md](docs/document-conversion.md).

## Media and pilots

All of these are opt-in. Install the Node pilots into `tools/<tool>/` from
tracked lockfiles (nothing global, no Hermes changes):

```bash
make tool-pilots-check                                   # read-only; downloads nothing
TOOL_PILOTS_ALLOW_DOWNLOADS=1 make tool-pilots-install   # TOOLS=ui-audit or TOOLS=hyperframes for one
```

| Pilot | What it does | Limits | Docs |
|-------|--------------|--------|------|
| Marketing video | Renders with pinned HyperFrames after claims, asset-rights and project gates, then ffprobe QA. `ENGINE=remotion` is the legacy lane; no fallback between engines. | Gates check the recorded facts and provenance, not the rights themselves. Not network-isolated. Publishing waits for approval. | [docs/marketing-video.md](docs/marketing-video.md) |
| Visual explainers | The `anatomy` skill builds an interactive isometric SVG/HTML figure when you ask to see how something works; plain questions still get text. | Headless Chrome flags are not a sandbox; never point it at untrusted pages. Keep only one of this and Hermes' optional `creative/anatomy`. | `hermes/skills/anatomy/references/upstream-notice.md` |
| UI audits | axe-core, Lighthouse CI and Impeccable (advisory) on your own built static pages, served on `127.0.0.1`. | Not accessibility sign-off; no performance assertions; no dev servers or client-routed SPAs. | [docs/tool-pilots.md](docs/tool-pilots.md), [tools/ui-audit-pilot/README.md](tools/ui-audit-pilot/README.md) |
| BrowserOS neo | Browser in Docker with a noVNC viewer and Hermes MCP after a separate `hermes-enable`. | Loopback ports, but not isolated from host processes. Real-account login is NO-GO. | [docs/browseros-neo.md](docs/browseros-neo.md) |

```bash
make marketing-video-render    # gates, then render + QA (synthetic sample by default)
make ui-audit-project PROJECT=/abs/path/to/dist PAGES=index.html
make test-anatomy
```

The `anatomy` skill vendors [Anatomy](https://github.com/wheresryan22/anatomy)
at `1482e84` under MIT. Generated pages, SVGs and kit sources carry the full
license; a bundled or minified distribution of the kit must ship `LICENSE`
too. The sample video font (Liberation Sans 2.1.5, SIL OFL 1.1) is vendored
with its license under `tools/hyperframes-marketing/fonts/`.

## What ships vs what is running

Everything here is source in this repo. What is live depends on what you ran:

| State | What | How it becomes active |
|-------|------|-----------------------|
| Installed by the quick start | Docker stack, both proxies, Hermes config, model-router, non-capability skills | `make up`, `make claude-proxy-install`, `make hermes-install` |
| Configured by the quick start | specialist routing (`ai` mode); profiles route once installed | `make specialist-install` / `specialist-enable` |
| Applied on update | changed config, skills and plugins | `make hermes-config-apply`, then `make hermes-restart` |
| Upstream + runbook | Orca install and pairing; foreground server → user service handover | [Remote Orca Servers](https://www.onorca.dev/docs/remote-servers), then [docs/orca-hermes.md](docs/orca-hermes.md) |
| Gated | the twelve capability skills | [docs/capability-activation.md](docs/capability-activation.md) |
| Opt-in pilots | HyperFrames, UI audits, Remotion, BrowserOS neo | [Media and pilots](#media-and-pilots) |
| Your machines | Mac and Windows workers | [docs/windows-vm-worker.md](docs/windows-vm-worker.md), [docs/mobile-validation.md](docs/mobile-validation.md) |

`make doctor`, `make specialist-status`, `make capability-compat` and
`make tool-pilots-check` report what is actually installed. A skill in the
repo is not proof that it is live.

## What is in the box

| Piece | Where it runs | What it does |
|-------|---------------|--------------|
| Hermes | host, `~/.hermes` | the agent: TUI, gateway, tools, cron, delegation, profiles, Kanban |
| model-router | Hermes plugin | model tier, privacy guard, specialist and capability selection |
| Honcho | Docker | long-term memory, reasoning via your ChatGPT subscription |
| Ollama | Docker | embeddings for Honcho and the local model for `#private` turns when privacy routing is on |
| CLIProxyAPI | Docker `:8317` | ChatGPT subscription as an OpenAI-compatible API |
| claude-max-proxy | host, systemd user service `:3456` | Claude Max subscription as an OpenAI-compatible API; subagents get your repos, toolchains, docker and gh |
| Browser Use | host (or Cloud) | the browser backend Hermes drives |
| Mac / Windows workers | your machines | their own Hermes; build, test and computer use |
| `.claude/` kit | any repo | hooks, agents and skills for Claude Code |

## How a task flows

1. You ask in an Orca terminal. Hermes checks memory, triages and picks a route.
2. The model-router picks the tier and suggests specialists and skills.
3. Coding goes to a Claude subagent following the `coder` profile: plan,
   implement, verify, commit on a branch, report.
4. Web work uses the browser tools; you handle logins and MFA.
5. Device and desktop work goes through the engineering workflow or the
   `windows-operator` profile.
6. Specialist questions become Kanban tasks; Hermes waits for their reviews
   and writes one answer.
7. Hermes verifies before it says done, and writes what it learned to Honcho.

## Safety model

- **You set the scope.** Carry out the actions the operator explicitly requests.
  Make routine decisions and run appropriate tests within the task scope. Ask
  when the requested action or its consequences are unclear, a required login or
  permission is missing, or an action falls outside the authorization given.
- **One explicit request counts once.** A merge, deploy, release or sign-in you
  specifically authorize, with a known scope, goes ahead where the setup supports
  it; you enter credentials and MFA yourself. Your conditions and the enforced
  gates still apply, and a material change in scope needs fresh approval.
  Purchases and anything public happen only when you ask for them. Workers never
  merge, deploy, release or sign in.
- **Handoff, approval and block differ.** A worker or card that stops at such a
  step hands it back to Hermes. Hermes carries it out if you authorized it and the
  gates allow it; otherwise it reports an open approval. A gate refusal is a
  technical block, never a reason to ask you to approve around it.
- **Private stays local, when enabled.** With `MODEL_ROUTER_PRIVACY=true`,
  `#private` turns run on local Ollama or are refused. The shipped `false`
  sends them on the normal cloud route; in both cases marked turns stay out of
  the specialist classifier and compression.
- **Fail closed.** Gated installs, unready tools and missing evidence stop the
  work instead of guessing. The `dev_test_run` runner stays disabled until its
  isolation design is approved; [docs/dev-test-runner.md](docs/dev-test-runner.md)
  is the reference for that design. Approved tests against isolated Compose
  services use [dev-test mode](docs/dev-test-mode.md).
- **Evidence over claims.** Tests run, pages open, files read back, and the
  workflow gate checks the exact SHA.

## Repository layout

```
docker-compose.yml        Honcho, Ollama, CLIProxyAPI
Makefile                  every operator command, grouped in `make help`
.env.example              every setting, commented
scripts/                  installers, routing, knowledge, capability and workflow tools + tests
vendor/claude-max-api-proxy  vendored proxy sources (UPSTREAM pins the commit)
hermes/                   config templates, SOUL.md, plugins/model-router, profiles/, teams/, skills/
hermes/capabilities/      capability registry, upstream lock, schemas, activation manifest
hermes/companies, projects  company/project manifest contracts with synthetic examples
docker/                   CLIProxyAPI config, Honcho init, Ollama entrypoint, BrowserOS neo pilot
tools/                    opt-in pilots: hyperframes-marketing, remotion-marketing, ui-audit-pilot
docs/                     guides for every part of the stack
.claude/                  the Claude Code kit (installable into other repos)
```

## Documentation

- Start: [docs/install.md](docs/install.md), [docs/orca-hermes.md](docs/orca-hermes.md), [docs/troubleshooting.md](docs/troubleshooting.md), [docs/README.md](docs/README.md)
- Stack: [docs/hermes.md](docs/hermes.md), [docs/honcho.md](docs/honcho.md), [docs/proxies.md](docs/proxies.md), [docs/browser-use.md](docs/browser-use.md)
- Routing: [docs/model-routing.md](docs/model-routing.md), [docs/specialist-routing.md](docs/specialist-routing.md), [docs/routing-eval.md](docs/routing-eval.md)
- Capabilities: [docs/capability-registry.md](docs/capability-registry.md), [docs/capability-activation.md](docs/capability-activation.md)
- Engineering: [docs/discord-kanban-workflow.md](docs/discord-kanban-workflow.md), [docs/mobile-validation.md](docs/mobile-validation.md), [docs/hermes-autonomous-development.md](docs/hermes-autonomous-development.md)
- Media and pilots: [docs/marketing-video.md](docs/marketing-video.md), [docs/tool-pilots.md](docs/tool-pilots.md), [tools/ui-audit-pilot/README.md](tools/ui-audit-pilot/README.md), [docs/browseros-neo.md](docs/browseros-neo.md)
- Agents: [docs/profiles-and-teams.md](docs/profiles-and-teams.md), [docs/windows-vm-worker.md](docs/windows-vm-worker.md), [docs/windows-operator-workflows.md](docs/windows-operator-workflows.md)
- Make output: [docs/make-output-coverage.md](docs/make-output-coverage.md)
- Upstream: [Hermes](https://hermes-agent.nousresearch.com/docs), [Orca](https://github.com/stablyai/orca), [Honcho](https://honcho.dev/docs), [Browser Use](https://docs.browser-use.com), [CLIProxyAPI](https://github.com/router-for-me/CLIProxyAPI), [claude-max-api-proxy](https://github.com/mattschwen/claude-max-api-proxy), [gstack](https://github.com/garrytan/gstack), [PM Skills](https://github.com/phuryn/pm-skills), [HyperFrames](https://github.com/heygen-com/hyperframes), [axe-core](https://github.com/dequelabs/axe-core), [Lighthouse CI](https://github.com/GoogleChrome/lighthouse-ci), [Impeccable](https://github.com/pbakaus/impeccable), [Anatomy](https://github.com/wheresryan22/anatomy)

## The Claude Code kit

`.claude/` is the coding worker's rulebook: a bash guard, protected files,
auto-format, session logging, staged agents (autopilot, triage, fixer,
closer), skills and an eval harness. Install it into any repo:

```bash
curl -fsSL https://raw.githubusercontent.com/NorkzYT/agent-ops-kit/main/install.sh \
  | bash -s -- --repo NorkzYT/agent-ops-kit --ref main --force
```

Details in [docs/workflow.md](docs/workflow.md) and `.claude/CLAUDE.md`.

## Principles

1. One controller. Hermes decides; everything else is a tool or a worker.
2. Subscriptions, not API keys. The proxies are adapters and can be swapped.
3. You own logins, MFA, purchases and anything public. The agents act on them
   only at your explicit request, and you enter credentials and MFA yourself.
4. Verify before "done". Tests run, pages open, files read back.
5. Smallest change that satisfies the task. Feature branches, never `main`.

## License

GPL-3.0. See [LICENSE](LICENSE). Adapted gstack and PM Skills methods and the vendored Anatomy kit keep their MIT notices inside each skill.
