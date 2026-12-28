# Makefile output colour coverage (inventory)

Status: **partial**. Not every human-facing line `make` prints is readable
with colour yet. This file lists, for each target, what it prints, what is
coloured today, and which route still owns the rest. Rows are what is on this
branch; colour work that lives on other, unmerged branches is not counted here
and stays listed as a gap until it lands.

Basis: the Makefile (205 targets) plus a static read of each producer script
(stream, use of `scripts/lib.sh` / `scripts/make-ui.py` /
`scripts/router-log-colour.py`, `scripts/term_style.py`,
`scripts/lifecycle_term_style.py`, the rule copy embedded in
`scripts/capability-plan.py`, JSON modes). Not every target was run. Rows
marked *verified* have offline tests run by `make test-make-ui`, except the
`doc2md.py` colour tests, which run in the separate
`make test-document-converter`, the HyperFrames render/gate colour tests
(`test_node_marketing_colour.py`), which run in `make test-marketing-video`,
and the UI-audit runner colour tests, which run browser-free in CI and
locally inside the full `make test-ui-audit-pilot` browser suite (see
[Checks](#checks)).

Every target appears in exactly one inventory row below, by its exact name
(no globs or `-suffix` shorthand). `test_make_ui.py`
(`CoverageInventoryTest`) compares that name set with the Makefile's targets
and fails on any missing, extra or repeated name.

## Terms

Output classes:

| Class | Meaning |
|---|---|
| human | Lines written for a person (status, reports, prompts) from kit code |
| structured | Machine-readable stdout (JSON, model lists, gate result, tab-separated report) that must stay plain |
| native | Output from a third-party program passed through unchanged (docker compose, journalctl, systemctl, npm, hermes, claude, curl, git, tail) |
| mixed | Kit human lines and native or structured output from the same target |
| streaming | Long-running follow or tail, written to the terminal as it arrives |

Colour levels. These are different things; do not count one as another.

| Level | Meaning |
|---|---|
| status | Make-owned `$(UI)` lines (`==>`, `[OK]`, `[WARN]`, `[FAIL]`, `-->`) on stderr |
| heading | `$(TEST_RUN)` heading and result line around a test command. **The test tool's own output is not recoloured.** |
| prefix | `lib.sh` `log`/`warn`/`die` prefix only (`[agent-ops-kit]`, `[warn]`, `[error]`). The message text and any plain `echo`/`printf` lines in the script stay uncoloured. |
| label | Script-painted status words, headings and counts: `st_paint` / `ui_paint` in shell, `term_style.py` / `lifecycle_term_style.py` in Python. The rest of each line, and every copyable command, stays plain. |
| record | Log records painted line by line by the display stage `scripts/router-log-colour.py` (router/specialist selection, or `--hermes` for the gateway log) |
| native | Colour the third-party producer draws itself. The kit only turns it off (`--no-color`, `SYSTEMD_COLORS=0`) when colour is off |
| none | No colour |

Routes, meaning who owns the remaining gap:

| Route | Owner / scope |
|---|---|
| R-make | Make recipes. Usage diagnostics, test headings, native-target step lines and the `clean` prompt are done |
| R-shell | Plain `echo`/`printf` human lines in shell scripts not yet covered by a label pass |
| R-py | Python human output not yet styled. The shared helper `scripts/term_style.py` (the `make-ui.py` rule) exists; the scripts listed under gaps do not use it yet |
| R-file | Hermes-written file logs the kit does not display through a record stage (knowledge-learn per-unit logs) |
| R-3p | Third-party output. Use native switches only; never pipe it through a filter |

## Colour rule and stream policies

One rule decides colour: `COLOR=1` forces it, otherwise `COLOR=0`, any
non-empty `NO_COLOR` (whitespace included) or `TERM=dumb` turn it off,
otherwise the stream must be a terminal. It is decided **per stream**. Three
policies apply it differently and are deliberately different:

| Policy | Used by | Terminal | Pipe / redirect | `COLOR=1` into a pipe |
|---|---|---|---|---|
| Make status (`make-ui.py`, `lib.sh ui_paint`) | `$(UI)` lines, `$(TEST_RUN)`, `lib.sh` prefixes, `make help`, the `hermes-profile.sh` ready block, `browseros-neo.sh` / `windows-vm-network.sh` status words, the `browseros-neo.sh access` `LOGIN:` / `NO-GO` labels, the `marketing-video.sh` unknown-`ENGINE` error prefix | coloured | plain | coloured |
| Python human output (`term_style.py`, `lifecycle_term_style.py`; `capability-plan.py` carries a self-contained copy of the rule because the activation bundle ships it without `term_style.py`, and a test pins the copy equal) | local-route.py (incl. `probe`), specialist-route.py, specialist-activate.py, knowledge-learn.py, knowledge-apply.py (incl. `--legacy-report`), knowledge-classify.py, knowledge-reconcile.py, knowledge-benchmark.py, capability-plan.py (`--format summary` and stderr errors), apply-dev-workflow.py, model-floor-migrate.py, hermes-native-patch.py (human modes only; JSON output and written files never styled) | coloured | plain | coloured |
| UI-audit runner labels (`tools/ui-audit-pilot/scripts/lib/term-style.mjs`, a self-contained copy of the rule because the pilot is a standalone npm workspace; same tokens; no test pins it equal to `term_style.py`) | `run-axe.mjs`, `run-lhci.mjs`, `run-impeccable.mjs` (`ui-audit`, `ui-audit-project`); report files and captured tool output never styled | coloured | plain | coloured |
| Record stage (`router-log-colour.py`) | `router-logs`, `router-logs-follow`, `specialist-logs`, `specialist-logs-follow`, `hermes-logs` | records painted | plain bytes from the producer | painted; stripping the SGR codes gives the plain bytes |
| Terminal-only labels (`st_paint`: `ui_paint` only if the fd is a terminal) | `knowledge-refresh.sh`, `hermes-runtime-patch.sh`, `knowledge-stage.sh` summary counts and `next:`, `tool-pilots.sh` `MISSING:` | labels painted | plain | **plain** (escape codes never reach a pipe or file; `lib.sh` prefixes still follow the Make status policy) |

Log-target stream policies:

| Targets | Recipe (what Make runs) | Colour off | Colour on |
|---|---|---|---|
| `logs`, `cliproxyapi-logs`, `cliproxyapi-logs-follow` | `docker compose logs ...` directly, no pipe | `--no-color` passed | compose's own colour, bytes untouched |
| `claude-proxy-logs` | `journalctl ...` directly, no pipe | `SYSTEMD_COLORS=0` set | journalctl's own colour |
| `router-logs`, `router-logs-follow`, `specialist-logs`, `specialist-logs-follow` | `bash scripts/router-logs.sh ...` only | grep selection printed as selected (`tail -F \| grep --line-buffered` when following) | selection piped through `router-log-colour.py`: timestamp, level, `[tag]`, logger, the `model_router` event and `key=value` fields painted; unknown, already-coloured and non-UTF-8 lines pass byte for byte. Notes are `make-ui.py` status lines on stderr |
| `hermes-logs` | `bash scripts/hermes-logs.sh` only | `exec tail -n 200 -f` straight to stdout: tail's bytes, partial lines, exit status and Ctrl-C | `tail \| router-log-colour.py --hermes`: Hermes record headers (timestamp, level, session tag, logger; `model_router` fields) painted; an unterminated line is written after at most 100 ms from its first byte or 64 KiB; `pipefail` keeps tail's status; SIGINT drains |

In every case the log file is only read. *Verified:* `test_make_ui.py`
(native targets have no pipe and keep producer bytes and native switches;
script-backed targets run exactly their producer script; router/specialist PTY,
pipe, `NO_COLOR`/`COLOR=0`/`TERM=dumb`, follow, rotation, Ctrl-C) and
`test_hermes_logs.py` (PTY and pipe, live append, partial-line deadline,
upstream failure, Ctrl-C, `HOME` fallback, files unchanged).

### Protected machine streams (must stay plain)

These are not gaps. No colour is to be added to them, under any policy:

- `workflow-gate` stdout and exit status. The output is human text, one
  `OK  <id>  <reason>` / `FAIL <id>  <reason>` line per check and a final
  `review gate: PASS` / `review gate: FAIL` (`workflow.py` `run_command`,
  kind `"text"`; Make does not expose `--json`). It is also a captured
  contract: the report-card prompt in `workflow.py` (`report_body`) runs
  `workflow.py gate` and puts "its output" into
  `kanban_block(reason="review-gate: ...")`, and callers act on the exit
  status (0 pass, 1 fail, 2 `kanban-workflow: ...` error on stderr). The op
  ledger stores it, and `sync` compares its fresh re-evaluation with the
  stored outcome. So it is read by people *and* captured; it stays plain on
  every stream, including a terminal with `COLOR=1`, `FORCE_COLOR` or
  `CLICOLOR_FORCE`.
- `workflow.py` `--json`, the pending native-op envelope and the op ledger.
- `capability-plan` JSON (the default `--format json`; plain even with
  `COLOR=1`, verified) and `capability-select` JSON stdout.
- `capability-validate` (`capability_registry.py validate`),
  `capability-compat` (`capability_compat.py`) and
  `capability-activation-check` (`capability_activation.py check`): each
  prints one JSON object on stdout (errors, counts and note; the compat
  report; `matches` / `manifest` / `computed_sha256`) and signals the result
  by exit status. Only one-line `<script>: <error>` messages go to stderr.
- knowledge-classify / -reconcile / -benchmark artifacts: the plan JSON,
  `.review.md` / `.review.html`, `--report` JSON, approvals template,
  appended book-list lines, and benchmark `results.json` / `scores.json` /
  `report.md` (verified escape-free and identical between terminal and pipe
  runs, `COLOR=1` included); the copyable `make ...` commands in their
  terminal output stay uncoloured.
- `local-models JSON=1`, `knowledge-learn-status JSON=1`.
- The JSON trace printed before the `specialist-route` and
  `specialist-classify-probe` summaries, and the `<specialist-routing>`
  payload of `specialist-route PLAN=1`.
- `models` model id lines on stdout and the copyable `make auth-*` hints in
  its reachability notes (verified plain under `COLOR=1`).
- `route-smoke` `gpt:` / `code:` model id lines and the tier / model
  columns of its tier table; the unittest suite output it runs is passed
  through untouched.
- `honcho-health` (curl body).
- `hermes-runtime-patch-status` / `-apply` stdout: the tab-separated,
  delivery-checked report and `--json`. Only stderr diagnostics are labelled.
- The `knowledge-refresh.sh --uncategorized` porcelain.
- `doc2md.py --json` (both streams, even with `COLOR=1`; knowledge-apply
  captures it) and the converted Markdown files.
- UI-audit report files (axe JSON, LHCI upload dir, Impeccable summary JSON
  and SARIF), the LHCI stderr pass-through and the Impeccable stderr tail in
  a `SCAN ERROR` line.
- Any byte of a log target when colour is off.

## Landed coverage on this branch

- **Usage diagnostics (R-make).** `workflow-status`, `workflow-gate`,
  `capability-plan`, `capability-select`, `knowledge-convert`,
  `knowledge-stage`, `knowledge-apply`, `knowledge-legacy-report`,
  `knowledge-learn` and `hermes-profile` print `$(UI) fail "usage: ..."` on
  stderr and exit 2, with nothing on stdout. The check is
  `$(if <required vars>,,...)`, so once the variables are set it expands to
  nothing and `make -n` shows only the command. A value of only whitespace
  (`NAME=" "`) counts as missing.
  *Verified:* `test_make_usage_test_colour.py`, `test_makefile.py`.
- **Test headings (R-make).** Every `test-*` recipe line
  runs through `$(TEST_RUN) "<label>" <cmd...>`: a `==>` heading, the command in
  the foreground (no pipe, capture or filter), then `[OK] <label>` or
  `[FAIL] <label> (exit n)`, exiting with the command's own status. Multi-step
  targets print one heading per step and stop at the first failure.
  `test-ui-audit-pilot` does its `cd` inside the child so `$(UI)` still
  resolves. No test recipe calls `$(MAKE)`.
  *Verified:* `test_make_usage_test_colour.py` (probe makefile: byte-exact child
  output, exit 3/130 propagated, later lines skipped; static check on every
  `test-*` line; real `test-ui-audit-pilot` against a fake `npm`).
- **Router/specialist records.** See the stream table above.
  *Verified:* `test_make_ui.py`.
- **Script status labels.** Terminal-only `st_paint`:
  - `knowledge-refresh.sh` (`knowledge-refresh`, `knowledge-inventory`): report
    heading, STATUS column (padded before painting so columns align;
    `updated`/`current` yellow instead of green when staging exited 3, `error`
    always red), section
    headings by count (yellow when non-zero, green at zero), `Next:` /
    `Inventory only:`.
  - `hermes-runtime-patch.sh` (`hermes-runtime-patch-status`,
    `hermes-runtime-patch-apply`): stderr diagnostics only (errors,
    `refused:`, `warning:`).
  - `tool-pilots.sh` (`tool-pilots-check`, `tool-pilots-install`): the
    `MISSING:` label only (red). The tool name keeps its padding; versions,
    paths and the copyable `make tool-pilots-install` command stay plain. The
    exit-2 refusals (unknown tool, missing download opt-in) print the `lib.sh`
    `die` prefix, so they follow the Make status policy like `die` itself.
  - `ui-audit-project.sh` (`ui-audit-project`): no labels. The missing-`PROJECT`
    error (exit 2) uses the `die` prefix; the closing run id line is printed by
    `log`, byte-identical to the old `printf` when colour is off. The three
    runners it starts paint their own status labels (see UI-audit runner
    labels below); this script does not restyle their output.
  *Verified:* `test_script_status_colour.py` (PTY painted and equal to the
  piped text once SGR is stripped; pipe plain including `COLOR=1`; same exit
  codes; temp dirs only). For the two pilot scripts (`PilotColour`, every
  external command stubbed): `COLOR=1` into a pipe paints the `lib.sh`
  prefixes but never `MISSING:`; exit codes 0/1/2 equal on pipe, `COLOR=1`
  and PTY with colour on or off; plain lines pinned byte for byte.
- **Workflow status.** `workflow.py status`
  (`workflow-status`) paints the card status and state fields only when stdout
  itself is a terminal. `COLOR=1` does not force colour into pipes or
  captures (agents parse these lines); `COLOR=0`, `NO_COLOR` or `TERM=dumb`
  turn it off on a terminal too. Each status line is a `Line`, a `str`
  subclass whose text is the plain line, with its colour spans kept beside it;
  escapes are added only at print time, so `--json`, the native-op envelope,
  the ledger, errors and exit codes are unchanged. `gate` (`workflow-gate`)
  builds exact `str` lines and stays plain on every stream, a terminal
  included. `sync`
  never prints the stored outcome: once the ops have landed it re-evaluates
  the command, refuses (exit 4) if the result moved, and otherwise prints the
  fresh result through the same path, so a synced `status` on a terminal is
  coloured like a direct one and a synced `gate` stays plain.
  *Verified:* `test_workflow_status_colour.py`. Through the real script
  (fake `hermes`, read-only fixture board, PTY and pipe): `status` painted on
  a PTY (also with `COLOR=1`) and equal to the piped bytes once SGR is
  stripped; `status` piped plain with `COLOR` set (`1`, `yes`, empty);
  `gate` plain piped and on a PTY with `COLOR=1`, `FORCE_COLOR` and
  `CLICOLOR_FORCE`, exit codes kept; `COLOR=0`, `NO_COLOR` and `TERM=dumb`
  off on a PTY; `--json` and errors plain; `sync` with no pending op plain.
  In process: gate lines are exact `str` (not `Line`) and print plain on a
  fake TTY with `COLOR=1`; the pending-op envelope and the stored ledger
  outcome carry no SGR; the gate lines compare equal to their ledger
  round-trip under `certified`. A full `sync` readback of a stored op, and a
  synced `status` on a terminal, are not exercised. Temp state only.
- **hermes-logs records.** See the stream table above.
  *Verified:* `test_hermes_logs.py`.
- **Document converter.** `doc2md.py` (`knowledge-convert`,
  and the conversion step of `knowledge-stage`) colours the human status table
  on stdout and the error prefix on stderr, decided per stream: `COLOR=1`
  forces (pipes included), `COLOR=0` disables, otherwise `NO_COLOR` / `TERM=dumb`
  disable and only a terminal is coloured. `--json` is plain on both streams.
  *Verified:* `test_doc2md_color.py` (pipe and PTY per stream, forced colour
  strips to the plain text, `--json` byte-clean, knowledge-apply converter
  errors ANSI-free, converted files identical, exit codes kept), run by
  `make test-document-converter` and the `document-converter` CI job (not
  by `make test-make-ui`).
- **UI-audit runner labels.**
  `run-axe.mjs`, `run-lhci.mjs` and `run-impeccable.mjs` paint only their
  own status labels (page heading, violation / needs-manual-review counts,
  LHCI `pass` / `assertion-failed` / `error`, Impeccable `ADVISORY`, outcome
  and `SCAN ERROR`, `WARNING`, the notes) per stream; stdout/stderr routing
  is unchanged and stripped output is the old plain text. Tool children
  (Chrome, LHCI, the Impeccable detector) run with `NO_COLOR=1`, `COLOR=0`
  and `FORCE_COLOR=0`.
  *Verified:* `tools/ui-audit-pilot/tests/colour.test.mjs` (rule cases;
  pure line builders strip to the plain text; report objects unmutated and
  `writeNew` never given a style; a real child under the tool env sees
  colour off; the five refusal paths of the three runners under
  `COLOR=0` / `COLOR=1` / `NO_COLOR` / pipe, exit 1, nothing on stdout, no
  run directory). No browser, server or audit runs, so the coloured lines of
  a real scan (page, LHCI status, Impeccable header/scan lines) are checked
  only through the pure builders, not end to end.
- **Native-target step lines and `clean` prompt (R-make).** `down`,
  `restart`, `pull`, `ps`/`status`, `claude-proxy-restart`, `ui-audit-install`
  and `ui-audit` print `make-ui.py` step/ok/warn lines on stderr; producer
  stdout and exit status are unchanged (ui-audit keeps its rc precedence).
  The `clean` prompt is painted on a terminal with the same text, `read -p`
  gating and confirmation. With colour off the native switches are passed
  (compose `--ansi never`, npm `--color=false`, `SYSTEMD_COLORS=0`).
  *Verified:* `test_make_native_progress.py` (stub compose/systemctl/npm, PTY).
- **Compose colour-off for up, update, auth-codex.** Every `$(COMPOSE)` call in
  these recipes (`up -d`, `pull`, `run --rm --no-deps -it ... -codex-device-login`,
  `restart cliproxyapi`) gets `--ansi never` right after `$(COMPOSE)` when colour
  is off by the Make rule; otherwise the argv is unchanged. COLOR=1 adds nothing,
  so compose keeps its own terminal detection (no forced colour off a terminal).
  No pipe is added: stdout, stdin/TTY, `-it`, partial lines and exit status
  stay compose's, and a failing call stops the recipe as before.
  *Limits:* `--ansi` governs compose's own output (progress, status, prefixes);
  what a container writes, such as the CLIProxyAPI device-login text under
  `run -it`, passes through as written. `update`'s `claude-proxy-update` step is
  not compose and is covered by the R-shell / R-3p routes.
  *Verified:* `test_make_compose_ansi.py` (fixture copy of the Makefile; inert
  init sentinel never runs via `make -o init`; stub compose argv, failure,
  unbuffered partial line, PTY stdin for auth-codex).
- **Profile-ready and staging summaries.** `hermes-profile.sh`
  paints the ready heading and padded labels with `ui_paint` (Make status
  policy; command lines plain; stripped block byte-for-byte the old text).
  `knowledge-stage.sh` paints its summary counts and the `next:` label only
  when stdout is a terminal; the copyable command is plain. `knowledge-refresh.sh`
  runs its captured stage/sync children with `COLOR=0`, so per-profile logs and
  report notes stay plain under `COLOR=1`. A partial stage (exit 3) paints
  that profile's STATUS cell yellow on a terminal; words, exit and logs unchanged.
  *Verified:* `test_knowledge_profile_color.sh` (real entry points, stub
  hermes, PTY via util-linux `script`; PTY groups print `SKIP` when `script`
  is missing).
- **Python term style.** `scripts/term_style.py` holds the
  per-stream rule and tokens; `make-ui.py` reuses it. `local-route.py`
  (status, readback, human catalog) and `specialist-activate.py`
  (status/install/enable/disable lines; `warn:`/`error:` by stderr) are
  styled. `catalog --json`, including its unreachable diagnostic, stays plain
  under `COLOR=1` or a terminal.
  *Verified:* `test_term_style.py` (local-route status/readback/catalog,
  specialist-activate status/install; enable/disable are not exercised).
- **knowledge-learn and knowledge-apply.** Status
  table, summaries, per-unit lines and report/resume labels styled per
  stream; `--status --json`, state, runs, prompts, unit logs and
  report/checkpoint/approval JSON are never styled, and captured children run
  with `COLOR=0`.
  *Verified:* `test_knowledge_term_style.py`.
- **Hermes lifecycle helpers.** `apply-dev-workflow.py`,
  `model-floor-migrate.py` and `hermes-native-patch.py` colour status tokens,
  summaries and refusals via `scripts/lifecycle_term_style.py`; `--json`,
  emitted patch bytes, written files and exit codes are unchanged.
  *Verified:* `test_lifecycle_term_style.py`.
- **knowledge-classify, -reconcile, -benchmark.**
  Report headings, mode (`DRY-RUN` / `PROPOSAL` / `APPLY`), section counts,
  `needs_review:` / `staging:` / `note:` labels, per-item action (`failed`
  and `refused` in the error colour), summary/plan/artifact labels and the
  benchmark `recommendation:` and table cells are styled through
  `term_style.py` on stdout; the `[knowledge-*]` tag and `[error]` /
  `[warn]` prefixes on stderr follow the stderr stream. Benchmark `run`
  progress is on stderr. Captured children get `COLOR=0`. The style module
  is published only after it executes.
  *Verified:* `test_knowledge_kcrb_colour.py` (PTY vs pipe for classify,
  reconcile, benchmark score and run; reconcile refusal exit 1 with stderr
  label; forced-colour apply writes plain book lists; `failed` red; every
  captured child gets `COLOR=0`; loader races). `COLOR=0` is also pinned for
  the plain-output children in `test_knowledge_match.py` (that file is not
  run by `make test-make-ui`).
- **knowledge-legacy-report.** Runs `knowledge-apply.py --legacy-report`,
  which paints its heading and the duplicate count with the same
  `knowledge-apply.py` style. **Partial:** no test exercises the colour of
  this mode.
- **capability-plan summary.** `--format summary` (`FORMAT=summary`)
  colours the task heading, status, `executable_now`, `reason:` / `error:` /
  `blocked:` / `needs input:` / `stale` labels and the permission line,
  decided on stdout; stderr errors are painted in the error colour decided
  on stderr. Exit codes (2 invalid, 3 refused) unchanged; stripped output is
  the old plain text.
  *Verified:* `test_capability_plan_colour.py` (embedded rule equals
  `term_style.py`, strip equals plain, pipe plain, JSON never coloured,
  stderr rule, installed bundle runs standalone).
- **Specialist route and probe summaries.**
  `specialist-route.py` (`specialist-route`) styles the human summary
  (heading, selected count, profile names, knowledge status, dropped /
  unknown-allowlist / no-route warnings, hint footer) and its usage text;
  `local-route.py probe` (`specialist-classify-probe`) styles its summary
  (heading, classifier and outcome, selected routes, `none` / classifier
  unavailable warnings) and usage label. The JSON trace before each summary
  and the `<specialist-routing>` `--plan` payload stay plain bytes even with
  `COLOR=1`; stripped output equals the plain output; exit codes unchanged.
  *Verified:* `test_route_summary_colour.py` (PTY and pipe, temp profiles
  root, probe against a 127.0.0.1 stub classifier; off switches, usage,
  failure exits) and the `COLOR=1` twin in `test_specialist_cli.py`.
- **BrowserOS neo and Windows VM network status words.**
  `browseros-neo.sh status` and `windows-vm-network.sh status` paint the
  safety verdict words with `ui_paint` (Make status policy): red for
  `EXPOSED`, `INCONSISTENT`, `UNKNOWN`, a Serve forward to the wrong target
  and another pilot's gate `WARNING`; yellow for closed-but-not-drained,
  `DRAINING` and missing pieces; green for drained `CLOSED` and `[OK]`; cyan
  for the `OPEN` agent path. The `browseros-neo.sh` pause (`CLOSED`,
  `DRAINING`) and open (`OPEN`, used by `up`/`resume`) progress lines use the
  same painter. Stripped output is byte-identical, copyable commands are
  outside any colour span, exit codes and guards unchanged.
  *Verified:* `test_network_status_colour.sh` (both `status` entry points
  only, stub docker/tailscale/curl, isolated pause record; pipe, `COLOR=1`
  pipe and PTY; read-only and no-network asserted; PTY checks print `SKIP`
  without util-linux `script`). The pause/open progress lines are not
  exercised by it.
- **models and route-smoke labels.** `models.sh`
  (`models`) paints its `==` section headings bold and only the label of
  each reachability note (`not reachable` red, `reachable, but no models
  yet` yellow); `route-smoke.sh` (`route-smoke`) decides colour for its
  stdout with the lib.sh rule and paints the `[ok]` (green) / `[MISSING]`
  (red) result labels and the degraded-max `(refused)` label (green). Model
  id lines, the `make auth-*` hints and the tier/model columns stay plain;
  stripped output equals the piped bytes; exit codes (including a failing
  suite's) unchanged; `die` on stderr is decided per stream.
  *Verified:* `test_models_route_smoke_colour.py` (real entrypoints, stub
  `curl` fixtures and a stub for the unittest suite only; pipe, `COLOR=1`
  pipe and PTY; `COLOR=0` / `NO_COLOR` / `TERM=dumb` off).
- **Claude proxy health-wait progress prefix.** `install.sh`
  (`claude-proxy-install`, and the install step of `claude-proxy-update`)
  paints the `[agent-ops-kit]` prefix of its `waiting for
  http://127.0.0.1:<port>/health ` partial line with `ui_paint 1 36`, the
  same stdout rule as `log()`; the rest of the line, the dots streamed while
  `/health` is polled, the closing newline, stderr warnings and the exit code
  are unchanged, and with colour off the bytes are the old ones. npm,
  systemctl and curl output is not repainted.
  *Verified:* `test_proxy_health_wait_colour.py` (real `install.sh` and
  `lib.sh` in a throwaway copied kit tree with a dummy `.env`, stub
  `sync-upstream.sh` and proxy sources, stub node/npm/claude/git/curl/
  systemctl/loginctl/sleep and a PATH of only those plus a few coreutils,
  environment built from scratch: no network, install, systemd or live
  service. Each run is compared with a copy whose prefix line is the old
  printf: pipe and `COLOR=0` / `NO_COLOR` / `TERM=dumb` (pipe and PTY)
  byte-identical and plain; PTY and `COLOR=1` painted, equal to the baseline
  once the prefix is swapped; stdout decides, not stderr; the painted prefix
  and each dot reach the terminal while the health probe is still pending;
  never-healthy 40 dots + warning exit 0; no-token, no-systemd-session and
  `--render-only` print no progress; bad mode and old Node refusals exit 1
  unchanged). The other `install.sh` lines already use `log`/`warn`/`die`.
- **Claude proxy upstream sync outcomes.** `sync-upstream.sh`
  (`claude-proxy-update`, `update`, and the `--check` report inside
  `claude-proxy-install`) paints its `[sync-proxy]` prefix cyan and one
  outcome word per status line with `lib.sh ui_paint` on stdout (the Make
  status policy): `current` and `updated` green; `has moved on`,
  `unreachable or gone` and `git not found` yellow. URLs, hashes and the
  `make claude-proxy-update` / `git diff` / `git add ... && git commit`
  commands stay plain and contiguous, so they copy cleanly and the
  `using the vendored copy` phrase that CI greps from a `$(...)` capture
  survives even under `COLOR=1`. Pipes, captures, `COLOR=0`, `NO_COLOR`,
  `TERM=dumb`, and `FORCE_COLOR` / `CLICOLOR_FORCE` (not part of the rule)
  give the old bytes exactly. `warn`/`die` stay on stderr, decided there;
  exit codes unchanged; git output is not repainted.
  *Verified:* `test_proxy_sync_upstream_colour.py` (real script and
  `lib.sh` in a throwaway copied kit tree and vendored dir, stub `git`
  answering ls-remote/status/clone/log/archive from env, PATH of only that
  stub plus a few coreutils, environment built from scratch: no network.
  Each outcome (current, moved on, unreachable in both modes, git missing,
  update) compared with a copy whose helpers are the old `echo`: pipe and
  off switches byte-identical; `COLOR=1` pipe and PTY painted exactly and
  equal to the old bytes once stripped; the CI capture shape; stdout and
  stderr decided independently; dirty-tree and failed-clone warnings and the
  missing-sources `die` (exit 1) unchanged; update replaces the tree, keeps
  `dist`, drops `.github`, rewrites `UPSTREAM`).
- **HyperFrames render/gate labels.**
  `tools/hyperframes-marketing/scripts/render-campaign.mjs`
  (`marketing-video-gates`, `marketing-video-render` with the default
  `ENGINE=hyperframes`) paints its `== ... ==` section headings, the `✓`/`✗`
  markers, the `✓ passed` gate line and the `gates passed` prefix of the
  `--gates-only` line (green), and the `!` warning label, per stream, through
  `scripts/term_style.mjs`, a Node copy of the `term_style.py` rule and
  tokens. Messages, paths, commands, written files, provenance/manifest JSON
  and the renderer's log bytes are unchanged; the log tail echoed on failure
  is not repainted; the renderer child runs with `NO_COLOR=1` and `COLOR=0`.
  The Remotion lane is not styled.
  *Verified:* `test_node_marketing_colour.py`, run by
  `make test-marketing-video` (not `make test-make-ui`): rule parity with
  `term_style.py` on PTY and pipe per stream, the real entry point with
  `--gates-only` on the sample and the unlicensed fixture, byte-identical
  files with colour on/off, the render-log boundary via a stub `hyperframes`
  CLI in a temp layout, the existing Node suite under inherited `COLOR=1`,
  and the test's own `run()` deadline. Node classes skip without Node 22+
  (and the tone and existing-suite tests without ffmpeg); CI fails before
  the run if either is missing. The render-log boundary test also skips when
  the temp root (`TMPDIR`) is longer than 40 characters, since the renderer's
  Chrome socket path would overflow.

- **BrowserOS access warning and marketing ENGINE error.**
  `browseros-neo.sh access` (`browseros-neo-access`) paints the sign-in
  warning's `LOGIN:` label yellow and `NO-GO` red on stdout with `ui_paint`
  (Make status policy, like the status words); the rest of that line, the
  `ssh -N -L ...` command, both URLs and every other line stay plain.
  `marketing-video.sh` paints the `[agent-ops-kit][error]` prefix of its
  unknown-`ENGINE` refusal like `lib.sh` `die`, decided on stderr, but keeps
  exit 2 (every `marketing-video-*` target and `test-marketing-video`).
  With colour off both are byte-identical to the old text; stdout of the
  refusal stays empty and nothing is run.
  *Verified:* `test_access_engine_colour.py` (real entry points, environment
  built from scratch with logging stubs for docker/node/npm/curl/tailscale/
  hermes/ssh/python3 asserted unused; exact plain text on a pipe; `COLOR=1`
  pipe and PTY painted and stripping to the plain text; the deciding stream
  only; `COLOR=0`, `NO_COLOR` (incl. whitespace), `TERM=dumb` off on a PTY;
  `COLOR=1` still paints over `NO_COLOR`/`TERM=dumb` on a pipe and a PTY;
  ENGINE values with `%`, escapes and spaces pass byte for byte; the profile
  folder is not created; `test_marketing_video.sh` still passes with
  `COLOR=1` exported).

Headings and labels only: unittest dots and tracebacks, and the bash test
harnesses' plain `ok`/`FAIL` lines, are not coloured.

## Per-target inventory

`Make-owned` = colour Make itself adds. `Producer` = colour from the program
that runs.

### Setup and Docker stack

| Target | Class | Make-owned | Producer | Gap → route |
|---|---|---|---|---|
| help | human | full (make-help.py) | — | none |
| init | human | none | prefix (stack-init.sh, lib.sh) | message text → R-shell |
| up | mixed | status | native (compose; `--ansi never` when off, verified) | compose → R-3p |
| down, restart, pull, ps, status | native | status ✔ (step/ok on stderr; verified) | native (compose; `--ansi never` when off) | compose → R-3p |
| kit-update | mixed | none | plain preview and errors (kit-update.sh) + native (git) | R-shell |
| public-check | human | none | plain refusal (check-public-files.py) | R-py |
| update | mixed | status | native (compose; `--ansi never` when off, verified) + prefix + sync outcome words ✔ (claude-proxy-update; `test_proxy_sync_upstream_colour.py`) | R-3p |
| logs | streaming | none | native, `--no-color` when off | none (native policy, verified) |
| clean | human prompt + native | prompt painted on a terminal ✔ + step / `warn` on abort (verified) | native | compose → R-3p |

### Proxies and auth

| Target | Class | Make-owned | Producer | Gap → route |
|---|---|---|---|---|
| auth-codex | mixed, interactive | status | native (compose `--ansi never` when off, verified; CLIProxyAPI device-login text as the container writes it) | R-3p |
| claude-proxy-install | mixed | none | prefix ✔ (install.sh, incl. health-wait progress prefix; verified by `test_proxy_health_wait_colour.py`) + `sync-upstream.sh --check` outcome words ✔ (`test_proxy_sync_upstream_colour.py`) + native (npm/systemctl) | R-3p |
| claude-proxy-update | mixed | none | prefix + outcome words ✔ (sync-upstream.sh; verified by `test_proxy_sync_upstream_colour.py`) + prefix (install.sh) + native (git/npm) | R-3p |
| auth-claude-proxy | mixed, interactive | none | prefix + native (claude) | R-shell, R-3p |
| claude-proxy-restart | native | status ✔ (step; verified) | native (systemctl status) | R-3p |
| claude-proxy-logs | streaming | none | native, `SYSTEMD_COLORS=0` when off | none (native policy, verified) |
| claude-cli-update | mixed | `fail` when the CLI is missing | native (claude update) | R-3p |
| claude-bridge-check | human | none | plain | no colour |
| models | structured + human | none | label ✔ (models.sh: `==` headings bold, reachable/unreachable notes painted; verified by `test_models_route_smoke_colour.py`) | model id lines and copyable `make auth-*` hints protected (verified plain under `COLOR=1`) |
| cliproxyapi-logs, cliproxyapi-logs-follow | streaming | `fail` on bad LINES | native, `--no-color` when off | none (native policy, verified) |

### Hermes

| Target | Class | Make-owned | Producer | Gap → route |
|---|---|---|---|---|
| hermes-install, hermes-config-apply | mixed | none | prefix + native (hermes, pip, git) | R-shell, R-3p |
| hermes-dev-workflow-plan, hermes-dev-workflow-apply | human | none | label ✔ (apply-dev-workflow.py; verified) | none known |
| hermes-restart | mixed | `fail` on refusal | label ✔ (model-floor-migrate.py --check; verified) + native (hermes gateway) | R-3p |
| hermes-runtime-patch-status, hermes-runtime-patch-apply | human stderr + structured stdout | none | label on stderr diagnostics ✔ (verified) + native git | stdout report and `--json` protected |
| hermes-native-patch-verify | human | none | label ✔ (hermes-native-patch.py; verified) | none known |
| hermes-logs | streaming, file log | none | record (`--hermes`) on a terminal ✔ (verified); exec'd tail when off | lines that are not Hermes records pass plain (by design) |
| notion-search, notion-read, notion-comments, notion-sources, notion-sync-all, notion-write | JSON | plain | plain | no colour |
| notion-connect, notion-status, notion-discover, notion-test, notion-sync, notion-update | human and JSON | plain | plain | no colour |
| notion-setup | human | plain | plain | no colour |
| fleet-add, fleet-alert, fleet-update, fleet-withdraw, fleet-supersede, fleet-send-back, fleet-pause, fleet-resume, fleet-dispatch, fleet-backlog, fleet-review, fleet-status, fleet-limits, fleet-supervise, fleet-report, fleet-roadmap, fleet-team-status, fleet-candidate, fleet-approve | JSON | plain | machine | no colour |
| work-push, company-backup, paperclip-status | JSON | plain | machine | no colour |
| mission, company, company-status, fleet-consult, disk-clean, disk-check, resource-watch, kit-watch, kit-watch-install, kit-incidents, kit-eval, kit-protected | human | plain | plain | no colour |
| fleet-coder, profile-fallbacks | human | plain | plain | no colour |
| paperclip-install, fleet-paperclip-install, fleet-handoff-install, fleet-bridge-install, work-push-install, company-backup-install, disk-care-install, resource-limits-install | human | plain | plain + native tools (systemctl, Docker, npm) | no colour |
| workflow-status | human (`--json` not exposed) | usage `fail` ✔ | status/state fields ✔ on a terminal only, `COLOR=1` does not force pipes (workflow.py; verified) | none known |
| workflow-gate | hybrid: human `OK`/`FAIL` lines + `review gate: PASS/FAIL` on stdout, captured by the report card; exit 0/1, 2 on error | usage `fail` ✔ | none: plain even on a terminal with `COLOR=1`, `FORCE_COLOR` or `CLICOLOR_FORCE` (workflow.py; verified) | stdout and exit protected (no colour by design); stderr `kanban-workflow:` error plain → R-py |
| hermes-ui, hermes-ui-status, hermes-ui-stop | human | none | prefix (hermes-ui.sh) | R-shell |

### Health and routing

| Target | Class | Make-owned | Producer | Gap → route |
|---|---|---|---|---|
| doctor | human | none | prefix (doctor.sh) + label ✔ (`[OK]`/`[WARN]`/`[FAIL]` and the green/yellow/red summary; verified by `test_doctor_summary_colour.py`) | per-check detail text plain → R-shell; `hermes doctor` and compose diagnostics go to private `mktemp` files under `$TMPDIR` (path printed when kept), never a fixed `/tmp` name |
| honcho-health | structured | none | none (curl body) | protected; failure message is curl's → R-3p |
| route-smoke | human | none | prefix (route-smoke.sh) + label ✔ (`[ok]`/`[MISSING]` and degraded `(refused)`; verified by `test_models_route_smoke_colour.py`) | `gpt:`/`code:` model id lines and tier/model columns protected; unittest → R-3p |
| router-logs, router-logs-follow | streaming (grep selection) | none | record on a terminal ✔ (verified); notes are status lines | none on the record stream |
| local-route-status, local-route-readback | human | none | label ✔ (local-route.py; verified) | none known |
| local-models | human / structured with JSON=1 | none | label ✔ in human mode (local-route.py catalog; verified) | JSON protected (verified plain under `COLOR=1`) |
| hermes-upgrade | human | none | Python upgrade and native tools | plain summary → R-python, native tools → R-3p |
| hermes-upgrade-check | human | none | Python runtime comparison and isolated probe | plain summary → R-python, native tools → R-3p |
| orca-upgrade-check, orca-upgrade, orca-rollback | human | none | Python orca_server.py and native tools | plain summary → R-python |
| hermes-private-update | human | none | Python runtime check and native tools | plain summary → R-python, native tools → R-3p |
| orca-local-install | human | none | Python installer and native Docker, Git and uv output | plain summary → R-python, native tools → R-3p |
| orca-local-ssh, orca-refuseless-ssh | human | none | Python enable_ssh.py | plain summary → R-python |
| orca-refuseless | human | none | Python refuseless.py | plain summary → R-python |
| orca-private-recovery-status | human | none | Python supervise.py + systemctl | plain summary → R-python |
| orca-local-specialist-sync | human | none | Python sync_specialists.py | plain summary → R-python |
| orca-local-specialists, orca-local-specialist-logs | human | none | Python specialist_status.py | plain summary → R-python |
| specialist-classify-probe | human summary after a JSON trace | none | label ✔ on the summary (local-route.py probe; verified) | JSON trace protected |

### Specialist routing

| Target | Class | Make-owned | Producer | Gap → route |
|---|---|---|---|---|
| specialist-route | human summary after a JSON trace (+ `PLAN=1` payload) | none | label ✔ on the summary and usage (specialist-route.py; verified) | JSON trace and payload protected |
| specialist-logs, specialist-logs-follow | streaming (grep selection) | none | record on a terminal ✔ (verified); notes are status lines | none on the record stream |
| specialist-status, specialist-install, specialist-enable, specialist-disable | human, interactive (enable) | none | label ✔ (specialist-activate.py; status and install verified, enable/disable share the styled code but have no own colour test) | R-3p for hermes/systemctl |
| capability-validate | structured JSON on stdout + exit status | none | none (capability_registry.py) | stdout protected; plain stderr error line → R-py |
| capability-plan | structured JSON (default); human with FORMAT=summary | usage `fail` ✔ | label ✔ on summary and stderr errors (capability-plan.py embedded rule; verified) | JSON protected (verified plain under `COLOR=1`) |
| capability-select | structured JSON; errors on stderr | usage `fail` ✔ | none | stdout protected; stderr errors → R-py |
| capability-compat, capability-activation-check | structured JSON on stdout + exit status | none | none (capability_compat.py, capability_activation.py check) | stdout protected; plain stderr error line → R-py |

### Knowledge

| Target | Class | Make-owned | Producer | Gap → route |
|---|---|---|---|---|
| knowledge-update | human | none | Python edition preview and optional refresh | plain summary → R-python, staging → R-shell |
| knowledge-inventory, knowledge-refresh | human report | none | prefix + label ✔ (knowledge-refresh.sh: heading, STATUS column, section counts, `Next:`; verified) | per-book detail lines → R-shell; porcelain protected |
| knowledge-convert | human progress | usage `fail` ✔ | status table + error prefix ✔ (doc2md.py, per stream; verified) | none; `--json` protected |
| knowledge-stage | human | usage `fail` ✔ | prefix + terminal-only summary counts / `next:` label ✔ (knowledge-stage.sh; verified) + doc2md.py status table ✔ | other `echo`/`printf` lines → R-shell |
| knowledge-classify | human proposals + files | none | label ✔ (knowledge-classify.py; verified) | files protected; nested classifier calls → R-3p |
| knowledge-benchmark | human progress (stderr) + table + files | none | label ✔ (knowledge-benchmark.py; verified) | files protected |
| knowledge-apply | human report, long run | usage `fail` ✔ | label ✔ (knowledge-apply.py; verified) | nested hermes runs → R-3p |
| knowledge-legacy-report | human | usage `fail` ✔ | label (knowledge-apply.py `--legacy-report`; **not verified**, no colour test) | colour test outstanding |
| knowledge-reconcile | human proposals + report files | none | label ✔ (knowledge-reconcile.py; verified) | files protected |
| knowledge-learn | human progress + per-unit file logs | usage `fail` ✔ | label ✔ (knowledge-learn.py; verified) | `<profile>/knowledge-learn/logs/*.log` → R-file |
| knowledge-learn-status | human / structured with JSON=1 | none | label ✔ in human mode (verified) | JSON protected (verified plain under `COLOR=1`) |
| hermes-profile | human | usage `fail` ✔ | prefix + ready heading/labels ✔ (hermes-profile.sh; verified) | other `echo`/`printf` lines → R-shell |

### Windows VM, BrowserOS neo, marketing video, tool pilots

| Target | Class | Make-owned | Producer | Gap → route |
|---|---|---|---|---|
| windows-vm-network, windows-vm-network-off | human + native (tailscale) | none | prefix | R-shell, R-3p |
| windows-vm-network-status | human | none | prefix + `[OK]`/`[FAIL]` marks and summary verdict ✔ (windows-vm-network.sh; verified) | other prose → R-shell |
| browseros-neo-status | human + native (compose ps) | none | prefix + safety verdict words ✔ (browseros-neo.sh; verified) | other prose → R-shell; compose → R-3p |
| browseros-neo-up, browseros-neo-pause, browseros-neo-resume | human + native (compose) | none | prefix + `OPEN` / `CLOSED` / `DRAINING` progress words (same painter as status; not exercised by a test) | R-shell, R-3p |
| browseros-neo-down, browseros-neo-check, browseros-neo-hermes-enable, browseros-neo-hermes-disable | human + native (compose) | none | prefix (browseros-neo.sh) | R-shell, R-3p |
| browseros-neo-access | human | none | `LOGIN:` / `NO-GO` warning labels ✔ (browseros-neo.sh; verified) | other prose → R-shell; SSH command and URLs stay plain by design |
| marketing-video-install | mixed (npm) | none | prefix (incl. the unknown-`ENGINE` error, exit 2; verified) + native | R-shell, R-3p |
| marketing-video-render, marketing-video-gates | mixed (engine render logs) | none | prefix + HyperFrames headings / `✓` `✗` / `✓ passed` / `gates passed` / `!` labels ✔ (render-campaign.mjs via term_style.mjs; verified, `ENGINE=hyperframes` only) | other prose → R-shell; Remotion lane and renderer log → R-3p |
| understand-install, understand-status, understand-update, understand-query, caveman-install, caveman-status, caveman-benchmark, caveman-mode, caveman-enable, caveman-disable, caveman-compress, caveman-recover | human and native | compressed or recovered bytes | plain | local engine and graph tools |
| tools-list, tools-status, tools-install, tools-enable, tools-disable, tools-update, tools-remove, tools-doctor | human and native | none | plain status and uv | R-py |
| optional-tools | plain Markdown guide | none | plain | static file |
| tool-pilots-check, tool-pilots-install | human + native (npm) | none | prefix + `MISSING:` label ✔ (tool-pilots.sh; verified) | other report rows → R-shell; npm → R-3p |
| ui-audit-install | native (npm ci) | status ✔ (step/ok; verified) | native (`--color=false` when off) | R-3p |
| ui-audit | mixed (runner status lines, npm) + reports | status ✔ (step per tool, ok/warn with exit; verified) | runner labels ✔ (run-axe/-lhci/-impeccable.mjs; verified, refusal paths and line builders only) + native (npm run audit:*) | report files protected; npm → R-3p |
| ui-audit-project | human + runner status lines + reports | none | prefix incl. exit-2 error and run id line ✔ (ui-audit-project.sh; verified) + runner labels ✔ (same runners as `ui-audit`; refusal paths and line builders only) | report files and captured tool output protected |

### Tests (offline): all have the `$(TEST_RUN)` heading ✔

| Target | Tool output | Producer colour | Remaining gap |
|---|---|---|---|
| test-make-ui | unittest + bash harnesses (`test_knowledge_profile_color.sh`, `test_network_status_colour.sh`: plain `ok`/`FAIL`/`SKIP`) | none | R-3p (unittest), R-shell (harness) |
| test-hermes-native-patch, test-apply-dev-workflow, test-anatomy, test-router, test-local-route, test-specialists, test-specialist-activate, test-knowledge-learn, test-knowledge-classify, test-knowledge-apply, test-document-converter, test-capabilities, test-kanban-workflow | unittest (stderr dots, tracebacks, summary) | none | R-3p (stdlib unittest has no colour; a coloured runner is a design decision) |
| test-hermes-runtime-patch, test-tool-pilots, test-knowledge-refresh, test-knowledge-stage, test-browseros-neo | bash harness, plain `ok`/`FAIL` | none | R-shell (harness `ok`/`bad` helpers) |
| test-marketing-video | node --test (engine suite), bash harness (dispatcher), verbose unittest (`test_node_marketing_colour.py`) | none | R-3p (node/unittest), R-shell (harness) |
| test-ui-audit-pilot | npm test (node runner; real axe/LHCI/Impeccable, needs Chrome; includes the browser-free `colour.test.mjs` and `env.test.mjs`) | native | R-3p; the full suite is not run in CI, only the two browser-free files are (see [Checks](#checks)) |

## Remaining gaps

Protected machine streams (above) are excluded; these are real gaps.

1. **Python human output (R-py)** is the largest gap. workflow.py now
   colours `status` on a terminal (`gate` stays plain by design; see
   "Workflow status" above). No colour in the one-line stderr errors of
   capability_registry.py, capability_compat.py, capability_activation.py
   and capability-select.py (their stdout is JSON and protected). The shared
   helper `scripts/term_style.py` exists; each script still has to adopt it,
   for human modes only.
   **Outstanding verification:** `knowledge-legacy-report` is styled but has
   no colour test; `specialist-enable` / `specialist-disable` share styled
   code without their own test.
2. **Shell scripts (R-shell).** `lib.sh` colours only the prefix. Plain
   `echo`/`printf` lines remain in stack-init, doctor checks,
   hermes-ui, hermes-profile (outside the ready block), knowledge-stage
   (outside the summary), the pilot scripts (outside `tool-pilots.sh`'s
   `MISSING:` label and the `lib.sh` prefixes), the bash test harnesses and
   the per-book detail in knowledge-refresh.sh. `router-logs.sh`'s own usage line (direct invocation
   only) is plain.
3. **Hermes file logs not displayed by the kit (R-file).** knowledge-learn
   per-unit logs. (The gateway log via `hermes-logs` and the agent-log
   selections via `router-logs`/`specialist-logs` are covered by the record
   stage.)
4. **Third-party (R-3p).** compose, journalctl, systemctl, npm, hermes, claude,
   curl, git, tailscale, sudo and unittest draw their own colour or none. The
   kit only passes the off switch.
5. **Make-owned (R-make).** None known: the `clean` prompt and the
   native-target step lines are covered above.

## Checks

`make test-make-ui` runs, each under its own `$(TEST_RUN)` heading:
`test_make_ui.py` (status lines, colour rule, native and script-backed log
targets, router/specialist records, and the inventory name check),
`test_make_usage_test_colour.py`, `test_makefile.py` (`make help` colour,
usage diagnostics), `test_make_native_progress.py`,
`test_make_compose_ansi.py` (compose colour-off for up/update/auth-codex),
`test_script_status_colour.py`, `test_hermes_logs.py`,
`test_knowledge_profile_color.sh`, `test_term_style.py`,
`test_knowledge_term_style.py`, `test_lifecycle_term_style.py`,
`test_capability_plan_colour.py` (capability-plan summary),
`test_knowledge_kcrb_colour.py` (knowledge-classify/-reconcile/-benchmark),
`test_route_summary_colour.py` (specialist-route and probe summaries),
`test_network_status_colour.sh` (BrowserOS neo / Windows VM network status
words), `test_workflow_status_colour.py` (workflow-status colour,
workflow-gate plain), `test_models_route_smoke_colour.py` (models
headings/notes, route-smoke result labels; stub `curl` and unittest),
`test_proxy_health_wait_colour.py` (claude-proxy-install health-wait
prefix; copied kit tree, every external command stubbed),
`test_doctor_summary_colour.py` (doctor.sh labels and summary, exit codes,
private per-run diagnostic files under `$TMPDIR`; copied script, synthetic
HOME/.env and stub docker/curl/systemctl/hermes; every launch is
preceded by a preflight of the copied sources and environment that refuses
any host temp path or a TMPDIR outside the fixture, so a reintroduced fixed
`/tmp` write is never executed),
`test_access_engine_colour.py` (BrowserOS access `LOGIN:`/`NO-GO` labels and
the marketing unknown-`ENGINE` error prefix; real entry points with logging
stubs, each child in its own session and group with a deadline),
`test_proxy_sync_upstream_colour.py` (sync-upstream.sh prefix and outcome
words; stub `git`, copied kit tree, every stream read under one deadline and
size cap) and
`test_make_output_coverage_doc.py` (this file against the Makefile and
producer sources), twenty-two steps in that order; all twenty-two files are
present. CI runs it
in the `shell-tests` job of `.github/workflows/ci.yml`. All use stub
producers, temp dirs and PTYs only; nothing touches `~/.hermes` or the
network. `test_knowledge_profile_color.sh` needs util-linux `script` for its
PTY groups; without it those groups print `SKIP` and the final line reports
how many were skipped; `test_network_status_colour.sh` does the same for its
PTY checks.

`scripts/tests/test_make_output_coverage_doc.py` checks this file against
the source: the stated target count, the files `test-make-ui` selects, the
scripts named in the Python policy row, that inventory rows do not call
a styled producer "none", that the marketing paragraph below matches the
`test-marketing-video` recipe and that CI runs the Node 22+/ffmpeg guard
before it, and that every landed coverage entry names its feature
descriptively (no commit hashes: feature commits stop being ancestors after
a squash or rebase merge and are absent from shallow clones and exported
trees) and either names existing `*Verified:*` test files or is marked
**Partial:**. It reads only files, never git history, and runs no test it
names, so its place in `make test-make-ui` is just the last step.

The `doc2md.py` colour tests (`test_doc2md_color.py`) are not part of
`make test-make-ui`: they run with the converter tests in
`make test-document-converter` and the `document-converter` CI job.

`test_access_engine_colour.py` (BrowserOS access warning and marketing
ENGINE error) runs as a `make test-make-ui` step, so the `shell-tests` CI
job runs it too. It uses temp dirs, PTYs and logging stubs only; no Docker,
network or service. Each child starts in its own session with a deadline;
on timeout or exit the runner SIGKILLs only that child's group before
reaping it, and closes every pipe/PTY descriptor even when `openpty` or
`Popen` fails (`RunnerSafety`; each timeout subtest records its pids in its
own file, published by rename, so no subtest can read another's pids).

The HyperFrames render/gate colour tests (`test_node_marketing_colour.py`)
are not part of `make test-make-ui` either: `make test-marketing-video` runs
`scripts/marketing-video.sh test`, `scripts/test_marketing_video.sh` and then
that file as a verbose unittest (skipped classes are named in the log), each
under its own heading. CI runs it in the `media-and-tool-pilots` job after a
step that fails unless Node 22+ and ffmpeg are on `PATH`. It uses temp dirs,
PTYs and a stub `hyperframes` CLI; no browser, network or real render.
A `TMPDIR` longer than 40 characters skips the render-log boundary test.

The upstream-sync outcome colour test (`test_proxy_sync_upstream_colour.py`)
runs as a `make test-make-ui` step, so the `shell-tests` CI job runs it too.
It is offline (stub `git`, temp dirs, PTYs). Its runners read every stream
under one deadline and a size cap, kill only the child's own process group on
a timeout and close the PTY master and pipes on every path; `RunnerBounds`
checks that with its own short-lived `sh`/`sleep` children.

The UI-audit runner colour tests (`tools/ui-audit-pilot/tests/colour.test.mjs`,
with `tests/env.test.mjs`) are not part of `make test-make-ui` and have no
Make target of their own; locally `make test-ui-audit-pilot` runs them as
part of its full browser suite (`npm test` runs every `tests/*.test.mjs`).
The `media-and-tool-pilots` CI job (Node 24) runs
`npm ci --ignore-scripts --no-audit --no-fund` in `tools/ui-audit-pilot`,
then `node --test` on those two files with `UI_AUDIT_REQUIRE_DEPS=1`, and
fails if TAP reports any skip or todo. They start no browser, server or
audit; the full `make test-ui-audit-pilot` (Chrome, real scans) is not run
in CI.
