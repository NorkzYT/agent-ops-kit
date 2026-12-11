# Dev-test-mode and dev_test_run: removed

Current state. Agent-Ops-Kit no longer has a database-test mode or a typed database-test
tool. Removed from source:

- Dev-test-mode: the `dev_test_mode.py` module, intake `--dev-test-mode`, the
  `Dev-test-mode:` card header, the `dev-test-mode body-plan` command, the hidden
  `completion evidence --backend` and `completion capabilities --dev-test-mode` flags, and
  `docs/dev-test-mode.md`.
- The `dev_test_run` tool: the root-owned runner (`hermes/libexec/hermes-devtest-runner`),
  its profile registry example (`hermes/devtest/`), the installer
  (`scripts/install-hermes-devtest.sh`), the Make targets `hermes-devtest-status`,
  `hermes-devtest-install` and `test-devtest-runner`, the runbook `docs/dev-test-runner.md`,
  the runner tests, and legacy runtime patch 0004 (the tool, its `RECOVERY:` directive, its
  `kanban_block` refusal and its credential guards; never reviewed, never installable on the
  official runtime) with its manifest entry. Runtime patches 0001–0003 are unchanged.
- Every prompt reference: code card step 3, scanner-recovery step 7, `SKILL.md`,
  `hermes/SOUL.md`, the coder `SOUL.md` and `completion capabilities`.

Database tests run only against an isolated, disposable test database from the
repository's own test setup. Never production or shared data or credentials, and never a
database URL or credential file on a terminal command line. The exact command, exit code
and counts are recorded with `completion evidence`. A card that needs a database and has no
isolated one stops with `capability:` after `completion block-check`.
When the repository's test setup uses its Docker Compose development services, `SKILL.md`
(not the code card; step 3 has no Compose text) gives these rules for every card: the
project, files, services and test commands the repository defines, never production; a
separate test database, never the main development database; never reading or printing
`.env` files, plain `compose config`, a container's environment or an unformatted
`docker inspect`; never `compose down`, `stop`, `rm`, `--force-recreate`, `-V`,
`--remove-orphans`, `volume rm`, `prune`, `dropdb`, `DROP` or a migration reset or down. A
test that would need one of these blocks with `human-approval:`. These are agent
instructions, not OS isolation. History: the removed mode's Compose rules (`COMPOSE_RULES`
in `workflow.py`) were mode-specific, written only on `Dev-test-mode: compose` code cards,
and longer; they were removed with the mode. Only the shorter rules above remain. The
generic scanner rule is unchanged: if a rejection names an approved equivalent, make that
call once; otherwise block with the exact command, the finding and the missing capability.

## Old settings are refused

The settings below no longer select anything. **Commit aaaac00 said they were "ignored".
That is wrong now.** If any of them is present, every `workflow.py` command (intake, board
commands, completion commands, `sync`) exits 3 with `capability: obsolete setting(s) of the
removed Dev-test-mode ...`, naming each setting and where it was found. The check runs
before any board read or write. Argument errors still exit 2 first. The one exception is
`release`: it only gives this run's lease back, so refusing it would strand the lease. It
runs and prints the same setting list as a warning on stderr.

| Setting | Where it is detected |
|---------|----------------------|
| `agent_ops_kit.dev_test` (any value, null included; any YAML spelling) | `$HERMES_HOME/config.yaml`; when `$HERMES_HOME` is a profile home (`<root>/profiles/<name>`), also `<root>/config.yaml` |
| `AOK_REQUIRE_DEV_TEST_RUN`, `AOK_TEST_BACKEND` | the process environment, any letter case, any value (an empty value counts) |

The config file is read with a real YAML loader: PyYAML `SafeLoader` (YAML 1.1, as Hermes
reads config), with or without a UTF-8 BOM. Every legitimate spelling of the key therefore
counts: block or flow style, plain or quoted, an explicit `? dev_test` key, a flow mapping
on the next line, an anchored (`&a`), aliased, tagged (`!!map`, `!!str`) or `<<:` merged
mapping. Only a `dev_test` key directly in the top-level `agent_ops_kit` mapping is the
setting. These are not: other `agent_ops_kit` keys, a `dev_test` key nested deeper or under
another section (`terminal.backend` and the like), `dev_test` inside a string, a list item
or a scalar value, and comments. An empty file or a file whose top level is not a mapping
holds no setting.

**A config that cannot be checked is refused too, never treated as absent.** The setting
cannot be ruled out, so the same exit 3 applies (and `release` again only warns) when a
`config.yaml` that exists:

- cannot be read (permissions, a directory) or is not UTF-8;
- is not valid YAML, holds more than one document, or uses a tag the safe loader refuses;
- has a **duplicate mapping key** at any level (`agent_ops_kit:` twice, say). Hermes' own
  config loader rejects duplicate keys, so the workflow does not pick a "winning" copy
  either. A `<<:` merged key overridden by an explicit key is not a duplicate;
- exists while PyYAML is not importable by the `python3` running `workflow.py`. PyYAML is a
  dependency only when a config file exists (it is imported lazily); install
  `python3-yaml` (Debian/Ubuntu) or run under the Hermes venv, which ships it.

The refusal names the file, the error kind and its line, never the file's contents or the
loader's message (it quotes the file, which may hold secrets). A missing `config.yaml` is
simply absent.

To clear a refusal, delete the setting:

```bash
# config: remove the whole dev_test block under agent_ops_kit (and agent_ops_kit itself if it is now empty)
$EDITOR ~/.hermes/config.yaml            # and ~/.hermes/profiles/<name>/config.yaml if named
# environment: remove the names wherever they are set, then restart what reads them
grep -n -i -E 'AOK_(REQUIRE_DEV_TEST_RUN|TEST_BACKEND)' ~/.hermes/.env ~/.hermes/profiles/*/.env
```

## Cards created before the removal

The workflow gives cards created before the removal no special handling. A leftover
`Dev-test-mode:` header line is an unknown header field. A request whose bodies were
rendered with the old step 3 or step 7 text gets the ordinary body mismatch (exit 4) when
its intake reruns. Re-file it with intake under a new `--key`. Nothing rewrites existing
card bodies.

## Installed copies

Source removal does not change an installed copy. The narrow skill rollout
(`make hermes-dev-workflow-apply`) copies files but never deletes any, so an installed
`~/.hermes/skills/agent-ops-kit/kanban-workflow/scripts/dev_test_mode.py` remains after
an update. Nothing imports it any more. Delete it once the new skill is installed. A host
that installed the runner has `/usr/local/libexec/hermes-devtest-runner` and
`/usr/local/etc/hermes-devtest/` (installer defaults). Remove those by hand with sudo; the kit no longer ships an
uninstaller.
