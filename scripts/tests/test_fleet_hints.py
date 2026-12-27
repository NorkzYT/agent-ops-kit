"""What the check without a model points the reviewer to."""
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fleet_hints
import fleet_session

DONE, REFUSED = dict(output="", exit_code=1, error=None), dict(error="Use read_file instead")
EDIT, TEST, GIT = ("patch", dict(path="a"), dict(success=True)), ("terminal", dict(command="vitest run a"), DONE), (
    "terminal", dict(command="git diff"), DONE)


def session(coder, name, calls):
    """The session database of one worker run, with the columns of Hermes that are read."""
    run = coder / "runs" / name
    run.mkdir(parents=True)
    db = sqlite3.connect(run / "state.db")
    db.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, role TEXT, content TEXT, tool_call_id TEXT, tool_calls TEXT)")
    for number, (tool, args, answer) in enumerate(calls):
        made = json.dumps([dict(id=f"call{number}", function=dict(name=tool, arguments=json.dumps(args)))])
        db.execute("INSERT INTO messages (role, tool_calls) VALUES ('assistant', ?)", (made,))
        db.execute("INSERT INTO messages (role, tool_call_id, content) VALUES ('tool', ?, ?)",
                   (f"call{number}", answer if isinstance(answer, str) else json.dumps(answer)))
    db.commit()
    db.close()


class Hints(unittest.TestCase):
    def hints(self, before, after):
        """The hints for a real Git diff between two sets of files."""
        with tempfile.TemporaryDirectory() as temp:
            for side, files in (("a", before), ("b", after)):
                for name, text in files.items():
                    path = Path(temp, side, name)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(text)
                Path(temp, side).mkdir(exist_ok=True)
            result = subprocess.run(["git", "diff", "--no-index", "--no-ext-diff", "--no-renames", "a", "b"], cwd=temp,
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 1, result.stderr)
        # --no-index writes a/a/name and b/b/name.
        return [hint.removeprefix("a/").removeprefix("b/") for hint in fleet_hints.hints(result.stdout)]

    def test_a_deleted_test_file(self):
        found = self.hints({"tests/test_a.py": "def test_a():\n    assert a() == 1\n", "src/a.py": "a = 1\n"}, {})
        self.assertEqual(found, ["tests/test_a.py: test file deleted",
                                 "tests/test_a.py: test removed or changed: def test_a():",
                                 "tests/test_a.py: assertion removed or changed: assert a() == 1"])

    def test_skip_markers_in_several_languages(self):
        for line in ("it.skip('adds', () => {})", "describe.only('cart', () => {", "test.concurrent.skip('x', f)", "xit('adds', f)",
                     "@pytest.mark.skipif(True)", "@pytest.mark.xfail", "pytest.skip('later')", "@unittest.skip('later')",
                     "@unittest.expectedFailure", "self.skipTest('later')", "t.Skip()", "#[ignore]", "@Disabled"):
            with self.subTest(line=line):
                self.assertEqual(self.hints({"src/a.test.ts": "one\n"}, {"src/a.test.ts": f"one\n  {line}\n"}),
                                 [f"src/a.test.ts:2: skip, only or expected failure added: {line}"])

    def test_removed_and_loosened_assertions(self):
        before = "it('adds', () => {\n  expect(add(1)).toBe(2)\n  expect(add(2)).toBe(3)\n  call()\n})\n"
        after = "it('adds', () => {\n  expect(add(1)).toBeDefined()\n  call()\n})\n"
        self.assertEqual(self.hints({"web/a.spec.ts": before}, {"web/a.spec.ts": after}),
                         [f"web/a.spec.ts: assertion removed or changed: expect(add({n})).toBe({n + 1})" for n in (1, 2)])

    def test_ordinary_work_gives_no_hint(self):
        before = "def test_a():\n    x = 1\n    assert x\n"
        after = "def test_b():\n    assert 1\n\n\ndef test_a():\n    if True:\n        assert x\n    x = 1\n"
        self.assertEqual(self.hints({"tests/test_a.py": before, "src/a.py": "assert a\n"},
                                    {"tests/test_a.py": after, "src/a.py": "items.skip(1)\n"}), [])

    def test_a_line_that_looks_like_a_header_stays_text(self):
        found = self.hints({"tests/a.sql": "-- a/tests/x\n-- assert one\nkeep\n"}, {"tests/a.sql": "++ /dev/null\nkeep\n"})
        self.assertEqual(found, ["tests/a.sql: assertion removed or changed: -- assert one"])

    def test_invisible_and_bidirectional_characters_are_named(self):
        for char, name in (("\u202e", "U+202E RIGHT-TO-LEFT OVERRIDE"), ("\u2066", "U+2066 LEFT-TO-RIGHT ISOLATE"),
                           ("\u200b", "U+200B ZERO WIDTH SPACE"), ("\ufeff", "U+FEFF ZERO WIDTH NO-BREAK SPACE"),
                           ("\U000e0041", "U+E0041 TAG LATIN CAPITAL LETTER A"), ("\u3164", "U+3164 HANGUL FILLER"),
                           ("\x1b", "U+001B control character")):
            with self.subTest(name=name):
                self.assertEqual(self.hints({"src/a.py": "a = 1\n"}, {"src/a.py": f"a = 1\nb = 'x{char}y'\n"}),
                                 [f"src/a.py:2: invisible character added: {name}"])
        self.assertEqual(self.hints({"src/a.py": "a = '\u202e'\nb = 1\n"}, {"src/a.py": "b = 'Grüße, 日本 ✓'\n\tc = 1\n"}), [])

    def test_a_test_after_the_last_edit_is_read_from_the_session(self):
        refused = ("terminal", dict(command="cat a"), REFUSED)
        for calls, expected in (([EDIT, TEST], True), ([TEST, EDIT], False), ([EDIT, TEST, EDIT, GIT, refused], False),
                                ([EDIT, TEST, ("patch", dict(path="a"), REFUSED)], True), ([TEST], None), ([], None),
                                ([EDIT, (*TEST[:2], "<persisted-output>")], True)):
            with self.subTest(calls=calls), tempfile.TemporaryDirectory() as temp:
                session(Path(temp), "20260101-000000-job-aaaaaaaa-7", calls)
                session(Path(temp), "20260101-000001-other-aaaaaaaa-8", [EDIT])
                with patch.object(fleet_session, "CODER", Path(temp)):
                    self.assertIs(fleet_hints.tested(Path("/x/job-aaaaaaaa")), expected)

    def test_all_passes_of_a_worker_count_and_a_broken_session_says_nothing(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(fleet_session, "CODER", Path(temp)):
            tree = Path("/x/job-aaaaaaaa")
            self.assertIsNone(fleet_hints.tested(tree))
            session(Path(temp), "20260101-000000-job-aaaaaaaa-7", [EDIT])
            session(Path(temp), "20260101-000001-job-aaaaaaaa-8", [TEST])
            self.assertIs(fleet_hints.tested(tree), True)
            (Path(temp) / "runs/20260101-000001-job-aaaaaaaa-8/state.db").write_text("no database, but long enough" * 40)
            self.assertIsNone(fleet_hints.tested(tree))

    def test_only_a_missing_test_run_is_a_hint(self):
        self.assertEqual([len(fleet_hints.hints("", value)) for value in (None, True, False)], [0, 0, 1])

    def test_the_form_of_a_task_text(self):
        def unclear(objective="Fix the empty list state", acceptance="Add a regression test and run the web suite"):
            return list(fleet_hints.unclear(dict(objective=objective, acceptance=acceptance)))

        self.assertEqual(unclear(), [])
        self.assertEqual(unclear("Fix the list\n- a <div> in `x`", "Shows 3 rows"), [])
        for item, part in ((dict(acceptance="Fix the empty  list state"), "repeats the objective"),
                           (dict(acceptance="Make it look good"), "names no test"), (dict(objective="Fix it"), "fewer than three"),
                           (dict(objective="Fix the TBD list"), "placeholder: TBD"),
                           (dict(objective="Fix the list <page name>"), "placeholder: <page name>"),
                           (dict(objective="Fix the \u202elist now"), "U+202E RIGHT-TO-LEFT OVERRIDE")):
            with self.subTest(item=item):
                (found,) = unclear(**item)
                self.assertIn(part, found)

    def test_long_lists_and_lines_are_cut(self):
        text = "".join(f"assert {n} == '\x07{'x' * 400}'\n" for n in range(50))
        found = self.hints({"tests/test_a.py": text}, {"tests/test_a.py": "pass\n"})
        self.assertEqual((len(found), found[-1]), (41, "and 10 more"))
        self.assertTrue(all(len(line) <= 240 and line.isprintable() for line in found))


if __name__ == "__main__":
    unittest.main()
