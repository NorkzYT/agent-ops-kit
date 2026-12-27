# Agent tools we reviewed

Reviewed on 26 December 2026: 21 links (graphify has two). Of each project the kit uses at most one small part, named
below, and **the rest was not taken**. No tool was installed for it and no code or text was copied: the kit's own code is
inspired by the idea. Two projects were in use before this review: Paperclip is the task board, and the kit installs it.
Three older skills of the kit were adapted from superpowers.

An [independent test](https://blog.kiruban.fr/en/posts/spec-driven-development-tools-benchmark) built the same
application from a precise description, three runs per tool. No framework did better than a plain agent, and they cost
1.57 (spec-kit) to 11.57 (gsd-core) times as much. The cost factors below come from that test.

## In the kit

"In the kit" means built and tested with made-up data. Whether the reviewer or the workers do better with it has only
been measured where the table says so. The reviewer's hints point to a place. They never block a change.

| Project, and what it inspired | Where it lives | What we left out, and why |
|---|---|---|
| [paperclip](https://github.com/paperclipai/paperclip): used as the task board, with its usage data and announcement feed turned off (#51) | `scripts/paperclip-install.sh` | Letting it start agents. Its budget limits do not count work that runs on a subscription. |
| [ai-agents topic page](https://github.com/topics/ai-agents), there ArtJack/verdict: repeat a failed CI run once before a worker repairs it (#52). Off until a project sets `rerun` | `scripts/fleet_ci.py` | The other projects read there. The proof is thin. |
| [humanlayer](https://github.com/humanlayer/humanlayer): tell each worker up front which files it may change and which limits apply (#57) | `scope` in `scripts/fleet_handoff.py` | The app. Its Claude plugin sends prompts and replies to its makers' cloud. |
| [superpowers](https://github.com/obra/superpowers): test a new rule against the old version with real workers in their real sandbox (#56) | `scripts/kit_eval.py`, `evals/` | Its Hermes plugin. It clashes with three skills we already adapted from it. 2.57 times the cost. |
| [oh-my-claudecode](https://github.com/Yeachan-Heo/oh-my-claudecode): the repair task for a failed CI run names the step and up to five failing tests | `scripts/fleet_ci.py` | Its 47 hook commands. The result file behind "saves 30-50%" holds only zeros and the word "Placeholder". |
| [mattpocock/skills](https://github.com/mattpocock/skills): the reviewer gets the project's own written rules, as they were before the change | `rules` in `scripts/fleet_hints.py`, `scripts/fleet_review.py` | The full set. It says itself: "There is no automated eval". 3.16 times the cost. |
| [addyosmani/agent-skills](https://github.com/addyosmani/agent-skills): point the reviewer to tests a change deletes, skips or takes an assertion from | `weaker_tests` in `scripts/fleet_hints.py` | The plugin and its personas. 2.85 times the cost. |
| [claude-code-best-practice](https://github.com/shanraisshan/claude-code-best-practice): read from the worker's session whether a test ran after its last edit. Only with `"runner": "hermes"` | `tested` in `scripts/fleet_hints.py`, `scripts/fleet_supervisor.py` | The rest. We follow most of it. 74 of its 84 tips name a source, and none is an experiment. |
| [BMAD-METHOD](https://github.com/bmad-code-org/BMAD-METHOD): one rule for workers, stop and say what is missing instead of guessing. **Not yet measured** | `worker` in `scripts/fleet_supervisor.py` | The method. 3.99 times the cost for the same result. |
| [compound-engineering](https://github.com/EveryInc/compound-engineering-plugin): a repeated mistake gets an automatic check first and a written rule second. The report says so, and a person decides | `scripts/kit_incidents.py`, [the process](self-improvement.md#the-owners-rule) | Its many reviewer roles and rule packs. |
| [taste-skill](https://github.com/Leonxlnx/taste-skill): open pages 320 and 390 pixels wide and name the element that is too wide. You start it | `tools/ui-audit-pilot/scripts/run-layout.mjs` | Its style rules and random design choices. |
| [Front-End-Checklist](https://github.com/thedaviddias/Front-End-Checklist): the same page check finds dead internal links and fails on every fault it finds | `tools/ui-audit-pilot/scripts/run-layout.mjs` | The plugin, because it sends code out. 102 of the 386 rules need a person or an AI to judge. |
| [OpenSpec](https://github.com/Fission-AI/OpenSpec): `make fleet-add` names what is unclear in the form of a task text | `unclear` in `scripts/fleet_hints.py` | The framework. 1.63 times the cost, and it sends usage data unless you turn that off. |
| [ECC](https://github.com/affaan-m/ECC): point the reviewer to invisible and direction-changing characters in a change | `invisible` in `scripts/fleet_hints.py` | The collection. Its own test shows no gain: "every arm scored 1.000 on every task". 4.45 times the cost. |
| [graphify, and graphify.com](https://github.com/Graphify-Labs/graphify): check the code that depends on the changed files. **An example only**, because this belongs in each project's own check | [Check what depends on a change](orca-fleet.md#check-what-depends-on-a-change) | The tool. It has no proof that agents finish more tasks or cost less, and its hook downloads a package from the internet. |

## Waits for a test

These are sentences for workers. They are **not in the kit**. Each needs a measured comparison with real workers first.

| Project | The sentence it inspired | What we left out, and why |
|---|---|---|
| [ponytail](https://github.com/DietrichGebert/ponytail) | Test empty and wrong input. | The plugin. Its authors measured 53% fewer lines and 26% lower cost. An independent test found 13 to 16% higher cost, and it handled bad input in 99 of 120 runs instead of 116. |
| [gsd-core](https://github.com/open-gsd/gsd-core) | A new test must fail without the change. | The framework. 11.57 times the cost for the same result. |
| [spec-kit](https://github.com/github/spec-kit) | End the report with "Not run: ..., because ...". | The chain of documents. 1.57 times the cost for the same result. |

## Not taken

| Project | Why |
|---|---|
| [archify](https://github.com/tt-a1i/archify) | Nobody has measured that it helps people understand a change faster. Its one good habit is to say so when a list of affected places may be incomplete. |
| [OmniRoute](https://github.com/cheaper-inference/OmniRoute) | 67 of its free providers train on your prompts. By its own count, about 135 million of the advertised 11.8 billion free tokens a month are real. |
