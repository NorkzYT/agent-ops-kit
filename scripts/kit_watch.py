"""Notice without a model when something needs the owner, and leave the message for him to read in Orca."""
import argparse
from calendar import timegm
from concurrent.futures import ThreadPoolExecutor
import fcntl
from functools import partial
import os
import re
import signal
import sys
import time

from disk_care import Failed, load, place, run, save

NAME, STATE, DAY = "Kit watch", "watch/state.json", 24 * 3600
ALL, ONE = 45, 10  # seconds for a whole look, and for one command or site
DEFAULTS = dict(compose=[], sites=[], alert_minutes=60, quiet=[])
CONTAINER = ('{{index .Config.Labels "com.docker.compose.project"}}|{{.HostConfig.RestartPolicy.Name}}|{{.State.Status}}|'
             "{{if .State.Health}}{{.State.Health.Status}}{{end}}")


def settings():
    """The owner's watch.json over the defaults. A mistake in it is named, never guessed at."""
    def need(ok, text):
        if not ok:
            raise Failed("watch.json " + text)

    need(isinstance(given := load("watch.json"), dict), "must hold one JSON object")
    given = DEFAULTS | given
    need(given.keys() == DEFAULTS.keys(), "has unknown settings: " + ", ".join(sorted(given.keys() - DEFAULTS.keys())))
    for key, value in DEFAULTS.items():
        need(type(given[key]) is type(value), f"needs a {'list' if value == [] else 'whole number'} for {key}")
    need(all(isinstance(name, str) for name in given["compose"]), "needs a list of names for compose")
    need(len(given["quiet"]) in (0, 2) and all(re.fullmatch(r"\d\d:\d\d", str(at)) for at in given["quiet"]),
         'needs two times for quiet, like ["22:00", "07:00"]')
    for row in given["sites"]:
        need(isinstance(row, dict) and {"name", "url"} <= row.keys() <= {"name", "url", "expect"}
             and type(row["name"]) is type(row["url"]) is str and type(row.get("expect", 200)) is int,
             "needs name, url and maybe a number for expect in each site")
        need(re.fullmatch(r"https?://[\w.-]+(:\d+)?([/?][!-~]*)?", row["url"]),
             f"has a wrong address for {row['name']}. It must start with http:// or https://")
    need(len({row["name"] for row in given["sites"]}) == len(given["sites"]), "has two sites with the same name")
    return given


def clock(at, now):
    """Local time, with the day when it is not today."""
    at, now = time.localtime(at), time.localtime(now)
    return time.strftime("%H:%M" if at[:3] == now[:3] else "%-d %b %H:%M", at)


def reason(error):
    """Only our own sentences are safe to show. Others can hold paths or output."""
    return str(error) if isinstance(error, Failed) else type(error).__name__


def command(*args):
    found = run(*args, seconds=ONE)
    # systemctl list-unit-files also fails, without a word, when nothing matches.
    if not found or found[0] and (found[2] or "list-unit-files" not in args):
        raise Failed(f"{args[0]} does not answer")
    return found[1]


# Each check returns name -> what is wrong now, or nothing for what is fine. A pair is a fact: its mark and the message.


def docker(known):
    """Systemd answers this, so a dead Docker cannot hang it. The first look knows no earlier process."""
    row = dict(line.split("=", 1) for line in command("systemctl", "show", "docker", "--timestamp=utc", "-p",
               "MainPID,ActiveState,ActiveEnterTimestamp,ActiveExitTimestamp").splitlines())
    start, end = (at and timegm(time.strptime(at, "%a %Y-%m-%d %H:%M:%S UTC"))
                  for at in (row["ActiveEnterTimestamp"], row["ActiveExitTimestamp"]))
    if row["ActiveState"] != "active":
        return {"Docker": dict(state="not running", since=end)}
    text = known and f"Docker restarted at {clock(start, time.time())}."
    return {"Docker": None, "restart": (f"{row['MainPID']} {start}", text)}


def containers(projects):
    """Containers that should run and do not. One without a restart policy is a one-time job and never counts."""
    ids = projects and command("docker", "ps", "-aq", "--filter", "label=com.docker.compose.project").split()
    rows = [line.split("|") for line in command("docker", "inspect", "--format", CONTAINER, *ids).splitlines()] if ids else []
    found = {}
    for project in projects:
        lasting = [row[2:] for row in rows if row[0] == project and row[1] not in ("", "no")]
        off = sum(status != "running" for status, _ in lasting)
        sick = sum(row == ["running", "unhealthy"] for row in lasting)
        detail = ", ".join(f"{count} of {len(lasting)} containers {'is' if count == 1 else 'are'} {word}"
                           for count, word in ((off, "stopped"), (sick, "unhealthy")) if count)
        if project not in [row[0] for row in rows]:
            detail = "it has no containers"
        found[project.replace("-", " ").capitalize()] = detail and dict(
            state="down" if off + sick == len(lasting) else "partly down", detail=detail)
    return found


def site(name, url, expect=200):
    """One plain GET. Nobody signs in, and a redirect is an answer like any other."""
    code, answer, _ = run("curl", "-q", "-gs", "--noproxy", "*", "-A", "agent-ops-kit-watch", "-m", str(ONE), "-o", os.devnull,
                          "-w", "%{http_code}", url, seconds=2 * ONE) or (28, "000", "")
    detail = ("it has no valid certificate" if code == 60 else "it does not answer" if answer == "000"
              else answer != str(expect) and f"it answers {answer} instead of {expect}")
    return {name: detail and dict(state="down", detail=detail)}


def timers():
    systemctl = partial(command, "systemctl", "--user")
    names = [line.split()[0] for line in systemctl("list-unit-files", "--state=enabled", "--no-legend", "--plain",
                                                   "agent-ops-*.timer").splitlines()]
    states = systemctl("show", "-p", "ActiveState", "--value", *names).split() if names else []
    return {f"The timer {name.removesuffix('.timer')}": state != "active" and dict(
        state="off", detail="it is enabled, but not active") for name, state in zip(names, states, strict=True)}


def alert(folder, minutes):
    """Only the age of the alert counts. Its text can hold test output or paths, so it is not even opened."""
    path = folder / "handoff-alert.json"
    return {f"The merge service of {folder.name}": path.exists() and dict(
        state="stuck", detail="its last attempt failed", since=int(path.stat().st_mtime), wait=minutes * 60)}


def answers(folder):
    import fleet_company as company  # here, so that an error in it is one failed check and not a silent watch
    text = company.limit(folder)
    # Its first sentence names the project and the day.
    return {"limit " + folder.name: (text.partition(".")[0], text)} if text else {}


def checks(given, facts):
    """Run every check at the same time. One that fails or hangs concerns only itself."""
    jobs = {"Docker": partial(docker, facts.get("restart")), "the timers": timers,
            "the containers": partial(containers, given["compose"])}
    jobs |= {f"the site {row['name']}": partial(site, **row) for row in given["sites"]}
    for folder in sorted(path.parent for path in place("fleet").glob("*/config.json")):
        jobs |= {f"the merge service of {folder.name}": partial(alert, folder, given["alert_minutes"]),
                 f"the answers of {folder.name}": partial(answers, folder)}
    with ThreadPoolExecutor(len(jobs)) as pool:
        found = {job: pool.submit(check) for job, check in jobs.items()}
    return {job: future.exception() or future.result() for job, future in found.items()}


def recall(now):
    """The notes. A damaged file is put aside, and that is told."""
    new = dict(look=0, cut=0, facts={}, open={}, outbox=[], told=[])
    try:
        return new | load(STATE)
    except (Failed, TypeError):
        os.replace(place(STATE), place("watch/damaged.json"))
    return dict(new, outbox=[[now, f"{NAME} lost its notes and starts again. The damaged file is watch/damaged.json."]])


def sentence(name, row, now):
    return f"{name} is {row['state']} since {clock(row['since'], now)}" + (row["detail"] and f": {row['detail']}") + "."


def settle(state, known, rows, now):
    """Compare what a check finds now with what was known, leave the messages, and return what is still wrong."""
    wrong = {}
    for name, row in rows.items():
        old, text = known.get(name, {}), ""
        said = old.get("said")  # what was told last: its state, since when, and the time of the message
        if isinstance(row, tuple):
            if state["facts"].get(name) != row[0]:
                state["facts"][name], text = row
        elif row:
            same = old.get("state") == row["state"]
            row = dict(detail="", need=2, wait=0) | row | dict(
                said=said, looks=old.get("looks", 0) + 1, since=min(row.get("since") or now, old["since"] if same else now))
            again = said and (now - said[2] >= DAY or same and (said[0], row["state"]) == ("partly down", "down"))
            if row["looks"] >= row["need"] and now - row["since"] >= row["wait"] and (not said or again):
                text, row["said"] = sentence(name, row, now), [row["state"], row["since"], now]
            wrong[name] = row
        elif said:
            text = f"{name} is fine again. It was {said[0]} from {clock(said[1], now)} to {clock(now, now)}."
        if text:
            state["outbox"].append([now, text])
    return wrong


def fail(state, detail, now, since=None):
    """The watch itself does not work. That is told at once."""
    state["open"][NAME] = settle(state, state["open"].get(NAME, {}), {
        NAME: dict(state="broken", detail=detail, since=since, need=1)}, now)


def due(state, quiet, now):
    """Whether something waits and may be told now. Quiet hours can go past midnight."""
    at, (begin, end) = time.strftime("%H:%M", time.localtime(now)), quiet or ("", "")
    return bool(state["outbox"]) and not (begin <= at < end if begin <= end else at >= begin or at < end)


def look(now):
    """The precheck in Orca. 0 starts the bot because something waits, everything else is silence."""
    state, quiet = recall(now), []
    try:
        given = settings()
        quiet = given["quiet"]
        if state["cut"] >= 3:  # tell it before the next try, which may be cut off as well
            fail(state, "its last looks were cut off", now, state["look"])
        if state["cut"] < 3 or not due(state, quiet, now):
            save(STATE, dict(state, cut=state["cut"] + 1))
            known, state["open"] = state["open"], {}
            for job, rows in (checks(given, state["facts"]) | {NAME: {NAME: None}}).items():
                old, check = known.get(job, {}), f"The check of {job}"
                if isinstance(rows, Exception):  # that is not "fine", so keep what was known
                    row = dict(state="broken", detail=reason(rows), need=6)
                    state["open"][job] = old | settle(state, old, {check: row}, now)
                else:
                    state["open"][job] = settle(state, old, rows | {check: None}, now)
            state.update(look=now, cut=0)
    except Exception as error:
        state = dict(recall(now), look=now, cut=0)  # what was known before the checks
        fail(state, reason(error), now)
    save(STATE, state)
    return 0 if due(state, quiet, now) else 1


def show(now):
    """Print what waits, oldest first and short enough for a phone. It counts as told only after it was printed."""
    state, rows = recall(now), []
    for at, text in state["outbox"][:10]:
        if rows and sum(map(len, rows)) + len(text) > 1500:
            break
        rows.append(("" if now - at < 3600 else clock(at, now) + ": ") + text)
    told, left = state["outbox"][:len(rows)], state["outbox"][len(rows):]
    if left:
        rows.append(f"More messages: {len(left)}. They follow with the next run.")
    print(*rows or ["Nothing new."], sep="\n\n", flush=True)
    save(STATE, dict(state, outbox=left, told=(state["told"] + told)[-10:]))


def tell(text, now):
    """Leave a text from stdin, for other scripts of the kit that have something to say."""
    if text := text.decode(errors="replace").strip():
        state = recall(now)
        state["outbox"].append([now, text if len(text) <= 4000 else text[:4000] + " (cut)"])
        save(STATE, state)


def status(now):
    """For a person. It writes nothing."""
    state = load(STATE)
    if not state.get("look"):
        print(f'{NAME} has not looked yet. Set it up: make kit-watch-install BOT="<your bot>"')
        return
    late = " That is too long ago, so Orca or the automation is off." if now - state["look"] > 20 * 60 else ""
    print(f"Last look: {clock(state['look'], now)}.{late}\n\nWrong now:", *[
        sentence(name, row, now) + ("" if row["said"] else " (not told yet)")
        for rows in state["open"].values() for name, row in rows.items()] or ["none"], sep="\n- ")
    print("\nLast messages:", *[f"{clock(at, now)}: {text}" for at, text in state["told"] + state["outbox"]][-10:] or ["none"],
          sep="\n- ")
    settings()  # names a mistake


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["look", "show", "tell", "status"], help="look: exit code 0 when something waits; "
                        "show: print it once; tell: leave a message from stdin; status: what is wrong now")
    name = parser.parse_args(argv).command
    os.umask(0o077)
    try:
        if name == "status":
            return status(int(time.time()))
        text = sys.stdin.buffer.read() if name == "tell" else b""  # can take minutes, so before the lock
        place("watch").mkdir(parents=True, exist_ok=True)
        with place("watch/.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | (fcntl.LOCK_NB if name == "look" else 0))
            return dict(look=look, show=show, tell=partial(tell, text))[name](int(time.time()))
    except BlockingIOError:
        return 1  # another look is running
    except Exception as error:
        full = " Is the disk full?" if isinstance(error, OSError) else ""
        print(f"{NAME} failed: {reason(error)}.{full}", file=sys.stderr)
        return 0 if name == "look" else 1  # the bot starts, and `show` then says the same


if __name__ == "__main__":
    signal.alarm(ALL if "look" in sys.argv else 0)  # Orca would end it a little later. Either way it counts as cut off
    sys.exit(main())
