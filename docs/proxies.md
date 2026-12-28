# Subscription proxies

No AI-provider API keys are used anywhere in this stack. Two proxies turn the
subscriptions you already pay for into OpenAI-compatible endpoints.

| Proxy | Subscription | Runs | Port | Used by |
|-------|--------------|------|------|---------|
| CLIProxyAPI | ChatGPT (Codex OAuth) | Docker | 8317 | Hermes orchestrator, Honcho, Windows worker |
| claude-max-proxy | Claude Max | host, systemd user service | 3456 | Hermes coding subagents (Claude Code under the hood) |

Both are adapters. If one breaks, the rest of the stack keeps its shape; swap
the `base_url` and carry on.

## CLIProxyAPI (ChatGPT subscription)

Image `eceasy/cli-proxy-api`, source
<https://github.com/router-for-me/CLIProxyAPI>. The config is rendered by
`make init` from `docker/cliproxyapi/config.example.yaml` into
`data/cliproxyapi/config.yaml`; OAuth state lives in `data/cliproxyapi/auths/`.

```bash
make auth-codex        # device-code login with the ChatGPT account
make models            # list what the subscription exposes
make cliproxyapi-logs  # last 200 container log lines (LINES=<n>); -follow to tail live
```

Clients authenticate with `Authorization: Bearer $CLIPROXY_API_KEY`. Rotate
the key by changing it in `.env`, then `make init && make restart S=cliproxyapi
&& make hermes-install`.

One login serves all clients. The template therefore passes an "overloaded" answer
on to the call that got it, after one more try, and keeps the model open for the
others. When the plan's limit is used up, the proxy answers 429 until it resets.

The management API and control panel are disabled in the template; enable
`remote-management.allow-remote` in the example config only behind Tailscale.

## claude-max-proxy (Claude Max subscription)

Source <https://github.com/mattschwen/claude-max-api-proxy>, vendored into
`vendor/claude-max-api-proxy` and built with `npm` by
`make claude-proxy-install`. The proxy
launches a real Claude Code CLI per request (`--dangerously-skip-permissions`,
cwd `REPOS_DIR`) and serves `/v1/chat/completions`, so Hermes subagents get the
full Claude Code toolchain.

The proxy ignores the `tools` a client sends. A Hermes chat or profile whose
**main** model is Claude therefore answers with Claude Code's own tools, in
`REPOS_DIR` and without permission prompts. Hermes tools, skills, MCP servers and
approvals do not apply to that chat. The picker therefore does not list it; only
delegation and the fallback chain use it, by address.

For a Hermes chat or bot on Claude pick the `claude-hermes` provider
(`custom:claude-hermes:claude-opus-5-6`). `claude-hermes-bridge.service`
(`hermes_bridge.py`, port 3457, loopback only) starts the same CLI with the same
login but without built-in tools, and offers it the tools Hermes sent over MCP.
A `/command` or an `@file` in a prompt is plain text to it.
Hermes runs every call, so skills, specialists, memory, MCP servers and approvals
work as with any other model. The Hermes system prompt is passed openly with
`--system-prompt-file`. One CLI process lives for one user turn; a restart in the
middle of a turn continues from the conversation Hermes sends. It counts against
the plan's normal limits; at the limit it answers 429 and Hermes uses its
fallback chain.

Fleet workers and reviews use a second copy, `claude-hermes-bridge-fleet.service`
on port 3458 with its own key and 24 turns (`CLAUDE_FLEET_BRIDGE_*` in `.env`,
`make fleet-bridge-install`). The install does not touch the other two services.
The sandbox of the workers has no network, so this copy also listens on a socket in
`~/.local/share/agent-ops-kit/fleet-bridge/`, with the same key.

**Name one claude version.** The bridge starts `claude` outside every sandbox, so a new
version must be tried first. Copy the program to a folder of its own, because the
updater of Claude Code later deletes old versions. Then try the copy:

```bash
version="$(claude --version | cut -d' ' -f1)"
bin="$HOME/.local/share/agent-ops-kit/claude/$version/claude"
install -D -m 500 "$(readlink -f "$(command -v claude)")" "$bin"
make claude-bridge-check BIN="$bin"    # a fake API and an empty home: no sign-in, no cost
```

The program must be a native one (ELF), like the installed Claude Code. The check and the
workers' bridge refuse a script, because it could start another `claude` that nobody tried.

If each line says `ok`, put the two lines it prints, `CLAUDE_BIN` and
`CLAUDE_BIN_VERSION`, into `.env` and install both bridges again. The bridge checks the
version at its start and again before each turn if the file changed. It starts exactly
the file it checked, and that program does not update itself. If the file changes during
the start, the new program is ended at once. Another or a missing
version is refused, and the answer and the log say why.

Without the two settings the workers' bridge does not start. Your own bridge still takes
any version and says so in its log. `make claude-cli-update` does not change the copy.

```bash
make claude-proxy-install    # node 24+ check, claude CLI, build, systemd unit, start
make auth-claude-proxy       # login URL -> sk-ant-oat01-... token, stored in .env, service restarted
make models                  # opus / sonnet / haiku / fable ...
make claude-proxy-logs       # journalctl -f
make claude-proxy-restart
make claude-proxy-update     # newer upstream sources if reachable, rebuild, restart
make claude-cli-update       # update the Claude Code CLI itself (claude update)
```

### Vendored sources

The proxy's source tree is committed to this repo (MIT licence kept alongside)
so the kit does not depend on the upstream repository staying online.
`vendor/claude-max-api-proxy/UPSTREAM` records the upstream commit it matches.

- `make claude-proxy-install` builds what is in the repo. It asks upstream
  once whether there is something newer and only prints the answer.
- `make claude-proxy-update` (also part of `make update`) replaces the
  vendored tree with upstream's current `main` when upstream is reachable,
  rewrites `UPSTREAM`, rebuilds and restarts. The change is left uncommitted
  for you to review (`git diff --stat -- vendor/`) and commit as
  `chore(proxy): sync claude-max-api-proxy to <sha>`. It refuses to overwrite
  uncommitted edits under `vendor/`.
- If upstream is unreachable or deleted, both targets say so and carry on
  with the vendored copy. Nothing breaks.

Build output (`dist/`, `node_modules/`) is ignored; the sources and
`package-lock.json` are tracked, so `npm ci` reproduces the same build.
To follow a fork instead, set `CLAUDE_MAX_PROXY_REPO` / `_REF` in `.env`.

### Why on the host and not in Docker

The proxy's job is to run Claude Code, and Claude Code's job is to work on
your repos with your tools. Inside a container that meant mounting the repos,
baking every toolchain into the image (and losing it on each rebuild), and no
`docker` at all. On the host the sessions see exactly what you see: `go`,
`node`, `uv`, `docker`, `gh`, your git identity, your repos. Upstream also
recommends the host and calls Docker optional.

The one thing the container gave you, hard limits so a runaway session cannot
freeze the host, the systemd unit keeps: `CPUQuota`, `MemoryMax` and
`TasksMax` apply to the proxy and every process it spawns (cgroup v2). Set
them in `.env`:

| `.env` | Unit setting | Default |
|--------|--------------|---------|
| `CLAUDE_MAX_PROXY_CPUS` | `CPUQuota` (x100%) | 4 |
| `CLAUDE_MAX_PROXY_MEM_LIMIT` | `MemoryMax` | 12G |
| `CLAUDE_MAX_PROXY_TASKS_MAX` | `TasksMax` | 4096 |
| `CLAUDE_PROXY_MAX_CONCURRENT_REQUESTS` | proxy queue width | 3 |

Sizing: about one core and 4 GB per concurrent session, `CPUS ~ 1.3 x
sessions`, `MEM ~ 4G x sessions`. All sessions share the Claude Max 5-hour
window, which caps usefulness well before the hardware does. Suggested
values are in `.env.example`; re-run `make claude-proxy-install` after
changing them (it re-renders the unit and restarts the service).

### How it is wired

- `~/.config/systemd/user/claude-max-proxy.service`, rendered from
  `scripts/claude-max-proxy/claude-max-proxy.service.tmpl`. `WorkingDirectory`
  is `REPOS_DIR`; `PATH` is captured from the shell that ran the install, so
  tools you can run, the subagents can run. Installed a new tool? Run
  `make claude-proxy-install` again from a shell that has it.
- `data/claude-max-proxy/proxy.env`: the proxy's environment, rendered from
  `.env` (token, port, `HOST=CLAUDE_MAX_PROXY_BIND`, the `CLAUDE_MAX_PROXY_API_KEY`
  bearer, thinking budget, concurrency).
- `data/claude-max-proxy/claude/`: the proxy's private `CLAUDE_CONFIG_DIR`.
  Its login and session state never touch your own `~/.claude`.
- `data/claude-max-proxy/data/`: conversation DB and session map.
- `scripts/claude-max-proxy/run.sh` is the unit's `ExecStart`. With no token
  it idles and logs `run make auth-claude-proxy` instead of crash-looping.
  With `CLAUDE_PROXY_MAX_UPTIME_HOURS` (default 12) it restarts the proxy
  after that long, but only once nothing is active or queued (it polls
  `/ops/snapshot`); systemd brings it straight back. Upstream does not
  implement that variable itself. Empty or 0 disables.

Other `.env` settings: `DEFAULT_THINKING_BUDGET` (`off|low|medium|high|xhigh|max`)
applied when a client sends none. Timeouts are built into the proxy per model
family (Opus and Fable: 120 s stall, 30 min hard, x3 when thinking is on).

The operator dashboard at `http://127.0.0.1:3456/` works; its banner images
404 because the proxy serves them relative to its cwd, which is `REPOS_DIR`
here rather than the checkout. Cosmetic.

Boot without a login session needs lingering enabled once:
`sudo loginctl enable-linger $USER` (the same requirement as the Hermes
gateway).

## Model names

- CLIProxyAPI: whatever `make models` lists (for example `gpt-6.1-sol`). Set
  `HERMES_MODEL` and `HONCHO_MODEL`.
- claude-max-proxy: `opus`, `sonnet`, `haiku`, `fable`, `best`, `default`, or
  an exact id from its `/v1/models`. Set `HERMES_CODING_MODEL`.

## Reaching the proxies from the Windows VM

Keep the Docker binds on `127.0.0.1` and publish the ports the worker needs to
your tailnet with Tailscale Serve. After `make up && make claude-proxy-install`,
run `make windows-vm-network` — it forwards CLIProxyAPI (`:8317`) and Honcho
(`:8000`) over Tailscale Serve (tailnet-only, `--bg` so they persist across
reboots) while Docker stays on loopback, then point the worker at
`http://<host-tailnet>:8317/v1`. `make windows-vm-network-status` verifies it and
`make windows-vm-network-off` removes just those two forwarders. Do **not** set
`CLIPROXY_BIND_ADDR`/`HONCHO_BIND_ADDR` to a Tailscale IP or `0.0.0.0`: the host's
own Hermes and `make doctor` probe `127.0.0.1`, and a non-loopback bind breaks
both and the forward. An unrelated Serve/Funnel config on the host (e.g. a public
`:443` site) is separate and left untouched.
