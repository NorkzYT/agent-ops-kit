# model-router plugin

The installer defaults to Orca picker control. Only the execution middleware
is registered for model calls. It records usage and enforces the GPT floor
and Astra restrictions. Specialist selection remains
independent. See [regular defaults](../../../docs/model-routing.md#regular-hermes-defaults).

## Legacy task routing and shared guards

The request middleware below requires `complexity_routing: true`.

Hermes hooks in one bundled plugin:

- **Task-scoped routing** (`llm_request`) — deterministically classifies the
  CURRENT user task (never history, system prompts, or tool output) and
  rewrites model **and** reasoning effort *within the request's family*:
  - orchestrator (CLIProxyAPI): status/lookup→`gpt-6.1-terra` (low effort),
    ordinary work→`gpt-6.1-terra` (medium), ambiguous/planning→`gpt-6.1-terra`,
    repeated failed verification (or a leading standalone `#sol` line)→the newest eligible
    Sol the live CLIProxyAPI catalog advertises (static `gpt-6.2-sol`); no
    fallback below the GPT floor (6.1+, Terra or higher) — a tier with no
    eligible model, or a below-floor request model, is refused;
    the newest eligible Astra (static `gpt-6.2-astra`) ONLY when the current task
    starts with a standalone `#max`/`#astra` control line (per-task, TTL-bound,
    never bleeding to the next task or session). The automatic ceiling is Sol.
  - delegated coding (claude-max-proxy): `opus` by default, `fable` only for
    explicit escalation or legacy complexity scoring. Claude effort per task — `medium`
    routine/ordinary, `high` complex, `xhigh` only for unusually hard
    debugging/architecture, `max` only with a leading `#max`/`#astra` — capped
    by `coding_effort_ceiling`, not the orchestrator ceiling.
  A **leading standalone `#opus`/`#fable`** line forces that coding model for the
  request, overriding complexity (effort still follows the task body, never
  `max`; no state stored). Because the
  middleware can rewrite the request body but not switch the bound
  provider/`base_url`, the force is honored only on a coding-family seam; on the
  orchestrator/GPT seam it is refused with a typed response at the execution seam
  rather than faked with a GPT alias.
  Quoted/fenced/tool-borne `#max`/`#deep`/`#hard`/`#opus`/`#fable` tags are inert; `#deep`/
  `#hard` never grant Astra. The classifier first reduces the Hermes wire
  format to the sender-authored segment (`task_intent.genuine_user_text`):
  gateway trigger/reply metadata, channel backfill (`[New message]` marker),
  the `[sender]` prefix, appended `<memory-context>` and
  `--- Attached Context ---` blocks are provenance-stripped, so recalled
  memories, other users' channel messages, quoted replies, attachments and
  pasted transcripts neither inflate the tier nor grant authorization — while
  a genuine leading `#max` still authorizes under the gateway wrapper. The
  same-task hash is stable across tool iterations, the absolute state
  lifetime survives per-iteration re-puts, and an expired (retired) task hash
  cannot re-authorize Astra from the same historical message. Effort is only
  rewritten on fields the request already carries (both Chat Completions and
  Responses shapes), never above the configured ceiling. It only rewrites
  models it manages (aliases and strict `gpt-N[.M]-<family>` ids; text in a
  message never selects a model) and degrades to an available tier when a
  live `/v1/models` probe says the first choice is gone; a missing lower tier
  never silently upgrades to Astra — an unauthorized Astra request that
  cannot be downgraded is refused with a typed response at the execution
  seam. Every managed decision (even unchanged) is logged with opaque hashes,
  tier/reason labels and transport outcomes — never prompt content; a lazy
  streaming response logs `stream-opened` (completion unobserved) rather than
  a fabricated `completed`, and is returned unconsumed.

- **Specialist routing pilot** (`pre_llm_call` hook, off by default) —
  `specialists.py` deterministically picks 0-15 book-backed profiles for the
  current genuine user task and appends a `<specialist-routing>` note to the
  orchestrator's turn (every profile advisory, `short` routes
  with the `skills` toolset only, readiness from the installed profile's
  `/learn` skill; no high-risk tier). With `specialist_classifier: cliproxy` a task with no or
  only weak keyword matches, or with verified attachments, asks CLIProxyAPI
  (`gpt-6.1-terra`, `medium` reasoning) for at most two
  additions, from the typed task plus the verified attached documents (PDF
  and DOCX text extracted locally, bounded; wire text and routing
  notes withheld). `local` asks the routine local model instead. `/route-specialists <task>` and `make
  specialist-route` are offline dry-runs; `make specialist-classify-probe`
  exercises the live classifier. See `docs/specialist-routing.md`.

## Configuration

`~/.hermes/config.yaml`:

```yaml
plugins:
  enabled: [model-router]
  entries:
    model-router:
      settings:
        complexity_routing: false
        failure_escalation: false
        effort_routing: false           # per-task effort rewrite (gpt family)
        coding_effort_routing: false    # per-task Claude effort (coding family)
        coding_effort_ceiling: max     # low | medium | high | xhigh | max
        astra_policy: task             # task | always | never
        task_ttl_seconds: 1800         # per-session task-state TTL
        ollama_base_url: "http://127.0.0.1:11434/v1"   # host-reachable, local-only Ollama
        ollama_model: "qwen3.5:27b"                     # legacy: default for unset roles
        ollama_routine_model: "qwen3.5:27b"             # local classifier
        ollama_fallback_model: "qwen3.6:27b"            # last native fallback
        ollama_agent_model: "qwen3.8:27b"               # native fallback agent
        gpt_catalog: live                               # live | off (newest Sol/Astra)
        gpt_catalog_ttl_seconds: 300
        available_gpt_models: []                        # static fallback when catalog unavailable
        available_coding_models: []
        specialist_routing: false        # pilot; docs/specialist-routing.md
        specialist_max_profiles: 4
        specialist_require_ready: false
        specialist_classifier: none      # none | local | cliproxy (gpt-6.1-terra, medium effort)
        specialist_classifier_timeout: 10  # seconds, both models, max 25
        specialist_profiles: []
```

Environment fallbacks (used when a setting is unset): `OLLAMA_BASE_URL`,
`OLLAMA_CHAT_MODEL`, `OLLAMA_ROUTINE_MODEL`, `OLLAMA_FALLBACK_MODEL`,
`OLLAMA_AGENT_MODEL`, `MODEL_ROUTER_SPECIALIST_CLASSIFIER_TIMEOUT`, `MODEL_ROUTER_COMPLEXITY`,
`MODEL_ROUTER_EFFORT`, `MODEL_ROUTER_CODING_EFFORT`,
`MODEL_ROUTER_CODING_EFFORT_CEILING`, `MODEL_ROUTER_ASTRA`, `MODEL_ROUTER_TASK_TTL`.

The loader defaults to `complexity_routing: false`. The kit's `hermes-install.sh`
renders it from `MODEL_ROUTER_COMPLEXITY` in `.env`; an explicit `false` is
preserved.

## Specialist selection mode

`specialist_selection_mode` (`MODEL_ROUTER_SPECIALIST_MODE`): `ai` (default; the
configured `specialist_classifier` selects up to `specialist_max_profiles`
profiles from the eligible installed catalog, including profiles created by
knowledge-apply; a model failure selects none), `hybrid` (keywords first,
classifier for weak/no matches) or `keywords` (deterministic only). The
allowlist, readiness, caps and dispatch mode are enforced in code in every
mode; there is no high-risk label or filter. See `docs/specialist-routing.md`.
