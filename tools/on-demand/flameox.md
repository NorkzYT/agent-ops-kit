---
name: kit-flameox
description: Analyze an explicitly selected local performance trace or benchmark artifact for a performance investigation. Skip ordinary tests and general requests to improve something.
---
Use only for an authorized local artifact. Avoid traces
containing secrets or personal data. Never run the recorded program, attach to
processes, install profilers or register servers. If the input is missing,
identify the measurement needed. Do not search the workspace for traces.

```bash
fx="$HOME/.hermes/skills/kit-flameox/cli"
"$fx" analyze preview_artifact /absolute/path/to/benchmark.json
```

Inspect the reported failure and coverage before drawing conclusions. For a
comparison, repeat with the second file. Check workload, units, hardware,
sample counts and versions. Report the measured difference, uncertainty and
a reproducible next check. Keep raw traces local.
