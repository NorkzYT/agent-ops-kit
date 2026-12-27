"""What the reviewer gets besides the change, found without a model. It points at things and never decides."""
from contextlib import closing
import glob
import json
import re
import sqlite3
import subprocess
import unicodedata

from fleet_supervisor import SAFE

RULES = 20000  # characters of the project's own rules
SHOWN = 40  # hints for one change
TEST_FILE = re.compile(r"(^|/)(tests?|__tests__|specs?|e2e)/|(^|/)(test_[^/]*|conftest\.py)$|[._-](test|spec)s?\.\w+$", re.I)
SKIP = re.compile(r"\b(?:it|test|describe|context|suite)(?:\.\w+)*\.(?:skip|only|todo|fixme|failing|fails)\b"
                  r"|\b(?:xit|xtest|xdescribe|fit|fdescribe)\s*\(|\bmark\.(?:skip|xfail)|\bpytest\.(?:skip|xfail|importorskip)\("
                  r"|\bskip(?:If|Unless|Test)\b|@(?:unittest\.)?(?:skip|expectedFailure)\b|\bSkipTest\b"
                  r"|\bt\.Skip(?:f|Now)?\(|@(?:Disabled|Ignore)\b|#\[ignore")
CASE = re.compile(r"\s*(?:(?:async )?def test\w*|func (?:Test|Fuzz)\w+|(?:it|test|describe)(?:\.\w+)*\s*\(|#\[test\]|@Test\b)")
CHECK = re.compile(r"\bassert|\bexpect\w*\s*[(.]|\.(?:should|to(?:Be|Equal|Have|Match|Throw)\w*)\b|\bself\.fail|\brequire\.\w+\("
                   r"|\bt\.(?:Error|Fatal|Fail)")


def rules(tree, base):
    """The project's written rules at the revision the change starts from, so a change cannot bring its own."""
    def git(*args):
        return subprocess.check_output(["git", *SAFE, *args], cwd=tree, timeout=45).decode(errors="replace")

    for name in ("AGENTS.md", "CLAUDE.md"):
        if git("ls-tree", base, "--", name).startswith("100"):  # a file, not a link
            text = git("show", f"{base}:{name}")
            return dict(file=name, text=text[:RULES], **(dict(cut=True) if len(text) > RULES else {}))
    return None


def changed(patch):
    """(path, sign, line number, text) of every added or removed line, and (path, "deleted", 0, "") for a deleted file."""
    old = new = 0  # lines the current hunk still has, so its text is never taken for a header
    path = before = ""
    for line in patch.split("\n"):
        if old > 0 or new > 0:
            sign, text = line[:1], line[1:]
            if sign == "\\":
                continue
            if sign in ("+", "-"):
                yield path, sign, number, text
            old, new, number = old - (sign != "+"), new - (sign != "-"), number + (sign != "-")
        elif found := re.match(r"@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line):
            old, new, number = int(found[1] or 1), int(found[3] or 1), int(found[2])
        elif line.startswith("--- "):
            before = line[4:].partition("/")[2]
        elif line.startswith("+++ "):
            path = line[4:].partition("/")[2]
            if line == "+++ /dev/null":
                path = before
                yield path, "deleted", 0, ""


def weaker_tests(rows):
    """Tests that a change deletes, skips or takes an assertion from. A line that only moved is not named."""
    added = {text.strip() for _, sign, _, text in rows if sign == "+"}
    for path, sign, number, text in rows:
        test, text = TEST_FILE.search(path), text.strip()
        if sign == "deleted" and test:
            yield f"{path}: test file deleted"
        elif sign == "+" and SKIP.search(text):
            yield f"{path}:{number}: skip, only or expected failure added: {text}"
        elif sign == "-" and test and text not in added:
            what = "test" if CASE.match(text) else "assertion" if CHECK.search(text) else None
            if what:
                yield f"{path}: {what} removed or changed: {text}"


def invisible(text):
    """The names of characters nobody sees, or that turn the reading direction around."""
    odd = {c for c in text if unicodedata.category(c) in ("Cf", "Cc") and c not in "\t\r\f" or c in "\u115f\u1160\u3164\uffa0"}
    return [f"U+{ord(c):04X} {unicodedata.name(c, 'control character')}" for c in sorted(odd)]


def tested(tree):
    """Whether the worker of this checkout ran a command after its last edit, from its own Hermes sessions. Read-only git does
    not count. The guard allows nothing else than the project's own commands, so False means that no test ran.
    None: there is no edit or no session to read, as with the "claude" runner, which keeps none."""
    import fleet_session
    result = edited = None
    try:
        for run in sorted((fleet_session.CODER / "runs").glob(f"*-{glob.escape(tree.name)}-*")):
            with closing(sqlite3.connect((run / "state.db").as_uri() + "?mode=ro", uri=True)) as db:
                calls = {}
                for role, made, call, content in db.execute("SELECT role, tool_calls, tool_call_id, content FROM messages ORDER BY id"):
                    if role == "assistant":
                        calls.update((item["id"], item["function"]) for item in json.loads(made or "[]"))
                    if role != "tool" or call not in calls:
                        continue
                    name, args = calls[call]["name"], json.loads(calls[call]["arguments"])
                    try:
                        answer = json.loads(content)
                    except (TypeError, ValueError):
                        answer = {"exit_code": None}  # a long answer is kept elsewhere, and a refusal is never long
                    if name in ("patch", "write_file") and not answer.get("error"):
                        edited, result = True, False
                    elif name == "terminal" and "exit_code" in answer and args["command"].split()[:1] != ["git"]:
                        result = True
    except (OSError, ValueError, KeyError, TypeError, AttributeError, sqlite3.Error):
        return None
    return result if edited else None


def unclear(item):
    """What is missing in the text of a new task, by its form alone. It is advice for the author and refuses nothing."""
    goal, proof = item["objective"], item["acceptance"]
    if goal.split() == proof.split():
        yield "acceptance repeats the objective. Say how a reviewer can tell that it is done"
    elif not re.search(r"test|check|suite|verif|reproduc|assert|command|output|return|show|expect|pass|fail", proof, re.I):
        yield "acceptance names no test, command or visible result"
    for name, text in (("objective", goal), ("acceptance", proof)):
        if len(text.split()) < 3:
            yield f"{name} has fewer than three words"
        if found := re.search(r"\b(?:TODO|TBD|FIXME|XXX)\b|\?\?\?|<[a-z]+(?:[ _][a-z]+)+>|\blorem ipsum\b", text):
            yield f"{name} still holds a placeholder: {found[0][:40]}"
        if names := invisible(text.replace("\n", "")):
            yield f"{name} holds invisible characters: {', '.join(names[:5])}"


def hints(patch, tested=None):
    """One line per finding. Text from the change is data, so it is short and plain."""
    rows = list(changed(patch))
    found = [f"{path}:{number}: invisible character added: {', '.join(names[:5])}" for path, sign, number, text in rows
             if sign == "+" and (names := invisible(text))]
    if tested is False:
        found.insert(0, "The worker ran no test after its last edit. Its session shows no command but read-only git after it.")
    found = [re.sub(r"[^\x20-\x7e]", "?", line)[:240] for line in (*found, *weaker_tests(rows))]
    return found[:SHOWN] + [f"and {len(found) - SHOWN} more"] * (len(found) > SHOWN)
