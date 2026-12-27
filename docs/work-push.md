# Push finished local work

Every hour, finished work that exists only on this computer goes to GitHub. Each branch is
pushed under its own name. Your checkouts are not changed and nothing is overwritten.

## What counts as finished

- Commits on a local branch.
- Uncommitted files in a separate checkout nobody touched for a day.
- A worker's change that has waited an hour for review or approval.

Uncommitted files in your main checkout are yours to commit. The output lists them.

## Set up

Install [gitleaks](https://github.com/gitleaks/gitleaks) and sign in with `gh auth login`.
List the repositories in `~/.config/agent-ops-kit/work-push.json`:

```json
{"gitleaks": "gitleaks",
 "repositories": [
  {"repo": "/path/to/project", "folder": "~/.config/agent-ops-kit/fleet/project"},
  {"repo": "/path/to/second-project"}]}
```

`folder` is optional. It keeps the private notes of a project on the branch `company/notes`,
without its logs. Everyone who can read the repository can read them. Add `"notes": false`
to keep them here and still push the workers' branches. To save them in one private repository
of their own, see [company-backup.md](company-backup.md).

```bash
make work-push            # show what would be pushed
make work-push APPLY=1    # push it now
make work-push-install    # push every hour
```

## What is not pushed

- `main`, `develop`, `staging`, `release/*` and `integration/*`, and branches with an open pull request.
- Branches that are already merged, also when they were squashed.
- Branches where GitHub has other commits. The output names them.
- Anything in a public repository.
- `.env` files, keys, files over 20 MB and everything Git ignores.
- Uncommitted work inside a submodule. The output does not name it.
- A branch or file with a possible secret. After checking it, add the gitleaks fingerprint to
  a file and set `"reviewed": "/path/to/that/file"`.

Results are in `~/.config/agent-ops-kit/work-push.log`.
