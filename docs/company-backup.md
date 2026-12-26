# Back up the companies

Once a day the private notes of every [company](company.md) and the Paperclip board go to one private
GitHub repository. It is off until you add the settings.

## Set up

Clone a private repository with a `main` branch. Then add `backup` to
`~/.config/agent-ops-kit/work-push.json`, next to the [repositories](work-push.md):

```json
{"backup": {"checkout": "~/.local/share/agent-ops-kit/company-backup",
            "board_dumps": "/path/to/folder/with/sql.gz/files"}}
```

```bash
make company-backup            # show what would change
make company-backup APPLY=1    # save it now
make company-backup-install    # save it every day at 04:30
```

## What is saved

- `notes/<name>/`: every `folder` in the list of repositories, also with `"notes": false`, without logs,
  `.env` files and keys. A note you delete disappears from the next backup and stays in the history.
- `paperclip/paperclip.sql`: the newest `pg_dump` file, unpacked. Tables with keys, sign-ins and secrets
  are there without their rows, so create the agents' keys again after a restore.

`README.md`, your other files and other branches are left alone.

## When it stops

Nothing is committed or pushed, and the output says why, if:

- the repository is public,
- the scan finds a possible secret; the output names the rule and the file, never the value,
- the dump is not in the plain `COPY` format, or a table with API keys still has rows,
- GitHub or the checkout has other commits, or somebody edited the copies in the checkout.

Results are in `~/.config/agent-ops-kit/company-backup.log`.
