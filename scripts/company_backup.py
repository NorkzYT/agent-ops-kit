"""Copy the private notes of every company and the Paperclip board into one private repository."""
import argparse
import fcntl
import gzip
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zlib

from fleet import require
import work_push as work

PARTS = ("notes", "paperclip")  # the rest of the repository belongs to the owner
MESSAGE = "chore: back up company notes and the Paperclip board"
COPY = re.compile(r"COPY (.+?) \(.*\) FROM stdin;\n")
# Tables with keys, sign-ins and secrets come back empty after a restore.
SECRET = re.compile(r'secret|_key|token|session|account$|auth|credential|verification|invite|grant|"user"|challenge|gateway'
                    r"|^public\.agent_wakeup_requests$", re.I)
KEPT = ('public."user"', "public.principal_permission_grants")


def folder(name):
    return Path(name).expanduser().resolve(strict=True)


def board(source, target):
    """Unpack a database dump without the rows of secret tables. They are never written, not even for a moment."""
    copied, table, skip = 0, None, False
    with gzip.open(source, "rt", encoding="utf-8", errors="surrogateescape", newline="\n") as old, \
            target.open("w", encoding="utf-8", errors="surrogateescape", newline="\n") as new:
        for line in old:
            if table is None:
                if match := COPY.fullmatch(line):
                    copied, table = copied + 1, match[1]
                    skip = bool(SECRET.search(table)) and table not in KEPT
                else:
                    require(not line.startswith(("COPY ", "INSERT INTO ")), "The dump is not in COPY format")
            elif line == "\\.\n":
                table = None
            elif skip:
                continue
            new.write(line)
    require(copied and table is None, "The dump is not in COPY format")
    # A second look at the result that does not rely on the loop above.
    left = re.search(rb"(?im)^COPY [^(\n]*api_key[^(\n]* \([^\n]*\n(?!\\\.$)", target.read_bytes())
    require(not left, "API key tables still hold rows")


def collect(settings, target):
    """Build the whole backup from nothing, so what is gone at the source is gone here too."""
    notes = {folder(row["folder"]) for row in settings["repositories"] if row.get("folder")}
    require(len({path.name for path in notes}) == len(notes), "Two note folders have the same name")
    for path in notes:
        work.copy_folder(path, target / "notes" / path.name)
    dump = max(folder(settings["backup"]["board_dumps"]).glob("*.sql.gz"), key=lambda p: p.stat().st_mtime, default=None)
    require(dump, "No *.sql.gz in board_dumps")
    (target / "paperclip").mkdir()
    board(dump, target / "paperclip/paperclip.sql")
    return dump.name


def run(settings, apply, scanner):
    """Commit and push what changed. The checkout follows only after GitHub has it, so a failure leaves nothing behind."""
    repo = folder(settings["backup"]["checkout"])

    def git(*args, **options):
        return work.git(repo, *args, **options).strip()

    require(git("branch", "--show-current") == "main", "The checkout is not on main")
    require(not git("status", "--porcelain", "--", *PARTS), "The checkout has changes of its own in " + " or ".join(PARTS))
    url = work.github(git("remote", "get-url", "origin"))
    git("fetch", "--quiet", "--no-tags", "origin", "+refs/heads/main:refs/remotes/origin/main", seconds=300)
    head = git("rev-parse", "HEAD")
    require(work.ancestor(repo, "origin/main", head), "GitHub has other commits on main. Pull them first")
    require(git("rev-parse", "origin/main") == head, "The checkout has commits of its own. Push them first")
    with tempfile.TemporaryDirectory() as temp:
        dump = collect(settings, Path(temp))
        if found := work.leaks(temp, scanner, ["dir"], None):
            raise RuntimeError("Possible secret, so nothing was saved: "
                               + ", ".join(sorted({f"{rule} in {name}" for _, rule, name in found})[:10]))
        fresh = git("ls-tree", work.tree_of(repo, Path(temp)))
    own = [row for row in git("ls-tree", head).splitlines() if row.split("\t")[1] not in PARTS]
    tree = git("mktree", text="\n".join([*own, fresh]) + "\n")
    changed = git("diff-tree", "-r", "--no-renames", "--name-status", head, tree).splitlines()
    result = dict(dump=dump, files=len(changed), changed=changed[:20])
    if not changed:
        return dict(result, status="nothing to save")
    if not apply:
        return dict(result, status="preview")
    commit = git("commit-tree", tree, "-p", head, "-m", MESSAGE)
    # No force: GitHub refuses this if main got other commits in the meantime.
    git("push", "--quiet", "--no-follow-tags", url, commit + ":refs/heads/main", seconds=900)
    require(git("ls-remote", url, "refs/heads/main").split("\t")[0] == commit, "GitHub does not show the backup")
    git("update-ref", "refs/remotes/origin/main", commit)
    git("merge", "--quiet", "--ff-only", commit)
    return dict(result, status="pushed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="commit and push; without it only show what would change")
    args = parser.parse_args()
    os.umask(0o077)
    settings = json.loads(work.CONFIG.read_text()) if work.CONFIG.exists() else {}
    if not settings.get("backup"):
        print(json.dumps(dict(status="off")))
        return 0
    scanner = work.scanner(settings)
    with work.CONFIG.with_name("company-backup.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            result = run(settings, args.apply, scanner)
        except (RuntimeError, OSError, ValueError, KeyError, EOFError, zlib.error, subprocess.SubprocessError) as error:
            result = dict(status="failed", why=str(error)[:600])
    print(json.dumps(result))
    return int(result["status"] == "failed")


if __name__ == "__main__":
    sys.exit(main())
