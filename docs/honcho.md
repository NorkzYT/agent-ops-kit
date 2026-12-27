# Honcho

Honcho is the long-term memory layer. Hermes keeps its own `MEMORY.md` and
`USER.md` for durable facts; Honcho adds a model of *you* that improves across
sessions, and a "dialectic" endpoint the agent queries in natural language
("what does the operator prefer for commit messages?"). Upstream docs:
<https://honcho.dev/docs>.

The kit self-hosts it. Nothing leaves the machine and no vendor API key is
needed.

## What runs

| Container | Role |
|-----------|------|
| `honcho-api` | REST API on :8000 that Hermes talks to |
| `honcho-deriver` | background worker that turns messages into conclusions about the user |
| `honcho-db` | Postgres 15 with pgvector |
| `honcho-redis` | cache |
| `ollama` | local embedding model (`nomic-embed-text`) for Honcho's vector search |

## How reasoning is routed

Honcho's components (deriver, summary, dialectic levels, dream) each accept an
OpenAI-compatible endpoint. The compose file points all of them at CLIProxyAPI,
so Honcho thinks on the same ChatGPT subscription as Hermes:

```
DERIVER_MODEL_CONFIG__TRANSPORT=openai
DERIVER_MODEL_CONFIG__MODEL=${HONCHO_MODEL}
DERIVER_MODEL_CONFIG__OVERRIDES__BASE_URL=http://cliproxyapi:8317/v1
LLM_OPENAI_API_KEY=${CLIPROXY_API_KEY}
```

`HONCHO_MODEL` in `.env` must be a model your subscription exposes; check with
`make models`.

## Embeddings

A ChatGPT subscription has no embeddings endpoint, so Ollama serves one
locally. `HONCHO_EMBED_MODEL` and `HONCHO_EMBED_DIMENSIONS` must agree.

| Model | Dimensions | Context | Size | Use when |
|-------|-----------:|--------:|-----:|----------|
| `nomic-embed-text` (default) | 768 | 2048 | 274 MB | English memory, CPU-only host |
| `bge-m3` | 1024 | 8192 | 1.2 GB | you chat with Hermes in several languages |
| `mxbai-embed-large` | 1024 | 512 | 670 MB | not recommended: truncates Honcho's longer documents |

Honcho sends inputs up to `EMBEDDING_MAX_INPUT_TOKENS=8192`. Ollama cuts them at
the model's context, so with the default the search by meaning misses what comes
after the first 2,048 tokens of an input. The message itself is stored in full.
Stay on the default unless you need multilingual recall.

Honcho's migrations always create the pgvector columns as `vector(1536)`.
The kit's `honcho-api` entrypoint (`docker/honcho/entrypoint.sh`) runs
upstream's `scripts/configure_embeddings.py --yes` after the migrations, which
resizes the columns to `HONCHO_EMBED_DIMENSIONS` while the tables are empty and
is a no-op afterwards. Changing the model after data exists therefore requires
`make clean` (the script refuses to alter populated tables).

## Database password

`honcho-db` is Postgres with password auth; `make init` generates
`HONCHO_DB_PASSWORD` in `.env` and both `honcho-api` and the deriver use it.
The port is not published to the host. Postgres only reads the password when
the data volume is first created, so a stack that was initialised before this
setting existed keeps its old auth until you either run `make clean && make up`
(empty database) or follow the manual steps in `docs/troubleshooting.md`.

## Identity: peers and workspaces

`~/.hermes/honcho.json`:

```json
{
  "baseUrl": "http://127.0.0.1:8000",
  "hosts": {
    "hermes": { "enabled": true, "aiPeer": "hermes", "peerName": "me", "workspace": "agent-ops" }
  }
}
```

- `peerName` is you. Honcho keeps a "peer" per participant and builds its
  model of the user under this name, so every profile and the Windows worker
  use the same value and share what they learn about you. `me` or your handle,
  it does not matter, but set it before the first install: a new name is a new
  peer with empty memory.
- `aiPeer` is the agent. Profiles get their own (`hermes.marketing`).
- `workspace` scopes everything. Keep one workspace for one operator.

Values come from `HONCHO_PEER_NAME` and `HONCHO_WORKSPACE` in `.env`.

## Which runs use the memory

Chats with a person do. The kit also starts `hermes chat` by itself: questions
to the roles (`ask()` in `scripts/fleet_mission.py`), fleet workers,
`make knowledge-learn` and `make understand-update`. Honcho would save their
long prompts as your words. So `scripts/honcho_env.py` names a program as the
author of these runs:

```bash
HERMES_TURN_AUTHOR='{"name":"automated run","is_bot":true}'
```

Hermes sends the author along with the turn, also to a running gateway. Honcho
saves nothing from a program without an id. It still looks up what it knows, so
a slow Honcho holds these runs up for some seconds too. The profile's rules,
skills, `MEMORY.md` and `USER.md` apply as usual.

## Checking it works

```bash
make honcho-health                 # {"status":"ok"}
hermes memory status               # provider honcho, connected
make logs S=honcho-deriver         # should show messages being processed after a chat
```

In a chat, tell Hermes something about yourself, start a new session, and ask
it back. The deriver needs a minute to process.

## Tuning

- **Deriver errors mentioning `response_format` or `json_schema`.** Some
  proxied models reject strict schemas. Set
  `HONCHO_STRUCTURED_OUTPUT_MODE=json_object` in `.env` and `make up`.
- **Slow first start.** Ollama pulls the model on first boot; Honcho waits for
  the healthcheck. `make logs S=ollama`.
- **Recall times out or is slow.** `OLLAMA_CPUS` in `.env` (default 2.0) sets the
  cores of the embedding model and its threads. With more threads than cores it
  stalls, and `nr_throttled` is close to `nr_periods`:

  ```bash
  docker exec ollama grep -E 'nr_periods|nr_throttled' /sys/fs/cgroup/cpu.stat
  ```

  `make up` applies the thread count. More cores help with long texts: 1,282
  tokens took 11 s with 2 cores, 6 to 7 s with 4 and 5.3 s with 8. Set
  `OLLAMA_CPUS=4.0` and run `make up`.
- **New entries are missing for hours.** Honcho works oldest first, and a worker
  stays with one conversation until it is empty. The kit sets four workers and
  gives a text one hour to wait for the local model. The queue should get
  shorter (`pending_work_units`); if it only grows, more is stored than the model
  can read:

  ```bash
  curl -s http://127.0.0.1:8000/v3/workspaces/agent-ops/queue/status
  ```
- **Entries were skipped.** When calls to the model keep failing, Honcho gives up
  one job after another. It then learns nothing from these entries; the text
  itself stays. The deriver logs `Model provider returned HTTP 503`. Jobs given
  up in the last 30 days:

  ```bash
  docker compose exec honcho-db psql -U postgres -c \
    "select left(error, 60) as error, count(*) from queue where error is not null group by 1"
  ```

  Many at once: `data/cliproxyapi/config.yaml` lacks the `routing` block of the
  template. `make init` adds it, and the running proxy reads it by itself.
- **Memory of a mistake.** Honcho is queryable and editable through its API
  (<http://127.0.0.1:8000/docs>). Deleting a workspace resets everything for
  that operator.
