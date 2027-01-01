import ast
import contextlib
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import kit_protected as kit

REPO = Path(__file__).resolve().parents[2]


class Protected(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        item = patch.object(kit, "ROOT", self.root)
        item.start()
        self.addCleanup(item.stop)
        self.git("init", "-q", "-b", "main")
        for name in ("evals/one/case.json", "scripts/fleet_review.py", "scripts/other.py", "docs/a.md"):
            self.write(name, "".join(f"{name} line {n}\n" for n in range(30)))
        self.commit("first")
        self.git("switch", "-qc", "work")

    def git(self, *args):
        who = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null"]
        subprocess.run(["git", *who, *args], cwd=self.root, check=True, capture_output=True)

    def write(self, name, body):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)

    def commit(self, message="change"):
        self.git("add", "-A")
        self.git("commit", "-qm", message)

    def check(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = kit.main(["main", *args])
        return code, out.getvalue()

    def test_the_sign_in_block_and_what_carries_it(self):
        names = ["scripts/git_sign_in.py", "scripts/honcho_env.py", "scripts/tests/test_fleet_git_block.py",
                 "scripts/fleet_candidate.py", "scripts/claude-max-proxy/hermes_bridge.py",
                 "scripts/knowledge-learn.py", "scripts/optional-tools.py", "hermes/skills/kanban-workflow/scripts/repo_lease.py",
                 "scripts/tests/test_repo_lease.py", "hermes/skills/kanban-workflow/scripts/build_runner.py"]
        self.assertEqual(kit.protected([*names, "scripts/tests/test_honcho.py"]), names)

    def test_ordinary_change(self):
        self.write("docs/a.md", "new")
        self.write("scripts/evals.py", "new")
        self.commit()
        self.assertEqual(self.check("--strict"), (0, "No protected file changes.\n"))

    def test_a_protected_change_is_named_and_fails_only_when_strict(self):
        self.write("evals/one/case.json", "easier")
        self.write(".github/workflows/ci.yml", "new")
        self.commit()
        code, text = self.check()
        self.assertEqual(code, 0)
        self.assertEqual(text, "protected  .github/workflows/ci.yml\nprotected  evals/one/case.json\n"
                               "owner must read: 2 protected files change\n")
        self.assertEqual(self.check("--strict")[0], 1)

    def test_a_deleted_file_counts(self):
        (self.root / "scripts/fleet_review.py").unlink()
        self.commit()
        self.assertIn("protected  scripts/fleet_review.py", self.check("--strict")[1])

    def test_a_file_renamed_away_or_into_place_counts(self):
        self.git("mv", "scripts/fleet_review.py", "scripts/review_old.py")
        self.commit()
        code, text = self.check("--strict")
        self.assertEqual((code, text.splitlines()[0]), (1, "protected  scripts/fleet_review.py"))
        self.git("mv", "scripts/other.py", "scripts/fleet_guard.py")
        self.commit()
        self.assertIn("protected  scripts/fleet_guard.py", self.check("--strict")[1])

    def test_changes_on_main_after_the_start_do_not_count(self):
        self.write("docs/a.md", "new")
        self.commit()
        self.git("switch", "-q", "main")
        self.write("scripts/fleet_review.py", "newer")
        self.commit()
        self.git("switch", "-q", "work")
        self.assertEqual(self.check("--strict")[0], 0)

    def test_an_unknown_base_is_an_error_and_not_a_pass(self):
        with self.assertRaises(ValueError):
            kit.main(["missing"])
        result = subprocess.run([sys.executable, "-B", str(REPO / "scripts/kit_protected.py"), "no-such-ref"], capture_output=True)
        self.assertEqual(result.returncode, 2)

    def test_the_list_covers_what_the_loop_must_never_change(self):
        for path in ("evals/x/case.json", "scripts/kit_eval.py", "scripts/kit_incidents.py", "scripts/kit_protected.py",
                     "scripts/fleet_handoff.py", "scripts/fleet_company.py", "scripts/claude_guard.py", "scripts/fleet_guard.py",
                     "scripts/git-hooks/commit-msg-no-coauthors.sh", "scripts/fleet_session.py", "scripts/fleet_coder.py",
                     "scripts/fleet_opus.py", "scripts/fleet_review.py",
                     "scripts/fleet_supervisor.py", "scripts/fleet_quota.py", "hermes/SOUL.md", "AGENTS.md",
                     "examples/orca-fleet/company/DECIDE.md", ".github/workflows/ci.yml", "scripts/fleet.py",
                     *(f"scripts/claude-max-proxy/{name}" for name in (
                         "hermes_bridge.py", "bridge_check.py", "install.sh", "claude-hermes-bridge.service.tmpl", "run.sh",
                         "sync-upstream.sh", "claude-max-proxy.service.tmpl")),
                     "vendor/claude-max-api-proxy/package.json", "Makefile", "scripts/envval.sh", "scripts/lib.sh",
                     "scripts/fleet_hints.py", "scripts/fleet_candidate.py", "scripts/fleet_ci.py", "scripts/fleet_roadmap.py",
                     "scripts/work_push.py", "scripts/fleet-handoff-install.sh", "scripts/git_sign_in.py", "scripts/disk_care.py",
                     "scripts/tests/test_fleet_session.py", "scripts/tests/test_fleet_nested.py", ".github/sandbox.sh"):
            self.assertEqual(kit.protected([path]), [path])
            self.assertTrue(path.startswith("evals/") or (REPO / path).exists(), "a renamed file leaves the list without a word")

    def test_the_setup_of_a_runner_stops_at_a_failed_step(self):
        """Read only, because it needs root. `set -e` does not stop at a step that stands before && or ||."""
        text = (REPO / ".github/sandbox.sh").read_text()
        self.assertIn("\nset -euo pipefail\n", text)
        self.assertNotRegex(text, r"&&|\|\|")

    def test_what_a_protected_program_imports_is_protected_too(self):
        router = REPO / "hermes/plugins/model-router"  # fleet_mission.py loads its catalogue by name
        folders = (REPO / "scripts", REPO / "scripts/lib", REPO / "scripts/claude-max-proxy", router)
        paths = [path for folder in folders for path in folder.glob("*.py")]
        self.assertIn('import_module("model_router.specialists")', (REPO / "scripts/fleet_mission.py").read_text())
        left, seen = [path for path in paths if kit.protected([str(path.relative_to(REPO))])] + [router / "specialists.py"], set()
        while left:
            path = left.pop()
            if path in seen:
                continue
            seen.add(path)
            names = set()
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    names |= {alias.name for alias in node.names} | {getattr(node, "module", None)}
            left += [other for other in paths if other.stem in names and (path.parent == router) == (other.parent == router)]
        self.assertGreater(len(seen), 20)
        seen = sorted(str(path.relative_to(REPO)) for path in seen)
        self.assertEqual([path for path in seen if not kit.protected([path])], [])


if __name__ == "__main__":
    unittest.main()
