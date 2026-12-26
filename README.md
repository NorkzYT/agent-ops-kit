<p align="center">
  <img src="docs/assets/agent-ops-kit-icon.png" alt="agent-ops-kit icon" width="160">
</p>

<h1 align="center">agent-ops-kit</h1>

<p align="center">
  <b>My Agentic Flow</b><br>
  How I use Orca Chat and Hermes every day to research, write code and check the result.
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#work-from-orca">Orca</a> ·
  <a href="#run-a-project-as-a-company">Company</a> ·
  <a href="#what-it-can-do">What it can do</a> ·
  <a href="#capability-skills-gstack-and-pm-methods">gstack + PM skills</a> ·
  <a href="#engineering-workflow">Engineering workflow</a> ·
  <a href="#media-and-pilots">Media + pilots</a> ·
  <a href="docs/README.md">Docs</a>
</p>

---

I start in the project's Orca worktree. I ask Hermes to reproduce a problem,
watch it open the page in Orca Browser, then review the patch and test results
in the same workspace. Claude Code handles implementation. When a decision
needs a second opinion, Hermes can ask specialist profiles.

![One task: Orca Chat sends it to Hermes, which can open a visible browser, delegate coding or consult specialists, then return evidence to Orca. A company for each project: you set the mission and approve releases, the chief executive decides with the departments, managers plan, Claude Code workers build, and reviewed and tested changes come back to you on a draft pull request. CLIProxyAPI, Claude Max proxy, Honcho, Ollama and Paperclip provide the underlying services.](docs/assets/flow.drawio.svg)

**You’ll need a Linux host and your own ChatGPT and Claude Max accounts.** The kit sets
up the services and agent instructions. You supply the credentials and any
books. The default route uses cloud services. Pick an Ollama model in Orca to
keep a chat on your own hardware.

## Quick start

Check the [host prerequisites](docs/install.md#prerequisites) first. Use a
writable directory and your regular account with Docker and systemd user services.

```bash
git clone https://github.com/NorkzYT/agent-ops-kit.git
cd agent-ops-kit
make init                 # .env with secrets, CLIProxyAPI config
make up                   # Honcho + Ollama + CLIProxyAPI (Docker)
make auth-codex           # sign in with the ChatGPT account
make claude-proxy-install # claude-max-proxy as a systemd user service
make auth-claude-proxy    # sign in with the Claude Max account (token stored in .env)
make hermes-install       # install the host agent and render the configuration
make doctor
```

Leave the optional gateway settings blank for Orca. A gateway warning is
expected without that service. For other failures see [troubleshooting](docs/troubleshooting.md).

## Work from Orca
[Set up Notion, project bots, incident intake and parallel work](docs/orca-fleet.md).

1. Open the checkout in [Orca](https://github.com/stablyai/orca) on the host.
   For another computer or a phone, [pair the host first](docs/orca-hermes.md).
2. Start a **Hermes** chat. It runs `hermes acp` with your host profile.
3. Try this read-only request before giving the agent a project.

> Read the Makefile. Which command previews kit changes and which updates
> running containers? Quote both target names. Do not run them or edit files.

Expect `kit-update` and `update`. To check the browser, ask Hermes to open
`https://example.com` in the current worktree and report the heading.
Look for **Example Domain** in a visible pane. Remote hosts need the
[full desktop build](docs/orca-hermes.md#browser-panes-on-a-remote-server).
[Browser Use](docs/browser-use.md) remains available outside Orca.

For local chats, [configure the Ollama picker](docs/orca-hermes.md#choose-an-ollama-model).
The [isolated launcher](docs/orca-local.md) adds a separate account, memory
and workers. It can edit the shared checkout by default.

## Run a project as a company

Give a project one sentence. A chief executive, finance, product, security and
the other departments then decide between themselves, while managers plan and
Claude Code workers build. You decide direction, releases, spending and anything
public.

```bash
make paperclip-install    # once per machine: goals, issues and org chart
make company PROJECT=sample REPO=/srv/sample BASE=integration/sample \
  MISSION='Help small shops plan their stock'
make mission PROJECT=sample MISSION='Help small shops plan their stock' APPLY=1
make company-status PROJECT=sample   # what needs you, release state, roadmap ideas
```

The first command lists the few steps only you can do. Roles without an Orca bot
answer automatically. See [Run a project as a company](docs/company.md).

## Update and configure

```bash
make kit-update
```

This fetches the tracked upstream and previews the diff summary. Review the
changes, then use the printed command with the exact revision. The checkout,
running services and agent configuration have [separate update steps](docs/install.md#updating).
For settings, [edit the checkout's .env and preview the render](docs/install.md#change-a-setting).

## What it can do

| Area | What you get |
|------|--------------|
| **IDE control** | Orca Chat connects to `hermes acp` on the host and lists the configured Ollama chat models. |
| **Model routing** | Per-task model tiers, `#sol` / `#max` / `#opus` / `#fable` overrides. The kit never routes on message content. |
| **Companies** | One mission per project. Roles decide between themselves and bring you releases, spending and direction. |
| **Coding** | Claude Code (Opus, Fable) writes on a feature branch, tests and reports the commit. |
| **Engineering workflow** | Kanban → one writer → Mac/Windows/BrowserStack evidence on an exact SHA → independent review → report. |
| **Product + design methods** | Twelve capability skills adapted from [gstack](https://github.com/garrytan/gstack) and [PM Skills](https://github.com/phuryn/pm-skills). |
| **Specialists** | Optional profiles that can learn from your own sources and cite them. |
| **Knowledge pipeline** | EPUB/PDF → Markdown, AI-proposed profile placement, reviewed apply, `/learn`. |
| **Memory** | Self-hosted Honcho keeps what it learns about you across sessions. |
| **Devices** | A Mac worker for Xcode and simulators, a Windows worker for builds and tests. |
| **Media + audits** | Gated marketing videos, interactive visual explainers, opt-in UI audits, a BrowserOS pilot. |

## Model routing

[Adaptive Caveman](docs/optional-tools.md#choose-a-mode) can reduce
repetitive terminal output and guide handoffs and browser snapshots.
Check `make caveman-status`. Put `#caveman off` on its own first line to
keep a turn untouched by the filter.

Routing lives in the `model-router` plugin and `.env`. Full rules:
[docs/model-routing.md](docs/model-routing.md).

| Route | Default |
|-------|---------|
| Orchestrator (CLIProxyAPI) | `HERMES_MODEL` (`gpt-6.1-terra`); hard work or `#sol` → newest eligible Sol; `#max`/`#astra` → Astra. Never below the GPT floor (6.1+, Terra or higher): a missing model is refused, not swapped. |
| Coding subagents (claude-max-proxy) | `opus`; `fable` for hard engineering; a leading `#opus`/`#fable` forces one. |
| Specialists | `ai` mode on by default: a classifier picks up to `MODEL_ROUTER_SPECIALIST_MAX=6` profiles; no fallback ([docs/specialist-routing.md](docs/specialist-routing.md)). |
| Compression, titles | CLIProxyAPI `gpt-6.1-terra`; titles use the main route. |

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

For registered mobile projects, [set up build-only runners](docs/build-runners.md).
The Linux coordinator sends a verified source snapshot to the Mac over
Tailscale. The Mac runs fixed simulator tests. Windows may stay offline.

Work that a Mac or Windows machine must build or test follows one path, with
every step as a Kanban card so it survives restarts:

1. The coordinator (Claude Opus or Fable) writes the code, pushes a feature
   branch and records the exact 40-character SHA.
2. Mac and Windows workers receive that SHA, build, test, install, launch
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

The automated board and report delivery require the
[optional gateway workflow](docs/discord-kanban-workflow.md). See also
[docs/mobile-validation.md](docs/mobile-validation.md) and
[docs/engineering-completion.md](docs/engineering-completion.md).

## Specialist agents

Start with a profile's instructions. For source-backed answers, add your own
books or notes and check learning status. The repo includes assignment metadata.
[Keep source files private](docs/public-release.md#sharing-knowledge) and review
metadata before pushing.

```bash
make hermes-profile NAME=marketing
hermes kanban create "Positioning for the new plan" --assignee marketing
```

To add books from `/mnt/books`: inventory, classify (dry run), approve, learn.

```bash
make knowledge-inventory     # read-only: uncategorized, imported, missing sources
make knowledge-classify      # AI proposals + reviewed plan (dry run)
make knowledge-apply PLAN="$PLAN" DRY_RUN=1  # set PLAN to the reviewed plan path
make knowledge-apply PLAN="$PLAN" APPROVE=1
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
| Applied on update | changed config, skills and plugins | `make hermes-config-apply`, then reopen Chat |
| Upstream + runbook | Orca install and pairing; foreground server → user service handover | [Remote Orca Servers](https://www.onorca.dev/docs/remote-servers), then [docs/orca-hermes.md](docs/orca-hermes.md) |
| Gated | the twelve capability skills | [docs/capability-activation.md](docs/capability-activation.md) |
| Opt-in pilots | HyperFrames, UI audits, Remotion, BrowserOS neo | [Media and pilots](#media-and-pilots) |
| Per project | a company, its schedules and its answering service | `make company`, [docs/company.md](docs/company.md) |
| Every hour | finished local work to GitHub, each branch under its own name | `make work-push-install`, [docs/work-push.md](docs/work-push.md) |
| Your machines | Mac and Windows workers | [docs/discord-kanban-workflow.md](docs/discord-kanban-workflow.md), [docs/mobile-validation.md](docs/mobile-validation.md) |

`make doctor`, `make specialist-status`, `make capability-compat` and
`make tool-pilots-check` report what is actually installed. A skill in the
repo is not proof that it is live.

## What is in the box

| Piece | Where it runs | What it does |
|-------|---------------|--------------|
| Hermes | host, `~/.hermes` | the agent: TUI, gateway, tools, cron, delegation, profiles, Kanban |
| model-router | Hermes plugin | model tier, specialist and capability selection |
| Honcho | Docker | long-term memory, reasoning via your ChatGPT subscription |
| Ollama | Docker | embeddings for Honcho and the local models you can pick in Orca |
| CLIProxyAPI | Docker `:8317` | ChatGPT subscription as an OpenAI-compatible API |
| claude-max-proxy | host, systemd user service `:3456` | Claude Max subscription as an OpenAI-compatible API; subagents get your repos, toolchains, docker and gh |
| Paperclip | host, systemd user service `:3141` | optional board: goals, issues and org chart per project |
| Browser Use | host (or Cloud) | native Hermes browser tools outside Orca |
| Mac / Windows workers | your machines | their own Hermes; build and test |

## How a task flows

1. You ask in Orca Chat. Hermes uses the selected model and profile.
2. The model-router picks the tier and suggests specialists and skills.
3. Coding goes to a Claude subagent following the `coder` profile: plan,
   implement, verify, commit on a branch, report.
4. Hermes prefers a visible Orca pane for web work. You handle logins and MFA.
5. Device work goes through the engineering workflow.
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
- **Fail closed.** Gated installs, unready tools and missing evidence stop the
  work instead of guessing.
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
```

## Documentation

- Start: [docs/install.md](docs/install.md), [docs/orca-hermes.md](docs/orca-hermes.md), [docs/troubleshooting.md](docs/troubleshooting.md), [docs/README.md](docs/README.md)
- Stack: [docs/hermes.md](docs/hermes.md), [docs/honcho.md](docs/honcho.md), [docs/proxies.md](docs/proxies.md), [docs/browser-use.md](docs/browser-use.md)
- Routing: [docs/model-routing.md](docs/model-routing.md), [docs/specialist-routing.md](docs/specialist-routing.md), [docs/routing-eval.md](docs/routing-eval.md)
- Capabilities: [docs/capability-registry.md](docs/capability-registry.md), [docs/capability-activation.md](docs/capability-activation.md)
- Engineering: [Gateway workflow](docs/discord-kanban-workflow.md), [docs/mobile-validation.md](docs/mobile-validation.md), [docs/hermes-autonomous-development.md](docs/hermes-autonomous-development.md)
- [On-demand skills](docs/optional-tools.md#on-demand-skills) for contribution research, performance traces, GitHub cards and software analysis. Run `make tools-list` or see the [REA example](docs/optional-tools.md#rea-for-one-off-inspection).
- Media and pilots: [docs/marketing-video.md](docs/marketing-video.md), [docs/tool-pilots.md](docs/tool-pilots.md), [tools/ui-audit-pilot/README.md](tools/ui-audit-pilot/README.md), [docs/browseros-neo.md](docs/browseros-neo.md)
- Agents: [docs/company.md](docs/company.md), [docs/orca-fleet.md](docs/orca-fleet.md), [docs/paperclip.md](docs/paperclip.md), [docs/profiles-and-teams.md](docs/profiles-and-teams.md)
- Make output: [docs/make-output-coverage.md](docs/make-output-coverage.md)
- Upstream: [Hermes](https://hermes-agent.nousresearch.com/docs), [Orca](https://github.com/stablyai/orca), [Honcho](https://honcho.dev/docs), [Browser Use](https://docs.browser-use.com), [CLIProxyAPI](https://github.com/router-for-me/CLIProxyAPI), [claude-max-api-proxy](https://github.com/mattschwen/claude-max-api-proxy), [gstack](https://github.com/garrytan/gstack), [PM Skills](https://github.com/phuryn/pm-skills), [HyperFrames](https://github.com/heygen-com/hyperframes), [axe-core](https://github.com/dequelabs/axe-core), [Lighthouse CI](https://github.com/GoogleChrome/lighthouse-ci), [Impeccable](https://github.com/pbakaus/impeccable), [Anatomy](https://github.com/wheresryan22/anatomy)

## Principles

1. One controller. Hermes decides; everything else is a tool or a worker.
2. Subscriptions, not API keys. The proxies are adapters and can be swapped.
3. You own logins, MFA, purchases and anything public. The agents act on them
   only at your explicit request, and you enter credentials and MFA yourself.
4. Verify before "done". Tests run, pages open, files read back.
5. Smallest change that satisfies the task. Feature branches, never `main`.

## License

GPL-3.0. See [LICENSE](LICENSE). Adapted gstack and PM Skills methods and the vendored Anatomy kit keep their MIT notices inside each skill.
