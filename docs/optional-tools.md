# Optional tools for agent work

Run `make optional-tools` for this guide offline. The kit adds no startup
hooks, MCP servers or gateway changes for the four tools below.

## On-demand skills

Choose one tool. The default install leaves all four absent. Installing
stages files under `~/.local/share/agent-ops-kit/optional/on-demand`.
Enabling copies one skill into the regular host's `~/.hermes/skills`.
Start a fresh Orca chat with host Hermes after changing enabled skills.

| TOOL | Use in a chat | What gets installed |
| --- | --- | --- |
| `gitcontribute` | “Check the stored brief for issue owner/repo#42 before planning a patch.” | [GitContribute](https://github.com/morluto/gitcontribute) 3.0.2 CLI for Linux x86-64 or ARM64, verified by SHA-256. Syncing public threads requires GitHub access. |
| `flameox` | “Compare the sample counts and timings in these two local benchmark JSON files.” | [Flameox](https://github.com/morluto/flameox) 0.2.10 CLI in an isolated Python 3.12 environment. Requires uv, compatible wheels and the kit's hash lock. |
| `social-preview` | “Design a GitHub preview card for the public README.” | Original kit skill inspired by [Generate Social Preview](https://github.com/morluto/generate-social-preview). Uses an available approved image tool or returns a prompt. |
| `re-reference` | “Help me document the behavior change between two builds of my sample app.” | Kit reference notes and a link to [Awesome Reverse Engineering](https://github.com/morluto/awesome-reverse-engineering). No binaries or REA registration. |

```bash
make tools-list
make tools-install TOOL=flameox
make tools-doctor TOOL=flameox
make tools-enable TOOL=flameox
make tools-status
```

The enabled skill description helps Hermes decide whether to load its
instructions. A business proposal, general marketing plan or styling fix
needs none of these. Name a skill explicitly for a matching request.
Selection instructions are model guidance. Disabling removes
the managed skill for new sessions, without restricting shell access to
installed files. No tool gets the conversation automatically. A cloud-backed
agent can see tool output, so use synthetic or approved input.

### Maintain an integration

After updating the checkout, preview the kit's pin. Apply preserves the
enabled or disabled state. It retains prior versions and refuses to replace
manually edited skill files. To restore an earlier pin, run the same update
from the previous trusted kit revision. The GitContribute corpus is separate.

```bash
make tools-update TOOL=flameox
make tools-update TOOL=flameox APPLY=1
make tools-doctor
```

To withdraw the skill and remove only the current kit version, run

```bash
make tools-disable TOOL=flameox
make tools-remove TOOL=flameox
```

Understand Anything and Caveman retain their existing commands below.

## Understand Anything — explore a repository

[Understand Anything 2.10.6](https://github.com/KnowifyLab/Understand-Anything/tree/v2.10.6)
requires Node 22+, pnpm 10 and Python 3.12+ for this installer. It links
the plugin at `~/.understand-anything-plugin` and its skills under
`~/.hermes/skills/understand-anything`. Conflicting paths stop installation.

```bash
make understand-install
make understand-status
make understand-update PROJECT=/path/to/checkout
```

For local inference, confirm your chosen Hermes session has the skill, the
checkout, Node and a local model for all analysis workers. The private
container does not inherit host skills. Run this inside the selected session.

```text
/understand --no-auto-update
```

Alternatively, for code approved for the regular Hermes provider, use
`make understand-update PROJECT=/path/to/checkout APPLY=1`. This runs an
agent with normal CLI permissions and can send code to configured providers
and consume quota. Start small. Subsequent runs request incremental updates.
Check the completion report and freshness. Linked worktrees may share the
main checkout's graph. Avoid concurrent writers. Keep `.ua/` and legacy
`.understand-anything/` data private. Do not publish or commit them.

Search a built graph locally, without invoking a model.

```bash
make understand-query PROJECT=/path/to/checkout QUERY="session lifecycle"
```

The kit's coordinator template recommends focused lookups before broad
exploration. Existing custom SOUL files remain untouched. Check source for
important details, especially when the graph reports incomplete coverage.

## Caveman — shorten repetitive test output

[Caveman 5.1.0](https://github.com/JuliusBrussee/caveman/tree/v5.1.0/engine)
runs locally without a provider proxy. Build with Go 1.26.11 and a C compiler.
The regular model-router plugin must match this checkout for automatic
activation. Install plugin changes separately when idle.

```bash
make caveman-install
make caveman-benchmark
make caveman-enable
make caveman-status
```

Enable runs the benchmark first. Status checks the files, flags and gateway
start time. If a restart is pending, wait until idle and run the following
from your own terminal. Restarting interrupts active work.

```bash
make hermes-restart
make caveman-status
```

Open a fresh regular Hermes chat. Gateway-backed chats can reuse the same
process across sessions. Mode changes work on the next turn once the matching
plugin is loaded.

### Choose a mode

```bash
make caveman-mode MODE=adaptive
```

| Mode | Regular host behavior |
| --- | --- |
| `adaptive` | Default when enabled. Select minimal for research and reviews, aggressive for repeated or batch work, otherwise use the standard filter. Ordinary messages get no extra instructions. |
| `minimal` | Keep progress brief and preserve nuance and citations. Leave tool results intact. |
| `aggressive` | Request compact internal reports and allow shorter successful test listings. Keep final answers readable and complete. |
| `off` | No automatic guidance or filtering. Manual stdin compression and recovery stay available. |

To override one turn, start the request with one standalone line, after
any leading model control. For example

```text
#caveman minimal
Compare the assumptions in these two growth plans.
```

Use `#caveman off` for unmodified evidence. A persistent off setting takes
precedence over chat overrides. Document relays and
recognized sensitive or verbatim requests bypass the hook. Detection is
conservative, imperfect and English-based. Disable before sensitive work.
This setting does not change model routing, provider privacy or Hermes's
own history compression.

### Where savings come from

- For handoffs, ask for the goal, constraints, evidence and gaps once.
  Preserve individual specialist outputs, source material and errors.
- For web work, prefer compact or scoped Orca snapshots, then deltas.
  Request a full snapshot when the baseline or context is unclear.
  These are instructions to Hermes. The hook never rewrites a page.
- The terminal filter handles successful Go, unittest or pytest listings
  after Hermes redaction. Standard thresholds are 40 passing rows and
  4 KiB. Aggressive thresholds are 20 rows and 1 KiB. Both cap input
  at 128 KiB of ASCII, check exact recovery and require at least 20%
  fewer characters including the recovery notice.
- For simple Make or npm build and lint commands, the filter can replace
  an entire output of 40 or more identical recognized success lines with
  the exact line and count. Join with LF and honor the recorded final LF.
  The same size limits apply. No recovery file is needed for this case.
- Failures, warnings, unknown formats, missing turn identifiers and other
  tools pass through. No extra classifier or model call runs. The isolated
  Ollama template and local specialists use concise instructions only.
  Host flags and the host recovery store stay outside private containers.

The benchmark uses synthetic logs. Prompt hints add input tokens, so savings
depend on the workload. Compare usage on the same task and model before
and after enabling. Include retries, outputs and repeated context.

For explicit filtering, keep a separate original log and exit status.
Avoid secrets, private conversations, security, payment and release data.

```bash
make caveman-compress < test.log > summary.txt
make caveman-disable
make caveman-recover HANDLE=ccr_example > restored.log
```

Disable turns both modes off. Recovery remains available. Use the handle
from the automatic notice or manual stderr report. Automatic handles
restore only the abbreviated rows. Unchanged output may have no handle.
Originals persist in the user-only `optional/recovery` directory.

## OpenMontage — prepare a product walkthrough

[OpenMontage](https://github.com/OpenMontageInc/OpenMontage#quick-start)
can plan, edit and render videos. Start with Studio or a separate checkout.
Give it a short approved recording with fictional data. Request a storyboard,
a cost estimate and a ten-second preview before generating the full video.
Check the provider settings before uploading footage or enabling paid
generation. Review the export locally before publishing.

## REA for one-off inspection

[REA](https://github.com/morluto/rea) can inspect an artifact without an MCP
registration. Use a file you own or have permission to analyze. Run this
from a fresh, trusted directory outside the project. The example uses a
temporary Node runtime and pinned package through npm. It downloads software
and may populate your npm cache. Review the package sources before use.

```bash
work=$(mktemp -d)
cd "$work" || exit 1
printf 'example build\n' > notes.txt
python3 -m zipfile -c sample.zip notes.txt
npm exec --yes --package=node@26.15.1 --package=rea-agents@7.2.0 -- \
  rea inspect-artifact "$PWD/sample.zip" --json > evidence.json
python3 -m json.tool evidence.json
```

Check the subject format, SHA-256, member name and limitations. For your
own archive, substitute its absolute path and keep the report private.
Inspect the report for local paths and sensitive metadata before sharing
any part with a model. In Orca, try the following with sanitized output.

> Compare the two reports from my application's releases. List added and
> removed files, cite evidence for each finding and separate what the
> archives prove from behavior that still needs a test.

For multi-step interactive work, read the [upstream setup guide](https://github.com/morluto/rea/blob/main/docs/getting-started/installation.md).
MCP setup can change persistent client configuration. The kit leaves it
off. Direct Hermes registration has not been verified.
