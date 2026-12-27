# Keep the disk from filling up

A nightly cleanup trims Docker without asking. A daily check only measures, and sends a message only when
something needs your decision.

## Set up

```bash
make disk-clean           # show what the cleanup would delete
make disk-clean APPLY=1   # delete it now
make disk-check           # show the numbers now
make disk-care-install    # clean every night at 03:30, check every morning at 08:30
```

The check leaves its message for one of your Orca bots. Set that up once with
[owner-messages.md](owner-messages.md). No output means no message. If the installer finds the old Hermes job that
sent it to Discord, it prints the command that removes it.

## What the cleanup deletes

- **Build cache:** everything but the newest 15 GB. While `docker build`, Buildx or Compose builds an image,
  it waits up to 30 minutes, then leaves the cache alone for this night. It does not see a build that a program
  sends straight to the Docker socket.
- **Volumes:** only those without a name of their own, that no container uses, and that every cleanup of at
  least 24 hours found unused. In practice a leftover goes on the second or third night.

Named volumes, images, containers and networks are never deleted. Results are in
`~/.config/agent-ops-kit/disk-care.log`.

## When the check speaks

- The disk is more than 85% full.
- A Docker category or a folder grew by more than 10 GB since the last measurement, about a day before.
- The last cleanup failed, or it or its build cache part did not succeed for 3 days.
- The check itself failed or took longer than an hour.

There is at most one message a day. The same news comes again after 7 days, or sooner when there is other news
or the disk is 3 points fuller than in the last message.

The message lists up to 8 of the largest items with one suggestion each. Folders in `caches` can be deleted,
other folders go to the archive after 90 days without a change, the rest stays. A Git checkout also shows
changed files and commits that are on no remote.

## Choose what is measured

Without a settings file the check measures Docker, `~/.cache` and `/opt/repos`. To change that, write
`~/.config/agent-ops-kit/disk-care.json`. Every key is optional:

```json
{"disk": "/",
 "caches": ["~/.cache", "~/.npm"],
 "folders": ["/opt/repos", "~/projects"],
 "archive": "/mnt/archive",
 "leave": {"~/.cache/go-build": "used by every Go build",
           "Docker images": "kept for quick rollbacks"},
 "disk_percent": 85, "growth_gb": 10, "archive_days": 90, "minutes": 20}
```

The check measures the direct children of each folder, so do not list a folder and its parent. It never enters
network shares or other mounted disks. It stops after `minutes`, and a folder it could not measure is named as
not measured.
