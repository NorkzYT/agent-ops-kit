"""Note every minute how busy the computer is, and tell the owner when it stays overloaded. Never ends a process."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from disk_care import Failed, load, place, save

STATE, LOG, LOG_BYTES = "resource-watch.json", "resource-watch.log", 1_000_000  # and one older log of that size
UP, DOWN = 3, 5  # runs in a row before the level rises, and before it falls
FLOOR = 4  # CPUs the test machines always keep
TAIL, FRESH = 256 * 1024, 150  # bytes read from the end of the trace, and seconds a stall counts as new
CALM, WARNING, CRITICAL = range(3)
LEVELS = "calm", "warning", "critical"
# Percent of the last minute in which at least one process had to wait.
LIMITS = dict(cpu=(40, 70), io=(40, 70), memory=(10, 30))
PROC, CGROUP = Path("/proc"), Path("/sys/fs/cgroup")


def pressure(path):
    if found := re.search(r"^some .*?avg60=([\d.]+)", path.read_text(), re.M):
        return float(found[1])
    raise ValueError(f"{path} has an unknown format")


def protected():
    """Pressure on the desktop server, the gateway and the other apps, without the agents.

    The numbers of the whole computer also count agents that wait for their own quota. Lowering the quota
    because of them would raise them further.
    """
    try:
        return {kind: pressure(user_group() / "app.slice" / f"{kind}.pressure") for kind in LIMITS}
    except (OSError, ValueError):
        return None


def user_group():
    uid = os.getuid()
    return CGROUP / f"user.slice/user-{uid}.slice/user@{uid}.service"


def group(path):
    """What one slice did, or None while nothing runs in it. `cpus` is its quota, 0 without one."""
    try:
        rows = dict(line.split() for line in (path / "cpu.stat").read_text().splitlines())
        scopes, throttled = sum(1 for _ in path.glob("*.scope")), int(rows.get("throttled_usec", 0))
    except (OSError, ValueError):
        return None
    try:
        most, period = (path / "cpu.max").read_text().split()
        cpus = 0 if most == "max" else int(most) / int(period)
    except (OSError, ValueError):
        cpus = 0
    return dict(scopes=scopes, throttled=throttled, cpus=cpus)


def stall(trace, now):
    """The longest wait of the desktop server's main loop in its newest report: total and CPU milliseconds."""
    if not trace:
        return None
    try:
        with open(trace, "rb") as file:
            file.seek(max(0, file.seek(0, os.SEEK_END) - TAIL))
            lines = file.read(TAIL).splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        if b'"eventLoop.stalls"' in line:
            try:
                row = json.loads(line)
                if row["name"] != "eventLoop.stalls":
                    continue
                if now - int(row["endTimeUnixNano"]) / 1e9 > FRESH:
                    return None
                return [int(row["attributes"]["eventLoop." + name]) for name in ("maxGapMs", "maxGapCpuMs")]
            except (ValueError, KeyError, TypeError):  # cut off, or another format
                continue
    return None


def level(kind, value):
    return sum(value >= limit for limit in LIMITS[kind])


def settle(old, recent):
    """The level that counts. It rises to what all of the last runs reached, and falls to the worst of more runs."""
    if len(recent) >= UP and min(recent[-UP:]) > old:
        return min(recent[-UP:])
    if len(recent) >= DOWN and max(recent[-DOWN:]) < old:
        return max(recent[-DOWN:])
    return old


def quota(cpus):
    """Change the quota of the test machines until the next restart. No file on the disk changes."""
    try:
        subprocess.run(["systemctl", "--user", "set-property", "--runtime", "agents-sandbox.slice",
                        f"CPUQuota={cpus * 100}%"], check=True, capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as error:
        print(f"resource-watch: could not set the quota: {error}", file=sys.stderr)
        return False
    return True


def adjust(cpu, state, sandbox, base):
    """Halve the quota on every critical run down to the floor, and bring it back only when CPUs are calm."""
    if cpu == CRITICAL and sandbox and (not sandbox["cpus"] or sandbox["cpus"] > FLOOR):
        cpus = max(FLOOR, int(min(sandbox["cpus"] or base, base)) // 2)
        if quota(cpus):
            state["lowered"] = cpus
    elif cpu == CALM and state.get("lowered") and quota(base):
        state.update(lowered=0, restored=True)


def notice(new, levels, row, state, base):
    if new == CALM:
        return "The computer is no longer overloaded." + (
            f" Test machines may use {base} CPUs again." if state.get("restored") else "")
    waits = row["apps"] or row
    names = dict(cpu="CPUs", io="the disk", memory="memory")
    busy = " and ".join(f"{names[kind]} ({waits[kind]:.0f}% of the last minute)"
                        for kind in LIMITS if levels[kind] == new)
    text = f"The computer is {'badly ' if new == CRITICAL else ''}overloaded: the desktop waits for {busy}."
    if state.get("lowered"):
        text += f" Test machines may use only {state['lowered']} CPUs until it is calm."
    if row["stall"] and row["stall"][0] >= 1000:
        gap, cpu = row["stall"]
        text += (f" The desktop server stood still for {gap / 1000:.0f} s"
                 + (", and it hardly used a CPU meanwhile, so it waited, probably for the disk." if cpu < gap / 10 else "."))
    return text + " Nothing was stopped. Numbers: ~/.config/agent-ops-kit/" + LOG


def write(row):
    path = place(LOG)
    if path.exists() and path.stat().st_size >= LOG_BYTES:
        os.replace(path, path.with_suffix(".log.1"))
    with path.open("a") as file:
        file.write(json.dumps(row, separators=(",", ":")) + "\n")


def measure(trace, now):
    row = dict(at=int(now), **{kind: pressure(PROC / "pressure" / kind) for kind in LIMITS}, apps=protected())
    row["load"] = float((PROC / "loadavg").read_text().split()[0])
    agents = user_group() / "agents.slice"
    return row | dict(agents=group(agents), sandbox=group(agents / "agents-sandbox.slice"), stall=stall(trace, now))


def watch(trace, base):
    now = time.time()
    row = measure(trace, now)
    reached = {kind: level(kind, (row["apps"] or row)[kind]) for kind in LIMITS}
    try:
        state = load(STATE)
        recent, old = state["recent"], state["levels"]
        # A gap, for example after a restart, is no row of runs.
        if not 0 <= now - state["at"] <= 300:
            recent = {kind: [] for kind in LIMITS}
        levels, recent = {}, {kind: (recent[kind] + [reached[kind]])[-DOWN:] for kind in LIMITS}
        for kind in LIMITS:
            levels[kind] = settle(old[kind], recent[kind])
    except (Failed, KeyError, TypeError):  # the first run, or a damaged file
        state, old = {}, {kind: CALM for kind in LIMITS}
        levels, recent = dict(old), {kind: [reached[kind]] for kind in LIMITS}
    adjust(levels["cpu"], state, row["sandbox"], base)
    before, new = max(old.values()), max(levels.values())
    write(row | dict(level=LEVELS[new]))
    save(STATE, dict(at=now, recent=recent, levels=levels, lowered=state.get("lowered", 0)))
    if new != before:
        print(notice(new, levels, row, state, base))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--show", action="store_true", help="print the numbers now, remember and change nothing")
    args = parser.parse_args(argv)
    os.umask(0o077)
    trace, base = os.environ.get("RESOURCE_WATCH_TRACE", ""), os.environ.get("SANDBOX_CPUS") or "12"
    try:
        if not re.fullmatch(r"[1-9]\d{0,3}", base) or int(base) < FLOOR:
            raise ValueError(f"SANDBOX_CPUS must be a whole number from {FLOOR}")
        if args.show:
            print(json.dumps(measure(trace, time.time()), indent=1))
            return 0
        place("").mkdir(parents=True, exist_ok=True)
        watch(trace, int(base))
    except (OSError, ValueError, TypeError) as error:
        print(f"resource-watch: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
