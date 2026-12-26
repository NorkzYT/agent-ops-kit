#!/usr/bin/python3 -I
"""Hermes pre_tool_call hook of the fleet-coder worker home. Refuses every tool call it does not know.

Reads rules.json beside itself (written per run by opus-worker): worktree, task, allow, read.
Exit 0 allows the call. Exit 2 refuses it with a message that names the allowed way.
"""
import json
import os
from pathlib import Path
import re
import shlex
import sys
import time

HOME = Path(__file__).absolute().parent
PATCH = "patch (or write_file for a new file)"
INSTEAD = dict.fromkeys(("cat", "head", "tail", "less", "nl"), "read_file")
INSTEAD.update(dict.fromkeys(("ls", "find", "tree"), "search_files with target='files'"))
INSTEAD.update(dict.fromkeys(("grep", "rg", "egrep"), "search_files or git grep"))
INSTEAD.update(dict.fromkeys(("sed", "awk", "perl", "python", "python3", "tee", "cp", "mv", "touch", "mkdir"),
                             "read_file to read and " + PATCH + " to change files"))
INSTEAD.update(rm="patch with '*** Delete File: <path>' between '*** Begin Patch' and '*** End Patch'",
               cd="the workdir argument of the terminal tool")
ARGUMENTS = dict(read_file={"path", "offset", "limit"}, write_file={"path", "content"},
                 patch={"path", "old_string", "new_string", "replace_all", "mode", "patch"},
                 search_files={"pattern", "target", "path", "file_glob", "limit", "offset", "output_mode",
                               "context", "order"},
                 terminal={"command", "timeout", "workdir"}, skills_list={"category"},
                 skill_view={"name", "file_path"})
# The same line markers as the V4A parser in Hermes (tools/builtin/files/v4a.py).
MARKERS = re.compile(r"\*\*\*\s*(?:(?:Update|Add|Delete)\s+File:\s*(?P<one>.+)"
                     r"|Move\s+File:\s*(?P<old>.+?)\s*->\s*(?P<new>.+))")
GIT = ("status", "diff", "log", "show", "blame", "grep", "ls-files", "rev-parse")
# Options that run a program, write a file or leave the repository. Git also accepts shortened names.
GIT_OPTIONS = ("--ext-diff", "--textconv", "--output", "--open-files-in-pager", "--no-index", "--contents")


class Refused(Exception):
    """str(error) is shown to the worker. It never holds file content or the full command."""


def inside(path, root):
    return path == root or root in path.parents


def locate(value, base):
    if not isinstance(value, str) or not value or value != value.strip() or value[0] in "~$" or "\0" in value:
        raise Refused("Give a plain path inside the worktree.")
    return (base / value).resolve()


def readable(value, rules):
    path = locate(value, rules["worktree"])
    if not any(inside(path, root) for root in [rules["worktree"], *rules["read"]]):
        raise Refused("Read and search only inside the worktree or the folders in your task notes.")


def writable(value, rules):
    path, tree = locate(value, rules["worktree"]), rules["worktree"]
    spelled = Path(os.path.normpath(tree / value))
    names = [name for p in (path, spelled) if inside(p, tree) for name in p.parts[len(tree.parts):]]
    if not inside(path, tree) or path == tree:
        raise Refused("Write only inside the assigned worktree. Links that lead out of it count as outside.")
    if {".git", ".claude"} & {name.lower() for name in names}:
        raise Refused("Do not change .git or .claude. The supervisor commits your work.")


def patched(args, rules):
    paths = [args["path"]] if args.get("path") else []
    if args.get("patch"):
        for line in args["patch"].split("\n"):
            if found := MARKERS.match(line.removesuffix("\r")):
                paths += [name.strip() for name in found.groups() if name]
    if not paths:
        raise Refused("Name the file: path with old_string and new_string, or a patch with '*** Update File: <path>'.")
    for path in paths:
        writable(path, rules)


def unquoted(command):
    """The characters the shell itself would act on, with a word's leading ~ as one of them."""
    found, quote, start = set(), "", True
    for char in command:
        if quote == "'":
            quote = "" if char == "'" else quote
        elif char in "'\"" and quote in ("", char):
            quote = "" if quote else char
        elif not quote and (char != "~" or start):
            found.add(char)
        elif char in "$`\\":  # Active in double quotes too. A \\" there would also hide where the quote ends.
            found.add(char)
        start = not quote and char in " \t="
    return found


def git_allowed(words, base, rules):
    rest = words[1:]
    while rest[:1] in (["-C"], ["--no-pager"]):
        if rest[0] == "-C":
            base = locate(rest[1] if len(rest) > 1 else "", base)
            rest = rest[1:]
        rest = rest[1:]
    if not inside(base, rules["worktree"]):
        raise Refused("Use git only in the assigned worktree: git -C <worktree> status.")
    if not rest or rest[0] not in GIT:
        raise Refused(f"Only read-only git is allowed: {', '.join(GIT)}, with no option before it except "
                      "-C <worktree>. The supervisor commits your work.")
    options = True
    for word in rest[1:]:
        options = options and word != "--"
        name = word.split("=", 1)[0]
        if options and name.startswith("--"):
            bad = name != "--text" and any(o.startswith(name) or name.startswith(o) for o in GIT_OPTIONS)
        elif options and name.startswith("-"):
            # git grep takes joined short options: -nO is -n with -O (opens a program).
            bad = word.startswith("-O") or rest[0] == "grep" and re.match(r"-[^eABCmf]*[Of]", word)
        else:  # Only git diff reads files outside the repository without being asked to (--no-index).
            bad = rest[0] == "diff" and not inside((base / word).resolve(), rules["worktree"])
        if bad:
            raise Refused("This git option or path runs a program, writes a file or leaves the worktree. "
                          "Use plain git diff, log, show or grep on paths inside the worktree.")


def terminal(args, rules):
    command, tree = args.get("command"), rules["worktree"]
    base = locate(args["workdir"], tree) if args.get("workdir") else tree
    if not inside(base, tree):
        raise Refused("Set workdir to a folder inside the assigned worktree.")
    if not isinstance(command, str) or not command.strip() or re.search(r"[\x00-\x08\x0a-\x1f\x7f]", command):
        raise Refused("Send one command on one line. Write longer text with " + PATCH + ".")
    active = unquoted(command)
    if active & set(";&|<>()$`\\"):
        raise Refused("One plain command per call: no ; && || | > < $( ) or backticks. Output already holds "
                      "stderr and may be long, so leave out 2>&1, head and tail. Put patterns in single quotes.")
    try:
        words = shlex.split(command)
    except ValueError:
        raise Refused("The quotes in this command do not close. Send one plain command.") from None
    if "~" in active or words[0] == "git" and active & set("*?[{"):
        raise Refused("Write paths without ~ and put git patterns in single quotes.")
    if words[0] == "git":
        return git_allowed(words, base, rules)
    for entry in rules["allow"]:
        if found := re.fullmatch(r"Bash\((.+?)(:\*)?\)", entry):
            prefix = shlex.split(found[1])
            if words == prefix or found[2] and words[:len(prefix)] == prefix:
                return None
    other = INSTEAD.get(Path(words[0]).name)
    raise Refused(f"Use {other} instead of this command." if other else
                  "This command is not on the project's list. Allowed: read-only git and " + "; ".join(
                      re.sub(r"^Bash\((.+?)(:\*)?\)$", r"\1", entry) for entry in rules["allow"]
                      if entry.startswith("Bash("))[:250] + ".")


def check(tool, args, rules):
    if tool not in ARGUMENTS:
        raise Refused("This tool is off for coding workers. Use read_file, search_files, patch, write_file, "
                      "terminal or skill_view.")
    if not isinstance(args, dict):
        raise Refused("The arguments of this call are not an object. Send them again.")
    if any(value for key, value in args.items() if key not in ARGUMENTS[tool]):
        raise Refused("Use only these arguments: " + ", ".join(sorted(ARGUMENTS[tool])) +
                      ". Commands run in the foreground and end within the call.")
    if tool == "terminal":
        terminal(args, rules)
    elif tool == "write_file":
        writable(args.get("path"), rules)
    elif tool == "patch":
        patched(args, rules)
    elif tool == "read_file":
        readable(args.get("path"), rules)
    elif tool == "search_files":
        readable(args.get("path") or ".", rules)
        for key in ("pattern", "file_glob"):
            text = args.get(key) or ""
            if (key == "file_glob" or args.get("target") in ("files", "find")) and (
                    text[:1] in ("/", "~") or ".." in text.split("/")):
                raise Refused("Put the folder in path and only a file name pattern in pattern.")


def load(path):
    rules = json.loads(path.read_text())
    tree = Path(rules["worktree"])
    if not tree.is_absolute() or tree.resolve(strict=True) != tree or tree == Path("/"):
        raise ValueError("Unexpected worktree")
    folders = [re.fullmatch(r"Read\(/(/[^*?\[\]]+?)(?:/\*\*)?\)", entry) for entry in rules["allow"]]
    rules.update(worktree=tree, read=[Path(p).resolve() for p in rules["read"]] +
                 [Path(found[1]).resolve() for found in folders if found])
    return rules


def record(rules, tool, args, reason):
    """One line per refusal, so a later tool can learn what workers miss. No command, path or content."""
    command = args.get("command") if isinstance(args, dict) and tool == "terminal" else None
    words = [word if re.fullmatch(r"[\w./:@+-]{1,60}", word) else "?" for word in str(command or "").split()[:2]]
    line = json.dumps(dict(time=int(time.time()), task=rules.get("task"), tool=str(tool)[:60],
                           words=" ".join(words), reason=reason)) + "\n"
    handle = os.open(HOME / "refusals.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(handle, "a") as output:
        output.write(line)


def main():
    rules, tool, args = {}, None, None
    try:
        rules = load(HOME / "rules.json")
        event = json.loads(sys.stdin.read())
        tool, args = event["tool_name"], event["tool_input"]
        if event["hook_event_name"] != "pre_tool_call":
            raise ValueError("Unexpected event")
        check(tool, args, rules)
        return 0
    except Refused as error:
        message = str(error)
    except Exception as error:  # Anything unexpected is a refusal, never a pass.
        message = f"The guard could not check this call ({type(error).__name__}). Send a simpler one."
    try:
        record(rules, tool, args, message)
    except Exception:
        pass  # A full disk must not turn a refusal into something else.
    print(json.dumps(dict(action="block", message=message)))
    return 2


if __name__ == "__main__":
    sys.exit(main())
