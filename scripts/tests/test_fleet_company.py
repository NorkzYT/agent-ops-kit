from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import fleet_company as company
import fleet_team as team


class Company(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / "sample"
        self.handoffs = self.folder / "managers/handoffs"
        self.handoffs.mkdir(parents=True)
        self.put("state.json", dict(paused=False, tasks={}))
        self.put("managers/team.json", dict(enabled=True, business="Business bot", timezone="UTC"))
        self.put("managers/company.json", dict(enabled=True, timezone="UTC"))
        self.asked = []
        self.ruling = dict(kind="company", decision="Hide it", reason="It fails for customers", options=[])
        self.brief = dict(summary="Good day", directions=[], roadmap=[], release=dict(ready=False, why="Tests", missing=["x"]))
        self.posts = []
        self.consult, self.advice, self.prompts = [], {}, []
        self.shown, self.broken = [], ()  # calls for role pages, and the ones the board refuses
        self.profiles = self.folder.parent / "profiles"
        for item in (patch.object(company.mission, "PROFILES", self.profiles),
                     patch.object(company.board, "ROOT", self.folder.parent / "paperclip"),
                     patch.object(company.board, "api", side_effect=self.post), patch.object(company.mission, "ask", side_effect=self.ask),
                     patch.object(company.time, "time", return_value=1704067200)):  # Monday 00:00 UTC
            item.start()
            self.addCleanup(item.stop)

    def put(self, name, value):
        (self.folder / name).write_text(json.dumps(value))

    def post(self, path, body=None, method=None, timeout=30):
        if path.startswith("agents/"):
            return self.show(path, body, method, timeout)
        self.posts.append((path, body, method))
        return dict(id=f"issue-{len(self.posts)}")

    def show(self, path, body, method, timeout):
        self.shown.append((path, body, method, timeout))
        if any(part in (path, method) for part in self.broken):
            raise OSError("board down")
        return dict(revision=dict(id="revision-7"))

    def page(self, role, passes=1):
        """The last page text the board accepted for a role."""
        for _ in range(passes):
            company.run(self.folder)
        path = f"agents/agent-{role}/instructions-bundle/file"
        return next((body["content"] for url, body, method, _ in reversed(self.shown) if (url, method) == (path, "PUT")), None)

    def link(self, *roles):
        root = self.folder.parent / "paperclip/sample"
        root.mkdir(parents=True, exist_ok=True)
        for role in roles:
            (root / (role + ".json")).write_text(json.dumps(dict(
                company="c", project="p", parent="t", agent="agent-" + role, token="TOKEN-" + role)))

    def install(self, *names):
        for name in names:
            (self.profiles / name).mkdir(parents=True)
            (self.profiles / name / "SOUL.md").write_text(f"# {name}\n\nYou advise on {name}.\n")

    def ask(self, profile, prompt, provider=None, model=None, timeout=600):
        self.prompts.append((profile, prompt))
        if company.CHARTER not in prompt:
            reply = self.advice.get(profile, "Advice of " + profile)
            if isinstance(reply, Exception):
                raise reply
            return reply
        if '{"consult"' in prompt:
            if callable(self.consult):
                return self.consult(prompt)
            return self.consult if isinstance(self.consult, str) else json.dumps(dict(consult=self.consult))
        self.asked.append((profile, provider, model))
        if '{"ask"' in prompt:
            return json.dumps(dict(ask=["product", "cfo", "nobody"]))
        if '{"accept": false, "reason": "..."}' in prompt:
            return json.dumps(dict(accept=True, reason="Tested"))
        if '"kind"' in prompt:
            return json.dumps(self.ruling)
        if '"directions"' in prompt:
            return json.dumps(self.brief)
        return "Advice"

    def request(self, name="engineering-to-ceo-import", body="Show the import?"):
        path = self.handoffs / (name + ".md")
        path.write_text(body)
        return path, path.with_suffix(".reply.md")

    def test_every_role_sees_the_newest_owner_answers(self):
        path = self.folder / "managers/DECISIONS.md"
        rows = [f"| 2030-01-01 | Answer {n} | {'word ' * 30}|\n" for n in range(400)]
        path.write_text("".join(rows[:60]))
        self.assertEqual(company.facts(self.folder)["decisions"], path.read_text())
        path.write_text("".join(rows))
        shown = company.facts(self.folder)["decisions"].splitlines(keepends=True)
        self.assertEqual((shown[0], shown[-1]), ("(older answers left out)\n", rows[-1]))
        self.assertEqual(shown[1:], rows[1 - len(shown):])
        self.assertLess(sum(map(len, shown)), 20100)
        path.unlink()
        self.assertEqual(company.facts(self.folder)["decisions"], "")

    def test_company_decides_and_the_reply_wakes_the_sender(self):
        path, reply = self.request()
        (self.folder / "managers/BACKGROUND.md").write_text("Sells to small shops")
        self.assertEqual(company.facts(self.folder)["background"], "Sells to small shops")
        self.assertEqual(company.run(self.folder)["answered"], [path.name])
        self.assertIn("Decision: Hide it", reply.read_text())
        self.assertIn("Do not ask the owner", reply.read_text())
        self.assertEqual(sorted(a[0] for a in self.asked), ["business", "strategy", "strategy", "strategy"])
        self.assertEqual(self.asked[0][1:], ("claude-hermes", "claude-sonnet-5-6"))
        self.assertEqual(json.loads((self.folder / "managers/owner.json").read_text()), {})
        self.assertIn("Hide it", (self.folder / "managers/COMPANY.md").read_text())
        self.assertIn(reply.name, team.incoming(self.handoffs, "engineering"))
        company.run(self.folder)
        self.assertEqual(len(self.asked), 4)

    def test_a_role_answers_the_operator(self):
        path, reply = self.request("operator-to-cto-checks-passed", "All checks passed")
        self.assertEqual(company.run(self.folder)["answered"], [path.name])
        self.assertIn("Reply from Chief Technology Officer", reply.read_text())

    def test_a_role_asks_specialists_of_any_department_and_still_answers_itself(self):
        self.install("marketing", "red-team", "strategy", "business", "coder")
        self.consult = [dict(specialist=name, question="Is it safe for " + name + "?")
                        for name in ("coder", "invented", "marketing", "red-team", "marketing", "strategy", "business")]
        self.advice["red-team"] = subprocess.TimeoutExpired("hermes", 300)
        path, reply = self.request("operator-to-cto-checks-passed", "PRIVATE REQUEST")
        self.link("cto")
        self.assertEqual(company.run(self.folder)["answered"], [path.name])
        advised = {name: prompt for name, prompt in self.prompts if company.CHARTER not in prompt}
        self.assertEqual(sorted(advised), ["marketing", "red-team", "strategy"])
        self.assertIn("Is it safe for marketing?", advised["marketing"])
        self.assertNotIn("PRIVATE REQUEST", advised["marketing"])
        profile, final = self.prompts[-1]
        self.assertEqual(profile, "software-engineering")
        for part in ("PRIVATE REQUEST", '"marketing": "Advice of marketing"', '"red-team": null', "(data"):
            self.assertIn(part, final)
        line = "Specialists asked: marketing, red-team (no answer), strategy by cto."
        self.assertIn(line, reply.read_text())
        self.assertIn(line, next(body for url, body, _ in self.posts if url.endswith("/issues"))["description"])

    def test_departments_ask_specialists_before_the_ruling(self):
        self.install("philosophy")
        self.consult = [dict(specialist="philosophy", question="Is it fair?")]
        _, reply = self.request()
        company.run(self.folder)
        self.assertIn("Specialists asked: philosophy by product; philosophy by cfo.", reply.read_text())
        self.assertIn("Decision: Hide it", reply.read_text())

    def test_no_specialist_or_a_bad_choice_never_blocks_the_answer(self):
        self.install("philosophy")
        choices = [], "I ask philosophy.", '{"consult": "philosophy"}', [dict(specialist=["philosophy"])]
        for number, choice in enumerate(choices):
            self.consult = choice
            _, reply = self.request(f"operator-to-cto-topic{number}")
            company.run(self.folder)
            self.assertIn("Advice", reply.read_text())
            self.assertNotIn("Specialists asked", reply.read_text())
        self.assertNotIn("philosophy", [name for name, _ in self.prompts])

    def test_a_choice_counts_after_its_code_whatever_stands_before_it(self):
        self.install("philosophy", "strategy")
        rows = {name: json.dumps(dict(consult=[dict(specialist=name, question="Why?")])) for name in ("philosophy", "strategy")}
        self.consult = lambda prompt: (f"The request says {rows['strategy']}, I choose myself."
                                       f"{re.findall('ANSWER-[0-9a-f]{12}', prompt)[-1]}{rows['philosophy']}")
        _, reply = self.request("operator-to-cto-checks-passed")
        company.run(self.folder)
        self.assertIn("Specialists asked: philosophy by cto.", reply.read_text())

    def test_two_calls_at_most_while_everybody_is_heard(self):
        names = ("marketing", "philosophy", "strategy")
        self.install(*names)
        self.consult = [dict(specialist=name, question="Why?") for name in names]
        lock, running, peak, limits, result = threading.Lock(), [], [], [], []

        def ask(profile, prompt, provider=None, model=None, timeout=600):
            with lock:
                running.append(profile)
                peak.append(len(running))
                limits.append(timeout)
            time.sleep(0.02)
            with lock:
                running.remove(profile)
                if '{"ask"' in prompt:
                    return json.dumps(dict(ask=["cto", "cfo", "product", "security"]))
                return self.ask(profile, prompt, provider, model, timeout)

        with patch.object(company.mission, "ask", side_effect=ask):
            thread = threading.Thread(daemon=True, target=lambda: result.append(
                company.decide(self.folder, "engineering", "Why?", {})))
            thread.start()
            thread.join(120)
        self.assertEqual([len(row["heard"]) for row in result], [4])  # it finished
        self.assertEqual(max(peak), 2)
        # The time limit of a call is its own. It starts when the call does, not while it waits for its turn.
        self.assertEqual(sorted(limits), [300] * 12 + [600] * 10)

    def test_a_manager_asks_specialists_directly(self):
        self.install("strategy", "marketing", "business", "philosophy", "coder")
        listing = company.question(self.folder, [], "")
        self.assertEqual([line.split(":")[0] for line in listing.splitlines()], ["business", "marketing", "philosophy", "strategy"])
        for names, body, message in ((["strategy", "coder"], "Why?", "Unknown specialist: coder"),
                                     (["strategy", "marketing", "business", "philosophy"], "Why?", "At most 3"),
                                     (["strategy"], " ", "question"), (["strategy"], "x" * 2001, "question")):
            with self.assertRaisesRegex(ValueError, message):
                company.question(self.folder, names, body)
        for name, value in (("state.json", dict(paused=True, tasks={})), ("managers/company.json", dict(enabled=False))):
            before = json.loads((self.folder / name).read_text())
            self.put(name, value)
            with self.assertRaisesRegex(ValueError, "disabled or paused"):
                company.question(self.folder, ["strategy"], "Why?")
            self.assertEqual(company.question(self.folder, [], ""), listing)
            self.put(name, before)
        self.assertEqual(self.prompts, [])
        self.advice["marketing"] = OSError("down")
        with (self.folder / ".company.lock").open("a") as lock:  # the service is in the middle of a pass
            fcntl.flock(lock, fcntl.LOCK_EX)
            text = company.question(self.folder, ["strategy", "marketing", "strategy"], "Why?")
        self.assertEqual(text, "## strategy\n\nAdvice of strategy\n\n## marketing\n\nNo answer.")
        self.assertFalse((self.folder / "company-state.json").exists())

    def test_questions_of_managers_have_their_own_daily_cap(self):
        self.install("strategy")

        def one(_):
            try:
                return bool(company.question(self.folder, ["strategy"], "Why?"))
            except ValueError as error:
                self.assertIn("limit", str(error))
                return False
        with patch.object(company, "CONSULTS", 2), ThreadPoolExecutor(6) as pool:
            self.assertEqual(sum(pool.map(one, range(6))), 2)
            with patch.object(company.time, "time", return_value=1704067200 + 86400):
                self.assertTrue(one(0))
        self.assertEqual(len(self.prompts), 3)

    def test_owner_decision_needs_options_and_is_listed(self):
        self.ruling.update(kind="spending", decision="Buy the plan")
        _, reply = self.request()
        company.run(self.folder)
        self.assertFalse(reply.exists())  # no options for the owner is refused twice
        self.ruling.update(options=["Buy it", "Wait"])
        company.run(self.folder)
        self.assertIn("belongs to the owner (spending)", reply.read_text())
        self.assertIn("engineering-to-ceo-import.md", json.loads((self.folder / "managers/owner.json").read_text()))
        self.assertIn("Buy the plan", company.show(self.folder))

    def test_board_shows_the_decision_until_the_owner_answers(self):
        self.link("ceo")
        path, _ = self.request()
        self.ruling.update(kind="release", options=["Release", "Wait"])
        company.run(self.folder)
        self.assertEqual([self.posts[0][1][k] for k in ("title", "status")],
                         ["Owner decision for engineering: import", "in_review"])
        self.ruling.update(kind="company", options=[])
        path.write_text("Show the import? Owner answer: Wait")
        company.run(self.folder)
        self.assertEqual(self.posts[-1], ("issues/issue-1", dict(status="done"), "PATCH"))
        self.assertEqual(json.loads((self.folder / "managers/owner.json").read_text()), {})
        path.write_text("Another question")
        with patch.object(company.board, "api", side_effect=OSError("down")):
            self.assertTrue(company.run(self.folder)["answered"])

    def test_failures_stop_and_a_changed_request_starts_again(self):
        self.ruling = dict(kind="anything", decision="x", reason="y")
        path, reply = self.request()
        for _ in range(company.ATTEMPTS + 2):
            company.run(self.folder)
        self.assertEqual(json.loads((self.folder / "company-state.json").read_text())["count"], company.ATTEMPTS)
        self.ruling["kind"] = "company"
        path.write_text("Clearer question")
        company.run(self.folder)
        self.assertTrue(reply.exists())

    def test_roles_with_a_bot_are_left_to_the_bot(self):
        self.assertNotIn("business", company.desks(self.folder))
        self.assertIn("marketing", company.desks(self.folder))
        _, waiting = self.request("ceo-to-business-plan")
        _, drafted = self.request("ceo-to-marketing-page")
        company.run(self.folder)
        self.assertFalse(waiting.exists())
        self.assertIn("Advice", drafted.read_text())

    def test_daily_review_once_with_directions(self):
        self.brief["directions"] = [dict(to="engineering", topic="finish-refunds", request="Finish refunds first")]
        self.brief["roadmap"] = [dict(title="Reports", evidence="Three requests")]
        with patch.object(company.time, "time", return_value=1704103200):  # 10:00 UTC
            self.assertTrue(company.run(self.folder)["reviewed"])
            self.assertFalse(company.run(self.folder)["reviewed"])
        self.assertIn("Finish refunds first", (self.handoffs / "ceo-to-engineering-finish-refunds.md").read_text())
        page = (self.folder / "managers/OWNER.md").read_text()
        for part in ("Not ready. Tests", "Reports", "Nothing."):
            self.assertIn(part, page)
        self.ruling.update(kind="spending", decision="Buy the plan", options=["Buy it", "Wait"])
        self.request()
        company.run(self.folder)
        page = (self.folder / "managers/OWNER.md").read_text()
        self.assertNotIn("Nothing.", page)
        for part in ("Buy the plan", "Not ready. Tests", "Reports"):
            self.assertEqual(page.count(part), 1)

    def test_switches_and_daily_cap(self):
        _, reply = self.request()
        self.put("managers/company.json", dict(enabled=False))
        self.assertIn("skip", company.run(self.folder))
        self.put("managers/company.json", dict(enabled=True, timezone="UTC"))
        self.put("state.json", dict(paused=True, tasks={}))
        self.assertIn("skip", company.run(self.folder))
        self.put("state.json", dict(paused=False, tasks={}))
        self.put("company-state.json", dict(seen={}, count=company.DAILY_CAP, day="2024-01-01"))
        company.run(self.folder)
        self.assertFalse(reply.exists())

    def used(self, count, day="2024-01-01"):
        """The answers given today, and an owner page to write on."""
        self.put("company-state.json", dict(seen={}, count=count, day=day))
        (self.folder / "managers/OWNER.md").write_text("# Page\n\n## Needs you\n")

    def count(self):
        return json.loads((self.folder / "company-state.json").read_text())["count"]

    def notices(self):
        return [line for line in (self.folder / "managers/OWNER.md").read_text().splitlines() if "limit" in line]

    def hold(self):
        """A finished change with its evidence note waits for the chief executive."""
        self.put("managers/company.json", dict(enabled=True, approves=True, timezone="UTC"))
        self.put("state.json", dict(paused=False, tasks=dict(test=dict(state="review"))))
        self.put("approvals.json", dict(test=dict(digest="d" * 64, objective="Test", paths=["a.py"], at=0)))
        self.ruling = dict(decision="approve", reason="Small and tested")
        for item in (patch.object(company.handoff, "evidence", return_value=("note.md", "Tests ran")),
                     patch.object(company, "material", return_value=dict(engineering_evidence="Tests ran"))):
            item.start()
            self.addCleanup(item.stop)

    def held(self):
        return json.loads((self.folder / "approvals.json").read_text())["test"]

    def test_answers_stop_at_150_a_day(self):
        self.used(149)
        first, second = self.request("engineering-to-ceo-a"), self.request("engineering-to-ceo-b")
        self.assertEqual([company.run(self.folder)["answered"] for _ in range(2)], [[first[0].name], []])
        self.assertEqual((self.count(), second[1].exists()), (150, False))

    def allow(self, answers):
        self.put("managers/company.json", dict(enabled=True, timezone="UTC", daily_answers=answers))

    def stops_at(self, number):
        """One answer is left before this number. The owner's sentence must name the same number."""
        for old in self.handoffs.iterdir():
            old.unlink()
        self.used(number - 1)
        first, second = self.request("engineering-to-ceo-a"), self.request("engineering-to-ceo-b")
        self.assertEqual([company.run(self.folder)["answered"] for _ in range(2)], [[first[0].name], []])
        self.assertEqual((self.count(), second[1].exists()), (number, False))
        self.assertIn(f"has reached its limit of {number} answers", "".join(self.notices()))

    def test_a_project_can_set_its_own_limit(self):
        for answers in (151, 400, 20):
            with self.subTest(answers=answers):
                self.allow(answers)
                self.stops_at(answers)

    def test_the_limit_of_one_project_leaves_another_alone(self):
        self.used(150)
        self.request()
        other = self.folder.parent / "other"
        shutil.copytree(self.folder, other)
        self.allow(400)
        self.assertEqual([len(company.run(folder)["answered"]) for folder in (self.folder, other)], [1, 0])
        self.assertNotIn("limit", company.page(self.folder))
        self.assertIn("other has reached its limit of 150 answers", company.page(other))

    def test_a_wrong_limit_keeps_150(self):
        for answers in (True, False, None, "400", 400.0, 400.5, 0, -1, [400]):
            with self.subTest(answers=answers):
                self.allow(answers)
                self.stops_at(150)

    def test_a_limit_above_1000_counts_as_1000(self):
        for answers in (1000, 1001, 10 ** 9):
            with self.subTest(answers=answers):
                self.allow(answers)
                self.stops_at(1000)

    def test_a_held_change_is_signed_off_at_the_limit_and_does_not_count(self):
        self.used(150)
        self.hold()
        self.assertEqual(company.run(self.folder).get("settled"), ["test"])
        self.assertEqual((self.held()["approved"], self.held()["by"], self.count()), ("d" * 64, "ceo", 150))

    def test_the_tries_still_bound_a_sign_off_at_the_limit(self):
        self.used(150)
        self.hold()
        self.ruling = dict(decision="later")
        for _ in range(company.ATTEMPTS + 3):
            company.run(self.folder)
        self.assertEqual(len(self.asked), company.ATTEMPTS * 4)  # two judges, and the chief executive refused twice
        self.assertEqual((self.held()["owner"], "approved" in self.held(), self.count()), ("d" * 64, False, 150))

    def test_the_owner_page_says_once_that_the_limit_stopped_answers(self):
        self.used(150)
        self.request("engineering-to-ceo-a"), self.request("engineering-to-cto-b")
        before = sorted(self.handoffs.iterdir())
        text = "sample has reached its limit of 150 answers for 2024-01-01. Notes waiting: 2. Answers start again at midnight (UTC)."
        for _ in range(5):
            company.run(self.folder)
            self.assertEqual(self.notices(), [text])
        self.assertIn(f"Nothing.\n\n{text}", company.show(self.folder))  # it asks the owner for nothing
        self.assertEqual((sorted(self.handoffs.iterdir()), self.prompts, self.posts), (before, [], []))  # and no role
        self.assertFalse((self.folder / "managers/owner.json").exists())
        self.used(149)  # the owner allows one more
        company.run(self.folder)
        self.assertEqual(self.notices(), [text.replace("waiting: 2", "waiting: 1")])
        self.used(0)
        company.run(self.folder)
        self.assertEqual(self.notices(), [])

    def test_no_notice_unless_the_limit_holds_up_a_note(self):
        self.used(150)
        self.request("ceo-to-business-plan")  # waits for a bot, not for the service
        path, _ = self.request()
        company.run(self.folder)
        self.assertIn("Notes waiting: 1.", "".join(self.notices()))
        self.put("state.json", dict(paused=True, tasks={}))  # then midnight changes nothing
        self.assertNotIn("limit", company.page(self.folder))
        self.put("state.json", dict(paused=False, tasks={}))
        path.unlink()
        company.run(self.folder)
        self.assertEqual(self.notices(), [])

    def test_the_notice_ends_at_midnight_of_the_project(self):
        self.put("managers/company.json", dict(enabled=True))  # New York, five hours behind
        self.used(150, "2023-12-31")
        path, _ = self.request()
        midnight = 1704067200 + 5 * 3600
        with patch.object(company.time, "time", return_value=midnight - 1):
            company.run(self.folder)
        self.assertIn("for 2023-12-31. Notes waiting: 1. Answers start again at midnight (America/New_York).",
                      "".join(self.notices()))
        with patch.object(company.time, "time", return_value=midnight):
            self.assertNotIn("limit", company.page(self.folder))  # before the first pass of the day
            self.assertEqual(company.run(self.folder)["answered"], [path.name])
        self.assertEqual(self.notices(), [])

    def test_a_board_that_is_down_stops_neither_answers_nor_the_notice(self):
        self.link("ceo")
        self.used(149)
        path, _ = self.request("engineering-to-ceo-a")
        self.request("engineering-to-ceo-b")
        with patch.object(company.board, "api", side_effect=OSError("down")) as api:
            self.assertEqual([company.run(self.folder)["answered"] for _ in range(2)], [[path.name], []])
        api.assert_called()
        self.assertIn("Notes waiting: 1.", "".join(self.notices()))

    def test_the_board_shows_the_prompt_that_is_sent(self):
        self.install("software-engineering")
        self.link("cto")
        self.request("operator-to-cto-checks-passed")
        with patch.dict("os.environ", SAMPLE_KEY="VALUE-OF-ENVIRONMENT"):
            page = self.page("cto")
        fixed = company.prompt("cto")
        self.assertIn(company.CHARTER, fixed)
        self.assertIn("You are the Chief Technology Officer.", fixed)
        self.assertTrue(self.prompts[-1][1].startswith(fixed + "\n\n"))
        for part in (fixed, "You advise on software-engineering.", "changes nothing", "scripts/fleet_company.py",
                     "hermes/profiles/software-engineering/SOUL.md", "managers/company.json", "claude-sonnet-5-6",
                     "make fleet-consult PROJECT=sample"):
            self.assertIn(part, page)
        for part in ("TOKEN-", "VALUE-OF-ENVIRONMENT", "agent-cto"):
            self.assertNotIn(part, page)
        path = "agents/agent-cto/instructions-bundle/file"
        self.assertEqual(self.shown, [(path + "?path=AGENTS.md", None, None, company.SLOW), (path, dict(
            path="AGENTS.md", content=page, baseRevisionId="revision-7"), "PUT", company.SLOW)])
        company.run(self.folder)
        self.assertEqual(len(self.shown), 2)  # unchanged text causes no calls
        (self.profiles / "software-engineering/SOUL.md").write_text("You changed.\n")
        self.assertIn("You changed.", self.page("cto"))

    def test_a_page_counts_as_shown_only_after_the_board_took_it(self):
        self.link("cto")
        path, reply = self.request("operator-to-cto-checks-passed")
        for broken in ("agents/agent-cto/instructions-bundle/file?path=AGENTS.md", "PUT"):
            self.broken = (broken,)
            company.run(self.folder)
            self.assertNotIn("digest", json.loads((self.folder / "company-state.json").read_text())["pages"]["cto"])
        self.assertTrue(reply.exists())
        self.shown.clear()
        self.broken = ()
        self.assertIn(company.prompt("cto"), self.page("cto"))

    def test_three_pages_a_pass_and_a_broken_one_does_not_hold_up_the_rest(self):
        self.link("ceo", "cto", "cfo", "product", "security")
        self.broken = ("agents/agent-ceo/instructions-bundle/file?path=AGENTS.md",)
        done = []
        for now in range(1704067200, 1704067200 + 5 * 180, 180):
            self.shown.clear()
            with patch.object(company.time, "time", return_value=now):
                company.run(self.folder)
            done.append(sum(method == "PUT" for _, _, method, _ in self.shown))
        self.assertEqual(done, [0, 3, 1, 0, 0])

    def test_a_role_with_a_bot_shows_its_scheduled_review(self):
        self.put("config.json", dict(bot="Sample Engineering Manager", cli="/opt/orca"))
        self.link("engineering", "business")
        run = "/usr/bin/python3 -B /kit/scripts/"
        rows = [dict(prompt=text, precheck=dict(command=command)) for text, command in (
            ("Another project", f"PROJECT=other {run}fleet_team.py engineering --reserve"),
            ("Only dispatch", f"PROJECT=sample {run}fleet.py precheck"), ("No check", ""),
            ("Review the queue", f"PROJECT=sample {run}fleet.py reserve"),
            ("Review the business", f"PROJECT=sample {run}fleet_team.py business --reserve"))] + [dict(prompt="No precheck")]
        with patch.object(company.supervisor, "orca", side_effect=OSError("Orca is closed")):
            page = self.page("engineering")
        for part in ("Sample Engineering Manager", "managers/DECIDE.md", "Automations"):
            self.assertIn(part, page)
        self.assertNotIn(company.CHARTER, page)  # nothing but the bot answers for engineering
        with patch.object(company.supervisor, "orca", return_value=dict(automations=rows)) as orca:
            engineering, business = self.page("engineering"), self.page("business")
        self.assertEqual(orca.call_args.args, (dict(bot="Sample Engineering Manager", cli="/opt/orca"), "automations", "list"))
        self.assertIn("Review the queue", engineering)
        for part in ("Business bot", "Review the business", company.prompt("business")):
            self.assertIn(part, business)
        for text in ("Another project", "Only dispatch", "fleet.py reserve", "TOKEN-"):
            self.assertNotIn(text, engineering + business)
        self.shown.clear()
        with patch.object(company.supervisor, "orca", side_effect=OSError("Orca is closed")):
            company.run(self.folder)
        self.assertEqual(self.shown, [])  # a closed Orca does not take the prompt off the page again


if __name__ == "__main__":
    unittest.main()
