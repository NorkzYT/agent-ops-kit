#!/usr/bin/env python3
"""Dev-test-mode and the dev_test_run tool are removed: mode, settings, CLI, runner, installer,
runtime patch 0004, docs and Make targets are gone (docs/dev-test-removal.md).

No source prompt names dev_test_run: card step 3 asks for an isolated, disposable test database
(the repository's own test setup), never production data or credentials, never a database URL
or credential file on a command line, and evidence of the exact command. Scanner-recovery step 7
keeps its generic rule (an approved equivalent named by the rejection, else a capability block).

The removed settings are not silently ignored: config.yaml `agent_ops_kit.dev_test` (own home, or
the root home of a profile home) or an `AOK_REQUIRE_DEV_TEST_RUN` / `AOK_TEST_BACKEND` environment
name (any case, any value) makes every workflow command exit 3 naming the setting and where to
delete it, before any board read or write.

A historical card whose header still records `Dev-test-mode:` gets no special handling: the
line is an unknown header field like any other (the operator handles old cards), so commands
act on it exactly as on a default card, and the retired flags old card text embeds are plain
unknown arguments.

Synthetic boards (FakeHermes), temp git repos and throwaway HERMES_HOME dirs only: no real board,
database or Docker.

    python3 -m unittest discover -s scripts/tests -p 'test_dev_test_mode_retired.py'
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_completion as tc  # noqa: E402
import test_kanban_workflow as tk  # noqa: E402

wf = tk.wf
nw = tk.nw
cp = wf.cp
REPO = Path(__file__).resolve().parents[2]
SKILL = REPO / "hermes" / "skills" / "kanban-workflow"
OLD_ENV = {"AOK_REQUIRE_DEV_TEST_RUN": "false", "AOK_TEST_BACKEND": "compose"}

# sha256 of the default renders at cb6f377 (also what 507314d renders by default), with the
# rendering workflow.py path replaced by <SCRIPT>. Only code card steps 3 (DB_TEST_STEP) and 7
# (SCANNER_RECOVERY) change: a code body with both old steps put back is byte-identical to these;
# round and review bodies are unchanged.
DEFAULT_DIGESTS = {
    "code": "1e5087a2d3f5585074a2ad4d1565fa32d79808d5f40c82110178fd51b0fe70bc",
    "round": "4bb7bb40b0b5485d5b74159d221880fc5a2ae1fdce7cf60d249453982c93b8b4",
    "review": "bb5744c12965de53e2d39d07f1cd16d50b0d1b3d86c0a2b2015fbb72a6ad0b49",
    "code/opt/repos/app": "ac2bed78a8d7bdc88f5660211f889b610273ff4e4847853c2db24aa0c09a541c",
    "round/opt/repos/app": "5a0604b18dfa081b89f0d696e0e09e260a86b7638b5fdeae0521ed90ea2babb4",
    "review/opt/repos/app": "0e79eacaae139f5007855546c7d61d01dbcef10fc4044250bd6aa38c0ada7024",
    "db": "6b29384856c92856522396762d549348df43f673364d71b021820bf07cc9f0b5",
    "scan": "4e628e433ab29d2b8a139630bb2371d34900f51251e05a045f9092ea33859b9d",
}
OLD_SCANNER_RECOVERY = """\
7. A command the security scanner rejects is not a blocker when an approved equivalent
   exists. Read the rejection; when it names one (RECOVERY: dev_test_run for registered
   Go/PostgreSQL tests), make that call once as a new request, verify its result and
   continue. Never retry the rejected command, wrap it in a script, encode it, or ask for a
   weaker scanner or approval mode. Without an approved equivalent, after completion
   block-check: kanban_block(reason="capability: <the exact command>; <the scanner finding>; missing <the capability>")."""
LEGACY_VALUES = ("compose", "dev_test_run", "bogus")
OLD_DB_TEST_STEP = """\
   Go tests against a registered local PostgreSQL test database run only through the
   dev_test_run tool (profile, packages, race, vet); never a terminal command carrying a
   database URL or a credential file, and never read that file. When dev_test_run is not
   among your tools, no approved equivalent exists on this host:
   kanban_block(reason="capability: <the exact command>; <the scanner finding>; missing <the capability>")
   (an operator-approved dev-test profile); do not assume one will appear.
"""
PROMPT_FILES = [SKILL / "SKILL.md", SKILL / "scripts" / "workflow.py", SKILL / "scripts" / "completion.py",
                REPO / "hermes" / "SOUL.md", REPO / "hermes" / "profiles" / "coder" / "SOUL.md"]
# Phrases that made dev_test_run the only database-test path or made its absence a blocker.
FORCING = ("run only through the dev_test_run", "run only through the\n   dev_test_run",
           "run through the `dev_test_run` tool", "When dev_test_run is not", "When the tool is not listed",
           "no approved equivalent exists on this host", "a registered dev_test_run profile",
           "missing capability (registered dev-test profile", "an operator-approved dev-test profile",
           "then run only through the dev_test_run")


def ctx(checkout=""):
    return wf.Ctx(key="k", title="T", repo="https://github.com/acme/app.git", branch="feat/x", base="main",
                  lanes={"mac-worker": "mac", "windows-worker": "windows"}, coder="coder", reviewer="reviewer",
                  orchestrator="orchestrator", checkout=checkout)


def digest(text: str) -> str:
    return hashlib.sha256(text.replace(str(wf.SCRIPT), "<SCRIPT>").encode()).hexdigest()


def run_cli(argv, fake):
    """(exit code, stdout JSON or None, stderr) of one `workflow.py` invocation, its native ops
    applied until it exits other than 5 (as the card's worker does)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = tk.converge_main(argv, fake)
        except SystemExit as exc:  # argparse
            code = exc.code
    text = out.getvalue()
    try:
        parsed = json.loads(text) if text.strip() else None
    except ValueError:
        parsed = text
    return code, parsed, err.getvalue()


def make_legacy(fake, tid, value):
    """Rewrite card *tid* as the retired generator rendered it: `Dev-test-mode: <value>` right
    before `Round:` in the header block (the header position of Ctx.FIELDS at 507314d)."""
    body = fake.shows[tid]["task"]["body"]
    head, sep, rest = body.partition("\n\n")
    lines = head.split("\n")
    at = next(i for i, ln in enumerate(lines) if ln.startswith("Round:"))
    lines.insert(at, f"Dev-test-mode: {value}")
    fake.shows[tid]["task"]["body"] = "\n".join(lines) + sep + rest
    return fake.shows[tid]["task"]["body"]


def bodies(fake):
    return {tid: s["task"]["body"] for tid, s in fake.shows.items()}


OLD_BLOCK = "agent_ops_kit:\n  dev_test:\n    require_dev_test_run: false\n    backend: compose\n"
# Unrelated keys that look alike (terminal.backend, another agent_ops_kit key) are not obsolete.
CLEAN_CONFIG = "model: x\nterminal:\n  backend: local\nagent_ops_kit:\n  other: 1\n# dev_test: a comment\n"


def clean_environ():
    """os.environ without any spelling of the removed environment names."""
    return {k: v for k, v in os.environ.items() if k.upper() not in OLD_ENV}


class CleanHome(tk.StateDirMixin):
    """A throwaway HERMES_HOME (root + one profile home) without the removed settings."""

    def setUp(self):
        super().setUp()
        self.root = tempfile.mkdtemp(prefix="removed-dev-test-home-")
        self.addCleanup(shutil.rmtree, self.root, True)
        self.home = self.root
        self.profile = Path(self.root, "profiles", "coder")
        self.profile.mkdir(parents=True)
        Path(self.root, "config.yaml").write_text(CLEAN_CONFIG)
        Path(self.profile, "config.yaml").write_text(CLEAN_CONFIG)
        patcher = mock.patch.dict(os.environ, {**clean_environ(), "HERMES_HOME": self.root}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)


# ------------------------------------------------------------- surface ---

class RemovedSurfaceTest(unittest.TestCase):
    def test_module_settings_and_docs_are_gone(self):
        self.assertFalse((SKILL / "scripts" / "dev_test_mode.py").exists())
        self.assertFalse((REPO / "docs" / "dev-test-mode.md").exists())
        self.assertFalse((REPO / "scripts" / "tests" / "test_dev_test_mode.py").exists())
        for rel in ("docs/dev-test-runner.md", "hermes/devtest", "hermes/libexec/hermes-devtest-runner",
                    "scripts/install-hermes-devtest.sh", "scripts/tests/test_devtest_runner.py",
                    "hermes/runtime-patches/0004-feat-kanban-typed-dev_test_run-tool-scanner-recovery.patch"):
            self.assertFalse((REPO / rel).exists(), rel)
        manifest = json.loads((REPO / "hermes" / "runtime-patches" / "manifest.json").read_text())
        self.assertEqual([p["file"][:4] for p in manifest["patches"]], ["0001", "0002", "0003"])
        make = (REPO / "Makefile").read_text(encoding="utf-8")
        for target in ("hermes-devtest-status", "hermes-devtest-install", "test-devtest-runner"):
            self.assertNotIn(target, make)
        self.assertFalse(hasattr(wf, "tm"))
        self.assertNotIn("dev_test_mode", sys.modules)
        for name in ("dev_test_mode", "body_plan", "body_plan_command", "card_mode_of", "inherit_mode",
                     "DB_TEST_STEP_COMPOSE", "DB_TEST_STEP_DEV_TEST_RUN", "COMPOSE_RULES",
                     "SCANNER_RECOVERY_COMPOSE", "DEV_TEST_ENFORCED", "DEV_TEST_INSTRUCTION_ONLY"):
            self.assertFalse(hasattr(wf, name), name)
        for name in ("RETIRED_HEADER_LABEL", "RETIRED_HEADER_KEY", "RETIRED_ACTION", "retired_mode",
                     "retired_flag", "refuse_retired_mode", "refuse_retired_request"):
            self.assertFalse(hasattr(wf, name), name)
        self.assertFalse(hasattr(cp, "DB_NEED_BY_MODE"))
        self.assertNotIn("dev_test_mode", [f for f, _ in wf.Ctx.FIELDS])

    def test_no_source_mentions_the_settings_or_the_migration_cli(self):
        files = [SKILL / "SKILL.md", SKILL / "scripts" / "completion.py", REPO / "hermes" / "SOUL.md", REPO / "hermes" / "profiles" / "coder" / "SOUL.md",
                 REPO / "docs" / "README.md", REPO / "Makefile", REPO / "scripts" / "apply-dev-workflow.py"]
        for f in files:
            text = f.read_text(encoding="utf-8")
            for needle in ("AOK_REQUIRE_DEV_TEST_RUN", "AOK_TEST_BACKEND", "agent_ops_kit.dev_test",
                           "body-plan", "dev-test-mode.md", "dev_test_mode.py", "test_dev_test_mode.py",
                           "Dev-test-mode: compose", "retired Dev-test-mode", "retired `Dev-test-mode`"):
                self.assertNotIn(needle, text, f"{f}: {needle}")
        # workflow.py names the obsolete settings once each, only to refuse them.
        text = (SKILL / "scripts" / "workflow.py").read_text(encoding="utf-8")
        self.assertEqual(wf.OBSOLETE_ENV, ("AOK_REQUIRE_DEV_TEST_RUN", "AOK_TEST_BACKEND"))
        self.assertEqual(wf.OBSOLETE_CONFIG, ("agent_ops_kit", "dev_test"))
        for needle in ("AOK_REQUIRE_DEV_TEST_RUN", "AOK_TEST_BACKEND"):
            self.assertEqual(text.count(needle), 1, needle)
        for needle in ("body-plan", "dev_test_mode.py", "Dev-test-mode: compose", "retired Dev-test-mode"):
            self.assertNotIn(needle, text)

    def test_no_tracked_file_mentions_the_removed_tool(self):
        """Every tracked file, not a list: only this test, the removal note and (for the obsolete
        setting names it refuses) workflow.py may name the removed pieces."""
        import subprocess
        files = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z"], capture_output=True, check=True,
                               text=True).stdout.split("\0")
        me = "scripts/tests/test_dev_test_mode_retired.py"
        note = "docs/dev-test-removal.md"
        wfp = "hermes/skills/kanban-workflow/scripts/workflow.py"
        allowed = {"dev_test_run": {me, note}, "devtest": {me, note}, "dev-test-runner": {me, note},
                   "dev_test_tool": {me, note}, "AOK_REQUIRE_DEV_TEST_RUN": {me, note, wfp},
                   "AOK_TEST_BACKEND": {me, note, wfp}, "dev_test:": {me, note, wfp},
                   "agent_ops_kit.dev_test": {me, note, wfp}}
        hits = []
        for rel in filter(None, files):
            path = REPO / rel
            if not path.is_file():
                continue
            text = path.read_bytes().decode("utf-8", "replace")
            if rel == wfp:  # the obsolete env names contain "dev_test_run"; only they may
                text = text.replace("AOK_REQUIRE_DEV_TEST_RUN", "AOK_REQUIRE_<x>")
            for needle, ok in allowed.items():
                if rel not in ok and needle.lower() in text.lower():
                    hits.append(f"{rel}: {needle}")
        self.assertEqual(hits, [])

    def test_no_legacy_set_counts_a_fourth_patch(self):
        import subprocess
        out = subprocess.run(["git", "-C", str(REPO), "grep", "-n", "-E", "0001(–|-|\\.\\.)0004"],
                             capture_output=True, text=True).stdout
        self.assertEqual(out, "")

    def test_rollout_helper_no_longer_deploys_the_module(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("apply_dev_workflow_t", REPO / "scripts" / "apply-dev-workflow.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod  # its dataclasses resolve their module
        self.addCleanup(sys.modules.pop, spec.name, None)
        spec.loader.exec_module(mod)
        self.assertNotIn("scripts/dev_test_mode.py", mod.SKILL_FILES)
        for rel in mod.SKILL_FILES:
            self.assertTrue((SKILL / rel).is_file(), rel)

    def test_capabilities_take_no_mode(self):
        import inspect
        self.assertNotIn("dev_test_mode", inspect.signature(cp.detect_capabilities).parameters)


class RemovedCliTest(tk.StateDirMixin, unittest.TestCase):
    def test_intake_flag_and_body_plan_are_unknown(self):
        fake = tk.FakeHermes()
        code, _, err = run_cli(["intake", "--title", "T", "--repo", tk.REPO_URL, "--lane", "mac", "--key", "k",
                                "--dev-test-mode", "compose"], fake)
        self.assertEqual(code, 2)
        self.assertIn("--dev-test-mode", err)
        self.assertEqual((fake.shows, fake.native_calls), ({}, []))
        tk.graph(fake)
        before = bodies(fake)
        code, _, err = run_cli(["dev-test-mode", "body-plan", "t_1", "--mode", "compose"], fake)
        self.assertEqual(code, 2)
        self.assertIn("invalid choice", err)
        self.assertEqual(bodies(fake), before)
        for argv in (["completion", "capabilities", "--repo-dir", ".", "--dev-test-mode", "compose"],
                     ["completion", "evidence", "t_1", "--repo-dir", ".", "--kind", "test", "--result", "pass",
                      "--backend", "compose"]):
            code, _, err = run_cli(argv, fake)
            self.assertEqual(code, 2, (argv, err))
            self.assertIn("unrecognized arguments", err)
            self.assertNotIn("retired", err)
        self.assertEqual(bodies(fake), before)


# ------------------------------------------------------------ defaults ---

class DefaultRenderTest(unittest.TestCase):
    def test_only_steps_three_and_seven_change(self):
        self.assertEqual(hashlib.sha256(OLD_DB_TEST_STEP.encode()).hexdigest(), DEFAULT_DIGESTS["db"])
        self.assertEqual(hashlib.sha256(OLD_SCANNER_RECOVERY.encode()).hexdigest(), DEFAULT_DIGESTS["scan"])
        self.assertNotEqual(wf.DB_TEST_STEP, OLD_DB_TEST_STEP)
        self.assertNotEqual(wf.SCANNER_RECOVERY, OLD_SCANNER_RECOVERY)
        for co in ("", "/opt/repos/app"):
            c = ctx(co)
            code = wf.code_body(c, 2, "the ask", "fix it")
            self.assertNotIn("Dev-test-mode", code)
            self.assertEqual(code.count(wf.DB_TEST_STEP), 1)
            self.assertIn(wf.SCANNER_RECOVERY, code)
            self.assertIn(f"completion capabilities --repo-dir {co or '~/hermes-work/'}", code)
            self.assertEqual(digest(code.replace(wf.DB_TEST_STEP, OLD_DB_TEST_STEP)
                                    .replace(wf.SCANNER_RECOVERY, OLD_SCANNER_RECOVERY)), DEFAULT_DIGESTS["code" + co])
            self.assertEqual(digest(wf.round_body(c, 1, "t_1", "the ask")), DEFAULT_DIGESTS["round" + co])
            self.assertEqual(digest(wf.review_body(c, 1, "t_1", "t_4", "0" * 40, "the ask")),
                             DEFAULT_DIGESTS["review" + co])


class DatabaseTestPromptTest(unittest.TestCase):
    """Step 3 keeps the database precautions and the evidence rule; no removed tool is named."""

    def test_step_three_keeps_precautions_without_forcing_dev_test_run(self):
        flat = " ".join(wf.DB_TEST_STEP.split())
        for text in ("isolated, disposable test database", "the repository's own test setup",
                     "never production", "never production credentials",
                     "never put a database URL or a credential file on a terminal command line",
                     "never read that file", "exact command, its exit code and the pass/fail/skip counts",
                     "completion evidence"):
            self.assertIn(text, flat)
        for text in ("kanban_block", "only through", "not among your tools", "do not assume", "compose",
                     "dev_test_run"):
            self.assertNotIn(text, flat)
        self.assertNotIn("dev_test_run", wf.SCANNER_RECOVERY)
        flat7 = " ".join(wf.SCANNER_RECOVERY.split())
        for text in ("not a blocker when an approved equivalent exists", "make that call once as a new request",
                     "Never retry the rejected command", "missing <the capability>"):
            self.assertIn(text, flat7)

    def test_no_prompt_forces_dev_test_run_or_blocks_on_its_absence(self):
        for f in PROMPT_FILES:
            text = f.read_text(encoding="utf-8")
            for needle in FORCING:
                self.assertNotIn(needle, text, f"{f}: {needle}")
        skill = (SKILL / "SKILL.md").read_text(encoding="utf-8")
        flat = " ".join(skill.split())
        self.assertNotIn("refuses until you tried it", flat)  # that came from the removed runtime patch
        self.assertIn("isolated, disposable test database", flat)
        self.assertIn("Never put a database URL or a credential file on a terminal command line", flat)
        for soul in ("hermes/SOUL.md", "hermes/profiles/coder/SOUL.md"):
            text = (REPO / soul).read_text(encoding="utf-8")
            self.assertIn("RECOVERY:", text, soul)  # scanner recovery stays
        soul = " ".join((REPO / "hermes" / "SOUL.md").read_text(encoding="utf-8").split())
        self.assertIn("isolated, disposable test database", soul)
        self.assertIn("never a terminal command with a database URL or credential file", soul)

    def test_capabilities_name_an_isolated_database_not_a_dev_test_run_profile(self):
        with tempfile.TemporaryDirectory(prefix="caps-db-") as root:
            Path(root, "migrations").mkdir()
            need = " ".join(cp.detect_capabilities(root)["approved_capabilities_needed"])
        self.assertIn("isolated, disposable test database", need)
        self.assertIn("never production data or credentials", need)
        self.assertIn("never a database URL or credential file on a command line", need)
        self.assertNotIn("dev_test_run", need)


class ObsoleteSettingsTest(CleanHome, unittest.TestCase):
    """The removed settings are refused loudly, before any board access; unrelated keys are not."""

    INTAKE = ["intake", "--title", "Build the iPad app", "--repo", tk.REPO_URL, "--lane", "mac", "--lane",
              "windows", "--key", "k", "--body", "full ask"]

    def refused(self, where, extra_env=None):
        """Every kind of command exits 3 naming *where*; no native board call is made."""
        fake = tk.FakeHermes()
        with mock.patch.dict(os.environ, extra_env or {}):
            for argv in (self.INTAKE, ["status", "t_1"], ["advance", "t_4"],
                         ["completion", "capabilities", "--repo-dir", self.root],
                         ["completion", "block-check", "t_1", "--reason", "dependency: t_9 first"]):
                code, out, err = run_cli(argv, fake)
                said = err + (out if isinstance(out, str) else json.dumps(out or {}))
                self.assertEqual(code, 3, (argv, said))
                self.assertIn("obsolete setting", said, argv)
                self.assertIn(where, said, argv)
                self.assertIn("removed", said, argv)
        self.assertEqual((fake.shows, fake.native_calls), ({}, []))

    def test_clean_home_renders_the_default_cards(self):
        fake = tk.FakeHermes()
        tk.graph(fake)
        for tid, body in bodies(fake).items():
            self.assertNotIn("Dev-test-mode", body, tid)
            self.assertNotIn("dev_test_run", body, tid)
        with mock.patch.dict(os.environ, {"HERMES_HOME": str(self.profile)}):
            again = tk.FakeHermes()
            tk.graph(again)
        self.assertEqual(bodies(again), bodies(fake))

    def test_environment_names_refused_in_any_case_and_value(self):
        for name in ("AOK_REQUIRE_DEV_TEST_RUN", "AOK_TEST_BACKEND", "aok_test_backend"):
            for value in ("compose", "dev_test_run", "true", ""):
                with self.subTest(name=name, value=value):
                    self.refused(name, {name: value})

    def test_root_config_block_refused(self):
        Path(self.root, "config.yaml").write_text(CLEAN_CONFIG.replace("agent_ops_kit:\n  other: 1\n", "")
                                                  + OLD_BLOCK)
        self.refused("agent_ops_kit.dev_test")
        self.refused(str(Path(self.root, "config.yaml")))

    def test_profile_home_reads_its_own_and_the_root_config(self):
        os.environ["HERMES_HOME"] = str(self.profile)
        Path(self.profile, "config.yaml").write_text("agent_ops_kit: {dev_test: {backend: compose}}\n")
        self.refused(str(self.profile / "config.yaml"))
        Path(self.profile, "config.yaml").write_text(CLEAN_CONFIG)
        Path(self.root, "config.yaml").write_text("model: x\n" + OLD_BLOCK.replace("  dev_test:", "  'dev_test':"))
        self.refused(str(Path(self.root, "config.yaml")))

    def test_lookalike_keys_are_not_obsolete(self):
        for text in (CLEAN_CONFIG, "terminal:\n  dev_test: x\n", "agent_ops_kit:\n  nested:\n    dev_test: 1\n",
                     "agent_ops_kit_dev_test: 1\n", "agent_ops_kit: # dev_test was here\n  other: 1\n",
                     "agent_ops_kit: {other: dev_test_x}  # dev_test\n",
                     # flow style: only a direct key of the agent_ops_kit mapping counts, never a
                     # nested key, a quoted string, a list item or a scalar value
                     "agent_ops_kit: {other: {dev_test: 1}}\n", 'agent_ops_kit: {note: "dev_test"}\n',
                     "agent_ops_kit: {note: 'a, dev_test: b'}\n", "agent_ops_kit: {x: [dev_test]}\n",
                     "agent_ops_kit: 'dev_test is gone'\n", "agent_ops_kit: dev_test\n",
                     "agent_ops_kit: [dev_test]\n", "agent_ops_kit:\n  note: {dev_test: 1}\n",
                     "agent_ops_kit: {other: {a: 1,\n  dev_test: 2}}\n"):
            with self.subTest(text=text):
                Path(self.root, "config.yaml").write_text(text)
                code, _, err = run_cli(["completion", "capabilities", "--repo-dir", self.root], tk.FakeHermes())
                self.assertEqual(code, 0, err)


    def test_flow_and_bom_spellings_refused(self):
        for text in ("agent_ops_kit: {dev_test: {backend: compose}}\n", "agent_ops_kit: {'dev_test': 1}\n",
                     'agent_ops_kit: { other: 1, "dev_test" : {backend: compose} }\n',
                     "agent_ops_kit: {other: [1, 2],\n  dev_test: {backend: compose}}\n",
                     "\ufeffagent_ops_kit:\n  dev_test:\n    backend: compose\n",
                     "\ufeffagent_ops_kit: {dev_test: 1}\n"):
            with self.subTest(text=text):
                Path(self.root, "config.yaml").write_text(text, encoding="utf-8")
                self.refused(str(Path(self.root, "config.yaml")))


    def test_every_yaml_spelling_of_the_setting_refused(self):
        """The config is read by a YAML loader, so every legitimate YAML spelling of
        agent_ops_kit.dev_test counts, not only the ones a line scanner knows."""
        for text in ('agent_ops_kit: {"dev_test":1}\n', "agent_ops_kit: {dev_test}\n",
                     "agent_ops_kit: {a: 1, dev_test}\n", "agent_ops_kit: &a {dev_test: 1}\n",
                     "agent_ops_kit: !!map {dev_test: 1}\n", "agent_ops_kit: {? dev_test : 1}\n",
                     "agent_ops_kit:\n  {dev_test: 1}\n", "agent_ops_kit:\n  ? dev_test\n  : 1\n",
                     "agent_ops_kit:\n  !!str dev_test: 1\n", "? agent_ops_kit\n: {dev_test: 1}\n",
                     "base: &b {dev_test: 1}\nagent_ops_kit:\n  <<: *b\n  other: 2\n",
                     "agent_ops_kit:\n  dev_test: null\n", "agent_ops_kit: {dev_test: ~}\n"):
            with self.subTest(text=text):
                Path(self.root, "config.yaml").write_text(text, encoding="utf-8")
                self.refused(str(Path(self.root, "config.yaml")))
                self.refused("agent_ops_kit.dev_test")

    def test_duplicate_keys_refused_like_hermes(self):
        """Hermes' own config loader rejects duplicate mapping keys, so a duplicate is invalid
        config here too (never "the later one wins" or "the first one wins")."""
        for text in ("agent_ops_kit: {}\nagent_ops_kit:\n  dev_test: 1\n",
                     "agent_ops_kit:\n  dev_test: 1\nagent_ops_kit: {}\n",
                     "model: a\nmodel: b\n", "agent_ops_kit: {other: 1, other: 2}\n"):
            with self.subTest(text=text):
                Path(self.root, "config.yaml").write_text(text)
                self.refused(str(Path(self.root, "config.yaml")))
                code, _, err = run_cli(["status", "t_1"], tk.FakeHermes())
                self.assertIn("duplicate key", err)

    def test_merge_key_overridden_by_an_explicit_key_is_not_a_duplicate(self):
        Path(self.root, "config.yaml").write_text("base: &b {x: 1}\nagent_ops_kit:\n  <<: *b\n  x: 2\n")
        code, _, err = run_cli(["completion", "capabilities", "--repo-dir", self.root], tk.FakeHermes())
        self.assertEqual(code, 0, err)

    def test_empty_and_non_mapping_configs_hold_no_setting(self):
        for text in ("", "# only a comment\n", "---\n", "[a, b]\n", "just a string\n"):
            with self.subTest(text=text):
                Path(self.root, "config.yaml").write_text(text)
                code, _, err = run_cli(["completion", "capabilities", "--repo-dir", self.root], tk.FakeHermes())
                self.assertEqual(code, 0, err)

    def test_invalid_or_unreadable_config_refused_without_its_contents(self):
        """A config that cannot be checked is never treated as absent; the refusal names the
        file and the error kind but never echoes file contents (they may hold secrets)."""
        secret = "sk-SECRET-should-not-leak"
        cfg = Path(self.root, "config.yaml")
        for text in (f"agent_ops_kit: [{secret}\n", f"a: 1\n  b: {secret}\n",
                     f"k: {secret}\n---\nk: 2\n", f"x: *undefined_{secret}\n", f"x: !!python/name:os.{secret} 1\n",
                     b"model: \xff\xfe " + secret.encode() + b"\n"):
            with self.subTest(text=text):
                cfg.write_bytes(text if isinstance(text, bytes) else text.encode())
                self.refused(str(cfg))
                for argv in (["status", "t_1"], ["release", "t_1", "--repo-dir", self.root]):
                    _, out, err = run_cli(argv, tk.FakeHermes())
                    said = err + (out if isinstance(out, str) else json.dumps(out or {}))
                    self.assertNotIn(secret, said)
                    self.assertNotIn("SECRET", said)
                    self.assertIn("cannot", said)
        cfg.unlink()
        cfg.mkdir()  # unreadable as a file
        self.refused(str(cfg))

    def test_missing_yaml_loader_refused_only_when_a_config_exists(self):
        with mock.patch.dict(sys.modules, {"yaml": None}):
            self.refused("PyYAML")
            Path(self.root, "config.yaml").unlink()
            Path(self.profile, "config.yaml").unlink()
            code, _, err = run_cli(["completion", "capabilities", "--repo-dir", self.root], tk.FakeHermes())
            self.assertEqual(code, 0, err)  # nothing to check: the loader is never imported


class TestHarnessIsolationTest(unittest.TestCase):
    """The shared StateDirMixin hands every workflow test a clean throwaway HERMES_HOME and no
    removed environment name, whatever the ambient process environment holds."""

    def test_state_dir_mixin_ignores_the_ambient_home_and_environment(self):
        dirty = tempfile.mkdtemp(prefix="dirty-hermes-home-")
        self.addCleanup(shutil.rmtree, dirty, True)
        Path(dirty, "config.yaml").write_text("agent_ops_kit:\n  dev_test:\n    backend: compose\n")

        class Probe(tk.StateDirMixin, unittest.TestCase):
            def runTest(self):
                pass

        with mock.patch.dict(os.environ, {"HERMES_HOME": dirty, "AOK_TEST_BACKEND": "compose",
                                          "aok_require_dev_test_run": "1"}):
            probe = Probe()
            probe.setUp()
            try:
                self.assertNotEqual(os.environ.get("HERMES_HOME"), dirty)
                self.assertEqual(wf.obsolete_settings(), [])
            finally:
                probe.doCleanups()
            self.assertEqual(os.environ["HERMES_HOME"], dirty)  # restored afterwards


class ReleaseWithObsoleteSettingTest(CleanHome, tc.Coordinator, unittest.TestCase):
    """release only gives this run's lease back: an obsolete setting is reported, never strands it."""

    def test_release_runs_and_names_the_setting(self):
        with mock.patch.dict(os.environ, {"AOK_TEST_BACKEND": "compose"}):
            code, out, err = run_cli(["release", "t_1", "--repo-dir", self.co], self.fake)
            self.assertEqual(code, 0, (out, err))
            self.assertEqual(out["status"], "released", out)
            self.assertIn("AOK_TEST_BACKEND", err)
            self.assertIn("obsolete setting", err)
            code, _, err = run_cli(["preflight", "t_1", "--repo-dir", self.co], self.fake)
            self.assertEqual(code, 3, err)  # every other command still refuses

    def test_release_runs_when_the_config_cannot_be_checked(self):
        Path(self.root, "config.yaml").write_text("agent_ops_kit: [\n")
        code, out, err = run_cli(["release", "t_1", "--repo-dir", self.co], self.fake)
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(out["status"], "released", out)
        self.assertIn("cannot", err)
        self.assertIn(str(Path(self.root, "config.yaml")), err)


class DefaultCoordinatorTest(CleanHome, tc.Coordinator, unittest.TestCase):
    """A default --checkout card with a database stack."""

    def test_default_completion_unchanged_and_backend_flag_unknown(self):
        code, out, _ = run_cli(["completion", "status", "t_1", "--repo-dir", self.co], self.fake)
        self.assertEqual(code, 0, out)
        self.assertNotIn("dev_test_mode", out)
        self.understand_and_plan()
        self.implement()
        rec = self.ev("pass", check="unit")[1]["record"]
        self.assertNotIn("backend", rec)
        before = len(wf.completion_records(wf.request_cards(self.fake, "t_1")))
        log = Path(self.tmp, "db.log")
        log.write_text("ok\n")
        code, out, err = run_cli(["completion", "evidence", "t_1", "--repo-dir", self.co, "--kind", "test",
                                  "--check", "db-tests", "--backend", "compose", "--result", "pass", "--command",
                                  "go test ./...", "--exit", "0", "--passed", "1", "--log", str(log)], self.fake)
        self.assertEqual(code, 2, (out, err))
        self.assertIn("unrecognized arguments: --backend", err)
        self.assertEqual(len(wf.completion_records(wf.request_cards(self.fake, "t_1"))), before)
        # block-check is unchanged: a capability stop is still accepted when a worker proposes one.
        code, _ = self.w("block-check", reason="capability: go test ./internal/db; scanner rejected the database "
                                               "URL; missing an approved isolated test database")
        self.assertEqual(code, 0)

    def test_capabilities(self):
        Path(self.co, "db", "migrations").mkdir(parents=True)
        code, out, _ = run_cli(["completion", "capabilities", "--repo-dir", self.co], self.fake)
        self.assertEqual(code, 0)
        self.assertNotIn("dev_test_mode", out)
        self.assertIn("isolated, disposable test database", " ".join(out["approved_capabilities_needed"]))


# ------------------------------------------------------- legacy cards ---

class LegacyGraphTest(tk.StateDirMixin, unittest.TestCase):
    """A leftover `Dev-test-mode:` header line is an unknown field: no refusal, no special path."""

    def test_next_round_opens_for_every_legacy_value(self):
        for value in LEGACY_VALUES:
            for legacy in (("t_1", "t_4"), ("t_1",), ("t_4",)):
                with self.subTest(value=value, legacy=legacy):
                    fake = tk.FakeHermes()
                    tk.graph(fake)
                    for tid in legacy:
                        make_legacy(fake, tid, value)
                    tk.push(fake)
                    for tid in ("t_2", "t_3"):
                        tk.validate(fake, tid, tk.evidence("fail", sha=tk.SHA, task=tid))
                    code, out, err = run_cli(["advance", "t_4"], fake)
                    self.assertEqual(code, 0, (out, err))
                    self.assertNotIn("retired", err)
                    (code2,) = fake.by_title("[code 2]")
                    self.assertNotIn("Dev-test-mode", fake.body(code2))
                    self.assertIn(wf.DB_TEST_STEP, fake.body(code2))

    def test_review_verdict_same_as_a_default_card(self):
        def verdict(legacy):
            fake = tk.FakeHermes()
            tk.graph(fake)
            tk.push(fake)
            for tid in ("t_2", "t_3"):
                tk.validate(fake, tid, tk.evidence("pass"))
            review = nw.advance("t_4", fake)[1]["metadata"]["next"]["review"]
            fake.finish("t_4")
            if legacy:
                make_legacy(fake, review, "compose")
            fake.claim(review)
            code, _, err = run_cli(["verdict", review, "changes", "--reason", "fix it"], fake)
            return code, err.replace(review, "<review>")

        default, legacy = verdict(False), verdict(True)
        self.assertNotIn("retired", legacy[1])
        self.assertEqual(legacy, default)

    def test_rediscovery_reports_a_plain_mismatch_and_rewrites_nothing(self):
        fake = tk.FakeHermes()
        tk.graph(fake)
        legacy = make_legacy(fake, "t_1", "compose")
        cards = set(fake.shows)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = tk.converge_main(["intake", "--title", "Build the iPad app", "--repo", tk.REPO_URL, "--lane",
                                     "mac", "--lane", "windows", "--key", "k", "--body", "full ask"], fake)
        self.assertEqual(code, 4, (out.getvalue(), err.getvalue()))  # the body differs: board-mismatch
        said = out.getvalue() + err.getvalue()
        self.assertIn("body differs", said)
        self.assertNotIn("retired", said)
        self.assertEqual(set(fake.shows), cards)
        self.assertEqual(fake.body("t_1"), legacy)


class LegacyCoordinatorTest(tk.CheckoutRepo, unittest.TestCase):
    """A historical --checkout code card whose header records Dev-test-mode acts like a default card."""

    VALUE = "compose"

    def setUp(self):
        super().setUp()
        self.intake("--checkout", self.co)
        self.git("checkout", "-b", tc.BRANCH, cwd=self.co)

    def outcomes(self):
        log = Path(self.tmp, "db.log")
        log.write_text("ok\n")
        res = []
        for argv in (["completion", "status", "t_1", "--repo-dir", self.co],
                     ["preflight", "t_1", "--repo-dir", self.co],
                     ["completion", "block-check", "t_1", "--reason", "capability: missing an isolated test database"],
                     ["record-sha", "t_1", "--repo-dir", self.co, "--notes", "x"],
                     ["release", "t_1", "--repo-dir", self.co]):
            code, out, err = run_cli(argv, self.fake)
            self.assertNotIn("retired", err, argv)
            self.assertNotIn("Dev-test-mode", err, argv)
            res.append((argv[0], argv[1], code))
        return res

    def test_same_outcomes_as_a_default_card(self):
        default = self.outcomes()
        self.doCleanups()  # a fresh board, checkout and state dir
        self.setUp()
        legacy = make_legacy(self.fake, "t_1", self.VALUE)
        self.assertEqual(self.outcomes(), default)
        self.assertEqual(self.fake.body("t_1"), legacy)  # never rewritten


class LegacyOtherValueCoordinatorTest(LegacyCoordinatorTest):
    VALUE = "bogus"


if __name__ == "__main__":
    unittest.main()
