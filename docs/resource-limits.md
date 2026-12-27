# Keep the desktop usable while agents work

Agents build and test on the same computer that serves your desktop. These limits let the desktop go first, and
a small watch tells you when the computer stays overloaded.

## What helps against what

- **Disk:** by default Linux collects file changes worth up to 20% of the memory before it makes the writing
  program wait. On a slow disk a single large write then blocks every other program for up to a minute, also one
  that saves only a few bytes. The root script lowers this to 128 MB and starts writing at 32 MB.
  In a virtual machine this may not be enough: the host can hold a pile of its own, and every save then waits for
  that. If saves stay slow while `Dirty` in `/proc/meminfo` is small, look at the disk and cache settings of the host.
- **CPU:** agent commands run in their own group, `agents.slice`, with a lower weight than your other programs.
  The weight counts only when CPUs are short, so agents can still use every idle CPU.
- **Test machines:** `agents-sandbox.slice` holds all of them together to 12 CPUs.
- **Embedding model:** `OLLAMA_CPU_SHARES` lets it yield to other containers.

An `io.max` limit for agents is not the main fix: on ext4 a slowed writer can hold the journal that all others
wait for.

## Install

```bash
make resource-limits-install                       # CPU groups and the watch, no root
sudo bash scripts/resource-limits-root.sh apply    # disk writes, and CPU weight for remote access and Docker
make up                                            # restarts the embedding model with its new share
```

The first two restart no service. Commands that already run stay where they are, only new ones move.

Set these before the first command to change a default:

| Variable | Default | Meaning |
|----------|---------|---------|
| `AGENTS_CPU_WEIGHT` | 30 | all agent commands together, against 100 for your other programs |
| `SANDBOX_CPUS` | 12 | CPUs for all test machines together, at least 4 |
| `SANDBOX_CPU_WEIGHT` | 20 | all test machines, against 100 for each agent command |
| `DESKTOP_CPU_WEIGHT` | 500 | desktop server and gateway, against 100 for each other service |
| `RESOURCE_WATCH_TRACE` | none | trace file of the desktop server, to note when it stood still |

Only Hermes commands move by themselves. Start a test machine in its group like this:

```bash
systemd-run --user --scope --slice=agents-sandbox.slice <command>
```

Started inside a Hermes command, it leaves that command's group. If it detaches itself, stopping the command no
longer reaches it, so stop it yourself. Containers belong to Docker and are not covered.

## The watch

Every minute it adds one line to `~/.config/agent-ops-kit/resource-watch.log`, which never grows beyond 2 MB with
its older half. It judges how long the desktop, the gateway and your other apps wait, without the agents.

- **Message:** when the level (calm, warning, critical) changes, through [owner-messages.md](owner-messages.md).
  It rises after 3 minutes in a row and falls after 5, so a short peak is no news.
- **Action:** while CPU waiting is critical, it halves the limit of the test machines each minute, down to 4 CPUs,
  and restores it when CPUs are calm. It never stops anything.

| Waiting, percent of the last minute | Warning | Critical |
|-------------------------------------|---------|----------|
| CPU | 40 | 70 |
| Disk | 40 | 70 |
| Memory | 10 | 30 |

## Check

```bash
make resource-watch                                   # the numbers now
systemd-cgls --user-unit agents.slice                 # what runs in the group
bash scripts/resource-limits-root.sh status           # the values in use
```

## Remove

```bash
make resource-limits-install REMOVE=1
sudo bash scripts/resource-limits-root.sh remove      # also restores the earlier disk values
```
