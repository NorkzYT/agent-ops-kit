# Refreshing profile knowledge after adding books

Use this after you drop new books into the library (`/mnt/books` by default).
One command stages and syncs every book-backed profile and tells you what
changed. It never moves, edits or deletes a book, never deletes staged
knowledge, and never decides which profile a new book belongs to. For
model-proposed profiles, use `make knowledge-classify`
([knowledge-classify.md](knowledge-classify.md)): it is dry-run by default and
assigns only with `APPLY=1` or your explicit approval.

## Fast path

From the repo root:

```bash
make knowledge-inventory                  # read-only: new, already imported, missing sources
make knowledge-classify                   # optional: AI proposals per book (dry-run)
# add each new book to the right profile's book list (lines are printed for you),
# or: make knowledge-classify APPLY=1 APPROVED_ONLY=1 APPROVE='<profile>=<library path>'
make knowledge-refresh                    # stage + sync every profile with a book list
make knowledge-refresh NAME=strategy      # or only one profile
```

Then, for each profile the report marks `updated`, open its chat and learn:

```
hermes -p strategy chat
/learn ~/.hermes/profiles/strategy/knowledge
```

`/learn` is a model turn and sends the book text to that profile's model, thus
the refresh prints the command and leaves it to you. Re-running `/learn` merges
new material into the profile's existing knowledge skill.

For many books, run it headless instead: `make knowledge-learn NAME=strategy`
learns one file per bounded Hermes run into `strategy-knowledge`, skips files
already learned, and resumes after a timeout. See
[knowledge-learn.md](knowledge-learn.md).

Books assigned through a reviewed plan (`make knowledge-apply`, see
[knowledge-apply.md](knowledge-apply.md)) are stored once under
`data/knowledge-canonical` and referenced from `knowledge/refs/`; the refresh
counts them as "canonical (referenced, not copied)" and never copies them
again.

## Update an existing book in both installations

Check one assigned profile against the source library. This preview
hashes canonical sources without calling a model. Review the list first.

```bash
make knowledge-update NAME=business
```

With `APPLY=1`, the kit converts changed editions, repairs moved references,
updates tracked assignment hashes and runs the regular staging and sync step.
It keeps existing reference filenames so the learner can recognize a revision.
Removed or renamed converted files require review. Review the assignment diff
before committing it. No original books are edited.

```bash
make knowledge-update NAME=business APPLY=1
make knowledge-learn NAME=business DRY_RUN=1
```

Learning can send book content to the regular profile's configured provider.
Only run it for material approved for that provider. Verify the updated
references before copying them to private Hermes.

```bash
make knowledge-learn NAME=business
make knowledge-learn-status NAME=business
make orca-local-specialist-sync
```

The last command previews all eligible profiles. After reviewing the scope,
apply the [private snapshot](orca-local.md) and check the result.

```bash
make orca-local-specialist-sync APPLY=1 WAIT=1
make orca-local-specialists
```

For trusted sources, after approving regular provider access and a private
sync of all eligible profiles, combine those steps. The command waits for
private idle time and skips publication if the named profile is incomplete.

```bash
make knowledge-update NAME=business APPLY=1 BOTH=1
```

## What the refresh does

For each profile with `hermes/profiles/<name>/knowledge-sources.txt`:

1. `scripts/knowledge-stage.sh` builds `data/knowledge/<name>` from the book
   list. Text is copied; EPUB/PDF is converted. Unchanged books are skipped.
2. `scripts/knowledge-sync.sh` copies that corpus into
   `~/.hermes/profiles/<name>/knowledge` (additive, no pruning) when the
   profile is installed. Profiles that are not installed are staged only; the
   report gives the `make hermes-profile NAME=<name>` command.
3. File hashes before and after decide the status.

## Reading the report

```
PROFILE                      STATUS         NOTES
strategy                     updated        2 file(s) new/changed in the profile
philosophy                   current
survival                     not-installed  0 staged file(s) new/changed; install with: make hermes-profile NAME=survival
```

| Status | Meaning | Action |
|--------|---------|--------|
| `updated` | New or changed files reached the profile | Run `/learn` in that profile |
| `current` | Nothing changed | None |
| `not-installed` | Staged under `data/knowledge/`, no Hermes profile yet | `make hermes-profile NAME=<name>` |
| `error` | Bad book list or sync failure; the note names the cause | Fix the line, rerun |

On a terminal the STATUS cell is coloured: `updated`/`current` green,
`not-installed` yellow, `error` red. When some books were missing or not
converted (exit 3), that profile's `updated`/`current` is yellow, not green.

Library books that no book list includes are sorted **by content**, not by
file name (`scripts/knowledge_match.py`): each book's text (EPUB/PDF converted
in a temp folder that is deleted afterwards, OCR off) is reduced to a bounded,
normalized word stream (converter front matter, Markdown markup, case,
punctuation and whitespace dropped) and compared with every staged file under
`data/knowledge/<profile>`. A match needs an identical stream (`exact`) or a
7-word-shingle resemblance of at least 0.85 (`strong`). Another volume of a
series, a revised edition or a file with the same name is not a match. The
check reads every staged file and converts each unlisted EPUB/PDF, so it takes
a few seconds per book; `KNOWLEDGE_MATCH=0` skips it.

**Missing manifest sources** lists book-list lines with no matching path
under the library (fix the spelling or remove the line), and **Staged without
a manifest source** lists files in `data/knowledge/<profile>` that no line of
that profile's book list stages from the library (legacy or hand-converted
copies). `make knowledge-reconcile` proposes a library source for those (see
[knowledge-classify.md](knowledge-classify.md#reconcile-legacy-staged-knowledge)).

**Already imported, source not linked** lists library books no book list
includes whose text is already staged in a profile under another path, for
example an EPUB in `edu/` whose text came in earlier from `books-in-text/`. Each
line names every owner profile, the staged file, the evidence and the book-list
line it came through. Several owners are all listed and flagged for
reconciliation review; none is chosen. These books need no classification and
are never re-ingested. To stop listing one, add its line to
`hermes/knowledge-ignore.txt`.

**Uncategorized** lists library books that no book list includes and no
profile has staged, at the smallest unlisted path (a new file inside a listed
folder is not reported, since the folder already covers it). Each comes with
the exact line to append:

```
  - edu/The Code Breaker - Jennifer Doudna, Gene Editing, and the Future of the Human Race
      printf '%s\n' 'edu/The Code Breaker - Jennifer Doudna, Gene Editing, and the Future of the Human Race' >> hermes/profiles/<profile>/knowledge-sources.txt
```

Replace `<profile>` with the profile you choose. The inventory does not
guess; `make knowledge-classify` can propose one (see
[knowledge-classify.md](knowledge-classify.md)).
To keep a book out of every profile on purpose, add its line to
`hermes/knowledge-ignore.txt` instead.

Logs for each profile's stage and sync run go to a temp folder; the report
prints its path.

## Retired collection: books-in-text

No book list uses `books-in-text/` any more; it can be deleted from the
library by hand. Each of its 9 text files matched, with `strong` evidence
(resemblance 0.94-0.998), the EPUB in the `edu/` folder of the same title, and
every book-list line was replaced by those folders:

| Old line | New lines | Profiles |
|----------|-----------|----------|
| `books-in-text/poor-charlies-almanack-the-wit-and-wisdom-of-charles` | `edu/Poor Charlie's Almanack The Wit and Wisdom of Charles T. Munger, Expanded Third Edition` | strategy, business |
| `books-in-text/the-great-mental-models` | the four `edu/The Great Mental Models, Volume 1-4 ...` folders | strategy, philosophy |
| `books-in-text/alex-hormozi` | `edu/$100M Leads - ...`, `edu/$100M Money Models_ ...`, `edu/$100M Offers - ...`, `edu/100M Offers Made Easy - ...` | offers-sales |
| `books-in-text/alex-hormozi/$100M Leads_ ....txt` | `edu/$100M Leads - How to Get Strangers To Want To Buy Your Stuff` | marketing |
| `books-in-text/the-great-mental-models/The Great Mental Models, Volume 3_ ....txt` | `edu/The Great Mental Models, Volume 3 Systems and Mathematics-` | software-engineering |

`scripts/tests/test_knowledge_manifests.py` fails if a book list uses the
collection again. Staged data is never pruned, so the earlier `.txt` copies
under `data/knowledge/<profile>/{alex-hormozi,poor-charlies-...,the-great-mental-models}`
stay in place and the inventory lists them under **Staged without a manifest
source**. The next `make knowledge-refresh` for those profiles converts the
`edu/` EPUBs into new Markdown files, so after it succeeds remove the old
`.txt` folders by hand (and from the installed profile's `knowledge/`) before
`/learn`, or the profile indexes each book twice.

## Exit codes

| Code | Meaning |
|------|---------|
| `0` | Every selected profile staged cleanly (uncategorized books do not fail the run) |
| `3` | A listed book is missing or could not be converted (see the log), and nothing failed hard |
| `1` | Usage or safety error (bad profile name, unsafe book-list path, library overlap), or any profile's `knowledge-stage.sh`/`knowledge-sync.sh` failed (status `error`) |

When one profile is partial (3) and another fails hard (1), the run exits `1`
regardless of profile order.

## Settings

| Variable | Default | Purpose |
|----------|---------|---------|
| `BOOKS_ROOT` | `/mnt/books` | Book library, read-only |
| `KNOWLEDGE_ROOT` | `data/knowledge` | Staged corpora, never pruned |
| `HERMES_HOME` | `.env` value, else `~/.hermes` | Where installed profiles live |
| `KNOWLEDGE_IGNORE` | `hermes/knowledge-ignore.txt` | Library paths left out on purpose |
| `KNOWLEDGE_CONVERT` | `1` | `0` copies text books only (and skips the EPUB/PDF content check) |
| `KNOWLEDGE_MATCH` | `1` | `0` skips the content check: every unlisted book is uncategorized |

Stale files from books you removed from a book list stay in
`data/knowledge/<name>` and the profile. Delete them by hand, or sync with
`KNOWLEDGE_SYNC_MODE=mirror make hermes-profile NAME=<name>`.

## Discord prompt template

Paste this to Hermes in Discord after adding books. Fill in the brackets. To
have the model propose the mapping first, use the template in
[knowledge-classify.md](knowledge-classify.md#discord-prompt-template).

```
I added books under /mnt/books. Refresh profile knowledge in the agent-ops-kit repo:
1. Run `make knowledge-inventory` and post the Missing manifest sources, Staged without a manifest source,
   Already imported and Uncategorized sections as they are. Already-imported books need no mapping.
2. Do not add books to any knowledge-sources.txt yourself. Wait for my mapping.
3. Mapping: [edu/<book folder> -> <profile>, ...]. Append exactly these lines with the printed printf commands and show `git diff hermes/profiles`.
4. Run `make knowledge-refresh` [NAME=<profile>] and post the report table and exit code.
5. Do not run /learn and do not touch /mnt/books. List the /learn command for every `updated` profile.
```

Then run `/learn` in each listed profile yourself.
