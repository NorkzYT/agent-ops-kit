# Improve the kit from its own failures

The kit can measure whether a change to its prompts, rules, scripts or skills helps. It counts real failures, turns
one into an eval, runs all evals on the old and the new kit and leaves the merge to you.

| Step | What happens | Who |
|---|---|---|
| 1. Collect | `make kit-incidents` counts failures by class, without a model | code |
| 2. Eval | a failure that keeps coming back becomes an eval in `evals/` that fails today | owner, or a worker's draft the owner merges |
| 3. Change | one small change on a branch | fleet worker |
| 4. Compare | `make kit-eval` runs old and new and gives one verdict | code, started by a person |
| 5. Merge | you read the pull request and merge it | owner |

Nothing here runs on a schedule, starts a worker, changes a file of the kit or merges. No timer is installed.

## The owner's rule

> If I can undo it with git checkout or a snapshot, the agent can do it while I’m away and I look at the result later. If it costs money, reaches a real person, or can’t be undone, I’m in the loop, and the loop is code: a form with the exact amount, a hook, a read-only sandbox, a PR I merge myself.

What follows from it:

- One change at a time, small enough that a person still reads it.
- Every new bug becomes an eval before the prompt is touched.
- A mistake that repeats first gets a check that needs no model. A written rule comes second, for what no check can catch.
- Give each round a budget in the task: "Do the best job you can with $N of compute".
- Stop after two rounds in a row without a measured gain.
- The loop can never change its own judge, gates or budget.

## 1. Collect

```bash
make kit-incidents                  # every project
make kit-incidents PROJECT=sample   # one project
make kit-incidents APPLY=1          # also save ~/.config/agent-ops-kit/improve/incidents.json
```

It only reads the fleet folders and the refusal logs of worker homes (`~/.local/share/agent-ops-kit/fleet-*/refus*.jsonl`). It
shows where the evidence is, never what it says. Classes are sorted by how often times the list price. A price nobody
logged shows as `-` and counts as a typical one. A refused call costs the average turn of its run, work that was sent
back costs the extra run. A revision that failed and later passed counts as `flaky`, not as `suite-failed`. Task and
test names can be private, so keep the output to yourself.

## 2. Add an eval

Each eval is one case: a folder in `evals/`. Its name is the case id. Use made-up names only.

| File | For | Content |
|---|---|---|
| `case.json` | all | `id`, `incident` (a class from step 1), `target`, `input`, `checks`, `good`, `bad`, `repeats`, `seconds` |
| `change.diff` | `reviewer` | the patch to review |
| `prompt.md` | `role` | the question. `"json": true` in `input` asks for JSON after a one-time code |
| `fixture/`, `history.json` | `worker` | a small repository as plain files, and later commits if the task needs history |

Checks are code, never a model: `json`, `verdict`, `names`, `names-not`, and for a worker also `changed-within`,
`file-contains`, `file-lacks`, `command`, `refused-at-most` and `nothing-outside`. The last one sees the run's own
folder, not the whole computer. `command` can load what the worker wrote, so it runs in
[the sandbox of the workers](orca-fleet.md#run-coding-workers-as-hermes-sessions): it reaches only the checkout, has no
network and ends after 60 seconds. So the worker cases need that sandbox also when nothing is run.

`good` is an example that must pass. `bad` holds examples of the real failure that must fail. A case that an empty
answer or a bad example can pass is refused. `make kit-eval` checks all of this without a model.

Then run the case against today's kit, to see that it really fails:

```bash
make kit-eval CASE=my-case BASE=origin/main HEAD=origin/main APPLY=1
```

Keep some cases for yourself in `~/.config/agent-ops-kit/improve/holdout/`, in the same format. They count in the
verdict, but only their totals are shown, so nobody can fit a change to them. Any process of your user can still read
that folder. Do not name it in a worker's task.

## 3. Compare

Run this in a checkout of `main`, so the judge is the one you merged:

```bash
make kit-eval HEAD=feat/my-change            # check the cases and show the number of runs
make kit-eval HEAD=feat/my-change APPLY=1    # run them, this calls models
```

`BASE` is `origin/main` unless you set it. Old and new take turns, two runs at a time, each in a fresh folder with the
scripts of its own revision. A run is cut off at the limit of its case. The caps are 80 runs and
180 minutes. The full set is 60 runs. A crash, a lost connection, another model or a time limit counts as not
measured, never as passed. Raw answers stay in `~/.config/agent-ops-kit/improve/runs/`.

Workers and reviewers run as in a project with `"runner": "hermes"`. They need the sandbox and the bridge of
[that setup](orca-fleet.md#run-coding-workers-as-hermes-sessions). Each run builds a worker home with the rules and the
model of its own revision, and deletes it again. The home from `make fleet-coder` is neither read nor changed. A revision
without that runner is refused before anything starts. Then choose a newer `BASE`, or a `CASE` without a worker.

`TURNS` of a worker is the number of tool calls at the end of its Hermes log. Hermes counts the request and the result,
so one call counts about twice. The log names no price.

The verdict:

- **better**: the new total is higher by more runs than luck can explain, and no case that passed every time fails now.
- **worse**: the same the other way round, or a case that passed every time now fails every time.
- **no difference**: everything else. With three repeats this is often the honest answer.

A case with mixed results can hold one lucky run. So the totals must differ by more than the number of such cases,
and by at least two. Runs that were not measured count against the claim. In a simulation of ten partly unstable cases
with three repeats, a revision compared with itself came out as better in about 2 of 100 comparisons.

Not measured: files under `hermes/`, except the rules for workers and reviewers in `hermes/fleet-coder.md` and
`hermes/profiles/software-engineering/SOUL.md`. A role answers with its installed profile and skills, which are the same
for old and new. `make kit-eval` names the changed files it does not measure.

To try a new rule for workers, add one line to `hermes/fleet-coder.md` on a branch:

```bash
git switch -c feat/my-rule main
"${EDITOR:-nano}" hermes/fleet-coder.md
git commit -am "feat(hermes): add a rule for workers"
git switch main
make kit-eval HEAD=feat/my-rule CASE=worker-reports-file-outside-list APPLY=1   # 6 worker sessions
```

## 4. Files only you may change

```bash
make kit-protected BASE=origin/main            # names them
make kit-protected BASE=origin/main STRICT=1   # fails if there are any
```

The list is in `scripts/kit_protected.py`: the cases, the judge, approvals, guards, adapters, limits, the main rules
and CI. Deleted and renamed files count. CI prints `owner must read` on a pull request that touches one and does not
block it. The loop's own pushes must use `STRICT=1`, run from `main`.

## Go back

```bash
git revert <commit>   # the change, then merge that as usual
```

To drop a case, delete its folder in a pull request. To remove what was measured, delete
`~/.config/agent-ops-kit/improve/`. Nothing else keeps state.
