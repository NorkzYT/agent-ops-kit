# Get told when something needs you

Every five minutes a small script checks this computer, without a model. Only when it has something to say does
one of your Orca bots start, and it repeats the message word for word. A quiet look costs nothing.

## Set up

```bash
make kit-watch-install BOT="Kit Manager"           # show what would be created
make kit-watch-install BOT="Kit Manager" APPLY=1   # create the automation Kit watch, or change it
make kit-watch                                     # last look, what is wrong now, the last ten messages
```

Take any of your bots. Each run that has news is a new conversation with it.

## What it watches

| What | You hear of it when |
|---|---|
| Projects of the [company](company.md) | one has used up its answers for the day and notes wait |
| Docker | it restarted, or it is not running |
| Containers of the Compose projects you name | some are stopped or unhealthy, or there are none |
| Sites you name | one gives a wrong answer or none |
| Merge service of a project | its last attempt failed, and that has lasted for an hour |
| Timers of the kit | one is enabled, but not active |
| Disk | the [daily check](disk-care.md) found something you have to decide |

A restart of Docker and a used-up limit are told at once. The other checks must find the same trouble on two looks
in a row, so a normal restart of a site stays silent. You hear of a trouble once, again after 24 hours if it
lasts, and once more when it is over. When a check or the watch itself does not work, you hear that too.

## Settings

Containers and sites are only watched when you name them in `~/.config/agent-ops-kit/watch.json`. Every key is
optional:

```json
{"compose": ["sample-staging"],
 "sites": [{"name": "Sample shop", "url": "https://shop.example.com/", "expect": 200}],
 "alert_minutes": 60,
 "quiet": ["22:00", "07:00"]}
```

- `compose`: names as in `docker compose ls`. A container without a restart policy is a one-time job and never counts.
- `sites`: one plain request each, without signing in or following a redirect. `expect` is 200 when you leave it out.
- `alert_minutes`: how long a merge service may be stuck before you hear of it.
- `quiet`: messages wait until these hours are over, in local time. Without it they come at any hour.

The next look uses a change. It also tells you about a mistake in the file.

## Try it

```bash
echo "This is a test." | python3 -B scripts/kit_watch.py tell
```

The bot repeats it after the next look. Other scripts can leave you a message in the same way.

## Switch it off

Turn off the automation **Kit watch** in Orca. The daily disk check has its own timer:

```bash
systemctl --user disable --now agent-ops-disk-check.timer
```

## What it cannot do

- When Orca is down or this computer is off, nothing can arrive in Orca. `make doctor` warns you when the last look
  is older than 20 minutes.
- It repairs nothing.
- It does not see a service that fails while its timer is active.

Its notes are in `~/.config/agent-ops-kit/watch/`.
