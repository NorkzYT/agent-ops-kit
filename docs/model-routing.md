# Model routing

Orca selects the main model and effort. The kit monitors transport outcomes,
checks model eligibility and keeps specialist suggestions separate from model selection.
Private gateways have their own configuration.

## Providers at a glance

| Role | Provider | Endpoint | Models |
|------|----------|----------|--------|
| Orchestrator | CLIProxyAPI (ChatGPT) | `:8317/v1` | `gpt-6.1-terra`, eligible Sol and Astra IDs selected in Orca; never below the [GPT model floor](#gpt-model-floor) — see [Newest Sol/Astra](#newest-solastra-live-catalog) |
| Coding (delegation) | claude-max-proxy (Claude Max) | `:3456/v1` | `opus`, `sonnet`, `haiku`, `fable`, `default` |
| Local / aux | Ollama (OpenAI-compatible) | `:11434/v1` (or a Tailscale host) | routine `qwen3.5:27b`, fallback `qwen3.6:27b`, agent `qwen3.8:27b` ([Local model roles](#local-model-roles)) |

## Regular Hermes defaults

New regular sessions default to Terra Medium. Select a model and effort in
Orca. Existing chats can keep an earlier choice. The plugin leaves both fields
alone, even after a failed test or a lengthy goal. Prompt tags such as `#pin`,
`#sol` and `#max` have no routing effect in this mode. Hermes still controls
provider fallbacks, model-specific effort support and separate auxiliary calls.
Delegated coding keeps its configured model. New versions of eligible GPT
families work with the existing floor. New family names still require review.

Use `make router-logs-follow` to compare the requested effort, requested
model and provider-reported `served=` value with the same request ID. A stream
may report only that it opened. A missing effort field appears as `unset`.

### One model per chat

Picking another model for a chat, in Orca or with `/model`, moves what runs under
it as well:

| Work | On the default model | On a picked model |
|---|---|---|
| Subagents (`delegation.backend: chat-model`) | the coding route (`HERMES_CODING_MODEL`) | the picked model |
| Specialists and their classifier | their own settings | the picked model |
| Compression with `AUX_COMPRESSION_ROUTE=aux` and no `AUX_BASE_URL` | the chat's model | the picked model |
| Session titles, background review | the chat's model | the picked model |

`fallback_providers` still applies when the picked model fails, thus a chat on a
local model can continue in the cloud. Honcho memory keeps its own model.

### Goal usage

`HERMES_GOAL_REQUEST_LIMIT=100` pauses a regular Orca goal before its next
automatic continuation once the main session has recorded at least 100
calls in the current round. Set it to 0 for monitoring only. A turn can go
over the threshold. This is a request count, and token costs vary. It does
not include separate workers, private gateways or every auxiliary call.
The native goal turn limit still applies independently.

Accounting starts at the first observed turn of a round, including when
enabling the limit on an existing goal. Only a session digest, round
identity and starting count are checkpointed in `~/.hermes/goal-usage/`.
Manual messages remain available. Check `/goal status` before deliberately
starting a fresh round with `/goal continue`. A manual resume also grants
a fresh round. Changing the model does not reset the counter.

### Existing installations

Set these kit values in `.env` to switch from automatic routing. Preserve
the separate specialist settings.

```dotenv
MODEL_ROUTER_COMPLEXITY=false
MODEL_ROUTER_EFFORT=false
MODEL_ROUTER_CODING_EFFORT=false
MODEL_ROUTER_FAILURE_ESCALATION=false
HERMES_GOAL_REQUEST_LIMIT=100
```

Follow the [configuration apply procedure](install.md). The picker mode
keeps the GPT floor and blocks an unexpected Astra substitution. Setting
`MODEL_ROUTER_ASTRA=never` also blocks selecting Astra directly.

To keep a chat on your own hardware, pick an Ollama model in Orca. The kit
never inspects a message to choose a provider.

## Legacy task routing

The following task controls require `MODEL_ROUTER_COMPLEXITY=true`.
With the legacy effort switches enabled, `MODEL_ROUTER_FAILURE_ESCALATION=true` makes a foreground test
failure start a burst of up to six requests at Terra high. A patch,
write or file edit followed by the same failed check moves to Sol medium.
Another repair and failure moves to Sol high. Each burst lasts at most
ten minutes. A passing rerun, a new turn or a new session ends the boost.
A Medium ceiling still permits a model switch at Medium. The router keeps
a command digest, counters and timing in memory. It ignores output text,
background jobs, compound shell commands, permission errors and polling.
Recognized simple commands include `go test`, `pytest`, `make test`,
`npm test` and `cargo test`. See `attempts.py` for the full list.

Put one control on its own first line for a specific task.

| Control | Effect within the selected ceiling |
| --- | --- |
| `#pin` | Keep the selected eligible Terra or Sol ID and effort, up to High. |
| `#sol` | Use the newest eligible Sol at Medium. |
| `#astra` | Authorize the newest eligible Astra at Medium. |
| `#max` | Authorize Astra at High. |
| `#quick` | Use Terra at Low. |

The GPT floor and Astra policy still apply. A provider
outage can still trigger native fallback. The picker shows the configured
model. Use `make router-logs-follow` and check `served=` for completed calls.
Turn budgets count goal turns. Each may include many model requests.
The recovery guard rejects queued automatic continuations of paused or
completed goals. Manual messages and worker completion notices remain valid.

## Legacy complexity scoring and shared controls

The keyword and length rules below select expensive tiers automatically
only with `MODEL_ROUTER_FAILURE_ESCALATION=false`. The escalation policy uses
the same task extraction, status classification and explicit controls.


Each request is classified deterministically from the **current user task
only** — the newest genuine `role: user` turn (Chat Completions `messages` or
Responses `input`). System prompts, assistant output, tool results, pasted
transcripts, fenced code and `>`-quoted lines are never signals, so a short
status question stays cheap no matter how much history the session carries,
and control tags inside quoted logs are inert. The model is rewritten **within
its own family**. *Managed* models are the short aliases (`terra`, `sol`,
`astra`, `opus`, `fable`) and every eligible strict GPT family id
`gpt-<major>[.<minor>]-<terra|sol|astra>` at version 6.1 or newer (e.g.
`gpt-6.2-sol`, `gpt-7-astra`); a managed model is re-routed per task, so
configuring or `/model`-selecting `gpt-6.1-sol` does **not** pin it. A
non-GPT id (a custom name) is unmanaged and sent exactly as configured — that,
or `complexity_routing: false`, is the only way to pin an exact model. A GPT id
below the floor (`gpt-5.6-*`, `gpt-6-astra`, any Luna, a non-canonical spelling
such as `gpt-6-1-terra` or `gpt-6.2-sol-preview`) is never sent: see
[GPT model floor](#gpt-model-floor). There is **no exact-model control in message text**: writing
"use gpt-6.2-sol" (or any model id) in a message selects nothing; only the
leading control lines below change routing, and they pick a *tier*, never a
specific id.

**Wire-format provenance (Discord):** the Hermes gateway ships each user turn
as one flat string with runtime material around the sender's text (verified
read-only against the installed core — `gateway/run_inbound.py`,
`agent/turn_context.py`, `agent/memory_manager.py`): reply/trigger metadata,
media notes and channel backfill are *prepended* (backfill ends with a literal
`[New message]` marker, then an inline `[sender]` prefix), while recalled
memory (`<memory-context>…</memory-context>`) and `--- Attached Context ---`
blocks are *appended*. The classifier reduces the turn to the sender-authored
segment first (`task_intent.genuine_user_text`), in provenance-safe order:
appended blocks are cut at the **first** marker (a sender faking one only
truncates their own text), the backfill is cut at the **last** `[New message]`
marker (forged copies in memory are already gone; forged copies in backfill or
quotes sit earlier), and only the gateway's exact metadata templates are
stripped from the front. So recalled memories, other users' channel messages,
quoted replies and attached files can neither inflate the tier nor grant
authorization — and a genuine leading `#max` still authorizes even when the
gateway wraps it in trigger metadata. Arbitrary bracket lines in a pasted
transcript are *not* stripped, so a `#max` buried under pasted content is not
a control line. `TestCoreWireContract` re-checks the installed core's marker
templates so a Hermes upgrade that changes them fails loudly.

| Task shape | Tier | Orchestrator (GPT) | Effort | Coding |
|------------|------|--------------------|--------|--------|
| status / lookup / report question | routine | `gpt-6.1-terra` | low | `opus` |
| ordinary execution / delegation | medium | `gpt-6.1-terra` | medium | `opus` |
| ambiguous / multi-constraint planning | elevated | `gpt-6.1-terra` | medium | `opus` |
| genuinely hard (debug/architecture/security), or leading `#sol` | high | newest eligible live Sol (static `gpt-6.2-sol`) | medium–high | `fable` |
| explicitly authorized max | max | newest eligible live Astra (static `gpt-6.2-astra`) | high | `fable` |

Sol requires **substantive** complexity (two distinct hard categories, or one
plus another strong signal — length, dense constraints, pasted code); a single
keyword routes to Terra at most.

**Control lines (current task only):**

Only the **first non-empty line** of the sender-authored task is a control line.
Precedence when that line is exactly one tag: coding force (`#opus`/`#fable`)
→ max authorization (`#max`/`#astra`) → Sol force (`#sol`) → routine force
(`#quick`/…).

- A **leading standalone** `#opus` or `#fable` line **forces the Claude coding
  model** for that request, overriding complexity (see *Forced coding* below).
- A **leading standalone** `#max` or `#astra` line (the first non-empty line of
  the task, containing only the tag) authorizes the max tier (the newest
  eligible live Astra, static `gpt-6.2-astra`) for that task.
- A **leading standalone** `#sol` line forces the hard tier for that task:
  the newest eligible live Sol on the orchestrator (static `gpt-6.2-sol`; `fable` on
  the coding seam). It never
  grants Astra; effort still follows the task body (at least `medium`, never
  above the request ceiling); a `continue` turn keeps Sol like any hard task.
  Inline/quoted/non-sender `#sol` is inert.
- Inline `#max`, `#deep`, `#hard` are hard-work *hints* (Sol at most) — they no
  longer grant Astra, and they are ignored entirely inside quotes/code fences,
  tool output, or older turns. Inline/quoted `#opus`/`#fable` are inert (not even
  a hint).
- `#quick` / `#routine` / `#cheap` / `#simple` / `#low` force the routine tier.

**Forced coding (`#opus` / `#fable`).** A leading standalone `#opus`/`#fable`
line forces that exact coding model regardless of task shape, for **that request
only** (no task state or authorization is stored, so it never bleeds into the
next task). The control names the model only: reasoning effort still follows
the task body ([Reasoning effort](#reasoning-effort)) and never reaches `max`
(that needs `#max`/`#astra`, which cannot share the control line). The
control is resolved through the provenance-safe extractor, so a tag in memory,
backfill, a reply quote, an attachment, a quote/fence, tool output or an older
turn grants nothing; only a genuine leading tag in the current turn counts.

Because the `llm_request` middleware can rewrite the request **body** but cannot
switch the bound provider/`base_url` (verified against the installed core —
`agent/turn_api_request.py`, `agent/turn_api_call.py`: the client is
`agent.client`, fixed before middleware), the force is honored only on a
**coding-family seam** (claude-max-proxy): the model is rewritten to
`opus`/`fable`, degrading to nothing (kept as configured, normal error/fallback)
if a live `/v1/models` probe proves it absent. On the **orchestrator/GPT seam**
the call cannot be redirected to the coding provider, so a forced request is
**refused with a typed response** at the execution seam rather than sent to the
wrong provider or faked with a GPT alias — delegate the task (delegation routes
to the coding proxy) or drop the control.

**Bounded task state:** per session the plugin keeps only an opaque task hash,
tier/effort and the authorization bit (sliding TTL `task_ttl_seconds`, default
30 min, absolute cap 4×, LRU-bounded). A short "continue" retains the running
task's tier (and its authorization); a status question routes low without
resetting it; a new substantive request replaces it — authorization never
bleeds into the next task or session. A request with no user turn at all
classifies as medium, never max.

The absolute cap is enforced against the agent loop itself: re-deriving the
same current task on every tool iteration keeps the task's **original**
`created` stamp (a re-put never restarts the clock, and the hash is computed
from the sender-authored segment only, so it stays stable while backfill and
recalled memory change around it). When a task exhausts its absolute lifetime
its hash is **retired** for that session: the same historical `#max` message
sitting at the tail of the transcript can neither re-store state nor
re-authorize Astra on later iterations, and a "continue" after the deadline
starts fresh at medium. A genuinely new task (different text, fresh hash)
authorizes normally. Known limit: re-sending the *byte-identical* task text in
the same session after retirement is still treated as the retired task —
rephrase (or start a new session) to re-authorize.

**Budget ceiling & degrade:** automatic routing is ceilinged at **Sol**. Given
a live `/v1/models` set, a chosen tier steps *down* to the nearest available
tier; the upward walk (nothing at or below available) can never select Astra
without explicit authorization — with no allowed model the request is left on
its configured model, and an *unauthorized Astra request* that cannot be
downgraded is **refused with a typed response** at the execution seam instead
of being sent. `make route-smoke` probes both proxies and proves every tier
resolves to a live model.

### Newest Sol/Astra (live catalog)

With `gpt_catalog: live` (default) the router reads CLIProxyAPI's
`GET /v1/models` (bearer from `$CLIPROXY_API_KEY`, or the variable named by
`gpt_catalog_key_env`) and uses that set as the live availability for
orchestrator requests. The **high** tier then picks the newest advertised
strict Sol id and an **authorized max** tier the newest strict Astra id,
ordered numerically by `(major, minor)` — `gpt-6.2-sol` beats `gpt-6.1-sol`,
`gpt-6.10-sol` beats `gpt-6.9-sol`, `gpt-7-sol` beats both. Only eligible ids
count (version 6.1 or newer: `gpt-6-astra` is version 6.0 and is ignored, as is
`gpt-5.6-sol`). Matching is exact: case variants, whitespace, prefixes
(`openai/…`), suffixes (`-preview`, `-mini`), leading zeros and three-part
versions are ignored. An older eligible version is used only when it is the
newest eligible one advertised; there is no walk to another tier and no
below-floor fallback — a tier with no eligible model is refused.

What it does **not** change: the tier is still decided from the current task
first; the catalog only picks the version inside that tier. Astra stays
gated by the per-task `#max`/`#astra` authorization and `astra_policy` — a
newer Astra in the catalog is never selected without it, and the execution
seam refuses any unauthorized strict Astra id (`gpt-7-astra` included). Model
ids are never taken from message text, old turns or tool output. Terra keeps
its static id `gpt-6.1-terra` (pinned, never upgraded; the live set is used
only for availability). The
coding seam (claude-max-proxy) never consults this catalog.

Fetching: content-free bodiless GET, 3 s socket timeout (applied per blocking
socket operation — connect, each read — not a hard total deadline), 512 KiB /
2000-id caps, no environment proxy, no redirects. A success is cached
`gpt_catalog_ttl_seconds` (default 300); a failure is retried after 30 s; a
failed refresh keeps serving the last good set while it is younger than
max(15 min, `gpt_catalog_ttl_seconds`). The fetch runs synchronously on the
first orchestrator request after the cache expires, so that request waits for
it; a slow but steadily responding endpoint can exceed 3 s in total. When the catalog is
unavailable (no key, HTTP error, timeout, malformed body) routing falls back to
`available_gpt_models` if set (below-floor entries ignored), else the static
table (`gpt-6.1-terra`, `gpt-6.2-sol`, `gpt-6.2-astra`) — the pre-catalog
behaviour. Logs carry only
`catalog=live|static|off|unavailable|error` and
`gpt catalog ok ids=<n>` / `unavailable:<kind>`, never the key, body or ids.

Miss recheck: when a nonempty live set lacks the decided tier's eligible id
(pinned `gpt-6.1-terra`, or any eligible Sol/Astra), the router re-fetches the
same endpoint once (same URL, bearer, proxy and redirect rules) before
refusing, instead of pinning the miss for the whole TTL. Rechecks are global
and serialized: at most one per 15 s, and concurrent misses share it. A
recheck that fails, is malformed or is empty — or raises while the router
re-evaluates its result — never replaces the known set and never falls back to
`available_gpt_models` or the static table: the miss stands and the request is
refused as `recheck-unavailable`, never dispatched unchanged. A recheck only re-reads availability: the tier, Astra authorization
and floor are already decided, and coding and static paths never
recheck. Route logs show `catalog=live-recheck` when it recovered; refusals log
`reason=no-eligible-model miss=confirmed|cooldown|recheck-unavailable|static|unconfirmed`
(distinct from `model-below-floor` and `*-gate-error`). This shortens a
transient catalog omission; it cannot make a provider-side outage or a model
the account genuinely lacks available.
Limitation: an advertised id is assumed usable; if CLIProxyAPI lists a model
the account cannot run, the call fails through normal provider error handling.

### GPT model floor

Every kit-managed GPT call uses **version 6.1 or newer, family Terra or
higher**: routine, ordinary and default/named-profile work on `gpt-6.1-terra`,
hard work on the newest eligible Sol, explicit `#max`/`#astra` work on the
newest eligible Astra. Effort levels and the Astra gate are unchanged, and the
router never upgrades a task to Astra on its own.

- **No downgrade, no fallback.** When the live catalog (or a static
  `available_gpt_models`) has no eligible model for the decided tier, the
  request is not rewritten and the execution seam refuses it
  (`reason=no-eligible-model`, after one bounded live recheck — see
  [Newest Sol/Astra](#newest-solastra-live-catalog)) — never an older version,
  Luna, another tier or the configured model.
- **Stale explicit overrides are refused, not rewritten.** A request whose model
  is a below-floor GPT id (an old `HERMES_MODEL`, a `/model` choice,
  `gpt-6-astra`) or an id that names a GPT model but is not a strict family id
  (`gpt-6-1-terra`, `GPT-6.1-Terra`, `gpt-4o`) is refused at the execution seam
  (`reason=model-below-floor`), independent of `complexity_routing`. That seam
  also sees Hermes' main-loop provider fallback (it swaps the agent model and
  re-enters `llm_execution`), so a below-floor `fallback_providers` entry is
  refused unsent. IDs are never case-folded or rewritten: an eligible
  provider-prefixed id (`openai/gpt-6.1-terra`) passes literally, and local
  names that merely start with "gpt" (`gpt4all`, `gpt-oss:20b`) are not GPT
  family ids. The
  specialist classifier refuses a below-floor `specialist_classifier_model`
  unsent (`refused:model-below-floor`, selects nothing); `knowledge-classify`
  and `knowledge-benchmark run` refuse below-floor `--model`/`--models`
  (historical benchmark results still re-score).
- **Install time.** `make hermes-install` refuses a below-floor
  `HERMES_MODEL`, `AUX_MODEL`, `AUX_FALLBACK_MODEL`, `AUX_COMPRESSION_MODEL`,
  `AUX_COMPRESSION_FALLBACK_MODEL`, `AUX_GOAL_JUDGE_MODEL`, `HONCHO_MODEL`,
  `MODEL_ROUTER_SPECIALIST_CLASSIFIER_MODEL`, `MODEL_ROUTER_GPT_MODELS` or
  `KNOWLEDGE_CLASSIFY_MODEL` before writing anything; `make init` refuses a
  below-floor `HONCHO_MODEL`. With `AUX_COMPRESSION_ROUTE=aux` the compression
  and goal judge values are unused and not checked; `AUX_MODEL` is.
- **Restart preflight (auxiliary paths).** Auxiliary calls (compression,
  title generation, vision, side questions), their `fallback_chain`, and the
  iteration-limit summary do not pass through the router's
  `llm_request`/`llm_execution` seams, and the installed Hermes offers no hook
  that sees their model *and* can block them (`pre_auxiliary_call` is an
  observer). The floor is therefore **not enforced at runtime on those
  paths**; instead `make hermes-restart` and the installer's gateway step run
  `model-floor-migrate.py --check` against the saved config (home, every
  profile, kit `.env`) and refuse to (re)start while anything is below the
  floor or unclear. Settings changed by hand after a restart are not seen until
  the next one. A reviewed native fix that enforces the floor on these paths
  at dispatch exists only as a disabled, source-only kit candidate
  (`hermes/native-patches/aux-model-floor/README.md`): it is not in the
  installed runtime, the kit does not render its `auxiliary.gpt_model_floor`
  key, and even when built in, the Claude proxy and standalone clients bypass it.
- Claude coding routes and Ollama routes are unaffected.

**Existing installs.** Profiles cloned before the floor keep their old
`config.yaml`/`.env` values until migrated. Plan (read-only), then apply with
the digest the plan prints, from your own terminal:

```bash
python3 scripts/model-floor-migrate.py --env-file .env                 # plan: kit .env, ~/.hermes, every profile
python3 scripts/model-floor-migrate.py --env-file .env --apply --approve <digest>
python3 scripts/model-floor-migrate.py --env-file .env --check         # preflight: exit 0 only when clean
```

It reads `config.yaml` structurally (PyYAML node graph; PyYAML is required) and
`.env` with a strict dotenv reader, and touches known settings only:
`model.default`/`model.model`, `auxiliary.<task>.model`, `delegation.model`,
the legacy `compression.summary_model` and `smart_model_routing.cheap_model.model`
and the router's `specialist_classifier_model` become `gpt-6.1-terra` (never Sol
or Astra), except the goal judge (`auxiliary.goal_judge.model`, `AUX_GOAL_JUDGE_MODEL`),
which becomes its default `gpt-6.2-sol`; below-floor entries are removed from `fallback_providers`, legacy
`fallback_model` (becomes `{}`), `auxiliary.<task>.fallback_chain` and
`delegation.fallback_providers` (an emptied list becomes `[]`), and from
`available_gpt_models`/`MODEL_ROUTER_GPT_MODELS`; in `.env`
`AUX_COMPRESSION_FALLBACK_MODEL` becomes `none`. Quotes and inline `# comments`
are kept. Each edit must read back as exactly the intended data, else the file
is left alone.

**Unresolved** settings are reported and never rewritten; plan and `--check`
exit 5 and `--apply` writes nothing while any remain: unrecognised GPT ids
(`gpt-6-1-terra`, case variants, `gpt-4o`), a provider-prefixed below-floor
single value (`openai/gpt-5.6-sol` — the replacement depends on that provider),
a below-floor id at any other setting (for example `custom_providers`), YAML
anchors/aliases, block scalars or unparseable files, `.env` values with
expansion or unbalanced quotes, and — with `--env-file` — a below-floor
`HONCHO_MODEL` exported in the shell (docker compose prefers it over `.env`;
`make init` refuses it too). Fix those by hand, then re-plan.

The Hermes home is the installer's: `--hermes-home`, else the last
`HERMES_HOME=` in the kit `.env`, else `~/.hermes` (without `--env-file`,
`$HERMES_HOME`); a differing exported `HERMES_HOME` is reported as a note, never
silently preferred. Each changed file is re-read without following symlinks
and must still match the plan, gets a same-mode backup beside it
(`<file>.bak.model-floor.<UTC>`, exclusive create), an atomic replace through a
fresh exclusive temp file, and a readback. Hidden, deleted-looking or
symlinked profile directories, symlinked files and missing `--profile` names
are skipped and reported (`--check` treats an unread file as not clean).
Output carries paths, key names and model ids only. Then
`make hermes-config-apply` and the usual operator-run `make hermes-restart`.

**Rollback.** For each `wrote` line: `mv <file>.bak.model-floor.<UTC> <file>`,
then `make hermes-restart` — which refuses again while the restored values are
below the floor, so a rollback of the floor itself also needs the previous kit
version.

## Reasoning effort

In legacy mode the configured effort (initially Medium) is the per-request
**ceiling**. With the plugin's `effort_routing` on (default), managed
orchestrator (GPT) requests get their effort rewritten per task — low for
status questions, medium for ordinary work, and high within the limits
of the active policy. Both transport
shapes are kept consistent (Chat Completions `reasoning_effort` /
`extra_body.reasoning.effort`, Responses `reasoning.effort`), so no stale
conflicting `high` rides along. Fields the request does not carry are never
invented, and explicitly disabled reasoning is never re-enabled.

**Coding requests** (claude-max-proxy) get a task-based Claude effort with
`coding_effort_routing` on (default), from the same current-task
classification. The table describes legacy scoring. With verification-based
escalation ordinary workers stay on Opus medium.

| Current coding task | Effort | Proxy thinking budget |
|---------------------|--------|-----------------------|
| routine / ordinary code (status, small fixes, single-keyword or planning work) | `medium` | 10k |
| complex code (Sol-tier: two hard categories, or one plus strong signals) | `high` | 32k |
| unusually hard debugging/architecture: hard tier with strong signals, naming `debug`/`arch`/`concurrency` **and** a second hard category or an explicit `#deep`/`#hard` | `xhigh` | 48k |
| leading standalone `#max`/`#astra` line (authorized, same TTL rules as Astra) | `max` | 64k |

The coding effort is capped by `coding_effort_ceiling` (default `max`), not
by `agent.reasoning_effort` — that orchestrator ceiling (`medium`) would rule
out `xhigh`. Every effort field the request carries is rewritten (Hermes'
custom provider sends top-level `reasoning_effort`, which the proxy reads);
a coding request with no reasoning field gets a top-level `reasoning_effort`
so the proxy's `DEFAULT_THINKING_BUDGET` is not silently used instead;
explicitly disabled reasoning (`none`, `enabled: false`) is never re-enabled.
Only managed coding aliases (`opus`/`fable`) are touched: GPT/orchestrator
effort and Ollama fallback hops (a non-managed model id) are unchanged.
`MODEL_ROUTER_CODING_EFFORT=false` restores the previous behavior (configured
effort passes through untouched). **Auxiliary** title/compression calls keep their per-entry
`reasoning_effort` from native config (compression never runs at `high`; see
[Auxiliary work](#auxiliary-work-title-generation-compression)).

If enabled GPT effort fields disagree, the lowest recognized level caps
the request. A session set to low can use Astra at low effort with a
leading standalone `#astra` line. A short continuation can retain that
authorization. A long goal alone cannot grant it.

Model selection (which model) and reasoning effort (how hard it thinks) are
decided independently by the same task classification.

### Limit coding effort in Orca

Use `/reasoning low` in each regular Hermes chat to cap GPT effort for
that session. To cap delegated Opus and Fable requests too, set this in
the kit's `.env` with coding effort routing enabled.

```dotenv
MODEL_ROUTER_CODING_EFFORT_CEILING=medium
```

Follow the [configuration steps](install.md) and check the host gateway's
registration log for `coding_effort=auto/medium`. Even `#max` and `#astra`
respect the coding cap. It limits effort per request. A long goal can
still use many calls or select Fable.

Regular Orca chats use the host gateway. Opening a new chat on that
gateway does not reload its router. An [isolated Ollama chat](orca-local.md)
uses its own gateway and keeps its own settings.

## Observability

Every managed routing decision is logged — including unchanged ones — as a
single `model_router: route …` line carrying only opaque correlation ids
(hashes of the session id and current-task text, plus the core
`api_request_id`), the family, tier, authorization bit, `model old->new`,
`effort old->new` (coding requests too, e.g. `family=coding … effort=high->xhigh`;
`unset->medium` when the request carried no field, `off` when reasoning was
disabled), stable reason labels and an outcome
(`rewritten` / `unchanged` / `no-candidate` / `refuse-scheduled` /
`forced-coding` / `forced-coding-unroutable`). A forced-coding request carries
the `force:opus` / `force:fable` reason label and is identified on both seams.
Prompt content and secrets never appear in logs.

At the execution seam, managed requests also get a `model_router: outcome …`
line distinguishing **requested** (what the middleware selected) from
**served** — reported only from actual provider evidence (the response's
`model` attribute) — with `status=completed|failed|stream-opened`, token usage
when the response exposes it, and `usage=unavailable` otherwise. `completed`
is only claimed for a materialized response; when the transport hands back a
lazy stream (generator, async iterator, SDK stream wrapper) the seam logs
`status=stream-opened … completion=unobserved` instead, and the stream is
returned untouched — never advanced or consumed for logging. (In the installed
core this path is defensive: `agent/chat_completion_helpers.py` materializes
streaming responses below the middleware seam.) Failures log the exception
*type* only and re-raise the original exception unchanged.

Known limitations, stated rather than invented: the middleware sees each
provider *attempt* (native fallback hops re-enter it with their own
`api_request_id`/`base_url`), but Hermes core does not expose the relay's
`call_role` to middleware, so fallback attempts are linked only via
`turn_id`/`api_call_count`; and for streaming responses no served-model or
usage evidence exists at this seam, so none is logged. View with
`make router-logs`. The coding proxy confirms what it applied in its own
`request.start` line (`reasoningSource`, `reasoningEffort`,
`reasoningBudget`): `make claude-proxy-logs`.

## Local model roles

Three explicit roles on the one local endpoint (`OLLAMA_BASE_URL`), rendered
into the plugin settings and the native chains. No role relies on
`provider: auto`.

| Role | Default | `.env` | Plugin setting | Used by |
|------|---------|--------|----------------|---------|
| routine | `qwen3.5:27b` | `OLLAMA_ROUTINE_MODEL` | `ollama_routine_model` | title generation (`AUX_MODEL` default; compression too with `AUX_COMPRESSION_ROUTE=aux`), specialist classifier |
| fallback | `qwen3.6:27b` | `OLLAMA_FALLBACK_MODEL` | `ollama_fallback_model` | one retry after a role-model failure; last hop of both native chains; aux `fallback_chain` |
| agent | `qwen3.8:27b` | `OLLAMA_AGENT_MODEL` | `ollama_agent_model` | the native fallback agent |

`OLLAMA_CHAT_MODEL` is the legacy single-model knob. When it is set, it is
the default for routine and agent, there is no default fallback, and the
installer warns. That way an upgraded single-model install keeps using the
model it has pulled. Set the three `OLLAMA_*_MODEL` roles to get the hierarchy.

Cloud stays primary for normal work: the orchestrator on CLIProxyAPI
(terra/sol), coding on claude-max-proxy (opus/fable). The local roles
answer only auxiliary calls pinned to Ollama, the specialist
classifier, and the native fallback tail after both cloud providers failed.

With only the legacy `ollama_model` set every role is that one model and
there is no fallback (the pre-roles behavior).

**Limits.**

- Ollama on the current host keeps one 27b model resident (`ollama ps`).
  Moving between roles reloads the model, about 20-25 s. The classifier has a
  10 s budget, so its first call after an agent turn usually times out and adds
  nothing.
- The native chains walk agent → fallback in a fixed order. The routine
  model is not in them, because a fallback hop has to run full agent turns.

## Fallback chains (native Hermes config)

Hermes walks the chain on a 429,
on a 503/timeout/connection failure (after its retries), and immediately on a
404 model-not-found. No entry duplicates the primary:

- Orchestrator: CLIProxyAPI → claude-max-proxy (`opus`) → Ollama agent
  (`qwen3.8:27b`) → Ollama fallback (`qwen3.6:27b`) (`fallback_providers`)
- Delegation: claude-max-proxy → Ollama agent → Ollama fallback
  (`delegation.fallback_providers`)
- Advisory profiles: CLIProxyAPI → Ollama agent → Ollama fallback. They leave
  claude-max-proxy out, because it brings its own shell. `make hermes-profile`
  does this for new profiles, and `make profile-fallbacks` (`APPLY=1` writes, with a
  copy of each file) for existing ones. `coder` keeps the full chain.

Hermes 0.21.2 keeps two entries on one `base_url` when their models differ.
It drops only an exact (provider, model, base_url) duplicate, and skips an
entry whose model matches the backend that just failed. So both local hops are
real, and `OLLAMA_FALLBACK_MODEL` equal to the agent model collapses to one
hop. `make local-route-status` prints the chains as Hermes resolves them.

## Auxiliary work (title generation, compression)

Cheap, high-volume helper calls (`auxiliary.title_generation` /
`auxiliary.compression`). Current defaults:

- **Title generation** uses the main route: CLIProxyAPI with the orchestrator
  model (`HERMES_MODEL`, default `gpt-6.1-terra`). `.env.example` sets no `AUX_*` title
  variables, so the installer renders `provider: auto` with
  `reasoning_effort: low` and empty strings for the model and base URL.
  Hermes 1.0.1 can send the literal model name `None` for a YAML null.
  `make local-route-readback` accepts this route only
  while the main model points at the configured CLIProxyAPI.
- **Compression** uses CLIProxyAPI `gpt-6.1-terra` with no fallback
  ([below](#compression-on-cliproxyapi-default)).
- **Goal judge** (`auxiliary.goal_judge`, decides whether a `/goal` is done) uses
  CLIProxyAPI `gpt-6.2-sol` (`AUX_GOAL_JUDGE_MODEL`) at `medium` effort, 180 s and
  no fallback. Claude writes the code, and a model favours work of its own family.
  `AUX_COMPRESSION_ROUTE=aux` moves it to the title-generation route with
  compression: with `AUX_BASE_URL` set it is the local `AUX_MODEL`, thinking off.

The installer still reads `AUX_BASE_URL` / `AUX_MODEL` / `AUX_FALLBACK_MODEL` /
`AUX_PROVIDER` as an optional override that moves title generation to a local
endpoint. Behavior on **Hermes 0.21.2**
(`agent/auxiliary_client.py:_resolve_task_provider_model`):

| `.env` | Rendered | Hermes resolves |
|--------|----------|-----------------|
| no `AUX_BASE_URL` (default) | `provider: auto`, empty model/base_url, `fallback_chain: []` | the **main provider + model**, following the top-level fallback policy. Install never breaks when Ollama is absent. |
| `AUX_BASE_URL` set | `provider: custom`, `model: AUX_MODEL` (default: routine role), `fallback_chain: [{provider: custom, model: AUX_FALLBACK_MODEL (default: fallback role), base_url: AUX_BASE_URL}]` | that local endpoint, then the fallback model on it |

`provider: auto` next to a base_url **without an api_key** resolves back to
`auto`, so Hermes drops the base_url and calls the main (cloud) provider with
the local model name. Ollama needs no key, so that layout silently leaves the
aux calls on the cloud. The installer therefore renders `custom` whenever
`AUX_BASE_URL` is set. `make local-route-readback` fails on the old layout. To keep
title generation off the cloud (optional; not the shipped default):

```
AUX_BASE_URL=http://127.0.0.1:11434/v1
# AUX_MODEL=qwen3.5:27b          default: OLLAMA_ROUTINE_MODEL
# AUX_FALLBACK_MODEL=qwen3.6:27b default: OLLAMA_FALLBACK_MODEL
```

### Compression on CLIProxyAPI (default)

`AUX_COMPRESSION_ROUTE=cliproxy` (the default) renders compression on
CLIProxyAPI, whatever `AUX_BASE_URL` says:

```yaml
compression:
  provider: custom
  model: gpt-6.1-terra                    # AUX_COMPRESSION_MODEL
  base_url: http://127.0.0.1:8317/v1      # CLIPROXY_PORT
  api_key: ${CLIPROXY_API_KEY}
  reasoning_effort: low
  extra_body: {}
  timeout: 120
  fallback_chain: []
```

Terra is the routing policy's model for work that needs judgment (a summary
must keep decisions, errors and file paths) and the GPT floor, so there is no
cheaper fallback (`AUX_COMPRESSION_FALLBACK_MODEL=none`, the default). An
explicit fallback must itself be an eligible id (6.1+, Terra or higher); the
installer refuses anything older. With one set, Hermes moves to it when Terra
hits a usage/rate limit (429, verified) or returns an invalid response, and the
compression stall retry pins it too. A 404 is not a fallback reason, and Hermes
scopes a payment error to the whole proxy endpoint. Wait budgets are the cloud
ones (120 s / 600 s).

| `.env` | Default | Effect |
|--------|---------|--------|
| `AUX_COMPRESSION_ROUTE` | `cliproxy` | `aux` follows the title-generation route (`AUX_BASE_URL` local Ollama, else the main provider) |
| `AUX_COMPRESSION_MODEL` | `gpt-6.1-terra` | primary model on CLIProxyAPI |
| `AUX_COMPRESSION_FALLBACK_MODEL` | `none` | optional same-proxy fallback; must be 6.1+ Terra or higher |

Verified by `test_cliproxy_compression_wire`
and `test_cliproxy_compression_explicit_fallback` (Hermes' own `call_llm`
against a stub proxy).

**Compression on a local route** (`AUX_COMPRESSION_ROUTE=aux` with
`AUX_BASE_URL` set) renders thinking off and prefill-sized
budgets. Measured on the Tailscale Ollama (qwen3.5:27b, 64k context): prefill
~200 tok/s, decode ~12 tok/s, so the ~52.6k-token summary prompt Hermes builds
(its input is capped at 160k chars; there is no aux-side chunking) streams
nothing for 4+ minutes and the default 120 s no-progress window always fires.

| Key | Local (`aux` + `AUX_BASE_URL`) | Cloud (CLIProxyAPI or inherited) |
|-----|--------------------------------|----------------------------------|
| `auxiliary.compression.reasoning_effort` | `""` | `low` |
| `auxiliary.compression.extra_body` | `{reasoning_effort: none}` | `{}` |
| `auxiliary.compression.timeout` | `600` | `120` |
| `compression.context_timeout_seconds` | `420` | `120` |
| `compression.context_total_ceiling_seconds` | `900` | `600` |

Ollama's `/v1` honors only a top-level `reasoning_effort`; the `reasoning`
object Hermes emits for the `reasoning_effort` key is ignored for thinking and
overrides the top-level field, so the local route disables thinking through
`extra_body` alone (verified on the wire by `test_local_compression_wire_disables_thinking`).

Re-run the installer (below) to re-render the `auxiliary.*` entries. With an
explicit provider Hermes still falls back to the main agent model after a
non-outage error (for example both local models rejected).

## Specialist routing (pilot)

The same plugin can suggest book-backed specialist profiles per task through a
`pre_llm_call` hook. The plugin default is off (`specialist_routing`); the shipped
`.env.example` turns it on with `MODEL_ROUTER_SPECIALIST_MAX=6` (hard cap 15)
and `MODEL_ROUTER_SPECIALIST_CLASSIFIER=cliproxy`. It uses the same
current-task extraction, and only runs in
the `default` profile. Typed keywords and verified attachment text (PDF/DOCX
extracted locally) add deterministic signals. For a task with weak or no
keyword matches, or with verified attachments, the hybrid classifier (CLIProxyAPI
`gpt-6.1-terra` at `medium` effort, or `local`, the routine role below) may add
at most two profiles. The cap applies once, to the combined list.
See
[specialist-routing.md](specialist-routing.md).

## Configuration

`config.yaml` is rendered from `hermes/config.yaml.tmpl` by `make hermes-install`.
The plugin is installed to `$HERMES_HOME/plugins/model-router/` and enabled via
`plugins.enabled`. Plugin settings (`plugins.entries.model-router.settings`)
and their `.env` fallbacks:

| Setting | `.env` fallback | Purpose |
|---------|-----------------|---------|
| `complexity_routing` | `MODEL_ROUTER_COMPLEXITY` | enable the task-scoped model rewrite (installer default **false**) |
| `failure_escalation` | `MODEL_ROUTER_FAILURE_ESCALATION` | bounded escalation on failed tests (installer default **false**) |
| `effort_routing` | `MODEL_ROUTER_EFFORT` | per-task reasoning-effort rewrite for managed GPT requests (installer default **false**; never above the config ceiling) |
| `coding_effort_routing` | `MODEL_ROUTER_CODING_EFFORT` | per-task Claude effort for managed coding requests (installer default **false**; see [Reasoning effort](#reasoning-effort)) |
| `coding_effort_ceiling` | `MODEL_ROUTER_CODING_EFFORT_CEILING` | cap for the coding effort: `low`/`medium`/`high`/`xhigh`/`max` (default `max`; anything else loads as `max`) |
| `astra_policy` | `MODEL_ROUTER_ASTRA` | `task` (default: leading standalone `#max`/`#astra` line authorizes), `always` (legacy allow), `never` |
| `gpt_catalog` | `MODEL_ROUTER_GPT_CATALOG` | `live` (default: newest Sol/Astra from CLIProxyAPI `/v1/models`) or `off` (static table / `available_gpt_models`); anything else loads as `live` |
| `gpt_catalog_ttl_seconds` | `MODEL_ROUTER_GPT_CATALOG_TTL` | catalog cache TTL (default 300, max 3600) |
| `gpt_catalog_base_url` | `MODEL_ROUTER_GPT_CATALOG_BASE_URL` | catalog base URL; empty = `$CLIPROXY_BASE_URL` or `http://127.0.0.1:$CLIPROXY_PORT/v1` |
| `gpt_catalog_key_env` | `MODEL_ROUTER_GPT_CATALOG_KEY_ENV` | name of the env var holding the bearer (default `CLIPROXY_API_KEY`; the value is never stored in config) |
| `task_ttl_seconds` | `MODEL_ROUTER_TASK_TTL` | sliding TTL for per-session task state / authorization (default 1800) |
| `ollama_base_url` | `OLLAMA_BASE_URL` | host-reachable **local** endpoint (the local classifier refuses a non-local URL) |
| `ollama_model` | `OLLAMA_CHAT_MODEL` | legacy single model: the default for every unset role (rendered as the routine model) |
| `ollama_routine_model` | `OLLAMA_ROUTINE_MODEL` | routine role (`qwen3.5:27b`) |
| `ollama_fallback_model` | `OLLAMA_FALLBACK_MODEL` | fallback role (`qwen3.6:27b`); empty = no local fallback |
| `ollama_agent_model` | `OLLAMA_AGENT_MODEL` | agent role (`qwen3.8:27b`) |
| `specialist_*` | `MODEL_ROUTER_SPECIALIST*` | specialist router, selection mode (`MODEL_ROUTER_SPECIALIST_MODE`, default `ai`: the classifier selects from the installed catalog; `hybrid`/`keywords` opt-in) and classifier ([specialist-routing.md](specialist-routing.md)); presence-aware on `--force` |

All knobs are backwards-compatible: a pre-upgrade config without the new keys
gets the balanced defaults (effort rewrite on, Astra opt-in per task), and
explicit `false`/`never` values render and load verbatim.

## Activate the local hierarchy

Run these from your own terminal in the repo checkout, not from a Hermes or
Discord turn. Nothing below restarts the gateway except step 6.

1. Offline checks, then what the endpoint has:

   ```bash
   cd /opt/agent-ops-kit
   make test-local-route && make test-router
   make local-models            # qwen3.5:27b, qwen3.6:27b, qwen3.8:27b present with "tools"
   ```

2. Set the roles in `.env`.

   ```
   OLLAMA_BASE_URL=http://100.64.0.10:11434/v1
   OLLAMA_ROUTINE_MODEL=qwen3.5:27b
   OLLAMA_FALLBACK_MODEL=qwen3.6:27b
   OLLAMA_AGENT_MODEL=qwen3.8:27b
   AUX_BASE_URL=http://100.64.0.10:11434/v1
   AUX_MODEL=qwen3.5:27b
   # compression stays on CLIProxyAPI gpt-6.1-terra unless AUX_COMPRESSION_ROUTE=aux
   MODEL_ROUTER_SPECIALISTS=true
   MODEL_ROUTER_SPECIALIST_MAX=4
   MODEL_ROUTER_SPECIALIST_CLASSIFIER=local
   ```

3. Probe and preview. Nothing is written:

   ```bash
   make specialist-classify-probe MODEL=qwen3.5:27b FALLBACK_MODEL=qwen3.6:27b TIMEOUT=25 \
     TASK="I keep going back and forth on what to do next with my bakery and the people around me"
   bash scripts/hermes-install.sh --render-only /tmp/hermes-next.yaml
   diff ~/.hermes/config.yaml /tmp/hermes-next.yaml
   ```

4. Back up the current config and plugin for rollback:

   ```bash
   stamp=$(date +%Y%m%d%H%M%S)
   cp -a ~/.hermes/config.yaml ~/.hermes/config.yaml.pre-local-roles.$stamp
   cp -a ~/.hermes/plugins/model-router ~/.hermes/backups/model-router.pre-local-roles.$stamp
   ```

5. Render and install, without restarting. `--force` also refreshes SOUL.md,
   honcho.json, the skills and the plugin, keeping `.bak` copies of the files
   it replaces:

   ```bash
   make hermes-config-apply     # = HERMES_SKIP_GATEWAY=1 bash scripts/hermes-install.sh --force
   make local-route-readback    # "live config matches the render; local-only invariants hold"
   ```

6. Restart, then read back:

   ```bash
   make hermes-restart
   make router-logs LINES=5     # model_router registered (... specialists=on) local_models=routine:qwen3.5:27b,fallback:qwen3.6:27b,agent:qwen3.8:27b classifier=local
   make local-route-status
   make specialist-status
   ```

7. One real turn: an open-ended question with no clear domain
   (`make specialist-logs` shows `gate=no-match classifier_model=...`).

**Rollback.**

- Classifier only: set `MODEL_ROUTER_SPECIALIST_CLASSIFIER=none` in `.env`,
  re-run step 5, then `make hermes-restart`.
- Specialists off: set `MODEL_ROUTER_SPECIALISTS=false` in `.env`. A `true` in
  `.env` wins on the next `--force`. Then `make specialist-disable` and
  `make hermes-restart`.
- Everything: restore the step-4 copies, revert the `.env` lines, restart.

  ```bash
  cp -a ~/.hermes/config.yaml.pre-local-roles.<stamp> ~/.hermes/config.yaml
  rm -rf ~/.hermes/plugins/model-router
  cp -a ~/.hermes/backups/model-router.pre-local-roles.<stamp> ~/.hermes/plugins/model-router
  make hermes-restart
  ```

The previous plugin ignores the new settings keys, and the new plugin reads an
old config through `ollama_model`, so either half can be rolled back alone.

## Verify

```bash
make route-smoke     # live: probe /v1/models, degrade-check tiers, run the plugin tests
make test-router     # offline: plugin unit tests
make models          # what each proxy exposes
make router-logs     # last 20 model_router lines from ~/.hermes/logs/agent.log (LINES=<n>)
make router-logs-follow  # same, then follow live (survives log rotation)
make local-route-status  # local roles vs endpoint, native chains + aux as Hermes resolves them
make local-models        # endpoint catalog: capabilities, size, loaded model, role
make local-route-readback  # live config vs the current render + local-only invariants (exit 1 on drift)
make test-local-route    # offline: roles, local fallback, classifier gate, installer render
```
