# agent-ops-kit — operator entry points.
#   make help                 list targets
#   make init                 create .env (+secrets), render CLIProxyAPI config
#   make up                   start the Docker half (Honcho, Ollama, CLIProxyAPI)
#   make claude-proxy-install claude-max-proxy on this host (systemd user service)
#   make hermes-install       install/configure Hermes on this host (Discord, Honcho, Browser Use)
#   make hermes-config-apply  re-apply .env to ~/.hermes (forced render, no gateway restart)
SHELL := /usr/bin/env bash
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help

COMPOSE ?= docker compose
ENV_FILE ?= .env
S ?=
NAME ?=

# Read a value from .env using the same parser the scripts use (scripts/lib.sh
# via scripts/envval.sh), so Make and the scripts never disagree on quoting.
define envval
$(shell bash scripts/envval.sh $(1) $(ENV_FILE))
endef

# Human output (scripts/make-ui.py): `$(UI) step|ok|warn|fail|hint "text"` prints
# one status line on stderr, so a recipe's stdout stays machine-readable. Color
# follows `make help`: only when stderr is a terminal; COLOR=1 forces, COLOR=0
# disables, else NO_COLOR (any non-empty value, "0" too) or TERM=dumb disables.
UI := python3 scripts/make-ui.py
# Stream log targets (logs, cliproxyapi-logs*, claude-proxy-logs) are never
# piped through a filter: the producer (docker compose, journalctl) writes straight to the terminal, keeping its own colour, bytes,
# partial-line streaming, exit status and Ctrl-C handling. When colour is off by
# the rule above, its native switch is passed (compose --no-color,
# SYSTEMD_COLORS=0); COLOR=1 does not force producer colour off a terminal.
# router-logs / specialist-logs are different: scripts/router-logs.sh selects
# lines with grep (line-buffered when following). When its stdout is coloured
# (terminal, or COLOR=1 forcing it even when captured) a display-only stage,
# scripts/router-log-colour.py, paints recognised records; otherwise they print
# exactly as grep selected them.
# hermes-logs runs scripts/hermes-logs.sh: with colour off by the rule above it
# execs `tail -n 200 -f` straight to stdout as before; with colour on, tail feeds
# scripts/router-log-colour.py --hermes, which paints Hermes record headers
# (timestamp, level, session, logger), passes other lines intact, writes partial
# lines after a short bounded hold and keeps tail's exit status (pipefail).
# NO_COLOR counts when it is non-empty at all, whitespace included (make-ui.py
# and lib.sh read the raw environment); $(findstring) avoids Make's strip.
UI_NO_COLOR := $(if $(filter 1,$(COLOR)),,$(if $(filter 0,$(COLOR))$(if $(findstring x$(NO_COLOR),x),,1)$(filter dumb,$(TERM)),1))
COMPOSE_LOG_COLOR := $(if $(UI_NO_COLOR), --no-color)
JOURNAL_COLOR := $(if $(UI_NO_COLOR),SYSTEMD_COLORS=0 )
# Bare native targets (down, restart, pull, ps/status, clean, ui-audit-install)
# and the compose steps of up, update and auth-codex keep their producer's
# stdout, stdin/TTY and exit status; Make adds only make-ui.py lines on stderr.
# With colour off by the rule above, the producer's own documented switch is
# passed: compose `--ansi never` (global flag, before the subcommand), npm
# `--color=false`, SYSTEMD_COLORS=0. Nothing forces colour on: COLOR=1 adds no
# flag, so off a terminal compose keeps its own auto choice. `--ansi` governs
# compose's own output only; what a container prints (the CLIProxyAPI device
# login in `run -it`) passes through as the container wrote it. `npm run` gets
# no flag (it would reach the audit scripts as npm_config_color).
COMPOSE_ANSI := $(if $(UI_NO_COLOR), --ansi never)
NPM_COLOR := $(if $(UI_NO_COLOR), --color=false)
# make-ui.py by absolute path, for recipes that cd first.
UI_ABS := python3 '$(CURDIR)/scripts/make-ui.py'
# Shell test: colour a Make-owned prompt (same rule as make-ui.py, on stderr).
UI_STDERR_COLOR := [[ -z "$(UI_NO_COLOR)" && ( -n "$(filter 1,$(COLOR))" || -t 2 ) ]]

# $(call tail_lines,<default>) sets shell var $$n to LINES (env or `make LINES=n`)
# validated as a positive integer, falling back to <default>.
define tail_lines
n="$${LINES:-$(1)}"; [[ "$$n" =~ ^[1-9][0-9]*$$ ]] || { $(UI) fail "LINES must be a positive integer (got '$$n')"; exit 2; }
endef

.PHONY: help init up down restart pull update ps status logs \
	    cliproxyapi-logs cliproxyapi-logs-follow router-logs router-logs-follow \
	    auth-codex auth-claude-proxy claude-proxy-install claude-proxy-update claude-proxy-restart claude-proxy-logs claude-cli-update claude-bridge-check \
	    models honcho-health doctor route-smoke test-router test-make-ui specialist-route specialist-logs specialist-logs-follow specialist-status specialist-install specialist-enable specialist-disable test-specialists test-specialist-activate \
	    local-route-status local-models orca-local-install orca-local-ssh hermes-upgrade hermes-upgrade-check hermes-private-update orca-local-specialist-sync orca-local-specialists orca-local-specialist-logs orca-private-recovery-status local-route-readback specialist-classify-probe test-local-route \
	    windows-vm-network windows-vm-network-status windows-vm-network-off \
	    browseros-neo-check browseros-neo-up browseros-neo-down browseros-neo-status browseros-neo-pause browseros-neo-resume browseros-neo-access browseros-neo-hermes-enable browseros-neo-hermes-disable test-browseros-neo \
	    marketing-video-install marketing-video-render marketing-video-gates test-marketing-video test-anatomy ui-audit-install ui-audit ui-audit-project test-ui-audit-pilot tool-pilots-check tool-pilots-install test-tool-pilots \
	    hermes-install hermes-config-apply hermes-dev-workflow-plan hermes-dev-workflow-apply hermes-profile knowledge-convert knowledge-stage knowledge-refresh knowledge-update knowledge-inventory knowledge-classify knowledge-benchmark knowledge-apply knowledge-legacy-report knowledge-reconcile knowledge-learn knowledge-learn-status test-knowledge-learn test-knowledge-stage test-knowledge-refresh test-knowledge-classify test-knowledge-apply test-document-converter hermes-restart hermes-logs hermes-ui hermes-ui-status hermes-ui-stop workflow-status workflow-gate test-kanban-workflow test-apply-dev-workflow hermes-runtime-patch-status hermes-runtime-patch-apply test-hermes-runtime-patch hermes-native-patch-verify test-hermes-native-patch capability-validate capability-plan capability-select capability-compat capability-activation-check test-capabilities clean

# Rendered by scripts/make-help.py: `##@ Title` starts a section, `##> text`
# is a section note (one paragraph per line), `##| text` lines just above a
# target are wrapped under its entry, `target: ## text` is the summary.
# Color only on a terminal; COLOR=1 forces it, COLOR=0 / NO_COLOR=1 / TERM=dumb
# turn it off. HELP_WIDTH=<n> sets the wrap width.
help: ## Show this help (COLOR=0|1, NO_COLOR=1, HELP_WIDTH=<n>)
	@COLOR='$(COLOR)' NO_COLOR='$(NO_COLOR)' HELP_WIDTH='$(HELP_WIDTH)' python3 scripts/make-help.py $(MAKEFILE_LIST)

##@ Setup and Docker stack

init: ## Create .env with generated secrets and render the CLIProxyAPI config
	@bash scripts/stack-init.sh

up: init ## Start (or update) the Docker half: Honcho, Ollama, CLIProxyAPI
	@$(UI) step "Starting the Docker half"
	@$(COMPOSE)$(COMPOSE_ANSI) up -d --remove-orphans
	@$(UI) ok "Docker half is starting"
	@$(UI) hint "Next: make auth-codex, make claude-proxy-install, make auth-claude-proxy, make doctor"

down: ## Stop the Docker half (data volumes are kept)
	@$(UI) step "Stopping the Docker half (data volumes are kept)"
	@$(COMPOSE)$(COMPOSE_ANSI) down
	@$(UI) ok "Docker half stopped"

restart: ## Restart all containers, or one with S=<service>
	@$(UI) step 'Restarting $(if $(S),$(subst ','\'',$(S)),all containers)'
	@$(COMPOSE)$(COMPOSE_ANSI) restart $(S)
	@$(UI) ok "Restart finished"

pull: ## Pull newer images
	@$(UI) step "Pulling images"
	@$(COMPOSE)$(COMPOSE_ANSI) pull
	@$(UI) ok "Images pulled"

.PHONY: kit-update public-check
public-check: ## Check tracked paths for operator data and book files
	@python3 scripts/check-public-files.py

kit-update: ## Preview upstream kit changes. REV=<full SHA> fast-forwards only the checkout
	@$(if $(filter command line,$(origin REV)),,unset REV && )bash scripts/kit-update.sh

update: ## Pull images, restart containers, refresh + rebuild + restart the Claude proxy
	@$(UI) step "Pulling images"
	@$(COMPOSE)$(COMPOSE_ANSI) pull
	@$(UI) step "Recreating changed containers"
	@$(COMPOSE)$(COMPOSE_ANSI) up -d --remove-orphans
	@$(UI) step "Refreshing claude-max-proxy"
	@$(MAKE) --no-print-directory claude-proxy-update
	@$(UI) ok "Update finished"

ps status: ## Container status
	@$(UI) step "Container status"
	@$(COMPOSE)$(COMPOSE_ANSI) ps

logs: ## Tail container logs (all, or S=<service>)
	@$(COMPOSE) logs$(COMPOSE_LOG_COLOR) -f --tail=200 $(S)

clean: ## Stop the Docker half AND delete its volumes: Honcho memory, Ollama models (asks first)
	@p="This deletes Honcho memory and the Ollama model. Type 'yes' to continue:"; \
	if $(UI_STDERR_COLOR); then p=$$'\e[1;33m'"$$p"$$'\e[0m'; fi; \
	read -r -p "$$p " a; \
	if [[ "$$a" == "yes" ]]; then $(UI) step "Stopping the Docker half and deleting its volumes"; $(COMPOSE)$(COMPOSE_ANSI) down -v; else $(UI) warn "aborted"; fi

##@ Proxies and auth

auth-codex: ## Log the ChatGPT/Codex subscription into CLIProxyAPI (device code flow)
	@$(UI) step "Follow the URL shown, sign in with your ChatGPT account, then come back."
	@$(COMPOSE)$(COMPOSE_ANSI) run --rm --no-deps -it cliproxyapi ./CLIProxyAPI -config /CLIProxyAPI/config.yaml -codex-device-login
	@$(COMPOSE)$(COMPOSE_ANSI) restart cliproxyapi
	@$(UI) hint "Verify with: make models"

claude-proxy-install: ## Build claude-max-proxy from the vendored sources and run it as a systemd user service (re-run after editing .env)
	@bash scripts/claude-max-proxy/install.sh

claude-proxy-update: ## Refresh vendor/claude-max-api-proxy from upstream if reachable (else keep the vendored copy), rebuild, restart
	@bash scripts/claude-max-proxy/sync-upstream.sh
	@bash scripts/claude-max-proxy/install.sh

auth-claude-proxy: ## Log the Claude Max subscription into claude-max-proxy (token stored in .env, service restarted)
	@bash scripts/auth-claude-proxy.sh

claude-proxy-restart: ## Restart claude-max-proxy and the Hermes bridge
	@$(UI) step "Restarting claude-max-proxy.service"
	@$(JOURNAL_COLOR)systemctl --user restart claude-max-proxy.service claude-hermes-bridge.service && $(JOURNAL_COLOR)systemctl --user --no-pager --lines=0 status claude-max-proxy.service claude-hermes-bridge.service

claude-proxy-logs: ## Tail claude-max-proxy and Hermes bridge logs
	@$(JOURNAL_COLOR)journalctl --user -u claude-max-proxy.service -u claude-hermes-bridge.service -n 200 -f

claude-cli-update: ## Update the Claude Code CLI itself (`claude update`); the proxy is claude-proxy-update
	@export PATH="$$HOME/.local/bin:$$PATH"; \
	 command -v claude >/dev/null || { $(UI) fail "claude CLI not found (make claude-proxy-install installs it)"; exit 1; }; \
	 claude update; claude --version

claude-bridge-check: ## Try one claude program behind the Hermes bridge, with a fake API and no sign-in (BIN=/full/path)
	@python3 -IB scripts/claude-max-proxy/bridge_check.py "$(BIN)"

models: ## List models exposed by both proxies (distinguishes down from empty)
	@bash scripts/models.sh

cliproxyapi-logs: ## Last 200 CLIProxyAPI container log lines (LINES=<n> to override)
	@$(call tail_lines,200); $(COMPOSE) logs$(COMPOSE_LOG_COLOR) --tail="$$n" cliproxyapi

cliproxyapi-logs-follow: ## Follow CLIProxyAPI container logs from the last 200 lines (LINES=<n> to override)
	@$(call tail_lines,200); $(COMPOSE) logs$(COMPOSE_LOG_COLOR) -f --tail="$$n" cliproxyapi

##@ Hermes

hermes-install: ## Install Hermes on this host and wire it to Discord, Honcho, both proxies, Browser Use
	@bash scripts/hermes-install.sh

# Re-apply .env to ~/.hermes: config.yaml, SOUL.md and honcho.json are re-rendered
# (.bak copies kept), skills and plugins refreshed. The running gateway keeps the
# old config until make hermes-restart.
hermes-config-apply: ## Apply .env changes: HERMES_SKIP_GATEWAY=1 bash scripts/hermes-install.sh --force; no gateway restart (then make hermes-restart)
	@HERMES_SKIP_GATEWAY=1 bash scripts/hermes-install.sh --force

# Narrow rollout of the dev workflow: only the kanban-workflow skill files and the
# coder profile SOUL.md (when that profile exists), with backups and atomic
# replaces. No config.yaml/.env/honcho/plugins/memories; config keys go through
# `hermes config set` separately (docs/hermes-autonomous-development.md).
hermes-dev-workflow-plan: ## Show what the narrow dev-workflow rollout would copy (kanban-workflow skill + coder SOUL.md); writes nothing [CODER_HOME=<dir>]
	@python3 scripts/apply-dev-workflow.py --plan $(if $(CODER_HOME),--coder-home "$(CODER_HOME)",)

hermes-dev-workflow-apply: ## Copy the kanban-workflow skill + coder SOUL.md into ~/.hermes (backups, atomic, no config, no restart) [CODER_HOME=<dir>]
	@python3 scripts/apply-dev-workflow.py --apply $(if $(CODER_HOME),--coder-home "$(CODER_HOME)",)

hermes-restart: ## Restart the Hermes gateway (Discord bot); refuses while saved model settings are below the GPT floor (model-floor-migrate.py --check)
	@python3 scripts/model-floor-migrate.py --check $(if $(wildcard .env),--env-file .env) \
	  || { $(UI) fail "hermes-restart: refused — migrate the settings above first (python3 scripts/model-floor-migrate.py $(if $(wildcard .env),--env-file .env), then --apply --approve <digest>)"; exit 1; }
	@hermes gateway restart

hermes-runtime-patch-status: ## Per kit runtime patch (hermes/runtime-patches): applied | applicable | conflict | ambiguous | blocked | dirty | unsafe in ~/.hermes/hermes-agent [SRC=<dir>]
	@bash scripts/hermes-runtime-patch.sh status $(if $(SRC),--src "$(SRC)",)

hermes-runtime-patch-apply: ## Apply the applicable kit runtime patches to an ISOLATED checkout SRC=<dir> (installed runtime refused; unexplained local changes on targets refused; a partly applied set resumes)
	@bash scripts/hermes-runtime-patch.sh apply $(if $(SRC),--src "$(SRC)",)

hermes-native-patch-verify: ## Offline, read-only check of the disabled native patch candidate (hermes/native-patches/aux-model-floor): manifest gates + exact SHA-256 + patch shape; no checkout, no git, no writes, nothing applied
	@python3 scripts/hermes-native-patch.py verify

test-hermes-native-patch: ## Run the native-patch artifact + read-only verifier tests (in-memory; no temp files, git repos or ~/.hermes)
	@$(TEST_RUN) "test-hermes-native-patch" python3 -m unittest discover -s scripts/tests -p 'test_native_patch.py'

test-apply-dev-workflow: ## Run the narrow dev-workflow rollout helper tests (temp Hermes homes; never ~/.hermes)
	@$(TEST_RUN) "test-apply-dev-workflow" python3 -m unittest discover -s scripts/tests -p 'test_apply_dev_workflow.py'

test-hermes-runtime-patch: ## Run the runtime-patch helper tests (throwaway git checkout and fixture patches; never ~/.hermes)
	@$(TEST_RUN) "test-hermes-runtime-patch" bash scripts/test_hermes_runtime_patch.sh

hermes-logs: ## Tail Hermes gateway logs, records coloured on a terminal (COLOR=0|1)
	@bash scripts/hermes-logs.sh

.PHONY: notion-setup fleet-add fleet-alert fleet-update fleet-withdraw fleet-supersede fleet-send-back fleet-pause fleet-resume fleet-dispatch fleet-backlog fleet-review fleet-status fleet-report
notion-setup: ## Preview regular Hermes Notion OAuth registration (APPLY=1 to register)
	@python3 scripts/notion_mcp.py $(if $(filter 1,$(APPLY)),--apply,)

.PHONY: notion-connect notion-status notion-discover notion-test notion-sync notion-update
notion-connect: ## Enter a hidden integration token and choose the task source (PROJECT=<slug>)
	@python3 scripts/notion_project.py connect

notion-status: ## Check local credentials and snapshot age (PROJECT=<slug>)
	@python3 scripts/notion_project.py status

notion-discover: ## List shared data sources (PROJECT=<slug>)
	@python3 scripts/notion_project.py discover

notion-test: ## Check read access and list property types (PROJECT=<slug>)
	@python3 scripts/notion_project.py test

notion-sync: ## Refresh the local task snapshot (PROJECT=<slug>)
	@python3 scripts/notion_project.py sync

notion-update: ## Preview a status change (PAGE=... STATUS=... APPLY=1 to write) (PROJECT=<slug>)
	@python3 scripts/notion_project.py update

.PHONY: notion-search notion-read notion-comments notion-sources notion-sync-all notion-write
notion-search: ## Find accessible pages and sources by title (QUERY=...) (PROJECT=<slug>)
	@python3 scripts/notion_project.py search

notion-read: ## Read page text and nested blocks (PAGE=...) (PROJECT=<slug>)
	@python3 scripts/notion_project.py read

notion-comments: ## Read page comments (PAGE=...) (PROJECT=<slug>)
	@python3 scripts/notion_project.py comments

notion-sources: ## Select workspace sources (SOURCES=id,id APPLY=1 saves locally) (PROJECT=<slug>)
	@python3 scripts/notion_project.py sources

notion-sync-all: ## Refresh selected sources without replacing the default task inventory (PROJECT=<slug>)
	@python3 scripts/notion_project.py sync-all

notion-write: ## Preview a single create, append or comment operation from stdin (APPLY=1 writes) (PROJECT=<slug>)
	@python3 scripts/notion_project.py write

fleet-add: ## Queue a trusted task from JSON on stdin (PROJECT=<slug>)
	@python3 scripts/fleet.py add

fleet-alert: ## Deduplicate an incident ID from JSON on stdin (PROJECT=<slug>)
	@python3 scripts/fleet.py alert

fleet-update: ## Record a worker transition and evidence from JSON on stdin (PROJECT=<slug>)
	@python3 scripts/fleet.py update

fleet-withdraw: ## Take a queued task back with a reason from JSON on stdin (PROJECT=<slug>)
	@python3 scripts/fleet.py withdraw

fleet-supersede: ## Close a blocked task that another finished task replaced, from JSON on stdin (PROJECT=<slug>)
	@python3 scripts/fleet.py supersede

fleet-send-back: ## Return a finished task to its worker with the reason on stdin (PROJECT=<slug> ID=<task>, FRESH=1 starts from nothing)
	@python3 -B scripts/fleet_handoff.py "$(PROJECT)" --send-back "$(ID)" --fresh "$(FRESH)"

fleet-pause: ## Pause new dispatch without interrupting workers (PROJECT=<slug>)
	@python3 scripts/fleet.py pause

fleet-resume: ## Allow new dispatch without starting workers (PROJECT=<slug>)
	@python3 scripts/fleet.py resume

fleet-dispatch: ## Preview eligible work or launch with APPLY=1 WORKERS=2 (PROJECT=<slug>)
	@python3 scripts/fleet.py dispatch

fleet-backlog: ## Show queued tasks and eligible IDs (PROJECT=<slug>)
	@python3 scripts/fleet.py backlog

fleet-review: ## Show review and uncertain launches (PROJECT=<slug>)
	@python3 scripts/fleet.py review

.PHONY: fleet-candidate
fleet-candidate: ## Check an integration commit for local staging (PROJECT, REVISION, APPLY=1 to run)
	@python3 -B scripts/fleet_candidate.py

.PHONY: fleet-roadmap
fleet-roadmap: ## Preview outcome evidence and eligible additions without reserving a review
	@python3 -B scripts/fleet.py roadmap

.PHONY: fleet-limits fleet-supervise fleet-team-status
fleet-team-status: ## Preview scheduled manager reviews and handoffs (PROJECT=<slug>)
	@for role in engineering business marketing; do printf '%s ' "$$role"; python3 -B scripts/fleet_team.py "$$role" || exit 1; done

fleet-limits: ## Preview or save project caps (LIMIT, DAILY_WORKERS, DAILY_MANAGERS, MAX_TURNS, RUN_SECONDS, RECOVER_BUDGET, APPLY=1)
	@python3 scripts/fleet.py limits

fleet-supervise: ## Preview worker health, automatic dispatch and daily usage (PROJECT=<slug>)
	@python3 scripts/fleet.py supervise

fleet-status: ## Show recorded worker states (PROJECT=<slug>)
	@python3 scripts/fleet.py status

fleet-report: ## Print the full project ledger (PROJECT=<slug>)
	@python3 scripts/fleet.py report

# Usage checks (here and in the capability/knowledge targets): $(if <required vars>,,...)
# expands to nothing once the required variables are set, so a dry run or a
# real run shows only the command; when one is missing, a $(UI) fail usage line
# goes to stderr (stdout stays empty) and the target exits 2 before any script.
workflow-status: ## Show every card of a Discord->Kanban workflow and its state: rounds, SHAs, lane evidence, review (ID=t_xxxx)
	@$(if $(ID),,$(UI) fail "usage: make workflow-status ID=<any card id of the request>"; exit 2)
	@python3 hermes/skills/kanban-workflow/scripts/workflow.py status "$(ID)"

workflow-gate: ## Check the workflow gate: exit 0 iff the final SHA passed every lane and an independent review (ID=t_xxxx)
	@$(if $(ID),,$(UI) fail "usage: make workflow-gate ID=<report card id>"; exit 2)
	@python3 hermes/skills/kanban-workflow/scripts/workflow.py gate "$(ID)"

hermes-ui: ## Start the Hermes dashboard (config/keys web UI) on 127.0.0.1 (HERMES_UI_PORT, default 9119)
	@bash scripts/hermes-ui.sh start

hermes-ui-status: ## Show whether the Hermes dashboard is running
	@bash scripts/hermes-ui.sh status

hermes-ui-stop: ## Stop the Hermes dashboard
	@bash scripts/hermes-ui.sh stop

##@ Health and routing

doctor: ## Check the whole stack (containers, both proxies, Honcho, Hermes)
	@bash scripts/doctor.sh

honcho-health: ## Check the Honcho API
	@curl -fsS http://127.0.0.1:$(or $(call envval,HONCHO_PORT),8000)/health && echo

route-smoke: ## Read-only routing smoke test: probe /v1/models, degrade-check tiers, run the canary
	@bash scripts/route-smoke.sh

router-logs: ## Last 20 model_router lines from the Hermes agent log, coloured on a terminal (LINES=<n>, COLOR=0|1)
	@bash scripts/router-logs.sh snapshot

router-logs-follow: ## Recent model_router lines, then follow live (survives log rotation)
	@bash scripts/router-logs.sh follow

# Local model roles (routine qwen3.5 / fallback qwen3.6 / agent qwen3.8 by
# default; docs/model-routing.md, Local model roles). All read-only: metadata
# calls go only to the configured local endpoint; nothing is restarted.
local-route-status: ## Read-only: local roles vs endpoint, native fallback chains + aux routes as Hermes resolves them, specialist knobs
	@PATH="$$HOME/.local/bin:$$PATH" python3 scripts/local-route.py status

orca-local-install: ## Install and check the private Orca Hermes stack [ORCA_WORKSPACE=/path/to/repos]
	@python3 -m unittest discover -s scripts/tests -p 'test_orca*.py'
	@python3 docker/orca-local/install.py

.PHONY: orca-upgrade-check orca-upgrade orca-rollback
orca-upgrade-check: ## Compare the running Orca server with the latest stable release
	@python3 -IB scripts/orca_server.py check

orca-upgrade: ## Preview Orca server upgrade. APPLY=1 switches only when idle
	@python3 -IB scripts/orca_server.py $(if $(filter 1,$(DRY_RUN)),check,$(if $(filter 1,$(APPLY)),upgrade,check))

orca-rollback: ## Restore the previous Orca server when idle. DRY_RUN=1 previews
	@python3 -IB scripts/orca_server.py $(if $(filter 1,$(DRY_RUN)),preview-rollback,rollback)

hermes-upgrade: ## Preview the stable upgrade. APPLY=1 updates changed installations from an operator terminal
	@python3 -Bu docker/orca-local/upgrade.py $(if $(filter 1,$(DRY_RUN)),,$(if $(filter 1,$(APPLY)),--apply))

hermes-upgrade-check: ## Compare both Hermes installs with upstream stable and test private compatibility in isolation
	@python3 -Bu docker/orca-local/upgrade_check.py

.PHONY: orca-refuseless orca-refuseless-ssh
orca-refuseless-ssh: ## Preview separate hosted SSH access to the existing pinned peer. APPLY=1 enables and verifies
	@python3 -B docker/orca-local/enable_ssh.py --hosted $(if $(filter 1,$(DRY_RUN)),,$(if $(filter 1,$(APPLY)),--activate))

orca-refuseless: ## Check optional hosted picker settings. APPLY=1 installs an isolated chat service
	@python3 -B docker/orca-local/refuseless.py $(if $(filter 1,$(DRY_RUN)),,$(if $(filter 1,$(APPLY)),--activate))

orca-local-ssh: ## Preview one private SSH connection [SSH_IP=... SSH_USER=...]. APPLY=1 enables and verifies it
	@python3 -B docker/orca-local/enable_ssh.py $(if $(filter 1,$(DRY_RUN)),,$(if $(filter 1,$(APPLY)),--activate))

hermes-private-update: ## Check private Hermes against the reviewed kit pin. APPLY=1 requires a stopped private agent and a different pin
	@python3 -B docker/orca-local/update_runtime.py $(if $(filter 1,$(DRY_RUN)),,$(if $(filter 1,$(APPLY)),--activate))

orca-private-recovery-status: ## Show private checkpoint counts and timer status without opening chats
	@python3 -IB scripts/orca-recovery/supervise.py --private-status
	@systemctl --user is-active hermes-task-recovery.timer

orca-local-specialist-sync: ## Preview private book and router updates. APPLY=1 backs up changes and reloads private plugins [WAIT=1]
	@python3 docker/orca-local/sync_specialists.py $(if $(filter 1,$(APPLY)),--activate) $(if $(filter 1,$(WAIT)),--wait)

orca-local-specialists: ## Check private Orca specialist configuration and installed profiles without opening chat history
	@python3 docker/orca-local/specialist_status.py status

orca-local-specialist-logs: ## Show private routing decisions and tool results (local time, profile and outcome only)
	@python3 docker/orca-local/specialist_status.py history

local-models: ## Read-only: models on the local Ollama endpoint (capabilities, size, loaded, role) [JSON=1 BASE_URL=...]
	@args=(catalog); \
	 [[ "$${JSON:-0}" == "1" ]] && args+=(--json); \
	 [[ -n "$${BASE_URL:-}" ]] && args+=(--base-url "$$BASE_URL"); \
	 python3 scripts/local-route.py "$${args[@]}"

local-route-readback: ## Read-only: live config vs what hermes-install.sh --force renders now (Hermes' own resolver) + local-only invariants; exit 1 on drift
	@python3 scripts/local-route.py readback

specialist-classify-probe: ## Dry-run the specialist router with the LIVE classifier for TASK="..." (AI selection in mode ai; content-free trace; nothing dispatched) [MODE=ai|hybrid|keywords CLASSIFIER=local|cliproxy NO_CALL=1 MODEL= FALLBACK_MODEL= TIMEOUT=]
	@args=(probe); \
	 [[ -n "$${MODE:-}" ]] && args+=(--mode "$$MODE"); \
	 [[ -n "$${CLASSIFIER:-}" ]] && args+=(--classifier "$$CLASSIFIER"); \
	 [[ "$${NO_CALL:-0}" == "1" ]] && args+=(--no-call); \
	 [[ -n "$${MODEL:-}" ]] && args+=(--model "$$MODEL"); \
	 [[ -n "$${FALLBACK_MODEL+x}" ]] && args+=(--fallback-model "$$FALLBACK_MODEL"); \
	 [[ -n "$${TIMEOUT:-}" ]] && args+=(--timeout "$$TIMEOUT"); \
	 python3 scripts/local-route.py "$${args[@]}"

##@ Specialist routing

specialist-route: ## Offline keyword dry-run of the specialist router for TASK="..." or TASK=- < prompt.txt (no model; PLAN=1 shows the note; MODE=ai shows the gate; live AI: specialist-classify-probe)
	@python3 scripts/specialist-route.py $(if $(PLAN),--plan) $(if $(REQUIRE_READY),--require-ready) $(if $(MODE),--mode $(MODE))

specialist-logs: ## Last 20 live specialist-routing decisions from the Hermes agent log, coloured on a terminal (content-free; LINES=<n>, COLOR=0|1)
	@bash scripts/router-logs.sh snapshot specialists

specialist-logs-follow: ## Recent specialist-routing decisions, then follow live (survives log rotation)
	@bash scripts/router-logs.sh follow specialists

# Activation: install = plugin + specialist_* keys via `hermes config set`, read
# back, never restarts. enable = install + a guarded gateway restart (asks; YES=1
# on the make command line skips the question; refused inside Hermes or an
# agent it runs) + a check that the router registered with specialists=on.
specialist-status: ## Read-only: plugin vs repo, specialist_* settings (incl. selection mode), gateway, restart pending, knowledge readiness
	@PATH="$$HOME/.local/bin:$$PATH" python3 scripts/specialist-activate.py status

specialist-install: ## Install the router plugin + set specialist_routing on (hermes config set, read back); NO restart [MAX=0-15 MODE=ai|hybrid|keywords REQUIRE_READY=0|1 CLASSIFIER=none|local|cliproxy PROFILES=a,b|all DRY_RUN=1]
	@args=(install); \
	 [[ -n "$${MAX:-}" ]] && args+=(--max "$$MAX"); \
	 [[ -n "$${MODE:-}" ]] && args+=(--mode "$$MODE"); \
	 [[ "$${REQUIRE_READY:-}" == "1" ]] && args+=(--require-ready); \
	 [[ "$${REQUIRE_READY:-}" == "0" ]] && args+=(--no-require-ready); \
	 [[ -n "$${CLASSIFIER:-}" ]] && args+=(--classifier "$$CLASSIFIER"); \
	 [[ -n "$${PROFILES+x}" ]] && args+=(--profiles "$$PROFILES"); \
	 [[ "$${DRY_RUN:-0}" == "1" ]] && args+=(--dry-run); \
	 PATH="$$HOME/.local/bin:$$PATH" python3 scripts/specialist-activate.py "$${args[@]}"

specialist-enable: ## specialist-install, then restart the gateway (asks; YES=1 skips; refused inside Hermes) and verify specialists=on [same vars incl. MODE=, WAIT=90]
	@args=(enable); \
	 [[ -n "$${MAX:-}" ]] && args+=(--max "$$MAX"); \
	 [[ -n "$${MODE:-}" ]] && args+=(--mode "$$MODE"); \
	 [[ "$${REQUIRE_READY:-}" == "1" ]] && args+=(--require-ready); \
	 [[ "$${REQUIRE_READY:-}" == "0" ]] && args+=(--no-require-ready); \
	 [[ -n "$${CLASSIFIER:-}" ]] && args+=(--classifier "$$CLASSIFIER"); \
	 [[ -n "$${PROFILES+x}" ]] && args+=(--profiles "$$PROFILES"); \
	 [[ "$${DRY_RUN:-0}" == "1" ]] && args+=(--dry-run); \
	 [[ "$(if $(filter command line,$(origin YES)),$(YES))" == "1" ]] && args+=(--yes); \
	 [[ -n "$${WAIT:-}" ]] && args+=(--wait "$$WAIT"); \
	 PATH="$$HOME/.local/bin:$$PATH" python3 scripts/specialist-activate.py "$${args[@]}"

specialist-disable: ## Set specialist_routing: false (read back); NO restart: then make hermes-restart [DRY_RUN=1]
	@args=(disable); \
	 [[ "$${DRY_RUN:-0}" == "1" ]] && args+=(--dry-run); \
	 PATH="$$HOME/.local/bin:$$PATH" python3 scripts/specialist-activate.py "$${args[@]}"

capability-validate: ## Validate the capability registry, source lock, schemas and synthetic company/project examples (read-only; no install/runtime claim)
	@python3 scripts/capability_registry.py validate

capability-plan: ## Read-only capability plan for TASK=<envelope.json> and SELECTION=<selection.json> or CAPS="id id" (explicit offline); FORMAT=summary
	@$(if $(and $(TASK),$(or $(SELECTION),$(CAPS))),,$(UI) fail "usage: make capability-plan TASK=task.json SELECTION=selection.json | CAPS=\"pm.lean-prd ...\" [FORMAT=summary]"; exit 2)
	@python3 scripts/capability-plan.py --task "$(TASK)" $(if $(SELECTION),--selection "$(SELECTION)") $(foreach c,$(CAPS),--capability $(c)) $(if $(FORMAT),--format $(FORMAT))

capability-select: ## Read-only capability selection through the model-router seam for TASK=<envelope.json> TEXT=<prompt file|-> with FIXTURE=<cases.json> (offline) or LIVE=1 (configured classifier)
	@$(if $(and $(TASK),$(TEXT),$(or $(FIXTURE),$(LIVE))),,$(UI) fail "usage: make capability-select TASK=task.json TEXT=prompt.txt FIXTURE=cases.json | LIVE=1"; exit 2)
	@python3 scripts/capability-select.py --task "$(TASK)" --text-file "$(TEXT)" $(if $(FIXTURE),--fixture "$(FIXTURE)",--live)

capability-compat: ## Read-only: capability skills vs the installed Hermes skill rules (source parsed as text), name collisions, model-router drift
	@h="$${HERMES_HOME:-$$HOME/.hermes}"; python3 scripts/capability_compat.py --hermes-agent "$${HERMES_AGENT_DIR:-$$h/hermes-agent}" --skills-root "$$h/skills" --installed-plugin "$$h/plugins/model-router"

capability-activation-check: ## Read-only: the committed activation manifest equals the one computed from source (docs/capability-activation.md)
	@python3 scripts/capability_activation.py check

##@ Knowledge
##> Flow: inventory (what is new) -> classify (writes the reviewed plan plan-<report>.json with complete new-profile specs, plus <report>.review.md and the offline <report>.review.html workspace to read, filter, edit and export the plan) -> knowledge-apply PLAN=<plan> DRY_RUN=1 (report: ready / pending review / pending profile approval / pending error / pending stale for risk labels from an earlier release: regenerate the plan) -> edit/review the plan if needed (decide assign/skip/existing, adjust any new profile spec) -> knowledge-apply PLAN=<plan> APPROVE=1 APPROVE_ALL=<plan id> [SKIP_ERRORS=1] (one command: approve proposals, create profiles, canonical copy once, references, install/sync, learn) -> knowledge-learn-status
##> Legacy flow (still works): classify APPLY=1 / reconcile -> refresh (stage + sync) -> learn. Books assigned through a plan are stored once under data/knowledge-canonical and referenced from each profile's knowledge/refs/ (no duplicate Markdown); refresh never copies them again.
##> Ownership: one canonical profile per book. A second profile only by explicit approval (SECONDARY='<profile>=<source>' SECONDARY_REASON='...', or secondary_reason in the plan) for a substantial, recurring, independent purpose. Books already in several lists are reported, never changed.
##> Library: /mnt/books is read-only; nothing here writes, moves or deletes a book.

##| Read-only. Compares the library (/mnt/books) with every profile book list
##| (hermes/profiles/<p>/knowledge-sources.txt) and reports, by text content:
##| books no list includes, books already imported under another path, and
##| book-list lines missing from the library. Writes and converts nothing.
knowledge-inventory: ## Read-only: library vs. book lists by content: uncategorized, already imported (source not linked), missing sources
	@bash scripts/knowledge-refresh.sh --inventory $(NAME)

##| Manual converter. SRC and DEST are both required (usage error otherwise).
##| Converts the eligible EPUB/PDF files under SRC only (or the named paths in
##| ARGS) into Markdown under DEST. It does NOT find and convert every book under
##| /mnt/books; for profile books use knowledge-stage or knowledge-refresh, which
##| convert automatically. Copy-only; unchanged books are skipped as up-to-date.
knowledge-convert: ## Convert EPUB/PDF under SRC to Markdown in DEST; SRC and DEST required (SRC=/mnt/books/edu DEST=data/knowledge/<profile> [ARGS="--dry-run 'Book folder'"])
	@$(if $(and $(SRC),$(DEST)),,$(UI) fail "usage: make knowledge-convert SRC=<book dir> DEST=<output dir> [ARGS=...]"; exit 2)
	@python3 hermes/skills/document-converter/scripts/doc2md.py --source "$(SRC)" --dest "$(DEST)" $(ARGS)

##| Builds data/knowledge/<NAME> from that profile's book list only. EPUB/PDF
##| books listed there are converted to Markdown automatically by default
##| (KNOWLEDGE_CONVERT=1; set 0 to copy only .md/.txt). Does not sync into
##| Hermes; run hermes-profile next (or use knowledge-refresh for both).
knowledge-stage: ## Build data/knowledge/<NAME> from hermes/profiles/<NAME>/knowledge-sources.txt (NAME=strategy [BOOKS_ROOT=/mnt/books KNOWLEDGE_CONVERT=0])
	@$(if $(NAME),,$(UI) fail "usage: make knowledge-stage NAME=<profile> [BOOKS_ROOT=<dir>]"; exit 2)
	@bash scripts/knowledge-stage.sh "$(NAME)"

##| Runs knowledge-stage (with the same automatic EPUB/PDF conversion of listed
##| books) and then syncs into each installed profile, for every profile with a
##| book list or just NAME. Books no list includes are reported, not converted.
##| Does not run knowledge-learn.
knowledge-refresh: ## After adding books: stage + sync every book-backed profile (or NAME=<profile>) and report updated/current/missing/uncategorized
	@bash scripts/knowledge-refresh.sh $(NAME)

##| Check the library hashes and paths of one profile's shared books.
##| APPLY=1 updates references and stages the profile. Add BOTH=1 only to
##| allow regular provider learning and idle private sync of all profiles.
knowledge-update: ## Preview canonical book changes for NAME. APPLY=1 refreshes assignments and syncs regular knowledge without model calls
	@python3 -B scripts/knowledge-apply.py --refresh-profile "$${NAME:?Set NAME to one profile}" $(if $(filter 1,$(DRY_RUN)),--dry-run,$(if $(filter 1,$(APPLY)),--approve,--dry-run))
ifeq ($(APPLY),1)
ifneq ($(DRY_RUN),1)
	@KIT_LEARN_NEXT="$${BOTH:-}" bash scripts/knowledge-refresh.sh "$$NAME"
ifeq ($(BOTH),1)
	@$(MAKE) --no-print-directory knowledge-learn
	@python3 scripts/knowledge-learn.py --status --json "$$NAME" | python3 -c 'import json,sys; sys.exit(0 if json.load(sys.stdin)[0]["status"] == "ready" else "Profile incomplete. Private sync skipped.")'
	@$(MAKE) --no-print-directory orca-local-specialist-sync APPLY=1 WAIT=1
endif
endif
endif

# Values reach the script through the environment (command-line make variables
# are exported), so book paths with spaces or quotes are passed through intact.
# APPLY counts only when given on the make command line, never from a stray
# exported shell variable.
##| Asks a model which profile each uncategorized book belongs to and prints
##| proposals (dry-run). Also writes the reviewed plan plan-<report>.json: one
##| editable item per book (content hash, proposal, decision assign/skip/
##| existing/review) and any new-profile proposal (never created here); apply
##| it with knowledge-apply. Legacy: APPLY=1 appends approved or guardrail-clean
##| book-list lines and stages a full copy (run knowledge-refresh afterwards).
##| Policy: one canonical profile per book; an approval for a book whose text
##| another profile already has is refused unless given as
##| SECONDARY='<profile>=<source>' with SECONDARY_REASON (the substantial,
##| recurring, independent purpose). Taxonomy: existing broad profiles first;
##| overlapping new-profile proposals are folded into one broad family per run
##| (hermes/knowledge-taxonomy.json, KNOWLEDGE_TAXONOMY=<file>|off); rerun
##| the same command to get consolidated proposals.
knowledge-classify: ## AI proposals + reviewed plan, Markdown review and offline HTML workspace for uncategorized books (dry-run). Then: knowledge-apply PLAN=<plan>. [MODEL=gpt-6.1-terra EFFORT=medium|high SOURCE=<path> CLASSIFIER=local METADATA_ONLY=1 LIMIT=n] Legacy: APPLY=1, APPROVE='<profile>=<source>' / APPROVALS=<file> [APPROVED_ONLY=1]
	@args=(); \
	 [[ -n "$${SOURCE:-}" ]] && args+=("$$SOURCE"); \
	 [[ "$(if $(filter command line,$(origin APPLY)),$(APPLY))" == "1" ]] && args+=(--apply); \
	 [[ "$${APPROVED_ONLY:-0}" == "1" ]] && args+=(--approved-only); \
	 [[ "$${METADATA_ONLY:-0}" == "1" ]] && args+=(--metadata-only); \
	 [[ -n "$${APPROVE:-}" ]] && args+=(--approve "$$APPROVE"); \
	 [[ -n "$${APPROVALS:-}" ]] && args+=(--approvals "$$APPROVALS"); \
	 [[ -n "$${SECONDARY:-}" ]] && args+=(--secondary "$$SECONDARY"); \
	 [[ -n "$${SECONDARY_REASON:-}" ]] && args+=(--secondary-reason "$$SECONDARY_REASON"); \
	 [[ -n "$${CLASSIFIER:-}" ]] && args+=(--classifier "$$CLASSIFIER"); \
	 [[ -n "$${MODEL:-}" ]] && args+=(--model "$$MODEL"); \
	 [[ -n "$${EFFORT:-}" ]] && args+=(--effort "$$EFFORT"); \
	 [[ -n "$${LIMIT:-}" ]] && args+=(--limit "$$LIMIT"); \
	 python3 scripts/knowledge-classify.py "$${args[@]}"

# Benchmark artifacts go under OUT only (default: a timestamped folder in the
# gitignored staging area). The runner imports the classifier's prompt and
# evidence builders but has no code path that touches book lists, profiles or
# data/knowledge. Values reach the script through the environment.
##| Compares CLIProxyAPI models and reasoning efforts on the classification
##| prompt against a versioned rubric (docs/benchmarks/knowledge-classify/
##| rubric-v1.json, built from the operator-reviewed plan). CATALOG=build
##| (default when the catalog is missing) precomputes the exact production
##| evidence from the library once; every cell then gets identical requests.
##| Writes results.json (raw per-request metadata), scores.json and report.md
##| under OUT. Never writes a plan, a manifest or a profile.
knowledge-benchmark: ## Benchmark classifier models x efforts against the rubric; writes results/scores/report under OUT only [RUBRIC=<json> CATALOG=<json>|build OUT=<dir> MODELS=a,b EFFORTS=medium,high REPEATS=2 CONCURRENCY=4 TIMEOUT=120 SOURCES=<n>|stratified]
	@args=(run --rubric "$${RUBRIC:-docs/benchmarks/knowledge-classify/rubric-v1.json}"); \
	 [[ -n "$${OUT:-}" ]] && args+=(--out "$$OUT"); \
	 [[ -n "$${CATALOG:-}" ]] && args+=(--catalog "$$CATALOG"); \
	 [[ -n "$${MODELS:-}" ]] && args+=(--models "$$MODELS"); \
	 [[ -n "$${EFFORTS:-}" ]] && args+=(--efforts "$$EFFORTS"); \
	 [[ -n "$${REPEATS:-}" ]] && args+=(--repeats "$$REPEATS"); \
	 [[ -n "$${CONCURRENCY:-}" ]] && args+=(--concurrency "$$CONCURRENCY"); \
	 [[ -n "$${TIMEOUT:-}" ]] && args+=(--timeout "$$TIMEOUT"); \
	 [[ -n "$${SOURCES:-}" ]] && args+=(--sources "$$SOURCES"); \
	 python3 scripts/knowledge-benchmark.py "$${args[@]}"

# APPROVE and APPROVE_ALL count only when given on the make command line, never
# from a stray exported shell variable. The plan path reaches the script through
# the environment so paths with spaces or quotes stay intact.
##| Applies one reviewed plan in one run. DRY_RUN=1 on an unedited classifier
##| plan is a report, not a wall of errors: ready (assign/skip/existing),
##| pending review (a proposed existing profile), pending profile approval (a
##| new-profile proposal), pending error (classifier error, no target); only
##| structural problems (stale hash, bad name) are errors. APPROVE_ALL=1 is the
##| explicit bulk approval: on a copy of the plan (the file is never edited)
##| pending review -> assign, complete new-profile proposals -> approved and
##| assigned; errors stay pending unless SKIP_ERRORS=1 skips them. Preview it
##| with DRY_RUN=1; the preview prints APPROVE_ALL=<plan id>, which binds the
##| apply to that exact file. Receipt: apply/<plan id>/approval.json.
##| Steps: validate (every executable item decided; approved specs complete;
##| source hashes unchanged; safe names) -> create approved new profiles
##| from hermes/profiles/_template -> append book lists + knowledge-assignments
##| .json -> copy/convert each unique book ONCE into data/knowledge-canonical ->
##| write tiny knowledge/refs/*.ref.md per profile (no duplicate Markdown) ->
##| install or sync the profiles -> knowledge-learn (resumable) -> report +
##| checkpoint under data/knowledge-canonical/apply/<plan id>/. Any refusal
##| stops before a write; a failed step stops nonzero and prints the resume
##| command (same plan; verified work is skipped). Legacy full copies in a
##| profile are reported, never migrated or deleted.
knowledge-apply: ## Apply a reviewed plan in one command: validate -> new profiles -> assign -> canonical copy once -> references -> install -> learn -> report (PLAN=<plan.json> APPROVE=1 [APPROVE_ALL=1|<plan id> SKIP_ERRORS=1 DRY_RUN=1 VERBOSE=1 LEARN=0 INSTALL=0])
	@$(if $(PLAN),,$(UI) fail "usage: make knowledge-apply PLAN=plan-<report>.json APPROVE=1 [APPROVE_ALL=1|<plan id> SKIP_ERRORS=1 DRY_RUN=1 VERBOSE=1 LEARN=0 INSTALL=0]   (plan written by: make knowledge-classify; DRY_RUN=1 reports ready/pending)"; exit 2)
	@args=(--plan "$$PLAN"); \
	 [[ "$(if $(filter command line,$(origin APPROVE)),$(APPROVE))" == "1" ]] && args+=(--approve); \
	 aa="$(if $(filter command line,$(origin APPROVE_ALL)),$(APPROVE_ALL))"; \
	 [[ -n "$$aa" && "$$aa" != "0" ]] && args+=(--approve-all "$$aa"); \
	 [[ "$${SKIP_ERRORS:-0}" == "1" ]] && args+=(--skip-errors); \
	 [[ "$${VERBOSE:-0}" == "1" ]] && args+=(--verbose); \
	 [[ "$${DRY_RUN:-0}" == "1" ]] && args+=(--dry-run); \
	 [[ "$${LEARN:-1}" == "0" ]] && args+=(--no-learn); \
	 [[ "$${INSTALL:-1}" == "0" ]] && args+=(--no-install); \
	 PATH="$$HOME/.local/bin:$$PATH" python3 scripts/knowledge-apply.py "$${args[@]}"

##| Read-only. Lists files under data/knowledge/<profile> whose bytes equal a
##| canonical copy (legacy full copies of books now shared through refs/).
##| Nothing is migrated or deleted; remove a copy by hand after its reference
##| learned. Needs any plan file for the environment checks (PLAN=<plan>).
knowledge-legacy-report: ## Read-only: legacy profile-local copies of books that have a canonical copy (PLAN=<plan.json>)
	@$(if $(PLAN),,$(UI) fail "usage: make knowledge-legacy-report PLAN=<plan.json>"; exit 2)
	@python3 scripts/knowledge-apply.py --plan "$$PLAN" --legacy-report

# Proposal only by default. APPLY counts only on the make command line and only
# together with explicit approvals; it appends book-list lines, nothing else.
##| Finds staged knowledge whose book-list line is gone and library copies of
##| books already staged, and proposes book-list fixes. APPLY=1 with approvals
##| appends the approved lines; nothing is deleted or converted. Also lists
##| books in several book lists (reported only). Linking a source another
##| profile already lists or stages needs SECONDARY= and SECONDARY_REASON=.
knowledge-reconcile: ## Proposal only: staged knowledge with no book-list source, library copies of staged books. APPLY=1 APPROVE='<profile>=<library path>' / APPROVALS=<file> appends approved lines [SCOPE=<library path>]
	@args=(); \
	 [[ "$(if $(filter command line,$(origin APPLY)),$(APPLY))" == "1" ]] && args+=(--apply); \
	 [[ -n "$${APPROVE:-}" ]] && args+=(--approve "$$APPROVE"); \
	 [[ -n "$${APPROVALS:-}" ]] && args+=(--approvals "$$APPROVALS"); \
	 [[ -n "$${SECONDARY:-}" ]] && args+=(--secondary "$$SECONDARY"); \
	 [[ -n "$${SECONDARY_REASON:-}" ]] && args+=(--secondary-reason "$$SECONDARY_REASON"); \
	 [[ -n "$${SCOPE:-}" ]] && args+=(--scope "$$SCOPE"); \
	 python3 scripts/knowledge-reconcile.py "$${args[@]}"

# One bounded headless /learn turn per knowledge file into the exact skill
# <profile>-knowledge; state, logs and a lock live in the profile's
# knowledge-learn/ folder, so an interrupted run resumes where it stopped.
##| Turns a profile's synced Markdown into its <NAME>-knowledge skill with one
##| headless Hermes /learn run per file. A knowledge/refs/*.ref.md reference is
##| learned from the shared canonical copy it points to, after the path and
##| sha256 validate. Re-running resumes; unchanged files are skipped. This is
##| the model-cost step; DRY_RUN=1 lists the work first.
knowledge-learn: ## Learn synced books into <NAME>-knowledge, one file per Hermes run, resumable (NAME=<profile>|all [TIMEOUT=1800 MAX_TURNS=200 LIMIT=n JOBS=1 DRY_RUN=1 FORCE=1 RETRY=1])
	@$(if $(NAME),,$(UI) fail "usage: make knowledge-learn NAME=<profile>|all [TIMEOUT=s LIMIT=n JOBS=n DRY_RUN=1]   (status: make knowledge-learn-status)"; exit 2)
	@args=($(NAME)); \
	 [[ -n "$${TIMEOUT:-}" ]] && args+=(--timeout "$$TIMEOUT"); \
	 [[ -n "$${MAX_TURNS:-}" ]] && args+=(--max-turns "$$MAX_TURNS"); \
	 [[ -n "$${LIMIT:-}" ]] && args+=(--limit "$$LIMIT"); \
	 [[ -n "$${JOBS:-}" ]] && args+=(--jobs "$$JOBS"); \
	 [[ "$${DRY_RUN:-0}" == "1" ]] && args+=(--dry-run); \
	 [[ "$${FORCE:-0}" == "1" ]] && args+=(--force); \
	 [[ "$${RETRY:-0}" == "1" ]] && args+=(--retry); \
	 PATH="$$HOME/.local/bin:$$PATH" python3 scripts/knowledge-learn.py "$${args[@]}"

##| Read-only. Per profile: synced files and size, how many the <NAME>-knowledge
##| skill has learned, how many are still to learn (new or changed) or blocked.
knowledge-learn-status: ## Read-only: raw synced knowledge vs. learned <profile>-knowledge skill per profile (NAME=<profile> [JSON=1])
	@args=(--status $(NAME)); \
	 [[ "$${JSON:-0}" == "1" ]] && args+=(--json); \
	 python3 scripts/knowledge-learn.py "$${args[@]}"

##| Creates the Hermes profile if needed (SOUL.md, .env) and copies the staged
##| Markdown from data/knowledge/<NAME> into it. Run after knowledge-stage;
##| knowledge-refresh already does this sync for installed profiles.
hermes-profile: ## Create/refresh a Hermes profile and sync its staged books from data/knowledge/<NAME> (NAME=marketing [KNOWLEDGE_ROOT=data/knowledge])
	@$(if $(NAME),,$(UI) fail "usage: make hermes-profile NAME=<profile> [KNOWLEDGE_ROOT=<dir>]"; exit 2)
	@bash scripts/hermes-profile.sh "$(NAME)"

##@ Windows VM

windows-vm-network: ## Publish CLIProxyAPI (:8317) + Honcho (:8000) to the Windows VM over Tailscale Serve (Docker stays on 127.0.0.1)
	@bash scripts/windows-vm-network.sh apply

windows-vm-network-status: ## Verify the loopback services and the two Tailscale Serve forwarders for the Windows VM
	@bash scripts/windows-vm-network.sh status

windows-vm-network-off: ## Remove only the two Tailscale Serve forwarders (unrelated Serve/Funnel config is left intact)
	@bash scripts/windows-vm-network.sh off

##@ BrowserOS neo pilot

##> One persistent browser profile in Docker, viewed over noVNC (SSH tunnel), driven by Hermes over MCP. Loopback only; real-account login is NO-GO (docs/browseros-neo.md, Login status).
browseros-neo-check: ## Render the pilot's Compose config and refuse anything outside its loopback-only envelope
	@bash scripts/browseros-neo.sh check

browseros-neo-up: ## Check, start BrowserOS neo, then open the agent MCP path unless paused
	@bash scripts/browseros-neo.sh up

browseros-neo-down: ## Stop and remove the pilot containers (profile kept); operator approval: APPROVE_DOWN=yes
	@bash scripts/browseros-neo.sh down $(if $(filter yes,$(APPROVE_DOWN)),--approve-down,)

browseros-neo-status: ## Reconcile the pause record with the live gate, port and bindings (OPEN/DRAINING/CLOSED/INCONSISTENT)
	@bash scripts/browseros-neo.sh status

browseros-neo-pause: ## Close the agent MCP path, then drain the pinned run budget (CLOSED is not proof the page is quiet)
	@bash scripts/browseros-neo.sh pause

browseros-neo-resume: ## Re-check config/engine/profile against `up`, then reopen the agent MCP path
	@bash scripts/browseros-neo.sh resume

browseros-neo-access: ## Print the SSH tunnel and sign-in steps for the viewer
	@bash scripts/browseros-neo.sh access

browseros-neo-hermes-enable: ## Opt-in: register Neo in the current HERMES_HOME (disabled first, enabled last); needs APPROVE_ACTIVATION=yes
	@bash scripts/browseros-neo.sh hermes-enable $(if $(filter yes,$(APPROVE_ACTIVATION)),--approve-activation,)

browseros-neo-hermes-disable: ## Set mcp_servers.browseros_neo.enabled false in the current HERMES_HOME (entry kept)
	@bash scripts/browseros-neo.sh hermes-disable

##@ Marketing video

##> New videos render with HyperFrames (pinned, local; Chrome behind a dead proxy, no network-isolation proof); ENGINE=remotion selects the legacy Remotion lane explicitly. No fallback between engines. Claims and asset-rights gates run before any render (docs/marketing-video.md).
marketing-video-install: ## Install the pinned engine deps project-locally with npm ci --ignore-scripts [ENGINE=hyperframes|remotion]
	@bash scripts/marketing-video.sh install

##| Without PROPS/PROVENANCE/OUT it renders the tracked synthetic sample into tools/<engine>/out.
marketing-video-render: ## Gates, then render + QA [PROPS= PROVENANCE= OUT= ASSETS= RATIOS=16:9,9:16 QUALITY=draft|looks|delivery ENGINE=hyperframes|remotion]
	@bash scripts/marketing-video.sh render $(if $(PROPS),--props "$(PROPS)",) $(if $(PROVENANCE),--provenance "$(PROVENANCE)",) $(if $(OUT),--out "$(OUT)",) $(if $(ASSETS),--assets "$(ASSETS)",) $(if $(RATIOS),--ratios "$(RATIOS)",) $(if $(QUALITY),--quality "$(QUALITY)",)

marketing-video-gates: ## HyperFrames: claims, rights and project-asset gates only; builds the project, renders nothing [PROPS= PROVENANCE= OUT= ASSETS=]
	@bash scripts/marketing-video.sh gates $(if $(PROPS),--props "$(PROPS)",) $(if $(PROVENANCE),--provenance "$(PROVENANCE)",) $(if $(OUT),--out "$(OUT)",) $(if $(ASSETS),--assets "$(ASSETS)",)

##@ Tool pilots (local, advisory)

##> Project-local pilots: axe-core, Lighthouse CI (filesystem upload) and the Impeccable detector (advisory) against owned fixtures or your own static pages served on 127.0.0.1 (tools/ui-audit-pilot). No hooks, no global installs, no uploads. Fresh machine: make tool-pilots-check, then TOOL_PILOTS_ALLOW_DOWNLOADS=1 make tool-pilots-install (docs/tool-pilots.md).
# TOOLS, PROJECT, PAGES and OUT reach the scripts through the environment (make
# exports command-line variables), never pasted into recipe text, so values with
# spaces or quotes pass through unchanged.
.PHONY: understand-install understand-status understand-update understand-query caveman-install caveman-status caveman-benchmark caveman-mode caveman-enable caveman-disable caveman-compress caveman-recover
understand-install: ## Install pinned Understand Anything skills for regular Hermes
	@python3 -IB scripts/optional-tools.py $@

understand-status: ## Check graph tool and skill links
	@python3 -IB scripts/optional-tools.py $@

understand-update: ## Preview PROJECT refresh. APPLY=1 runs Hermes with configured provider
	@APPLY=$(if $(and $(filter command line,$(origin APPLY)),$(filter 1,$(APPLY))),1,0) python3 -IB scripts/optional-tools.py $@

understand-query: ## Search a local graph with PROJECT and QUERY
	@python3 -IB scripts/optional-tools.py $@

caveman-install: ## Build pinned standalone Caveman engine locally
	@python3 -IB scripts/optional-tools.py $@

caveman-status: ## Check engine and opt-in state
	@python3 -IB scripts/optional-tools.py $@

caveman-benchmark: ## Measure synthetic log compression and verify exact recovery
	@python3 -IB scripts/optional-tools.py $@

caveman-mode: ## Set automatic MODE=adaptive, aggressive, minimal or off for regular Hermes
	@python3 -IB scripts/optional-tools.py $@

caveman-enable: ## Benchmark and enable stdin plus installed regular Hermes test compression
	@python3 -IB scripts/optional-tools.py $@

caveman-disable: ## Disable compression and preserve recovery
	@python3 -IB scripts/optional-tools.py $@

caveman-compress: ## Compress stdin locally and report recovery handle on stderr
	@python3 -IB scripts/optional-tools.py $@

caveman-recover: ## Write original output to stdout with HANDLE
	@python3 -IB scripts/optional-tools.py $@

.PHONY: tools-list tools-status tools-install tools-enable tools-disable tools-update tools-remove tools-doctor
tools-list: ## List on-demand integrations without running them
	@python3 -IB scripts/on_demand.py $@

tools-status: ## Show optional tool pins and enabled skills
	@python3 -IB scripts/on_demand.py $@

tools-doctor: ## Check installed skills and CLI startup without network sync
	@python3 -IB scripts/on_demand.py $@

tools-install: ## Install the reviewed pin for TOOL without enabling
	@python3 -IB scripts/on_demand.py $@

tools-enable: ## Expose the installed TOOL skill in regular Hermes
	@python3 -IB scripts/on_demand.py $@

tools-disable: ## Withdraw the managed TOOL skill
	@python3 -IB scripts/on_demand.py $@

tools-update: ## Preview TOOL update. APPLY=1 installs and switches an enabled skill
	@APPLY=$(if $(and $(filter command line,$(origin APPLY)),$(filter 1,$(APPLY))),1,0) python3 -IB scripts/on_demand.py $@

tools-remove: ## Remove disabled TOOL at the current kit pin
	@python3 -IB scripts/on_demand.py $@

.PHONY: optional-tools
optional-tools: ## Print the optional tool guide offline without installing anything
	@cat docs/optional-tools.md

tool-pilots-check: ## Check Node 22+, npm, Chrome, FFmpeg and the installed pins; downloads nothing [TOOLS=ui-audit,hyperframes]
	@bash scripts/tool-pilots.sh check

##| Downloads the pinned packages from the npm registry into tools/<tool>/node_modules only; refuses without TOOL_PILOTS_ALLOW_DOWNLOADS=1.
tool-pilots-install: ## Project-local npm ci --ignore-scripts for each pilot (explicit opt-in) [TOOLS=ui-audit,hyperframes]
	@bash scripts/tool-pilots.sh install

ui-audit-install: ## Install the pinned UI-audit pilot deps project-locally (npm ci --ignore-scripts)
	@$(UI) step "Installing the UI-audit pilot deps (npm ci --ignore-scripts)"
	@cd tools/ui-audit-pilot && npm ci --ignore-scripts --no-audit --no-fund$(NPM_COLOR)
	@$(UI) ok "UI-audit pilot deps installed"

ui-audit: ## Run axe, Lighthouse CI and Impeccable on the owned fixtures; reports stay in tools/ui-audit-pilot/reports (exit 2 = seeded findings)
	@cd tools/ui-audit-pilot && rc=0; for s in axe lhci impeccable; do $(UI_ABS) step "ui-audit: $$s"; npm run --silent audit:$$s || rc=$$?; done; \
	 if (( rc )); then $(UI_ABS) warn "ui-audit finished with exit $$rc (2 = seeded findings)"; else $(UI_ABS) ok "ui-audit finished"; fi; exit $$rc

##| PROJECT is an absolute directory of built static pages (not your home, /, a hidden or system dir); the pilot serves only that directory on 127.0.0.1 and only navigates to the listed pages (other localhost URLs are refused as targets; pages can still load subresources from other 127.0.0.1 ports; no network isolation). Each run writes a new OUT/<run-id>/ (default OUT tools/ui-audit-pilot/reports/project-<name>-<hash>), never into PROJECT, and never deletes or overwrites existing reports. make exits 2 on any failure; the script's own code (shown as Error 1 = tool error/refused, Error 2 = findings) is in docs/tool-pilots.md.
ui-audit-project: ## Run the phone-width and link check, axe, Lighthouse CI and Impeccable on your own static pages [PROJECT=/abs/dir PAGES=index.html,docs/a.html OUT=]
	@bash scripts/ui-audit-project.sh

##@ Tests (offline)

# Test runs: `$(TEST_RUN) "<label>" <command> [args...]` prints a coloured
# heading ($(UI) step, stderr), runs the command in the foreground with no pipe,
# capture or filter, so its own output, colour, partial lines, exit status and
# Ctrl-C handling are untouched, then prints [OK] <label> or
# [FAIL] <label> (exit <n>) and exits with the command's own status. Only these
# heading/result lines are coloured (same COLOR/NO_COLOR/TERM rule as $(UI));
# the test tool's output is never recoloured. A multi-step target prints one
# heading per step and, as before, stops at the first failing step.
TEST_RUN = run_test() { local label="$$1" rc=0; shift; $(UI) step "$$label"; "$$@" || rc=$$?; if (( rc )); then $(UI) fail "$$label (exit $$rc)"; else $(UI) ok "$$label"; fi; return "$$rc"; }; run_test

# npm must run inside the pilot dir, but $(UI) inside $(TEST_RUN) is repo-relative,
# so the cd happens in the child (a failed cd fails the step, npm never runs).
test-ui-audit-pilot: ## Run the UI-audit pilot tests (real axe/LHCI/Impeccable on 127.0.0.1 fixtures; needs ui-audit-install and Chrome)
	@$(TEST_RUN) "test-ui-audit-pilot" sh -c 'cd "$$1" && exec npm test' sh tools/ui-audit-pilot

test-tool-pilots: ## Run the tool-pilots setup/check script tests with stub node/npm/chrome (offline; downloads nothing)
	@$(TEST_RUN) "test-tool-pilots" bash scripts/test_tool_pilots.sh

test-marketing-video: ## Run the marketing-video gate/builder tests, the engine dispatcher tests and the HyperFrames render/gate colour tests (offline, no render; colour tests need node 22+ and ffmpeg, else those classes skip) [ENGINE=hyperframes|remotion]
	@$(TEST_RUN) "test-marketing-video: scripts/marketing-video.sh" bash scripts/marketing-video.sh test
	@$(TEST_RUN) "test-marketing-video: scripts/test_marketing_video.sh" bash scripts/test_marketing_video.sh
	@$(TEST_RUN) "test-marketing-video: test_node_marketing_colour.py" python3 -m unittest discover -s scripts/tests -p 'test_node_marketing_colour.py' -v

test-anatomy: ## Run the Anatomy skill tests: closure, workspace no-clobber, full MIT license in built pages/sheets, Chrome flag argv, trusted targets (node 20.10+; 22.18+ for the TS kit checks; Chrome for the print check)
	@$(TEST_RUN) "test-anatomy" python3 -m unittest discover -s scripts/tests -p 'test_anatomy_skill.py' -v

test-browseros-neo: ## Run the BrowserOS neo pilot config/wrapper/gate tests (offline, starts no containers)
	@$(TEST_RUN) "test-browseros-neo: scripts/test_browseros_neo.sh" bash scripts/test_browseros_neo.sh
	@$(TEST_RUN) "test-browseros-neo: scripts/test_browseros_neo_hermes_txn.sh" bash scripts/test_browseros_neo_hermes_txn.sh

test-make-ui: ## Run the human-output colour tests (doc2md: test-document-converter): status lines, per-stream TTY colour, COLOR/NO_COLOR/TERM=dumb, native log targets and progress headings, record colour, usage/test headings, make help, script labels, profile/staging summaries, Python term styles, workflow status (gate plain), models/route-smoke labels, proxy health-wait prefix, doctor summary + private diagnostic files, BrowserOS access warning + marketing ENGINE error, proxy upstream-sync outcome words, coverage inventory (offline, stub producers)
	@$(TEST_RUN) "test-make-ui: test_make_ui.py" python3 -m unittest discover -s scripts/tests -p 'test_make_ui.py'
	@$(TEST_RUN) "test-make-ui: test_make_usage_test_colour.py" python3 -m unittest discover -s scripts/tests -p 'test_make_usage_test_colour.py'
	@$(TEST_RUN) "test-make-ui: test_makefile.py" python3 -m unittest discover -s scripts/tests -p 'test_makefile.py'
	@$(TEST_RUN) "test-make-ui: test_make_native_progress.py" python3 -m unittest discover -s scripts/tests -p 'test_make_native_progress.py'
	@$(TEST_RUN) "test-make-ui: test_make_compose_ansi.py" python3 -m unittest discover -s scripts/tests -p 'test_make_compose_ansi.py'
	@$(TEST_RUN) "test-make-ui: test_script_status_colour.py" python3 -m unittest discover -s scripts/tests -p 'test_script_status_colour.py'
	@$(TEST_RUN) "test-make-ui: test_hermes_logs.py" python3 -m unittest discover -s scripts/tests -p 'test_hermes_logs.py'
	@$(TEST_RUN) "test-make-ui: test_knowledge_profile_color.sh" bash scripts/test_knowledge_profile_color.sh
	@$(TEST_RUN) "test-make-ui: test_term_style.py" python3 -m unittest discover -s scripts/tests -p 'test_term_style.py'
	@$(TEST_RUN) "test-make-ui: test_knowledge_term_style.py" python3 -m unittest discover -s scripts/tests -p 'test_knowledge_term_style.py'
	@$(TEST_RUN) "test-make-ui: test_lifecycle_term_style.py" python3 -m unittest discover -s scripts/tests -p 'test_lifecycle_term_style.py'
	@$(TEST_RUN) "test-make-ui: test_capability_plan_colour.py" python3 -m unittest discover -s scripts/tests -p 'test_capability_plan_colour.py'
	@$(TEST_RUN) "test-make-ui: test_knowledge_kcrb_colour.py" python3 -m unittest discover -s scripts/tests -p 'test_knowledge_kcrb_colour.py'
	@$(TEST_RUN) "test-make-ui: test_route_summary_colour.py" python3 -m unittest discover -s scripts/tests -p 'test_route_summary_colour.py'
	@$(TEST_RUN) "test-make-ui: test_network_status_colour.sh" bash scripts/test_network_status_colour.sh
	@$(TEST_RUN) "test-make-ui: test_workflow_status_colour.py" python3 -m unittest discover -s scripts/tests -p 'test_workflow_status_colour.py'
	@$(TEST_RUN) "test-make-ui: test_models_route_smoke_colour.py" python3 -m unittest discover -s scripts/tests -p 'test_models_route_smoke_colour.py'
	@$(TEST_RUN) "test-make-ui: test_proxy_health_wait_colour.py" python3 -m unittest discover -s scripts/tests -p 'test_proxy_health_wait_colour.py'
	@$(TEST_RUN) "test-make-ui: test_doctor_summary_colour.py" python3 -m unittest discover -s scripts/tests -p 'test_doctor_summary_colour.py'
	@$(TEST_RUN) "test-make-ui: test_access_engine_colour.py" python3 -m unittest discover -s scripts/tests -p 'test_access_engine_colour.py'
	@$(TEST_RUN) "test-make-ui: test_proxy_sync_upstream_colour.py" python3 -m unittest discover -s scripts/tests -p 'test_proxy_sync_upstream_colour.py'
	@$(TEST_RUN) "test-make-ui: test_make_output_coverage_doc.py" python3 -m unittest discover -s scripts/tests -p 'test_make_output_coverage_doc.py'

test-router: ## Run the model-router unit suite (offline)
	@$(TEST_RUN) "test-router" python3 -m unittest discover -s scripts/tests -p 'test_*.py'

test-local-route: ## Run the local-role / hybrid classifier / config-render tests (temp HERMES_HOME, stub endpoint; offline)
	@$(TEST_RUN) "test-local-route" python3 -m unittest discover -s scripts/tests -p 'test_local_route.py'

test-specialists: ## Run only the specialist-router tests (offline, temp fixtures)
	@$(TEST_RUN) "test-specialists" python3 -m unittest discover -s scripts/tests -p 'test_specialist*.py'

test-specialist-activate: ## Run only the specialist activation tests (stub hermes/systemctl, temp HERMES_HOME; offline)
	@$(TEST_RUN) "test-specialist-activate" python3 -m unittest discover -s scripts/tests -p 'test_specialist_activate.py'

test-knowledge-learn: ## Run the knowledge-learn tests (temp HERMES_HOME, stub hermes and /learn prompt; offline)
	@$(TEST_RUN) "test-knowledge-learn" python3 -m unittest discover -s scripts/tests -p 'test_knowledge_learn.py'

test-knowledge-refresh: ## Run the knowledge-refresh tests (temp library, profiles, HERMES_HOME; offline)
	@$(TEST_RUN) "test-knowledge-refresh" bash scripts/test_knowledge_refresh.sh

test-knowledge-classify: ## Run the knowledge-classify/reconcile/match tests (synthetic library, stub classifier server; offline)
	@$(TEST_RUN) "test-knowledge-classify" python3 -m unittest discover -s scripts/tests -p 'test_knowledge_*.py'

test-knowledge-stage: ## Run the knowledge-stage tests (temp library, stub converter, offline)
	@$(TEST_RUN) "test-knowledge-stage" bash scripts/test_knowledge_stage.sh

test-knowledge-apply: ## Run the reviewed-plan / knowledge-apply / bulk-approval tests (temp library, profiles, canonical store, stub hermes; offline)
	@$(TEST_RUN) "test-knowledge-apply: test_knowledge_appl*.py" python3 -m unittest discover -s scripts/tests -p 'test_knowledge_appl*.py'
	@$(TEST_RUN) "test-knowledge-apply: test_knowledge_approve_all.py" python3 -m unittest discover -s scripts/tests -p 'test_knowledge_approve_all.py'

test-document-converter: ## Run the document-converter tests, including doc2md colour (synthetic EPUB/PDF fixtures, offline)
	@$(TEST_RUN) "test-document-converter: test_document_converter.py" python3 -m unittest discover -s scripts/tests -p 'test_document_converter.py'
	@$(TEST_RUN) "test-document-converter: test_doc2md_color.py" python3 -m unittest discover -s scripts/tests -p 'test_doc2md_color.py'

test-capabilities: ## Run the capability registry/planner tests (strict JSON, schemas, lock, readiness, planning, CLIs; temp dirs, offline)
	@$(TEST_RUN) "test-capabilities: test_capability_*.py" python3 -m unittest discover -s scripts/tests -p 'test_capability_*.py'
	@$(TEST_RUN) "test-capabilities: test_specialist_capability_seam.py" python3 -m unittest discover -s scripts/tests -p 'test_specialist_capability_seam.py'

test-kanban-workflow: ## Run the Discord->Kanban workflow tests (fake runner, temp git repos; real hermes CLI on a temp board when installed), the repo_lease tests (leases, writers, manifests), the completion-policy tests and the Dev-test-mode removal tests
	@$(TEST_RUN) "test-kanban-workflow: test_build_runners.py" python3 -m unittest discover -s scripts/tests -p 'test_build_runners.py'
	@$(TEST_RUN) "test-kanban-workflow: test_kanban_workflow.py" python3 -m unittest discover -s scripts/tests -p 'test_kanban_workflow.py'
	@$(TEST_RUN) "test-kanban-workflow: test_repo_lease.py" python3 -m unittest discover -s scripts/tests -p 'test_repo_lease.py'
	@$(TEST_RUN) "test-kanban-workflow: test_completion.py" python3 -m unittest discover -s scripts/tests -p 'test_completion.py'
	@$(TEST_RUN) "test-kanban-workflow: test_dev_test_mode_retired.py" python3 -m unittest discover -s scripts/tests -p 'test_dev_test_mode_retired.py'

.PHONY: paperclip-install paperclip-status
paperclip-install: ## Install the local Paperclip service and regular Hermes task bridge
	@bash scripts/paperclip-install.sh

paperclip-status: ## Check the local Paperclip API
	@curl --noproxy '*' -fsS http://127.0.0.1:3141/api/health

.PHONY: mission
mission: override export MISSION := $(value MISSION)
mission: ## Plan goals and tasks from a mission with specialist advice (PROJECT, MISSION, APPLY=1 to create)
	@python3 -B scripts/fleet_mission.py "$(PROJECT)" $(if $(filter 1,$(APPLY)),--apply,)

.PHONY: fleet-paperclip-install
fleet-paperclip-install: ## Enable the project roadmap sync timer
	@PROJECT="$(PROJECT)" bash scripts/fleet-paperclip-install.sh

.PHONY: fleet-coder
fleet-coder: ## Build the locked worker home for Hermes coding workers and the reviewer (previews; APPLY=1 writes)
	@python3 -B scripts/fleet_coder.py $(if $(filter 1,$(APPLY)),--apply,)

.PHONY: profile-fallbacks
profile-fallbacks: ## Take the full-shell Claude proxy out of the advisory profiles' fallback chain (previews; APPLY=1 writes)
	@python3 -B scripts/profile-fallbacks.py $(if $(filter 1,$(APPLY)),--apply,)

.PHONY: fleet-bridge-install
fleet-bridge-install: ## Install the workers' own Claude bridge without restarting the other two services
	@bash scripts/claude-max-proxy/install.sh --fleet-bridge

.PHONY: fleet-handoff-install
fleet-handoff-install: export PROJECT := $(value PROJECT)
fleet-handoff-install: ## Enable supervised review and integration for a configured project
	@bash scripts/fleet-handoff-install.sh

.PHONY: company company-status fleet-approve fleet-consult
company: override export MISSION := $(value MISSION)
company: export REPO := $(value REPO)
company: export BASE := $(value BASE)
company: ## Give a project a company of agents (PROJECT, first time also REPO, BASE and MISSION)
	@python3 -B scripts/fleet_company_setup.py "$(PROJECT)"

company-status: ## Show the owner page, roles and what waits for the owner (PROJECT=<slug>)
	@python3 -B scripts/fleet_company.py "$(PROJECT)" --show

fleet-consult: export TO := $(value TO)
fleet-consult: ## Ask up to 3 specialists the question on stdin, or list them without TO (PROJECT=<slug> TO="strategy marketing")
	@python3 -B scripts/fleet_company.py "$(PROJECT)" --consult

fleet-approve: ## Approve one reviewed payment or database change (PROJECT=<slug> ID=<task>)
	@python3 -B scripts/fleet_handoff.py "$(PROJECT)" --approve "$(ID)"

.PHONY: work-push work-push-install
work-push: ## Show finished local work GitHub does not have (APPLY=1 pushes each branch under its own name)
	@python3 -B scripts/work_push.py $(if $(filter 1,$(APPLY)),--apply,)

work-push-install: ## Push finished local work every hour
	@bash scripts/work-push-install.sh

.PHONY: company-backup company-backup-install
company-backup: ## Show what the private backup of company notes and the board would save (APPLY=1 saves it)
	@python3 -B scripts/company_backup.py $(if $(filter 1,$(APPLY)),--apply,)

company-backup-install: ## Back up company notes and the board every day
	@bash scripts/company-backup-install.sh

.PHONY: disk-clean disk-check disk-care-install
disk-clean: ## Show what the nightly Docker cleanup would delete (APPLY=1 deletes it)
	@python3 -B scripts/disk_care.py clean $(if $(filter 1,$(APPLY)),--apply,)

disk-check: ## Show how full the disk is and what takes the most space
	@python3 -B scripts/disk_care.py check --show

disk-care-install: ## Clean up Docker every night and check the disk every morning
	@bash scripts/disk-care-install.sh

.PHONY: resource-watch resource-limits-install
resource-watch: ## Show how long programs wait for CPU, disk and memory now
	@python3 -B scripts/resource_watch.py --show

resource-limits-install: ## Let the desktop go before agent commands, and watch the load (REMOVE=1 undoes it)
	@bash scripts/resource-limits-install.sh $(if $(filter 1,$(REMOVE)),--remove,)

.PHONY: kit-watch kit-watch-install
kit-watch: ## Show what is wrong now and what the watch told you last
	@python3 -B scripts/kit_watch.py status

kit-watch-install: override export BOT := $(value BOT)
kit-watch-install: ## Let an Orca bot tell you when something needs you (BOT="<name>", APPLY=1 sets it up)
	@python3 -B scripts/kit_watch_setup.py $(if $(filter 1,$(APPLY)),--apply,) -- "$$BOT"

.PHONY: kit-incidents
kit-incidents: override export PROJECT := $(value PROJECT)
kit-incidents: ## Count agent failures by class from the fleet folders (PROJECT=<slug>, APPLY=1 saves them privately)
	@python3 -B scripts/kit_incidents.py --project "$$PROJECT" $(if $(filter 1,$(APPLY)),--apply,)

.PHONY: kit-eval kit-protected
kit-eval: override export BASE := $(value BASE)
kit-eval: override export HEAD := $(value HEAD)
kit-eval: override export CASE := $(value CASE)
kit-eval: override export REPEATS := $(value REPEATS)
kit-eval: ## Check the eval cases, or compare two kit revisions with APPLY=1, which calls models (BASE, HEAD, CASE=<id>, REPEATS=3)
	@python3 -B scripts/kit_eval.py --base "$$BASE" --head "$$HEAD" --case "$$CASE" $${REPEATS:+--repeats "$$REPEATS"} $(if $(filter 1,$(APPLY)),--apply,)

kit-protected: override export BASE := $(value BASE)
kit-protected: ## Name the changed files only the owner may merge (BASE=<ref>, STRICT=1 fails on one)
	@python3 -B scripts/kit_protected.py $(if $(filter 1,$(STRICT)),--strict,) -- "$$BASE"
