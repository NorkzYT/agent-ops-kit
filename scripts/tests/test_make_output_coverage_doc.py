"""docs/make-output-coverage.md must not drift from the Makefile and the producer scripts.

Offline and read-only: parses the Makefile, CI workflow, the doc and script sources and runs no
test it names, so being one of the steps of `make test-make-ui` it checks does not make it depend
on its own result. The doc checks read files only, never git history: coverage entries are named
by feature, not commit hash, because feature commits stop being ancestors of HEAD after a squash
or rebase merge and are missing from shallow clones and exported trees. The only subprocesses are
in LandedCoverageHistoryTest, which builds a throwaway local git repo to prove that.
The exact target-name check lives in test_make_ui.CoverageInventoryTest; this file checks
the substantive claims around it.
"""
import re
import io
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DOC = REPO / "docs" / "make-output-coverage.md"
MAKEFILE = REPO / "Makefile"
CI = REPO / ".github" / "workflows" / "ci.yml"
# A producer that styles its human output uses one of these (term_style.py, the lifecycle
# helper, or capability-plan.py's embedded copy of the rule).
STYLE_MARKERS = ("term_style", "want_color")


def doc_text():
    return DOC.read_text()


def section(title):
    return doc_text().split(f"\n## {title}\n", 1)[1].split("\n## ", 1)[0]


def recipes():
    """{target: recipe text} for every rule line `a b: ...` followed by tab-indented lines."""
    out, current = {}, []
    for line in MAKEFILE.read_text().splitlines():
        m = re.match(r"([A-Za-z0-9][A-Za-z0-9_. -]*):(?!=)", line)
        if m:
            current = m.group(1).split()
            for t in current:
                out[t] = ""
        elif line.startswith("\t") and current:
            for t in current:
                out[t] += line + "\n"
        elif not line.startswith("\t"):
            current = []
    return out


def styled(script):
    path = REPO / "scripts" / script
    return path.is_file() and any(m in path.read_text() for m in STYLE_MARKERS)


def inventory_rows():
    """(target, class, producer) for every per-target table that has a Producer column."""
    rows, header = [], None
    for line in section("Per-target inventory").splitlines():
        if re.fullmatch(r"\|[-| ]+\|", line.strip()):
            continue
        if not line.startswith("| "):
            header = None
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if cells[0] == "Target":
            header = cells
            continue
        if header is None or set(cells[0]) <= set("-") or "Producer" not in header or "Class" not in header:
            continue
        for name in cells[0].split(","):
            rows.append((name.strip().strip("`"), cells[header.index("Class")], cells[header.index("Producer")]))
    return rows


LANDED = "Landed coverage on this branch"
# A commit-hash-like token: 7-40 lowercase hex with at least one digit and one letter, so
# hex-only words ("decade") and decimal numbers (dates, counts) are not mistaken for hashes.
HASH = re.compile(r"\b(?=[0-9a-f]*[0-9])(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b")


def landed_entries(text):
    """[(heading, body)] for each top-level `- **...**` entry of the landed coverage section."""
    body = text.split(f"\n## {LANDED}\n", 1)[1].split("\n## ", 1)[0]
    parts = re.split(r"^- \*\*(.+?)\*\*", body, flags=re.M)
    return [(parts[i].strip().rstrip("."), parts[i + 1]) for i in range(1, len(parts), 2)]


def landed_problems(root):
    """Problems in <root>/docs/make-output-coverage.md's landed entries, from files alone."""
    problems = []
    entries = landed_entries((root / "docs" / "make-output-coverage.md").read_text())
    if len(entries) < 10:
        problems.append(f"only {len(entries)} landed entries found")
    for heading, body in entries:
        for token in HASH.findall(heading + body):
            problems.append(f"{heading}: cites commit hash {token}; name the feature instead")
        verified = body.split("*Verified:*", 1)
        if len(verified) == 1:
            if "**Partial:**" not in body:
                problems.append(f"{heading}: neither *Verified:* nor **Partial:**")
            continue
        names = re.findall(r"`(test_[\w]+\.(?:py|sh))`", verified[1])
        # Tests outside scripts/ (e.g. a tool's Node suite) are cited by repo-relative path.
        paths = re.findall(r"`((?:[\w.-]+/)+[\w.-]*test[\w.-]*\.(?:py|sh|mjs|js))`", verified[1])
        if not names and not paths:
            problems.append(f"{heading}: *Verified:* names no test file")
        for name in names:
            if not any((root / "scripts" / d / name).is_file() for d in ("tests", ".")):
                problems.append(f"{heading}: *Verified:* names missing {name}")
        for path in paths:
            if ".." in Path(path).parts or not (root / path).is_file():
                problems.append(f"{heading}: *Verified:* names missing {path}")
    return problems


# A landed entry saying its test is not (yet) run by `make test-make-ui`, matched across line wraps.
UNWIRED = re.compile(r"\bnot (?:yet )?(?:a step of|wired into|part of|run by) `make test-make-ui`"
                     r"|\bnot (?:yet )?wired into any make target", re.I)


def unwired_claims(text, selected):
    """Landed entries saying a test-make-ui step is unwired. A claim is about the test file named
    last before it in the entry ("`test_x.py` (that file is not run by ...)"), so a true note
    about some other, unselected file is not flagged."""
    out = []
    for heading, body in landed_entries(text):
        flat = " ".join(body.split())
        for m in UNWIRED.finditer(flat):
            named = re.findall(r"`(test_[\w]+\.(?:py|sh))`", flat[:m.start()])
            if named and named[-1] in selected:
                out.append((heading, named[-1]))
    return out


def test_make_ui_selected():
    recipe = recipes()["test-make-ui"]
    return re.findall(r"-p '([^']+)'", recipe) + re.findall(r"bash scripts/(\S+\.sh)", recipe)


class CoverageDocDriftTest(unittest.TestCase):
    def test_stated_target_count_matches_makefile(self):
        m = re.search(r"the Makefile \((\d+) targets\)", doc_text())
        self.assertIsNotNone(m, "the Basis line must state the target count")
        self.assertEqual(int(m.group(1)), len(recipes()))

    def test_checks_names_exactly_the_files_test_make_ui_selects(self):
        recipe = recipes()["test-make-ui"]
        selected = re.findall(r"-p '([^']+)'", recipe) + re.findall(r"bash scripts/(\S+\.sh)", recipe)
        self.assertTrue(selected)
        checks = section("Checks").split("The `doc2md.py` colour tests", 1)[0]
        for name in selected:
            with self.subTest(name=name):
                where = REPO / "scripts" / ("tests" if name.startswith("test_") and name.endswith(".py") else "") / name
                self.assertTrue(where.is_file(), f"test-make-ui selects missing {where}")
                self.assertIn(f"`{name}`", checks)
        named = set(re.findall(r"`(test_[\w]+\.(?:py|sh))`", checks))
        self.assertEqual(sorted(named - set(selected)), [], "Checks names files test-make-ui does not run")
        for stale in ("find no tests", "arrive with", "not by `make test-make-ui`"):
            self.assertNotIn(stale, checks)
        # A spelled-out step count ("fifteen steps") must equal the recipe's step count.
        words = "one two three four five six seven eight nine ten eleven twelve thirteen fourteen " \
                "fifteen sixteen seventeen eighteen nineteen twenty twenty-one twenty-two".split()
        for word in re.findall(r"\b([\w-]+) steps in that order", checks):
            with self.subTest(count=word):
                self.assertIn(word, words, "step count must be spelled out")
                self.assertEqual(words.index(word) + 1, len(selected))

    def test_proxy_sync_entry_does_not_claim_unwired(self):
        # Regression: the proxy sync entry kept "Not yet a step of `make test-make-ui`" after the
        # recipe gained the step.
        name = "test_proxy_sync_upstream_colour.py"
        selected = test_make_ui_selected()
        self.assertIn(name, selected)
        entries = [(h, b) for h, b in landed_entries(doc_text()) if h == "Claude proxy upstream sync outcomes"]
        self.assertEqual(len(entries), 1, "the proxy upstream sync landed entry must exist once")
        heading, body = entries[0]
        self.assertIn(f"`{name}`", body.split("*Verified:*", 1)[1])
        self.assertIsNone(UNWIRED.search(" ".join(body.split())), f"{heading} claims {name} is unwired")
        self.assertNotIn(heading, [h for h, _ in unwired_claims(doc_text(), selected)])

    def test_landed_entries_do_not_claim_selected_tests_unwired(self):
        self.assertEqual(unwired_claims(doc_text(), test_make_ui_selected()), [])

    def test_unwired_claim_detector_flags_wrapped_stale_sentence(self):
        entries = "".join(f"- **Feature {i}.** Painted.\n  *Verified:* `test_f{i}.py`.\n" for i in range(3))
        entries += ("- **Sync.** Painted.\n  *Verified:* `test_sync.py` (stubs). Not yet a step of\n"
                    "  `make test-make-ui`; see Checks.\n"
                    "- **Other.** Painted.\n  *Verified:* `test_other.py`. Not yet a step of\n"
                    "  `make test-make-ui`.\n"
                    "- **Aside.** Painted.\n  *Verified:* `test_f0.py`; also pinned in `test_side.py`\n"
                    "  (that file is not run by `make test-make-ui`).\n")
        text = f"# Doc\n\n## {LANDED}\n\n{entries}\n## Next\n"
        # Flagged only where the claim is about a test the recipe selects.
        self.assertEqual(unwired_claims(text, ["test_sync.py", "test_f0.py"]), [("Sync", "test_sync.py")])
        self.assertEqual(unwired_claims(text, ["test_side.py"]), [("Aside", "test_side.py")])
        self.assertEqual(unwired_claims(text.replace("Not yet a step of\n  `make test-make-ui`; see Checks.", ""),
                                        ["test_sync.py"]), [])

    def test_python_policy_row_names_styled_scripts(self):
        row = next(ln for ln in section("Colour rule and stream policies").splitlines()
                   if ln.startswith("| Python human output"))
        users = row.split("|")[2]
        names = sorted(set(re.findall(r"[\w-]+\.py", users)))
        self.assertTrue(names)
        for name in names:
            with self.subTest(script=name):
                self.assertTrue(styled(name), f"{name} is listed as styled but uses no style helper")

    def test_rows_with_styled_python_producer_do_not_say_none(self):
        rec = recipes()
        checked = 0
        for target, _cls, producer in inventory_rows():
            scripts = re.findall(r"python3 scripts/([\w-]+\.py)", rec.get(target, ""))
            if scripts and all(styled(s) for s in scripts):
                checked += 1
                with self.subTest(target=target):
                    # "none" is allowed only when the row says the mode it runs is the unstyled one.
                    self.assertFalse(producer.startswith("none") and "unstyled" not in producer,
                                     f"{target}: producer {scripts} is styled")
        self.assertGreater(checked, 5)

    def test_json_only_capability_targets_are_structured(self):
        # capability_registry.py validate / capability_compat.py / capability_activation.py check print
        # one JSON object on stdout; workflow.py gate prints human lines that the report card captures.
        rows = {t: c for t, c, _ in inventory_rows()}
        for target in ("capability-validate", "capability-compat", "capability-activation-check"):
            with self.subTest(target=target):
                self.assertTrue(rows[target].startswith("structured"), rows[target])
        self.assertTrue(rows["workflow-gate"].startswith("hybrid"), rows["workflow-gate"])

    def test_marketing_colour_paragraph_matches_test_marketing_video(self):
        recipe = recipes()["test-marketing-video"]
        selected = re.findall(r"-p '([^']+)'", recipe)
        self.assertEqual(selected, ["test_node_marketing_colour.py"])
        self.assertTrue((REPO / "scripts" / "tests" / selected[0]).is_file())
        self.assertNotIn(selected[0], recipes()["test-make-ui"])
        lead = "The HyperFrames render/gate colour tests"
        para = section("Checks").split(lead, 1)
        self.assertEqual(len(para), 2, "Checks must describe the marketing colour tests")
        para = lead + para[1].split("\n\n", 1)[0]
        self.assertIn(f"`{selected[0]}`", para)
        self.assertIn("`make test-marketing-video`", para)
        for step in ("scripts/marketing-video.sh test", "scripts/test_marketing_video.sh"):
            with self.subTest(step=step):
                self.assertIn(step, recipe)
                self.assertIn(f"`{step}`", para)

    def test_ci_guards_node_and_ffmpeg_before_test_marketing_video(self):
        jobs = re.split(r"\n  (?=[\w-]+:\n)", CI.read_text())
        job = [j for j in jobs if "- run: make test-marketing-video" in j]
        self.assertEqual(len(job), 1, "exactly one CI job runs make test-marketing-video")
        before = job[0].split("- run: make test-marketing-video", 1)[0]
        guard = before.rsplit("- name: Require Node >= 22 and ffmpeg", 1)
        self.assertEqual(len(guard), 2, "the Node/ffmpeg guard step must precede make test-marketing-video")
        self.assertIn("process.exit(1)", guard[1])
        self.assertIn("command -v ffmpeg", guard[1])
        self.assertIn("< 22", guard[1])

    def test_landed_entries_name_features_and_existing_tests(self):
        self.assertEqual(landed_problems(REPO), [])

    def test_verified_repo_relative_test_path_must_exist(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            (root / "tools" / "t" / "tests").mkdir(parents=True)
            (root / "tools" / "t" / "tests" / "colour.test.mjs").write_text("")
            entries = "".join(f"- **Feature {i}.** Painted.\n"
                              f"  *Verified:* `tools/t/tests/colour.test.mjs`.\n" for i in range(11))
            entries += "- **Gone.** Painted.\n  *Verified:* `tools/t/tests/gone.test.mjs`.\n"
            (root / "docs" / "make-output-coverage.md").write_text(
                f"# Doc\n\n## {LANDED}\n\n{entries}\n## Next\n")
            self.assertEqual(landed_problems(root),
                             ["Gone: *Verified:* names missing tools/t/tests/gone.test.mjs"])

    def test_hash_pattern_needs_hex_letters_and_digits(self):
        sha = "c12d70048befbb4be7b8e91f0650f66e8c2f458e"
        for token in ("40dec75", "ff225fe0", "c12d700", sha):
            with self.subTest(token=token):
                self.assertEqual(HASH.findall(f"see ({token})."), [token])
        for text in ("20261207", "1234567", "on 2026-12-07 with 1048576 bytes", "decade", "deadbeef",
                     "c12d70", sha + "0", "x40dec75", "40dec75z"):
            with self.subTest(text=text):
                self.assertEqual(HASH.findall(text), [])


def git(cwd, home, *args, ok=(0,), text=True):
    """Run git with no inherited GIT_* state, no user/system config and HOME inside the fixture."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), GIT_CONFIG_GLOBAL=os.devnull,
               GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid",
               GIT_AUTHOR_DATE="2026-01-01T00:00:00Z", GIT_COMMITTER_DATE="2026-01-01T00:00:00Z",
               GIT_TERMINAL_PROMPT="0")
    r = subprocess.run(["git", "-c", "commit.gpgsign=false", "-c", "protocol.file.allow=always",
                        *args], cwd=cwd, env=env, capture_output=True, text=text, timeout=30)
    if r.returncode not in ok:
        err = r.stderr if text else r.stderr.decode(errors="replace")
        raise AssertionError(f"git {args}: rc={r.returncode} {err.strip()}")
    return r


@unittest.skipUnless(shutil.which("git"), "git not installed")
class LandedCoverageHistoryTest(unittest.TestCase):
    """The landed-entry check holds after a squash merge, in a shallow clone and in an export."""

    def write_tree(self, root, heading):
        entries = "".join(f"- **{heading if i == 0 else f'Feature {i}'}.** Painted.\n"
                          f"  *Verified:* `test_a.py`.\n" for i in range(12))
        (root / "docs").mkdir(parents=True, exist_ok=True)
        (root / "scripts" / "tests").mkdir(parents=True, exist_ok=True)
        (root / "scripts" / "tests" / "test_a.py").write_text("")
        (root / "docs" / "make-output-coverage.md").write_text(
            f"# Doc\n\n## {LANDED}\n\n{entries}\n## Next\n")

    def test_squash_shallow_and_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            origin = tmp / "origin"
            origin.mkdir()
            # init + symbolic-ref instead of `init -b` (git 2.28+), so older gits work too.
            git(origin, tmp, "init", "-q")
            git(origin, tmp, "symbolic-ref", "HEAD", "refs/heads/main")
            self.write_tree(origin, "Feature 0")
            git(origin, tmp, "add", "-A")
            git(origin, tmp, "commit", "-qm", "base")
            git(origin, tmp, "checkout", "-qb", "feature")
            for i in range(2):
                (origin / "scripts" / f"step{i}.py").write_text("x\n")
                git(origin, tmp, "add", "-A")
                git(origin, tmp, "commit", "-qm", f"feat {i}")
            feature = git(origin, tmp, "rev-parse", "HEAD").stdout.strip()
            git(origin, tmp, "checkout", "-q", "main")
            git(origin, tmp, "merge", "-q", "--squash", "feature")
            git(origin, tmp, "commit", "-qm", "feat: squashed")
            git(origin, tmp, "branch", "-qD", "feature")
            # The old ancestry check's premise is gone after a squash merge.
            self.assertEqual(git(origin, tmp, "merge-base", "--is-ancestor", feature, "HEAD", ok=(0, 1)).returncode, 1)

            shallow = tmp / "shallow"
            git(tmp, tmp, "clone", "-q", "--depth", "1", origin.as_uri(), str(shallow))
            self.assertEqual(git(shallow, tmp, "rev-parse", "--is-shallow-repository").stdout.strip(), "true")

            export = tmp / "export"
            archive = git(origin, tmp, "archive", "--format=tar", "HEAD", text=False).stdout
            with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
                # Our own archive; the data filter only where this Python has it (3.12+, backports).
                tar.extractall(export, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
            self.assertFalse((export / ".git").exists())

            for root in (origin, shallow, export):
                with self.subTest(tree=root.name):
                    self.assertEqual(landed_problems(root), [])
                    # A heading citing the (now unreachable) feature commit is still flagged. The
                    # full SHA is cited: a 7-char abbreviation can be all decimal, which is exempt.
                    self.write_tree(root, f"Feature 0 ({feature})")
                    self.assertEqual([p for p in landed_problems(root) if feature in p],
                                     [f"Feature 0 ({feature}): cites commit hash {feature}; "
                                      "name the feature instead"])


if __name__ == "__main__":
    unittest.main()
