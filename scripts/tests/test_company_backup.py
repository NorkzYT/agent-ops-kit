import contextlib
import gzip
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import company_backup as backup
import work_push as work

SCANNER = """import json, pathlib, sys
rows = [dict(File=str(p), RuleID="sample-rule", Secret="LEAK-VALUE") for p in sorted(pathlib.Path(".").rglob("*"))
        if p.is_file() and b"LEAK" in p.read_bytes()]
pathlib.Path(sys.argv[sys.argv.index("--report-path") + 1]).write_text(json.dumps(rows))
"""
HEAD = "--\n-- PostgreSQL database dump\n--\n\nSET row_security = off;\nCREATE TABLE public.issues (id text, title text);\n\n"


def table(name, *rows):
    return f"COPY {name} (id, value) FROM stdin;\n" + "".join(f"{row}\t{row} value\n" for row in rows) + "\\.\n\n"


class Backup(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.remote, self.checkout, self.notes, self.dumps = (
            self.root / name for name in ("remote.git", "checkout", "fleet/sample", "dumps"))
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.remote)], check=True)
        self.clone(self.checkout)
        (self.checkout / "README.md").write_text("How to restore\n")
        self.save(self.checkout, "first")
        self.git("push", "-q", "origin", "main", "main:history/sample")
        self.write("MISSION.md", "Help shops\n")
        self.write("managers/OLD.md", "Old note\n")
        self.write("service.log", "noise\n")
        self.write(".env", "KEY=1\n")
        self.dump(table("public.issues", "one"))
        (self.root / "scan.py").write_text(SCANNER)
        self.settings = dict(repositories=[dict(repo="/srv/a"), dict(repo="/srv/b", folder=str(self.notes), notes=False)],
                             backup=dict(checkout=str(self.checkout), board_dumps=str(self.dumps)))
        item = patch.object(work, "github", side_effect=lambda url: url.strip())
        item.start()
        self.addCleanup(item.stop)

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd or self.checkout, check=True, capture_output=True, text=True).stdout.strip()

    def clone(self, path):
        subprocess.run(["git", "clone", "-q", str(self.remote), str(path)], check=True, capture_output=True)
        for key, value in (("user.name", "t"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            self.git("config", key, value, cwd=path)

    def save(self, tree, message):
        self.git("add", "-A", cwd=tree)
        self.git("commit", "-qm", message, cwd=tree)

    def write(self, name, text):
        path = self.notes / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def dump(self, *tables, name="1.sql.gz", age=0):
        self.dumps.mkdir(exist_ok=True)
        path = self.dumps / name
        path.write_bytes(gzip.compress((HEAD + "".join(tables) + "-- PostgreSQL database dump complete\n").encode()))
        os.utime(path, (1704067200 - age,) * 2)

    def run_backup(self, apply=True):
        return backup.run(self.settings, apply, [sys.executable, str(self.root / "scan.py")])

    def there(self, name="", ref="main"):
        """A file of the pushed branch, or the list of its files."""
        if name:
            return self.git("show", f"{ref}:{name}", cwd=self.remote)
        return self.git("ls-tree", "-r", "--name-only", ref, cwd=self.remote).split()

    def commits(self):
        return int(self.git("rev-list", "--count", "main", cwd=self.remote))

    def refused(self, message, commits=1):
        """Nothing is committed or pushed, and the checkout stays as it was."""
        before = self.git("rev-parse", "HEAD"), self.git("status", "--porcelain")
        with self.assertRaisesRegex((ValueError, RuntimeError, EOFError), message) as caught:
            self.run_backup()
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("status", "--porcelain")), before)
        self.assertEqual(self.commits(), commits)
        return str(caught.exception)

    def test_notes_and_board_go_to_main_and_nothing_else_changes(self):
        (self.checkout / "README.md").write_text("Edited by the owner\n")
        shown = self.run_backup(apply=False)
        self.assertEqual((shown["status"], self.commits()), ("preview", 1))
        self.assertIn("A\tnotes/sample/MISSION.md", shown["changed"])
        self.assertFalse((self.checkout / "notes").exists())
        self.assertEqual(self.run_backup()["status"], "pushed")
        self.assertEqual(self.there(), ["README.md", "notes/sample/MISSION.md", "notes/sample/managers/OLD.md",
                                        "paperclip/paperclip.sql"])
        self.assertEqual(self.there("README.md"), "How to restore")
        self.assertEqual(self.there(ref="history/sample"), ["README.md"])
        self.assertEqual(self.git("rev-parse", "HEAD"), self.git("rev-parse", "main", cwd=self.remote))
        self.assertEqual(self.git("status", "--porcelain"), "M README.md")
        self.assertEqual((self.checkout / "notes/sample/MISSION.md").read_text(), "Help shops\n")

    def test_an_unchanged_run_makes_no_commit_and_a_deleted_note_disappears(self):
        self.run_backup()
        self.assertEqual((self.run_backup()["status"], self.commits()), ("nothing to save", 2))
        (self.notes / "managers/OLD.md").unlink()
        self.assertEqual(self.run_backup()["changed"], ["D\tnotes/sample/managers/OLD.md"])
        self.assertNotIn("notes/sample/managers/OLD.md", self.there())
        self.assertFalse((self.checkout / "notes/sample/managers/OLD.md").exists())

    def test_rows_with_keys_and_sign_ins_are_left_out(self):
        emptied = ("public.agent_api_keys", "public.account", "public.session", "public.company_secrets", "public.Invites",
                   "public.cli_auth_challenges", "public.connection_grants", "public.tool_gateway_limits",
                   "public.agent_wakeup_requests", "public.verification", 'public."my tokens"', "public.muse_credentials")
        kept = ("public.issues", 'public."user"', "public.principal_permission_grants", "public.accounting_months")
        self.dump(*(table(name, "row") for name in emptied + kept))
        self.dump(table("public.issues", "stale"), name="2.sql.gz", age=3600)
        self.run_backup()
        text = self.there("paperclip/paperclip.sql") + "\n"
        for name in emptied:
            self.assertIn(table(name), text)
        for name in kept:
            self.assertIn(table(name, "row"), text)
        self.assertEqual(text, HEAD + "".join(table(n) for n in emptied) + "".join(table(n, "row") for n in kept)
                         + "-- PostgreSQL database dump complete\n")

    def test_other_dump_formats_are_refused(self):
        for tables in ((), ("INSERT INTO public.issues VALUES ('one');\n",), (table("public.issues", "one"),
                       "INSERT INTO public.agent_api_keys VALUES ('one');\n"), ("COPY public.issues (id) FROM stdin;\none\n",),
                       ("COPY public.agent_api_keys (id) FROM stdin WITH (FORMAT csv);\none\n\\.\n", table("public.issues"))):
            self.dump(*tables)
            self.refused("COPY format")
        self.dump(table("public.issues", "one"))
        whole = (self.dumps / "1.sql.gz").read_bytes()
        (self.dumps / "1.sql.gz").write_bytes(whole[:-12])  # still being written
        self.refused("ended")
        (self.dumps / "1.sql.gz").unlink()
        self.refused("No .*sql.gz")

    def test_rows_left_in_a_key_table_are_refused(self):
        self.dump(table("public.agent_api_keys", "one"), table("public.issues", "one"))
        with patch.object(backup, "SECRET", backup.re.compile("nothing")):
            self.refused("still hold rows")

    def test_a_finding_blocks_the_push_and_its_value_is_never_shown(self):
        self.write("managers/PLAN.md", "LEAK\n")
        self.assertNotIn("VALUE", self.refused("sample-rule in notes/sample/managers/PLAN.md"))
        self.write("managers/PLAN.md", "Clean\n")
        self.dump(table("public.issues", "LEAK"))
        self.refused("sample-rule in paperclip/paperclip.sql")
        (self.root / "scan.py").write_text("raise SystemExit(1)")
        self.refused("scan failed")

    def test_a_public_repository_is_refused(self):
        tools = self.root / "bin"
        tools.mkdir()
        (tools / "gh").write_text("#!/bin/sh\necho '{\"private\": false, \"full_name\": \"example/backup\"}'\n")
        (tools / "gh").chmod(0o700)
        self.git("remote", "set-url", "origin", "https://github.com/example/backup.git")
        self.git("config", "protocol.https.allow", "never")  # no network, even if the check under test is broken
        with patch.object(work, "github", REAL), patch.dict("os.environ", PATH=f"{tools}:{os.environ['PATH']}"):
            self.refused("public")

    def test_other_commits_stop_the_backup(self):
        other = self.root / "other"
        self.clone(other)

        def advance(*_):
            (other / "README.md").write_text("Changed on GitHub\n")
            self.save(other, "other")
            self.git("push", "-q", "origin", "main", cwd=other)
            return []

        with patch.object(work, "leaks", side_effect=advance):  # GitHub moves on while the backup is prepared
            self.refused("push failed", commits=2)
        self.refused("GitHub has other commits", commits=2)
        self.git("pull", "-q", "origin", "main")
        (self.checkout / "extra.md").write_text("Not pushed\n")
        self.save(self.checkout, "own")
        self.refused("commits of its own", commits=2)

    def test_local_edits_in_the_backup_are_not_overwritten(self):
        self.run_backup()
        self.write("MISSION.md", "New mission\n")
        (self.checkout / "notes/sample/MISSION.md").write_text("Edited here\n")
        self.refused("changes of its own", commits=2)

    def test_two_folders_with_one_name_are_refused(self):
        second = self.root / "elsewhere/sample"
        second.mkdir(parents=True)
        self.settings["repositories"].append(dict(repo="/srv/c", folder=str(second)))
        self.refused("same name")

    def test_off_without_settings_and_a_failure_is_printed(self):
        config = self.root / "work-push.json"

        def main(*args):
            with patch.object(work, "CONFIG", config), patch.object(sys, "argv", ["company_backup.py", *args]), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                return backup.main(), json.loads(out.getvalue())

        self.assertEqual(main("--apply"), (0, dict(status="off")))
        config.write_text(json.dumps(dict(repositories=[])))
        self.assertEqual(main("--apply"), (0, dict(status="off")))
        config.write_text(json.dumps(dict(self.settings, gitleaks=sys.executable)))  # not a scanner, so the scan fails
        code, shown = main("--apply")
        self.assertEqual((code, shown["status"], self.commits()), (1, "failed", 1))
        self.assertIn("scan failed", shown["why"])


REAL = work.github

if __name__ == "__main__":
    unittest.main()
