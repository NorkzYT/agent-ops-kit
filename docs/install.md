# Install

One Linux host runs everything. Hermes and the Claude proxy run on the host
(they need the terminal, the browser, your repos and your toolchains).
Honcho, Ollama and CLIProxyAPI run in Docker.

![Daily Orca and Hermes workflow](assets/flow.drawio.svg)

## Prerequisites

- Linux host (Ubuntu 22.04+ or Debian 12+ tested), a non-root user with `sudo`
  and in the `docker` group
- Docker Engine 24+ with the Compose plugin (`docker compose version`)
- Node.js 24+ (`node -v`), `git`, `curl`, `make`
- A ChatGPT subscription (Plus, Pro or Team) for the orchestrator model
- A Claude Max subscription for the coding worker
- Optional gateway only. Create a Discord application with a bot user. Enable **Message Content Intent** and
  **Server Members Intent** under Bot, and invite it to your server with the
  `bot` and `applications.commands` scopes.
- 4 CPU / 8 GB RAM minimum. Ollama runs a small embedding model on the CPU;
  each concurrent Claude Code session wants about a core and 4 GB more.

## Install

For Orca Chat, see [Orca setup](orca-hermes.md). To add a private Ollama
account, [configure the local tags](orca-local.md) in step 6 and run
`make orca-local-install` after Hermes Chat works. The Discord settings
below are for the optional bot.

```bash
git clone https://github.com/NorkzYT/agent-ops-kit.git
cd agent-ops-kit

make init                 # 1. .env with generated secrets, CLIProxyAPI config
make up                   # 2. start Honcho, Ollama, CLIProxyAPI (Docker)
make auth-codex           # 3. sign in with the ChatGPT account (device code)
make claude-proxy-install # 4. build claude-max-proxy, install it as a systemd user service
make auth-claude-proxy    # 5. sign in with the Claude Max account (token is stored in .env)
# 6. Optional bot only. Set DISCORD_BOT_TOKEN, DISCORD_ALLOWED_USERS and DISCORD_HOME_CHANNEL in .env
make hermes-install       # 7. install and configure Hermes
make doctor
```

Open the checkout in Orca and [verify your first chat](../README.md#work-from-orca).
The gateway check may warn on an Orca-only host.

## What each step does

**`make init`** copies `.env.example` to `.env` (mode 600), fills
`CLIPROXY_API_KEY`, `CLIPROXY_MANAGEMENT_KEY` and `HONCHO_DB_PASSWORD` with
random values, renders `data/cliproxyapi/config.yaml` and creates the `data/`
directories the containers write to. Safe to re-run.

**`make up`** runs `docker compose up -d`. First start pulls the Honcho,
pgvector, Redis, Ollama and CLIProxyAPI images, and Ollama downloads the
embedding model (about 270 MB). Honcho waits for that, so the first `make up`
takes a few minutes. Watch with `make logs`.

**`make auth-codex`** runs CLIProxyAPI's Codex device login. Open the URL it
prints, sign in with the ChatGPT account, and the OAuth state is saved under
`data/cliproxyapi/auths/`. `make models` should now list GPT models.

**`make claude-proxy-install`** checks for Node.js 24+, installs the Claude
Code CLI to `~/.local/bin` if missing, builds the vendored
[claude-max-api-proxy](https://github.com/mattschwen/claude-max-api-proxy)
sources in `vendor/`, renders `data/claude-max-proxy/proxy.env` and
`~/.config/systemd/user/claude-max-proxy.service` (with the CPU, memory and
task limits from `.env`), enables and starts the service. Without a token the
service idles. Re-run it after changing the proxy settings in `.env`. Newer
proxy sources: `make claude-proxy-update` (uses the vendored copy when
upstream is unreachable). Details in [proxies.md](proxies.md).

**`make auth-claude-proxy`** runs `claude setup-token` on the host against
the proxy's private config dir. Sign in with the Claude Max account, paste the
printed `sk-ant-oat01-...` token when asked, and the script stores it in
`.env` as `CLAUDE_CODE_OAUTH_TOKEN`, restarts the service and waits for it to
answer. The token lasts about a year.

**`make hermes-install`** runs the official Hermes installer if `hermes` is
missing, then writes `~/.hermes/config.yaml`, `~/.hermes/.env`,
`~/.hermes/honcho.json`, the orchestrator `SOUL.md`, and the kit skills. If a
Discord token is set it installs the gateway as a systemd user service
(`hermes-gateway.service`) and runs `hermes doctor`. On a re-run an existing
`config.yaml` is left alone and the new render is written next to it as
`config.yaml.agent-ops-kit`. To apply `.env` changes to a running install, use
[Change a setting](#change-a-setting) instead.

**`make doctor`** checks files, containers, the host proxy service, all three
HTTP endpoints, the Ollama model, and the Hermes configuration and gateway.

Both host services are systemd *user* units. So they start at boot without a
login, run once: `sudo loginctl enable-linger $USER`.

## Change a setting

`.env` in the checkout is the source of truth. `make hermes-install` renders it
into `~/.hermes`; the gateway reads `~/.hermes` only when it starts. Applying a
change is three separate steps: preview, apply, restart. Run them from your own
terminal in the checkout, not from a Hermes or Discord turn (a restart from
inside Hermes kills that turn).

1. Edit `.env`, then preview the render. Nothing under `~/.hermes` is written
   and `hermes` is not needed:

   ```bash
   bash scripts/hermes-install.sh --render-only /tmp/hermes-next.yaml
   diff ~/.hermes/config.yaml /tmp/hermes-next.yaml
   ```

2. Apply without restarting:

   ```bash
   make hermes-config-apply      # runs: HERMES_SKIP_GATEWAY=1 bash scripts/hermes-install.sh --force
   make local-route-readback     # "live config matches the render; local-only invariants hold"
   ```

   `--force` re-renders `config.yaml`, `SOUL.md` and `honcho.json` (each old
   file is kept as `.bak.<timestamp>`), updates the keys the kit owns in
   `~/.hermes/.env`, refreshes the kit skills and plugins, and runs
   `hermes doctor`. `HERMES_SKIP_GATEWAY=1` skips the gateway install and
   restart, so the running bot keeps the old config. Only the
   `MODEL_ROUTER_SPECIALIST*` keys
   are presence-aware: left out of `.env`, they keep the value already in
   `config.yaml`. Every other key is rendered from `.env` or its default, so a
   `hermes config set` change to it is overwritten.

3. Start a fresh Hermes chat in Orca. Only if you run the gateway, restart it from your own terminal when idle and check the logs.

   ```bash
   make hermes-restart
   make router-logs LINES=5      # model_router registered (... specialists=on) ... classifier=cliproxy:gpt-6.1-terra/medium
   make local-route-status       # aux routes, fallback chains, specialist knobs as Hermes resolves them
   make specialist-status        # plugin vs repo, specialist_* settings, restart pending
   ```

Rollback: copy the newest `~/.hermes/config.yaml.bak.<timestamp>` back over
`config.yaml`, revert the `.env` lines, then `make hermes-restart`.

Plain `make hermes-install` does not pass `--force` (an existing `config.yaml`
is left alone) and installs and restarts the gateway when configured; for a settings change use
`make hermes-config-apply`.

## Ports

| Port | Service | Notes |
|------|---------|-------|
| 8317 | CLIProxyAPI | OpenAI-compatible, needs `Authorization: Bearer $CLIPROXY_API_KEY` |
| 3456 | claude-max-proxy | OpenAI-compatible, any non-empty key |
| 8000 | Honcho API | no auth on the local stack |
| 1455 | CLIProxyAPI OAuth callback | only during browser-based login |

All bind to `127.0.0.1` by default, each via its own variable, and they stay
there. To let the Windows VM worker reach a service, keep the loopback bind and
publish that port to your tailnet with Tailscale Serve: `make windows-vm-network`
forwards CLIProxyAPI (`:8317`) and Honcho (`:8000`) tailnet-only while Docker
stays on loopback (verify with `make windows-vm-network-status`, remove with
`make windows-vm-network-off`). Do not bind Docker to a Tailscale IP or `0.0.0.0`
— the host's own Hermes and `make doctor` probe `127.0.0.1`. Honcho has no auth,
so only ever share it over the tailnet, and only when you accept that (see
[proxies.md](proxies.md)).

## Updating

Start from a clean tracking branch in your own terminal. Keep a private
backup of `.env`, `~/.hermes` and persistent service data before deployment.

```bash
git rev-parse HEAD          # save the previous revision
make kit-update
```

The preview fetches upstream refs and prints the changes and full target
revision. Run the printed diff command and review scripts, dependency changes
and `.env.example`. Run the printed `make kit-update REV=…` command to fast-forward.
If upstream moved, preview again. If you have local commits or changes
(including knowledge assignments), review them separately. The updater
never stashes or resets your work.

Apply only the parts you changed, when idle.

| Change | Action |
| --- | --- |
| Docs | Finished after the fast-forward |
| Hermes settings, prompts or plugins | [Preview and apply](#change-a-setting), reopen Chat and repeat the first request |
| Docker images or proxy | `make update` pulls images, restarts containers and refreshes and restarts the Claude proxy. Upstream versions can change independently of the kit revision. |
| Hermes or Orca itself | Preview separately with `make hermes-upgrade-check` or `make orca-upgrade-check` |

Run `make doctor` and check the affected workflow. To inspect the previous
source safely, use `git worktree add --detach ../kit-before "$PREVIOUS"`
with PREVIOUS set to the saved revision. Service data, installed config and
images have separate lifecycles. Recover those from backups or the relevant
service rollback instructions.

## Uninstall

```bash
make down                                              # stop containers, keep data
make clean                                             # stop and delete Honcho memory and the Ollama model
systemctl --user disable --now claude-max-proxy.service
hermes gateway uninstall
```
