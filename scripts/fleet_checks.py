"""Ask a project's own addresses, signed out, whether they still answer as they should."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException, HTTPSConnection
import json
import re

from fleet import require, slug

LIMIT = 10
EVERY = 6 * 3600
# Lower-case host and a plain path. No port, sign-in, query or fragment fits.
URL = re.compile(r"https://([a-z0-9.-]+)(/[A-Za-z0-9/._~%-]*)?")
UNREACHABLE = "unreachable"


def load(path, hosts):
    """The checks that may run and what is wrong with the others. The operator lists the hosts, roles list the checks."""
    require(isinstance(hosts, list), "check_hosts must be a list")
    listed, rows, refused = json.loads(path.read_text()) if path.exists() else [], {}, []
    require(isinstance(listed, list), "checks.json must be a list")
    for number, item in enumerate(listed, 1):
        try:
            require(number <= LIMIT, f"At most {LIMIT} checks")
            name, match = slug(item["name"]), URL.fullmatch(item["url"])
            require(name not in rows, "Duplicate name")
            require(match and match[1] in hosts, "Expected https, a host from check_hosts and a plain path")
            require(type(item["expect"]) is int, "Expected a status code")
            rows[name] = dict(url=match[0], expect=item["expect"], why=" ".join(str(item.get("why", "")).split())[:300])
        except (ValueError, KeyError, TypeError) as error:
            refused.append(f"Entry {number} is not checked: {error}")
    return rows, refused


def status(url):
    """The status of one GET without credentials, cookies, proxy or redirects. The body is never read."""
    host, path = URL.fullmatch(url).groups()
    connection = HTTPSConnection(host, timeout=20)
    try:
        connection.request("GET", path or "/", headers={"User-Agent": "agent-ops-check"})
        return connection.getresponse().status
    except (OSError, HTTPException):
        return UNREACHABLE
    finally:
        connection.close()


def run(rows, memory, now, stamp):
    """Ask what is due. Return the new memory and the names of new incidents: the same trouble on two passes in a row."""
    def past(name, row):
        old = memory.get(name, {})
        return old if (old.get("url"), old.get("expect")) == (row["url"], row["expect"]) else {}

    memory = {name: dict(past(name, row), **row) for name, row in rows.items()}
    due = [name for name, row in memory.items() if row.get("strikes") == 1 or now - row.get("at", 0) >= EVERY]
    with ThreadPoolExecutor(LIMIT) as pool:
        answers = dict(zip(due, pool.map(lambda name: status(memory[name]["url"]), due)))
    opened = []
    for name, seen in answers.items():
        row = memory[name]
        trouble = None if seen == row["expect"] else UNREACHABLE if seen == UNREACHABLE else "wrong"
        strikes = 0 if not trouble else row["strikes"] + 1 if row.get("trouble") == trouble else 1
        if strikes == 2 and not row.get("open"):
            opened.append(name)
        row.update(seen=seen, at=now, when=stamp, trouble=trouble, strikes=strikes,
                   open=bool(trouble) and (strikes >= 2 or row.get("open", False)))
    return memory, opened


def page(memory, refused):
    lines = [f"- {name}: expected {row['expect']}, got {row['seen']} at {row['when']}. {row['url']} {row['why']}".rstrip()
             for name, row in memory.items()] + ["- " + line for line in refused]
    return "\n".join(["# Signed-out checks\n\nThe kit writes this file. Any role may add to the list in checks.json:\n"
                      '[{"name": "short-slug", "url": "https://...", "expect": 401, "why": "..."}]\n', *(lines or ["No checks yet."])])


def request(name, row):
    """What the chief executive has to rule on."""
    meaning = ("Nobody answered there twice in a row." if row["seen"] == UNREACHABLE else "The status was wrong twice in a row. "
               "That can mean something private is open to everyone, or that the service is broken.")
    return (f"# Signed-out check {name}, {row['when']}\n\n{row['url']} was asked without signing in.\n\nExpected: {row['expect']}\n"
            f"Seen: {row['seen']}\nWhy it is checked: {row['why'] or 'not given'}\n\n{meaning} Decide what happens now and "
            "which manager does it.")
