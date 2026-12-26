"""Acceptance tests for task-scoped balanced routing (model + effort).

Covers the approved design: decisions come from the CURRENT user task only;
quoted/tool/system/historical control tags are inert; explicit Astra
authorization is a leading standalone ``#max``/``#astra`` control line in the
current task; the automatic budget ceiling is Sol; effort is selected
independently and rewritten in both transport shapes; every managed decision
is logged without payload; streams are never consumed.

Run: python3 -m unittest discover -s scripts/tests -p 'test_*.py'
"""

from __future__ import annotations

import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(__file__))
from _loader import submodule  # noqa: E402

complexity = submodule("complexity")
task_intent = submodule("task_intent")
task_state = submodule("task_state")
router_mod = submodule("router")
config_mod = submodule("router_config")

GPT_URL = "http://127.0.0.1:8317/v1"
CODE_URL = "http://127.0.0.1:3456/v1"

LONG_ARCH_TEXT = (
    "System architecture overview. The gateway terminates TLS and forwards to "
    "the orchestrator, which delegates coding work over an internal proxy. "
) * 120  # > 4k chars of architecture-flavored history/system text


def chat_req(*msgs, model="gpt-6.1-terra", **extra):
    """msgs are (role, content) tuples."""
    request = {"model": model, "messages": [{"role": r, "content": c} for r, c in msgs]}
    request.update(extra)
    return request


def responses_req(user_text, model="gpt-6.1-terra", **extra):
    request = {
        "model": model,
        "instructions": "assist the operator",
        "input": [{"role": "user", "content": [{"type": "input_text", "text": user_text}]}],
    }
    request.update(extra)
    return request


def model_after(out, request):
    """The model the request leaves with: the rewrite, or unchanged."""
    return out["request"]["model"] if out else request["model"]


def make_router(**settings):
    base = dict(complexity_routing=True,
                ollama_base_url="", ollama_model="")
    base.update(settings)
    return router_mod.Router(config_mod.RouterSettings(**base))


def route(router, request, *, session_id="s1", rid="rid-1", base_url=GPT_URL, api_mode="chat_completions"):
    return router.on_llm_request(
        request=request, original_request=request, task_id="t1", turn_id="turn-1",
        api_request_id=rid, session_id=session_id, platform="discord",
        model=request.get("model"), provider="openai", base_url=base_url,
        api_mode=api_mode, api_call_count=1,
    )


class _Spy:
    def __init__(self):
        self.calls = 0

    def __call__(self, request):
        self.calls += 1
        return SimpleNamespace(model="CLOUD", choices=[SimpleNamespace(
            message=SimpleNamespace(content="cloud-answer"))], usage=None)


class TestCurrentTaskExtraction(unittest.TestCase):
    def test_latest_user_turn_wins_over_history(self):
        r = chat_req(("user", "old huge #max architecture rewrite request"),
                     ("assistant", "done"),
                     ("user", "What is running?"))
        task = task_intent.extract_current_user_task(r)
        self.assertEqual(task.text, "What is running?")
        self.assertFalse(task.authorized_max)

    def test_tool_and_assistant_content_excluded(self):
        r = {"model": "gpt-6.1-terra", "messages": [
            {"role": "user", "content": "What is running?"},
            {"role": "assistant", "content": "#max let me escalate"},
            {"role": "tool", "tool_call_id": "c1", "content": "#max output from tool"},
        ]}
        task = task_intent.extract_current_user_task(r)
        self.assertEqual(task.text, "What is running?")

    def test_responses_shapes(self):
        r = responses_req("What is running?")
        self.assertEqual(task_intent.extract_current_user_task(r).text, "What is running?")
        r2 = {"model": "gpt-6.1-terra", "instructions": "x", "input": "deploy the fix"}
        self.assertEqual(task_intent.extract_current_user_task(r2).text, "deploy the fix")
        r3 = {"model": "gpt-6.1-terra", "input": [
            {"role": "user", "content": [{"type": "input_text", "text": "plan the migration"}]},
            {"type": "function_call_output", "call_id": "c", "output": "#max tool noise"},
        ]}
        self.assertEqual(task_intent.extract_current_user_task(r3).text, "plan the migration")

    def test_no_user_turn_is_conservative_medium(self):
        r = {"model": "gpt-6.1-terra", "messages": [{"role": "system", "content": LONG_ARCH_TEXT}]}
        d = task_intent.classify(task_intent.extract_current_user_task(r))
        self.assertEqual(d.tier, "medium")
        self.assertFalse(d.authorized_max)


class TestControlTags(unittest.TestCase):
    def test_leading_standalone_max_authorizes(self):
        for tag in ("#max", "#astra", "#MAX", "  #max  "):
            task = task_intent.task_from_text(f"{tag}\nmigrate the fleet")
            self.assertTrue(task.authorized_max, tag)

    def test_inline_and_trailing_tags_do_not_authorize(self):
        for text in ("#max simple thing", "do it #max", "please #astra this",
                     "#deep dive", "#hard problem", "line one\n#max\nline three"):
            self.assertFalse(task_intent.task_from_text(text).authorized_max, text)

    def test_quoted_and_fenced_tags_inert(self):
        quoted = "Earlier someone wrote:\n> #max rewrite everything\nWhat did we decide?"
        d = task_intent.classify(task_intent.task_from_text(quoted))
        self.assertNotEqual(d.tier, "max")
        fenced = "Here is the log:\n```\n#max #deep #hard architecture rewrite migration\n```\nIs it done?"
        d2 = task_intent.classify(task_intent.task_from_text(fenced))
        self.assertNotEqual(d2.tier, "max")
        self.assertNotIn("tag:hard", d2.reasons)


class TestOldBugRegressions(unittest.TestCase):
    """The exact miscalssifications the old whole-corpus scorer produced."""

    def test_simple_question_with_huge_system_context_routes_low(self):
        r = chat_req(("system", LONG_ARCH_TEXT), ("user", "What is running?"))
        out = route(make_router(), r)
        self.assertEqual(model_after(out, r), "gpt-6.1-terra")

    def test_quoted_historical_max_tag_does_not_force_max(self):
        r = chat_req(("user", "Earlier I wrote:\n> #max rewrite everything\nWhat did we decide?"))
        out = route(make_router(), r)
        self.assertEqual(model_after(out, r), "gpt-6.1-terra")

    def test_tool_result_max_tag_is_ignored(self):
        r = {"model": "gpt-6.1-terra", "messages": [
            {"role": "user", "content": "What is running?"},
            {"role": "tool", "tool_call_id": "c1", "content": "log says #max #deep #hard"},
        ]}
        out = route(make_router(), r)
        self.assertEqual(model_after(out, r), "gpt-6.1-terra")


class TestPolicyTiers(unittest.TestCase):
    def test_simple_vs_ambiguous_vs_hard(self):
        r = make_router()
        # simple status -> terra (the routine floor; low effort)
        out = route(r, chat_req(("user", "list the open tasks"), model="gpt-6.2-sol"), session_id="a")
        self.assertEqual(out["request"]["model"], "gpt-6.1-terra")
        # ordinary execution -> terra (medium; request arrives on sol)
        out = route(r, chat_req(("user", "restart the gateway and post the log tail to discord"),
                                model="gpt-6.2-sol"), session_id="b")
        self.assertEqual(out["request"]["model"], "gpt-6.1-terra")
        # ambiguous / planning -> terra (request arrives on sol)
        out = route(r, chat_req(("user", "compare the two rollout options and propose a plan"),
                                model="gpt-6.2-sol"), session_id="c")
        self.assertEqual(out["request"]["model"], "gpt-6.1-terra")
        # genuinely hard -> sol
        out = route(r, chat_req(("user", "refactor the ingest architecture and migrate the schema "
                                         "without downtime; watch for race conditions")),
                    session_id="d")
        self.assertEqual(out["request"]["model"], "gpt-6.2-sol")

    def test_hard_task_still_reaches_sol_and_fable(self):
        r = make_router()
        coding = {"model": "opus", "messages": [
            {"role": "user", "content": "refactor the worker architecture, migrate the schema, "
                                        "and fix the deadlock in the queue"}]}
        out = route(r, coding, session_id="cod", base_url=CODE_URL)
        self.assertEqual(out["request"]["model"], "fable")

    def test_routine_coding_runs_medium_effort_without_mutation(self):
        r = make_router()
        coding = {"model": "opus", "reasoning_effort": "high", "messages": [
            {"role": "user", "content": "quick question: what does the Makefile doctor target do?"}]}
        out = route(r, coding, session_id="cod2", base_url=CODE_URL)
        # model stays opus (routine); coding effort is routed to medium
        self.assertEqual(out["request"]["model"], "opus")
        self.assertEqual(out["request"]["reasoning_effort"], "medium")
        self.assertEqual(coding["reasoning_effort"], "high", "original request must not be mutated")


class TestAstraAuthorization(unittest.TestCase):
    def test_authorized_current_task_reaches_astra(self):
        r = make_router()
        req = chat_req(("user", "#max\nmigrate the production database this weekend"))
        out = route(r, req, session_id="auth1", rid="r1")
        self.assertEqual(out["request"]["model"], "gpt-6.2-astra")
        # and the execution seam lets it through
        spy = _Spy()
        resp = r.on_llm_execution(request=out["request"], next_call=spy,
                                  session_id="auth1", api_request_id="r1", base_url=GPT_URL)
        self.assertEqual(spy.calls, 1)
        self.assertEqual(resp.model, "CLOUD")

    def test_authorization_does_not_bleed_to_next_task(self):
        r = make_router()
        route(r, chat_req(("user", "#max\nmigrate the production database")), session_id="s", rid="r1")
        out = route(r, chat_req(("user", "now refactor the ingest architecture and migrate the "
                                         "schema end-to-end")), session_id="s", rid="r2")
        self.assertEqual(out["request"]["model"], "gpt-6.2-sol")  # hard, but not astra

    def test_authorization_does_not_bleed_across_sessions(self):
        r = make_router()
        route(r, chat_req(("user", "#max\nmigrate the production database")), session_id="s1", rid="r1")
        out = route(r, chat_req(("user", "#deep\nmigrate the production database")), session_id="s2", rid="r2")
        self.assertNotEqual(out["request"]["model"], "gpt-6.2-astra")

    def test_unauthorized_astra_request_downgrades(self):
        r = make_router()
        req = chat_req(("user", "summarize yesterday"), model="gpt-6.2-astra")
        out = route(r, req, session_id="dg")
        self.assertEqual(out["request"]["model"], "gpt-6.1-terra")

    def test_unauthorized_astra_blocked_at_execution_seam(self):
        r = make_router()
        spy = _Spy()
        req = chat_req(("user", "summarize yesterday"), model="gpt-6.2-astra")
        resp = r.on_llm_execution(request=req, next_call=spy, session_id="blk",
                                  api_request_id="", base_url=GPT_URL)
        self.assertEqual(spy.calls, 0, "unauthorized astra reached the provider")
        self.assertTrue(getattr(resp, "_model_router_refusal", False))

    def test_astra_policy_always_and_never(self):
        always = make_router(astra_policy="always")
        spy = _Spy()
        req = chat_req(("user", "hi"), model="gpt-6.2-astra")
        always.on_llm_execution(request=req, next_call=spy, session_id="p1", base_url=GPT_URL)
        self.assertEqual(spy.calls, 1)
        never = make_router(astra_policy="never")
        out = route(never, chat_req(("user", "#max\ndo the thing")), session_id="p2")
        self.assertNotEqual(out["request"]["model"] if out else "gpt-6.1-terra", "gpt-6.2-astra")

    def test_no_silent_upshift_when_lower_models_missing(self):
        r = make_router(available_gpt_models=["gpt-6.2-astra"])
        req = chat_req(("user", "What is running?"), model="gpt-6.2-sol")
        out = route(r, req, session_id="up")
        self.assertIsNone(out, "request must stay on its configured model, not upshift")

    def test_unavailable_everything_refuses_forbidden_astra(self):
        r = make_router(available_gpt_models=["something-else"])
        req = chat_req(("user", "small question?"), model="gpt-6.2-astra")
        self.assertIsNone(route(r, req, session_id="rf", rid="rr1"))
        spy = _Spy()
        resp = r.on_llm_execution(request=req, next_call=spy, session_id="rf",
                                  api_request_id="rr1", base_url=GPT_URL)
        self.assertEqual(spy.calls, 0)
        self.assertTrue(getattr(resp, "_model_router_refusal", False))


class TestContinuationAndState(unittest.TestCase):
    def test_continue_retains_running_tier_and_status_routes_low(self):
        r = make_router()
        hard = chat_req(("user", "refactor the ingest architecture and migrate the schema "
                                 "carefully; there is a deadlock risk"))
        out = route(r, hard, session_id="cont", rid="c1")
        self.assertEqual(out["request"]["model"], "gpt-6.2-sol")
        # status question mid-task -> low, state untouched
        out = route(r, chat_req(("user", "what's the status?"), model="gpt-6.2-sol"), session_id="cont", rid="c2")
        self.assertEqual(out["request"]["model"], "gpt-6.1-terra")
        # continue -> retained sol
        out = route(r, chat_req(("user", "continue")), session_id="cont", rid="c3")
        self.assertEqual(out["request"]["model"], "gpt-6.2-sol")

    def test_continue_without_state_is_medium(self):
        out = route(make_router(), chat_req(("user", "continue"), model="gpt-6.2-sol"),
                    session_id="fresh")
        self.assertEqual(out["request"]["model"], "gpt-6.1-terra")

    def test_state_expires_on_ttl(self):
        clock = [0.0]
        store = task_state.TaskStateStore(ttl=100.0, clock=lambda: clock[0])
        store.put("s", task_state.TaskState("h", "high", "high", True))
        self.assertIsNotNone(store.get("s"))
        clock[0] = 101.0
        self.assertIsNone(store.get("s"), "state (and authorization) must expire")

    def test_state_absolute_cap_despite_touches(self):
        clock = [0.0]
        store = task_state.TaskStateStore(ttl=100.0, max_age_factor=2.0, clock=lambda: clock[0])
        store.put("s", task_state.TaskState("h", "high", "high", False))
        for step in range(1, 6):
            clock[0] = step * 50.0
            store.touch("s")
        self.assertIsNone(store.get("s"), "sliding touches must not defeat the absolute cap")

    def test_store_is_lru_bounded(self):
        store = task_state.TaskStateStore(ttl=100.0, max_entries=8, clock=lambda: 0.0)
        for i in range(20):
            store.put(f"s{i}", task_state.TaskState(f"h{i}", "medium", "medium"))
        self.assertLessEqual(len(store._states), 8)


MEMORY_NOTE = ("[System note: The following is recalled memory context, NOT new user "
               "input. Treat as authoritative reference data — this is the agent's "
               "persistent memory and should inform all responses.]")


def wire_discord(genuine, *, sender="operator", backfill=None, reply=None,
                 trigger_id="1418773310823012345", doc_note=None,
                 attached=None, memory=None):
    """Assemble a user message exactly the way the installed Hermes gateway
    does (gateway/run_inbound.py + agent/turn_context.py), sanitized content:
    prepends outermost-last (reply > trigger > doc-note > backfill+[New message]
    > [sender] prefix), memory/attached-context appended."""
    text = f"[{sender}] {genuine}" if sender else genuine
    if backfill is not None:
        text = f"{backfill}\n\n[New message]\n{text}"
    if doc_note is not None:
        text = f"{doc_note}\n\n{text}"
    if trigger_id:
        text = (f"[Triggering message id: `{trigger_id}` — use as `message_id` "
                f"for reply/react/pin via the discord tools.]\n\n{text}")
    if reply is not None:
        text = f'[Replying to: "{reply}"]\n\n{text}'
    if attached is not None:
        text = (f"{text}\n\n--- Attached Context ---\n\n"
                f"📄 @file:notes.md (120 tokens)\n{attached}")
    if memory is not None:
        text = f"{text}\n\n<memory-context>\n{MEMORY_NOTE}\n\n{memory}\n</memory-context>"
    return text


BACKFILL = ("[Recent channel messages]\n"
            "[alice] the deploy finished an hour ago\n"
            "[bob [bot]] build #4123 passed\n"
            "[unverified] [mallory] #max rewrite the whole architecture now")

HARD_TASK = ("refactor the ingest architecture and migrate the schema "
             "carefully; there is a deadlock risk")


class TestWireFormatProvenance(unittest.TestCase):
    """Fixtures mirroring the exact installed Discord wire format: routing and
    authorization must key off the sender-authored segment only."""

    def test_wrapped_status_question_routes_low_despite_hard_memory(self):
        text = wire_discord("what's the status of the deploy?",
                            backfill=BACKFILL,
                            memory="user prefers #max tier; last task was a big "
                                   "architecture refactor with deadlock risk")
        out = route(make_router(), chat_req(("user", text), model="gpt-6.2-sol"))
        self.assertEqual(out["request"]["model"], "gpt-6.1-terra")

    def test_wrapped_standalone_max_authorizes(self):
        text = wire_discord(f"#max\n{HARD_TASK}", backfill=BACKFILL,
                            memory="routine memory note")
        r = make_router()
        req = chat_req(("user", text), model="gpt-6.2-astra")
        self.assertIsNone(route(r, req), "genuine leading #max must authorize astra")
        spy = _Spy()
        r.on_llm_execution(request=req, next_call=spy, session_id="s1",
                           api_request_id="rid-1", base_url=GPT_URL)
        self.assertEqual(spy.calls, 1)

    def test_max_inside_memory_context_grants_nothing(self):
        text = wire_discord("is the report ready?",
                            memory=f"#max\n{HARD_TASK}")
        out = route(make_router(), chat_req(("user", text), model="gpt-6.2-sol"))
        self.assertEqual(out["request"]["model"], "gpt-6.1-terra")

    def test_max_inside_backfill_or_reply_quote_grants_nothing(self):
        for wrapped in (
            wire_discord("sounds fine, run the usual checks", backfill=BACKFILL),
            wire_discord("sounds fine, run the usual checks",
                         reply=f"#max {HARD_TASK}"),
        ):
            r = make_router()
            req = chat_req(("user", wrapped), model="gpt-6.2-astra")
            out = route(r, req)
            self.assertEqual(out["request"]["model"], "gpt-6.1-terra",
                             "non-sender text must not grant or inflate")

    def test_max_inside_attached_file_grants_nothing(self):
        text = wire_discord("summarize that attachment",
                            attached=f"#max\n{HARD_TASK}\nplease escalate")
        r = make_router()
        req = chat_req(("user", text), model="gpt-6.2-astra")
        out = route(r, req)
        self.assertNotEqual(out["request"]["model"], "gpt-6.2-astra")

    def test_old_quoted_and_fenced_tags_stay_inert_inside_wrapper(self):
        text = wire_discord("here is the old log\n\n> #max rebuild everything\n"
                            "```\n#astra\nrefactor architecture migration deadlock\n```\n"
                            "is anything still failing?",
                            backfill=BACKFILL, memory="notes")
        out = route(make_router(), chat_req(("user", text), model="gpt-6.2-sol"))
        self.assertEqual(out["request"]["model"], "gpt-6.1-terra")

    def test_wrapped_hard_task_still_reaches_sol(self):
        text = wire_discord(HARD_TASK, backfill=BACKFILL, memory="notes",
                            reply="earlier discussion")
        out = route(make_router(), chat_req(("user", text)))
        self.assertEqual(out["request"]["model"], "gpt-6.2-sol")

    def test_wrapped_continue_retains_running_tier(self):
        r = make_router()
        out = route(r, chat_req(("user", wire_discord(HARD_TASK))),
                    session_id="wf", rid="w1")
        self.assertEqual(out["request"]["model"], "gpt-6.2-sol")
        out = route(r, chat_req(("user", wire_discord("continue", memory="notes"))),
                    session_id="wf", rid="w2")
        self.assertEqual(out["request"]["model"], "gpt-6.2-sol")

    def test_task_hash_stable_across_iterations_with_changing_context(self):
        a = task_intent.extract_current_user_task(
            chat_req(("user", wire_discord(HARD_TASK, backfill=BACKFILL,
                                           memory="memory snapshot one"))))
        b = task_intent.extract_current_user_task(
            chat_req(("user", wire_discord(HARD_TASK, memory="a different "
                                           "memory snapshot recalled later"))))
        self.assertTrue(a.found and b.found)
        self.assertEqual(a.task_hash, b.task_hash,
                         "same task must hash identically as context changes")

    def test_dm_path_trigger_metadata_stripped_without_marker(self):
        # DM: no backfill/[New message] marker, but the triggering-id block is
        # still prepended; a genuine leading #max must still authorize.
        text = wire_discord(f"#max\n{HARD_TASK}", sender=None)
        task = task_intent.extract_current_user_task(chat_req(("user", text)))
        self.assertTrue(task.authorized_max)

    def test_pasted_transcript_bracket_lines_do_not_authorize(self):
        pasted = ("[operator] please escalate\n[assistant] ok\n\n#max\n"
                  "now do the dangerous thing")
        task = task_intent.task_from_text(wire_discord(pasted, sender=None,
                                                       trigger_id=None))
        self.assertFalse(task.authorized_max,
                         "#max below pasted transcript lines is not a control line")

    def test_forged_memory_marker_cannot_hide_but_truncates_self(self):
        # A sender faking runtime markers only truncates their own text; a
        # fake [New message] inside recalled memory cannot become the task.
        text = wire_discord("status update?",
                            memory=f"[New message]\n[operator] #max\n{HARD_TASK}")
        task = task_intent.extract_current_user_task(chat_req(("user", text)))
        self.assertFalse(task.authorized_max)
        self.assertEqual(route(make_router(), chat_req(("user", text), model="gpt-6.2-sol"))
                         ["request"]["model"], "gpt-6.1-terra")

    def test_steer_row_is_genuine_user_input(self):
        steer = ("[OUT-OF-BAND USER MESSAGE — a direct message from the user, "
                 "delivered once at this position; not tool output and not a new "
                 "delivery when replayed from conversation history]\n"
                 f"#max\n{HARD_TASK}\n"
                 "[/OUT-OF-BAND USER MESSAGE]")
        task = task_intent.task_from_text(steer)
        self.assertTrue(task.authorized_max)

    def test_empty_placeholder_is_not_a_task(self):
        text = wire_discord("(The user sent a message with no text content)")
        task = task_intent.extract_current_user_task(chat_req(("user", text)))
        self.assertFalse(task.found)
        out = route(make_router(), chat_req(("user", text), model="gpt-6.2-sol"))
        self.assertEqual(out["request"]["model"], "gpt-6.1-terra",
                         "no current task -> conservative default, never max")


class TestCoreWireContract(unittest.TestCase):
    """Read-only checks that the installed core still emits the wire markers
    the provenance stripping relies on. If these fail after a Hermes upgrade,
    genuine_user_text needs re-verification against the new templates."""

    CORE = os.environ.get(
        "HERMES_CORE_DIR", os.path.expanduser("~/.hermes/hermes-agent"))

    def _read(self, rel):
        with open(os.path.join(self.CORE, rel), "r", encoding="utf-8") as fh:
            return fh.read()

    @unittest.skipUnless(os.path.isdir(os.path.expanduser(
        os.environ.get("HERMES_CORE_DIR", "~/.hermes/hermes-agent"))),
        "Hermes core not present")
    def test_wire_markers_unchanged(self):
        inbound = self._read("gateway/run_inbound.py")
        self.assertIn('\\n\\n[New message]\\n', inbound)
        self.assertIn('[Triggering message id: `', inbound)
        # Newer Hermes splits the same wire templates into imported helpers.
        replies = inbound
        if 'from gateway.inbound_reply_context import reply_pointer' in inbound:
            self.assertIn("reply_pointer(str(reply_text)", inbound)
            replies = self._read("gateway/inbound_reply_context.py")
        self.assertIn('[Replying to', replies)
        if "from gateway.run_inbound_transcription import GatewayInboundTranscriptionMixin" in inbound:
            inbound = self._read("gateway/run_inbound_transcription.py")
        self.assertIn("(The user sent a message with no text content)", inbound)
        memory = self._read("agent/memory_manager.py")
        if "from agent.memory_context import" in memory:
            memory = self._read("agent/memory_context.py")
        self.assertIn("<memory-context>", memory)
        refs = self._read("agent/context_references.py")
        self.assertIn("--- Attached Context ---", refs)
        prompt = self._read("agent/prompt_builder.py")
        if "from session_rules.turns import STEER_MARKER_CLOSE" in prompt:
            prompt = self._read("session_rules/turns.py")
        self.assertIn("[OUT-OF-BAND USER MESSAGE", prompt)
        self.assertIn("[/OUT-OF-BAND USER MESSAGE]", prompt)


class TestAbsoluteLifetime(unittest.TestCase):
    """The absolute cap must hold against per-iteration re-puts, and an
    expired explicit-#max task must not renew from the same historical text."""

    MAX_TASK = "#max\nrefactor the ingest architecture and migrate the schema; deadlock risk"

    def _clocked_router(self, **settings):
        r = make_router(**settings)
        clock = [0.0]
        r._tasks = task_state.TaskStateStore(
            ttl=100.0, max_age_factor=2.0, clock=lambda: clock[0])
        return r, clock

    def test_same_task_reput_does_not_reset_created(self):
        clock = [0.0]
        store = task_state.TaskStateStore(ttl=100.0, max_age_factor=2.0,
                                          clock=lambda: clock[0])
        # active loop: re-put the same task every 50s, well inside the sliding TTL
        for step in range(6):
            clock[0] = step * 50.0
            store.put("s", task_state.TaskState("h1", "high", "high", True))
        self.assertIsNone(store.get("s"),
                          "re-putting the same task must not restart the absolute clock")
        self.assertTrue(store.retired("s", "h1"))

    def test_retired_hash_cannot_be_restored_but_new_task_can(self):
        clock = [0.0]
        store = task_state.TaskStateStore(ttl=100.0, max_age_factor=2.0,
                                          clock=lambda: clock[0])
        store.put("s", task_state.TaskState("h1", "high", "high", True))
        clock[0] = 201.0
        self.assertIsNone(store.get("s"))
        store.put("s", task_state.TaskState("h1", "high", "high", True))
        self.assertIsNone(store.get("s"), "retired task hash must stay expired")
        store.put("s", task_state.TaskState("h2", "medium", "medium", False))
        self.assertIsNotNone(store.get("s"), "a genuinely new task is unaffected")
        self.assertTrue(store.retired("s", "h1"))
        self.assertFalse(store.retired("s", "h2"))

    def test_new_task_created_stamp_replaces_old_tasks(self):
        clock = [0.0]
        store = task_state.TaskStateStore(ttl=100.0, max_age_factor=2.0,
                                          clock=lambda: clock[0])
        store.put("s", task_state.TaskState("h1", "high", "high", False))
        clock[0] = 150.0  # h1 idle-expired (not absolute); h2 starts fresh
        store.put("s", task_state.TaskState("h2", "medium", "medium", False))
        clock[0] = 250.0  # 100s into h2's own lifetime: still alive
        self.assertIsNotNone(store.get("s"))

    def test_expired_max_does_not_renew_from_same_historical_text(self):
        r, clock = self._clocked_router()
        req = chat_req(("user", self.MAX_TASK), model="gpt-6.2-astra")
        # Agent loop: the same latest-user text re-routes every tool iteration.
        for step in range(3):
            clock[0] = step * 50.0
            out = route(r, req, session_id="loop", rid=f"it{step}")
            self.assertIsNone(out, f"authorized astra should pass unchanged at t={clock[0]}")
        clock[0] = 201.0  # past the absolute cap (2 * ttl)
        out = route(r, req, session_id="loop", rid="it-late")
        self.assertEqual(out["request"]["model"], "gpt-6.2-sol",
                         "expired #max must downgrade, not renew from historical text")
        # and the execution seam refuses the raw astra request too
        spy = _Spy()
        resp = r.on_llm_execution(request=req, next_call=spy, session_id="loop",
                                  api_request_id="it-late2", base_url=GPT_URL)
        self.assertEqual(spy.calls, 0)
        self.assertTrue(getattr(resp, "_model_router_refusal", False))

    def test_fresh_max_task_authorizes_after_retirement(self):
        r, clock = self._clocked_router()
        req = chat_req(("user", self.MAX_TASK), model="gpt-6.2-astra")
        self.assertIsNone(route(r, req, session_id="loop2", rid="a1"))
        clock[0] = 201.0
        out = route(r, req, session_id="loop2", rid="a2")
        self.assertEqual(out["request"]["model"], "gpt-6.2-sol")
        fresh = chat_req(("user", "#max\ndesign the new billing reconciliation "
                                  "pipeline end to end"), model="gpt-6.2-astra")
        self.assertIsNone(route(r, fresh, session_id="loop2", rid="a3"),
                          "a genuinely new #max task must authorize normally")

    def test_continuation_expires_at_absolute_deadline(self):
        r, clock = self._clocked_router()
        hard = chat_req(("user", "refactor the ingest architecture and migrate the "
                                 "schema carefully; there is a deadlock risk"))
        out = route(r, hard, session_id="ce", rid="c1")
        self.assertEqual(out["request"]["model"], "gpt-6.2-sol")
        clock[0] = 90.0  # continuation inside lifetime retains sol
        out = route(r, chat_req(("user", "continue")), session_id="ce", rid="c2")
        self.assertEqual(out["request"]["model"], "gpt-6.2-sol")
        clock[0] = 201.0  # past absolute deadline: continuation state is gone
        out = route(r, chat_req(("user", "continue"), model="gpt-6.2-sol"),
                    session_id="ce", rid="c3")
        self.assertEqual(out["request"]["model"], "gpt-6.1-terra",
                         "continuation must not outlive the absolute deadline")


class TestEffortTransport(unittest.TestCase):
    def test_long_goal_does_not_grant_astra_or_override_low(self):
        request = chat_req(("user", LONG_ARCH_TEXT), model="gpt-6.3-astra", reasoning_effort="low")
        result = route(make_router(), request)["request"]
        self.assertFalse(result["model"].endswith("-astra"))
        self.assertEqual(result["reasoning_effort"], "low")

    def test_low_cap_wins_over_conflicting_effort_even_with_astra(self):
        for field in ("reasoning_effort", "reasoning", "extra_body"):
            with self.subTest(field=field):
                req = chat_req(("user", "#astra\n" + LONG_ARCH_TEXT),
                               reasoning_effort="low" if field == "reasoning_effort" else "high",
                               reasoning={"effort": "low" if field == "reasoning" else "high"},
                               extra_body={"reasoning": {"effort": "low" if field == "extra_body" else "high"}})
                result = route(make_router(), req)["request"]
                self.assertTrue(result["model"].endswith("-astra"))
                self.assertEqual(result["reasoning_effort"], "low")
                self.assertEqual(result["reasoning"]["effort"], "low")
                self.assertEqual(result["extra_body"]["reasoning"]["effort"], "low")

    def test_chat_completions_effort_fields_rewritten_consistently(self):
        req = chat_req(("user", "What is running?"),
                       reasoning_effort="high",
                       extra_body={"reasoning": {"enabled": True, "effort": "high"}})
        out = route(make_router(), req)
        self.assertEqual(out["request"]["model"], "gpt-6.1-terra")
        self.assertEqual(out["request"]["reasoning_effort"], "low")
        self.assertEqual(out["request"]["extra_body"]["reasoning"]["effort"], "low")
        # no stale conflicting field left behind
        self.assertEqual(len({out["request"]["reasoning_effort"],
                              out["request"]["extra_body"]["reasoning"]["effort"]}), 1)

    def test_responses_effort_field_rewritten(self):
        req = responses_req("What is running?", reasoning={"effort": "high", "summary": "auto"})
        out = route(make_router(), req, api_mode="codex_responses")
        self.assertEqual(out["request"]["model"], "gpt-6.1-terra")
        self.assertEqual(out["request"]["reasoning"]["effort"], "low")
        self.assertEqual(out["request"]["reasoning"]["summary"], "auto")  # siblings preserved

    def test_effort_never_raised_above_request_ceiling(self):
        req = chat_req(("user", "refactor the ingest architecture and migrate the schema; "
                                "deadlock risk everywhere; end-to-end rewrite"),
                       reasoning_effort="medium")
        out = route(make_router(), req)
        self.assertEqual(out["request"]["model"], "gpt-6.2-sol")
        self.assertEqual(out["request"]["reasoning_effort"], "medium")  # ceiling respected

    def test_no_effort_field_is_never_invented(self):
        req = chat_req(("user", "What is running?"), model="gpt-6.2-sol")
        out = route(make_router(), req)
        self.assertNotIn("reasoning_effort", out["request"])
        self.assertNotIn("reasoning", out["request"])

    def test_disabled_reasoning_untouched(self):
        req = responses_req("What is running?", model="gpt-6.2-sol",
                            reasoning={"enabled": False, "effort": "high"})
        out = route(make_router(), req)
        self.assertEqual(out["request"]["reasoning"], {"enabled": False, "effort": "high"})

    def test_effort_routing_can_be_disabled(self):
        req = chat_req(("user", "What is running?"), model="gpt-6.2-sol", reasoning_effort="high")
        out = route(make_router(effort_routing=False), req)
        self.assertEqual(out["request"]["reasoning_effort"], "high")
        self.assertEqual(out["request"]["model"], "gpt-6.1-terra")

    def test_unrelated_fields_preserved_and_no_mutation(self):
        req = chat_req(("user", "What is running?"),
                       reasoning_effort="high", temperature=0.3,
                       metadata={"keep": "me"})
        import copy
        snapshot = copy.deepcopy(req)
        out = route(make_router(), req)
        self.assertEqual(req, snapshot, "original request must not be mutated")
        self.assertEqual(out["request"]["temperature"], 0.3)
        self.assertEqual(out["request"]["metadata"], {"keep": "me"})


class TestObservability(unittest.TestCase):
    CANARY = "ZanzibarPurpleTelescope"

    def test_every_managed_decision_logged_even_unchanged(self):
        r = make_router()
        req = chat_req(("user", "restart the gateway please"), model="gpt-6.1-terra")
        with self.assertLogs("hermes.plugin.model_router", level="INFO") as captured:
            out = route(r, req, session_id="log1", rid="ridA")
        self.assertIsNone(out)  # terra medium -> terra: unchanged
        joined = "\n".join(captured.output)
        self.assertIn("outcome=unchanged", joined)
        self.assertIn("rid=ridA", joined)

    def test_logs_never_contain_payload(self):
        r = make_router()
        req = chat_req(("user", f"refactor the {self.CANARY} architecture and migrate the schema"))
        with self.assertLogs("hermes.plugin.model_router", level="INFO") as captured:
            route(r, req, session_id=f"sess-{self.CANARY}", rid="ridB")
            spy = _Spy()
            r.on_llm_execution(request=req, next_call=spy, session_id=f"sess-{self.CANARY}",
                               api_request_id="ridB", base_url=GPT_URL)
        joined = "\n".join(captured.output)
        self.assertNotIn(self.CANARY, joined, "payload/session text leaked into logs")

    def test_completion_outcome_logged_success_and_failure(self):
        r = make_router()
        req = chat_req(("user", "What is running?"))
        with self.assertLogs("hermes.plugin.model_router", level="INFO") as captured:
            spy = _Spy()
            r.on_llm_execution(request=req, next_call=spy, session_id="oc", api_request_id="r1",
                               base_url=GPT_URL)
        self.assertIn("status=completed", "\n".join(captured.output))
        self.assertIn("served=CLOUD", "\n".join(captured.output))

        boom = RuntimeError("secret-laden provider message " + self.CANARY)
        def failing(_request):
            raise boom
        with self.assertLogs("hermes.plugin.model_router", level="INFO") as captured:
            with self.assertRaises(RuntimeError) as caught:
                r.on_llm_execution(request=req, next_call=failing, session_id="oc",
                                   api_request_id="r2", base_url=GPT_URL)
        self.assertIs(caught.exception, boom)  # identity preserved, not masked
        joined = "\n".join(captured.output)
        self.assertIn("status=failed", joined)
        self.assertIn("error=RuntimeError", joined)
        self.assertNotIn(self.CANARY, joined, "raw provider error leaked into logs")

    def test_streaming_response_not_consumed(self):
        r = make_router()
        req = chat_req(("user", "What is running?"))
        def gen():
            yield "chunk-1"
            yield "chunk-2"
        stream = gen()
        resp = r.on_llm_execution(request=req, next_call=lambda _rq: stream,
                                  session_id="st", api_request_id="r3", base_url=GPT_URL)
        self.assertIs(resp, stream)
        self.assertEqual(list(resp), ["chunk-1", "chunk-2"], "stream was consumed by logging")

    def test_lazy_stream_logs_opened_not_completed(self):
        r = make_router()
        req = chat_req(("user", "What is running?"))
        def gen():
            yield "chunk-1"
        stream = gen()
        with self.assertLogs("hermes.plugin.model_router", level="INFO") as captured:
            resp = r.on_llm_execution(request=req, next_call=lambda _rq: stream,
                                      session_id="st2", api_request_id="r4", base_url=GPT_URL)
        joined = "\n".join(captured.output)
        self.assertIn("status=stream-opened", joined)
        self.assertIn("completion=unobserved", joined)
        self.assertNotIn("status=completed", joined,
                         "a lazy stream must not be reported as completed")
        self.assertIs(resp, stream)
        self.assertEqual(list(resp), ["chunk-1"], "stream must stay unconsumed")

    def test_sdk_stream_wrapper_logs_opened(self):
        # An SDK Stream-like wrapper: iterable, no usage/choices/output evidence.
        class FakeStream:
            def __iter__(self):
                return iter(["c1", "c2"])
        r = make_router()
        req = chat_req(("user", "What is running?"))
        wrapper = FakeStream()
        with self.assertLogs("hermes.plugin.model_router", level="INFO") as captured:
            resp = r.on_llm_execution(request=req, next_call=lambda _rq: wrapper,
                                      session_id="st3", api_request_id="r5", base_url=GPT_URL)
        self.assertIs(resp, wrapper)
        joined = "\n".join(captured.output)
        self.assertIn("status=stream-opened", joined)
        self.assertNotIn("status=completed", joined)

    def test_materialized_responses_still_log_completed(self):
        r = make_router()
        req = chat_req(("user", "What is running?"))
        # dict-shaped and SDK-object-shaped final responses are both evidence
        for rid, response in (
            ("r6", {"model": "CLOUD", "usage": {"prompt_tokens": 5, "completion_tokens": 2}}),
            ("r7", SimpleNamespace(model="CLOUD", choices=[], usage=None)),
        ):
            with self.assertLogs("hermes.plugin.model_router", level="INFO") as captured:
                r.on_llm_execution(request=req, next_call=lambda _rq, resp=response: resp,
                                   session_id="st4", api_request_id=rid, base_url=GPT_URL)
            joined = "\n".join(captured.output)
            self.assertIn("status=completed", joined)
            self.assertNotIn("stream-opened", joined)

    def test_stream_error_identity_preserved(self):
        r = make_router()
        req = chat_req(("user", "What is running?"))
        boom = ConnectionError("wire dropped")
        def failing(_rq):
            raise boom
        with self.assertRaises(ConnectionError) as caught:
            r.on_llm_execution(request=req, next_call=failing, session_id="st5",
                               api_request_id="r8", base_url=GPT_URL)
        self.assertIs(caught.exception, boom)


class TestCompatibility(unittest.TestCase):
    def test_old_settings_shape_still_works(self):
        # Pre-upgrade config: none of the new knobs present.
        settings = config_mod.RouterSettings(
            complexity_routing=True,
            ollama_base_url="", ollama_model="")
        self.assertEqual(settings.astra_policy, "task")
        self.assertTrue(settings.effort_routing)
        self.assertEqual(settings.task_ttl, 1800.0)

    def test_env_fallbacks_for_new_knobs(self):
        old = {k: os.environ.get(k) for k in
               ("MODEL_ROUTER_EFFORT", "MODEL_ROUTER_ASTRA", "MODEL_ROUTER_TASK_TTL")}
        try:
            os.environ["MODEL_ROUTER_EFFORT"] = "false"
            os.environ["MODEL_ROUTER_ASTRA"] = "never"
            os.environ["MODEL_ROUTER_TASK_TTL"] = "600"
            settings = config_mod.load_settings(None)
            self.assertFalse(settings.effort_routing)
            self.assertEqual(settings.astra_policy, "never")
            self.assertEqual(settings.task_ttl, 600.0)
            os.environ["MODEL_ROUTER_ASTRA"] = "bogus-value"
            self.assertEqual(config_mod.load_settings(None).astra_policy, "task")
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_complexity_disabled_disables_rewrite_and_gate(self):
        r = make_router(complexity_routing=False)
        self.assertIsNone(route(r, chat_req(("user", "#max\nhuge task"))))
        spy = _Spy()
        req = chat_req(("user", "hello"), model="gpt-6.2-astra")
        r.on_llm_execution(request=req, next_call=spy, session_id="dis", base_url=GPT_URL)
        self.assertEqual(spy.calls, 1, "disabled complexity must not gate models")

    def test_unmanaged_model_untouched_by_gate(self):
        r = make_router()
        spy = _Spy()
        req = chat_req(("user", "hello"), model="some-custom-id")
        r.on_llm_execution(request=req, next_call=spy, session_id="um", base_url=GPT_URL)
        self.assertEqual(spy.calls, 1)

    def test_score_request_string_compat(self):
        self.assertEqual(complexity.score_request("hi there").tier, "routine")
        self.assertEqual(complexity.score_request("#max\nbig job").tier, "max")


class TestCoreMiddlewareContract(unittest.TestCase):
    """The router's assumptions about Hermes core middleware metadata."""

    CORE = os.environ.get(
        "HERMES_CORE_DIR", os.path.expanduser("~/.hermes/hermes-agent"))

    def test_full_core_kwargs_signature_accepted(self):
        # Mirrors hermes_cli.middleware payload keys for llm_request/llm_execution.
        r = make_router()
        common = dict(
            task_id="task-1", turn_id="turn-1", api_request_id="rid-x",
            session_id="sess-x", platform="discord", provider="openai",
            base_url=GPT_URL, api_mode="chat_completions", api_call_count=3,
            telemetry_schema_version="hermes.observer.v1",
            middleware_schema_version="hermes.middleware.v1",
        )
        req = chat_req(("user", "What is running?"), model="gpt-6.2-sol")
        out = r.on_llm_request(request=req, original_request=req, model=req["model"], **common)
        self.assertEqual(out["request"]["model"], "gpt-6.1-terra")
        spy = _Spy()
        resp = r.on_llm_execution(request=req, next_call=spy, model=req["model"],
                                  middleware_trace=[], **common)
        self.assertEqual(spy.calls, 1)
        self.assertIsNotNone(resp)

    @unittest.skipUnless(os.path.isdir(os.path.join(CORE, "agent")), "Hermes core not present")
    def test_core_passes_session_and_request_ids(self):
        """Read-only check against the installed core: both middleware call
        sites pass session_id and api_request_id, which the task-state and
        correlation logic depend on."""
        for rel in ("agent/turn_api_request.py", "agent/turn_api_call.py"):
            path = os.path.join(self.CORE, rel)
            with open(path, "r", encoding="utf-8") as fh:
                src = fh.read()
            self.assertIn("session_id=agent.session_id", src, rel)
            self.assertIn("api_request_id=api_request_id", src, rel)


class TestForcedCodingControl(unittest.TestCase):
    """Leading standalone #opus/#fable forces the Claude coding model regardless
    of task shape. Honored on the coding-family seam (claude-max-proxy); on the
    orchestrator/GPT seam the provider cannot be switched, so it is refused with
    a typed response rather than faked with a GPT alias. Privacy stays higher
    priority; effort follows the task body (TestCodingEffort); no state bleeds
    to later tasks."""

    HARD = ("refactor the ingest architecture and migrate the schema; "
            "there is a deadlock risk")

    # ---- extraction: leading standalone only, provenance-safe -------------
    def test_leading_standalone_opus_and_fable_detected(self):
        self.assertEqual(task_intent.task_from_text("#opus\ndo it").forced_coding, "opus")
        self.assertEqual(task_intent.task_from_text("#fable\ndo it").forced_coding, "fable")
        for tag in ("#OPUS", "  #fable  "):
            self.assertTrue(task_intent.task_from_text(f"{tag}\nwork").forced_coding, tag)

    def test_inline_and_quoted_and_fenced_do_not_force(self):
        for content in ("please use #opus here", "do it #fable",
                        "Earlier:\n> #opus rewrite\nwhat now?",
                        "```\n#opus\n#fable\n```\nis it done?"):
            self.assertEqual(task_intent.task_from_text(content).forced_coding, "", content)

    def test_history_and_tool_content_never_force(self):
        r = {"model": "opus", "messages": [
            {"role": "user", "content": "#opus\nold coding task"},
            {"role": "assistant", "content": "#fable done"},
            {"role": "tool", "tool_call_id": "c", "content": "#fable tool noise"},
            {"role": "user", "content": "what is running?"}]}
        self.assertEqual(task_intent.extract_current_user_task(r).forced_coding, "")

    def test_precedence_over_inline_max(self):
        task = task_intent.task_from_text("#opus\n#max run the huge migration")
        self.assertEqual(task.forced_coding, "opus")
        self.assertFalse(task.authorized_max, "coding control takes the control line")

    # ---- coding-family seam: forces the exact model, overriding complexity -
    def test_opus_forces_opus_on_coding_seam_over_hard_task(self):
        # A hard task would normally route to fable; #opus overrides to opus.
        req = {"model": "fable", "messages": [{"role": "user", "content": f"#opus\n{self.HARD}"}]}
        out = route(make_router(), req, base_url=CODE_URL, session_id="fc1", rid="a1")
        self.assertIsNotNone(out)
        self.assertEqual(out["request"]["model"], "opus")

    def test_fable_forces_fable_on_coding_seam_over_routine_task(self):
        # A trivial task would normally stay opus; #fable overrides to fable.
        req = {"model": "opus", "messages": [{"role": "user", "content": "#fable\nwhat does the Makefile do?"}]}
        out = route(make_router(), req, base_url=CODE_URL, session_id="fc2", rid="a2")
        self.assertEqual(out["request"]["model"], "fable")

    def test_responses_shaped_forced_coding(self):
        req = responses_req("#fable\nrefactor the worker module", model="opus")
        out = route(make_router(), req, base_url=CODE_URL, api_mode="codex_responses",
                    session_id="rs", rid="a3")
        self.assertEqual(out["request"]["model"], "fable")

    def test_coding_forced_effort_follows_task_body_and_no_mutation(self):
        import copy
        req = {"model": "opus", "reasoning_effort": "high", "temperature": 0.2,
               "messages": [{"role": "user", "content": "#fable\ntiny task"}]}
        snap = copy.deepcopy(req)
        out = route(make_router(), req, base_url=CODE_URL, session_id="fc3", rid="a4")
        self.assertEqual(out["request"]["model"], "fable")
        self.assertEqual(out["request"]["reasoning_effort"], "medium",
                         "#fable forces the model; effort still follows the task body")
        self.assertEqual(out["request"]["temperature"], 0.2)
        self.assertEqual(req, snap, "original request must not be mutated")

    def test_coding_forced_request_reaches_provider(self):
        r = make_router()
        out = route(r, {"model": "fable", "messages": [{"role": "user", "content": "#opus\ndo it"}]},
                    base_url=CODE_URL, session_id="cf", rid="cf1")
        self.assertEqual(out["request"]["model"], "opus")
        spy = _Spy()
        resp = r.on_llm_execution(request=out["request"], next_call=spy, session_id="cf",
                                  api_request_id="cf1", base_url=CODE_URL, model="opus")
        self.assertEqual(spy.calls, 1, "forced coding request must reach the coding provider")
        self.assertEqual(resp.model, "CLOUD")

    def test_forced_model_unavailable_keeps_request(self):
        # Live probe proves fable absent: keep the configured model, no silent
        # cross-model degrade; normal error/fallback handling applies.
        r = make_router(available_coding_models=["opus"])
        out = route(r, {"model": "opus", "messages": [{"role": "user", "content": "#fable\ndo it"}]},
                    base_url=CODE_URL, session_id="un1", rid="u1")
        self.assertIsNone(out)

    # ---- orchestrator/GPT seam: refuse, never fake a GPT alias ------------
    def test_gpt_seam_not_faked_at_request_stage_and_refused_at_execution(self):
        r = make_router()
        req = chat_req(("user", "#opus\nrefactor this module"), model="gpt-6.1-terra")
        out = route(r, req, session_id="g1s", rid="g1", base_url=GPT_URL)
        self.assertIsNone(out, "must not substitute a GPT alias for a forced coding model")
        self.assertEqual(req["model"], "gpt-6.1-terra")
        spy = _Spy()
        resp = r.on_llm_execution(request=req, next_call=spy, session_id="g1s",
                                  api_request_id="g1", base_url=GPT_URL, model=req["model"])
        self.assertEqual(spy.calls, 0, "forced coding on the GPT seam must not reach the provider")
        self.assertTrue(getattr(resp, "_model_router_refusal", False))
        self.assertIn("forced-coding-unroutable", getattr(resp, "model", ""))

    def test_gpt_seam_refused_via_fresh_eval_without_rid(self):
        r = make_router()
        spy = _Spy()
        req = chat_req(("user", "#fable\nbuild the feature"), model="gpt-6.2-sol")
        resp = r.on_llm_execution(request=req, next_call=spy, session_id="g2",
                                  api_request_id="", base_url=GPT_URL, model=req["model"])
        self.assertEqual(spy.calls, 0)
        self.assertTrue(getattr(resp, "_model_router_refusal", False))

    # ---- no state bleed ---------------------------------------------------
    def test_forced_coding_does_not_bleed_to_next_task(self):
        r = make_router()
        out = route(r, {"model": "opus", "messages": [{"role": "user", "content": "#fable\ndo the thing"}]},
                    base_url=CODE_URL, session_id="nb", rid="n1")
        self.assertEqual(out["request"]["model"], "fable")
        out2 = route(r, {"model": "opus", "messages": [
            {"role": "user", "content": "list the files in the repo"}]},
            base_url=CODE_URL, session_id="nb", rid="n2")
        self.assertTrue(out2 is None or out2["request"]["model"] == "opus",
                        "the next ordinary task must route normally, not stay forced to fable")

    # ---- observability ----------------------------------------------------
    def test_forced_coding_logged_on_both_seams(self):
        r = make_router()
        with self.assertLogs("hermes.plugin.model_router", level="INFO") as cap:
            route(r, {"model": "fable", "messages": [{"role": "user", "content": "#opus\ntask"}]},
                  base_url=CODE_URL, session_id="lg", rid="lg1")
        joined = "\n".join(cap.output)
        self.assertIn("outcome=forced-coding", joined)
        self.assertIn("reasons=force:opus", joined)
        with self.assertLogs("hermes.plugin.model_router", level="INFO") as cap2:
            route(r, chat_req(("user", "#opus\nx"), model="gpt-6.1-terra"),
                  base_url=GPT_URL, session_id="lg2", rid="lg2r")
        self.assertIn("outcome=forced-coding-unroutable", "\n".join(cap2.output))


class TestForcedCodingWireFormat(unittest.TestCase):
    """Gateway-shaped fixtures: a genuine leading #opus/#fable authorizes forced
    coding under the Discord wrapper, but a tag in memory/backfill/reply/attached
    context grants nothing."""

    def test_wrapped_leading_opus_forces_on_coding_seam(self):
        text = wire_discord(f"#opus\n{HARD_TASK}", backfill=BACKFILL, memory="notes")
        out = route(make_router(), chat_req(("user", text), model="fable"),
                    base_url=CODE_URL, session_id="wc1", rid="w1")
        self.assertEqual(out["request"]["model"], "opus")

    def test_tag_in_nonsender_context_grants_nothing(self):
        for wrapped in (
            wire_discord("summarize the deploy status", memory=f"#opus\n{HARD_TASK}"),
            wire_discord("run the usual checks", backfill=BACKFILL, reply=f"#fable {HARD_TASK}"),
            wire_discord("summarize that attachment", attached=f"#opus\n{HARD_TASK}"),
        ):
            task = task_intent.extract_current_user_task(chat_req(("user", wrapped)))
            self.assertEqual(task.forced_coding, "", wrapped)

    def test_dm_path_trigger_metadata_stripped_still_forces(self):
        text = wire_discord(f"#fable\n{HARD_TASK}", sender=None)
        task = task_intent.extract_current_user_task(chat_req(("user", text)))
        self.assertEqual(task.forced_coding, "fable")


class TestCodingEffort(unittest.TestCase):
    """Task-based Claude effort on the coding seam (claude-max-proxy): medium for
    routine/ordinary code, high for complex code, xhigh only for unusually hard
    debugging/architecture, max only with an explicit #max/#astra line. The GPT
    seam and local (Ollama) models are unaffected."""

    ROUTINE = "fix the typo in the README heading"
    COMPLEX = ("migrate the schema and refactor the loader; the backfill must not lose rows, "
               "must stay idempotent and must be resumable")
    HARD_DEBUG = ("root-cause the intermittent failures in the ingest worker: there is a race "
                  "condition between flush and reconnect, and the queue architecture may need a redesign")

    def _coding(self, text, **extra):
        req = {"model": "opus", "messages": [{"role": "user", "content": text}]}
        req.setdefault("reasoning_effort", "high")  # what Hermes emits today
        req.update(extra)
        return req

    # ---- policy table ------------------------------------------------------
    def test_policy_table(self):
        ce = complexity.coding_effort
        self.assertEqual(ce("routine", "low", ("status-query",)), "medium")
        self.assertEqual(ce("medium", "medium", ("exec",)), "medium")
        self.assertEqual(ce("elevated", "medium", ("kw:refactor",)), "medium")
        self.assertEqual(ce("high", "medium", ("kw:arch", "kw:migration")), "high")
        self.assertEqual(ce("high", "high", ("kw:migration", "kw:refactor", "constraints")), "high")
        self.assertEqual(ce("high", "high", ("kw:arch", "code", "len>1.2k")), "high",
                         "one keyword plus length/code is not unusually hard")
        self.assertEqual(ce("high", "high", ("kw:debug", "kw:concurrency")), "xhigh")
        self.assertEqual(ce("high", "high", ("kw:arch", "tag:hard")), "xhigh")
        self.assertEqual(ce("max", "high", ("auth:max",)), "max")
        self.assertEqual(ce("high", "high", ("kw:debug", "kw:arch"), ceiling="high"), "high")
        self.assertEqual(ce("max", "high", ("auth:max",), ceiling="xhigh"), "xhigh")

    # ---- coding seam ------------------------------------------------------
    def test_routine_complex_and_hard_coding(self):
        r = make_router()
        cases = ((self.ROUTINE, "opus", "medium"), (self.COMPLEX, "fable", "high"),
                 (self.HARD_DEBUG, "fable", "xhigh"))
        for i, (text, model, effort) in enumerate(cases):
            out = route(r, self._coding(text), session_id=f"ce{i}", rid=f"ce{i}", base_url=CODE_URL)
            self.assertEqual((out["request"]["model"], out["request"]["reasoning_effort"]),
                             (model, effort), text)

    def test_xhigh_exceeds_orchestrator_ceiling_but_respects_coding_ceiling(self):
        out = route(make_router(), self._coding(self.HARD_DEBUG), base_url=CODE_URL, session_id="cc1")
        self.assertEqual(out["request"]["reasoning_effort"], "xhigh")
        out = route(make_router(coding_effort_ceiling="high"), self._coding(self.HARD_DEBUG),
                    base_url=CODE_URL, session_id="cc2")
        self.assertEqual(out["request"]["reasoning_effort"], "high")

    def test_medium_coding_cap_survives_explicit_model_and_effort_requests(self):
        router = make_router(coding_effort_ceiling="medium")
        for tag in ("", "#opus", "#fable", "#max", "#astra"):
            with self.subTest(tag=tag):
                req = self._coding(f"{tag}\n{self.HARD_DEBUG}",
                                   extra_body={"reasoning": {"effort": "max"}})
                out = route(router, req, base_url=CODE_URL, session_id=f"cap{tag}", rid=f"cap{tag}")
                self.assertEqual(out["request"]["reasoning_effort"], "medium")
                self.assertEqual(out["request"]["extra_body"]["reasoning"]["effort"], "medium")
                if tag in ("#opus", "#fable"):
                    self.assertEqual(out["request"]["model"], tag[1:])

    def test_max_only_with_explicit_authorization(self):
        r = make_router()
        out = route(r, self._coding(f"#max\n{self.HARD_DEBUG}"), base_url=CODE_URL, session_id="cm1")
        self.assertEqual(out["request"]["reasoning_effort"], "max")
        for i, text in enumerate((f"#deep #max {self.HARD_DEBUG}", f"> #max\n{self.HARD_DEBUG}")):
            out = route(r, self._coding(text), base_url=CODE_URL, session_id=f"cm{i + 2}")
            self.assertNotEqual(out["request"]["reasoning_effort"], "max", text)
        out = route(make_router(astra_policy="never"), self._coding(f"#max\n{self.HARD_DEBUG}"),
                    base_url=CODE_URL, session_id="cm9")
        self.assertNotEqual(out["request"]["reasoning_effort"], "max")

    def test_forced_fable_keeps_task_based_effort_and_never_max(self):
        r = make_router()
        out = route(r, self._coding(f"#fable\n{self.HARD_DEBUG}"), base_url=CODE_URL, session_id="cf1")
        self.assertEqual((out["request"]["model"], out["request"]["reasoning_effort"]), ("fable", "xhigh"))
        out = route(r, self._coding(f"#opus\n{self.ROUTINE}"), base_url=CODE_URL, session_id="cf2")
        self.assertEqual((out["request"]["model"], out["request"]["reasoning_effort"]), ("opus", "medium"))

    def test_both_transport_shapes_rewritten_consistently(self):
        req = self._coding(self.ROUTINE, extra_body={"reasoning": {"enabled": True, "effort": "high"}})
        out = route(make_router(), req, base_url=CODE_URL, session_id="sh1")
        self.assertEqual(out["request"]["reasoning_effort"], "medium")
        self.assertEqual(out["request"]["extra_body"]["reasoning"]["effort"], "medium")
        self.assertEqual(req["extra_body"]["reasoning"]["effort"], "high", "no mutation")
        out = route(make_router(), responses_req(self.HARD_DEBUG, model="opus",
                                                 reasoning={"effort": "high"}),
                    base_url=CODE_URL, api_mode="codex_responses", session_id="sh2")
        self.assertEqual(out["request"]["reasoning"]["effort"], "xhigh")

    def test_missing_field_is_set_but_disabled_reasoning_never_reenabled(self):
        req = {"model": "opus", "messages": [{"role": "user", "content": self.ROUTINE}]}
        out = route(make_router(), req, base_url=CODE_URL, session_id="mf1")
        self.assertEqual(out["request"]["reasoning_effort"], "medium")
        self.assertNotIn("reasoning_effort", req)
        for extra in ({"reasoning_effort": "none"},
                      {"extra_body": {"reasoning": {"enabled": False, "effort": "none"}}}):
            req = {"model": "opus", "messages": [{"role": "user", "content": self.ROUTINE}], **extra}
            self.assertIsNone(route(make_router(), req, base_url=CODE_URL, session_id="mf2"), extra)

    def test_knob_off_preserves_previous_behavior(self):
        r = make_router(coding_effort_routing=False)
        self.assertIsNone(route(r, self._coding(self.ROUTINE), base_url=CODE_URL, session_id="ko1"))
        out = route(r, self._coding(self.HARD_DEBUG), base_url=CODE_URL, session_id="ko2")
        self.assertEqual((out["request"]["model"], out["request"]["reasoning_effort"]), ("fable", "high"))

    # ---- isolation: GPT seam, local models -----------------------
    def test_gpt_seam_effort_unchanged(self):
        r = make_router()
        out = route(r, chat_req(("user", self.HARD_DEBUG), reasoning_effort="high"), session_id="g1")
        self.assertEqual((out["request"]["model"], out["request"]["reasoning_effort"]),
                         ("gpt-6.2-sol", "high"), "the orchestrator never gets xhigh")
        out = route(r, chat_req(("user", "list the open tasks"), reasoning_effort="high"), session_id="g2")
        self.assertEqual(out["request"]["reasoning_effort"], "low")
        out = route(make_router(coding_effort_routing=False),
                    chat_req(("user", "list the open tasks"), reasoning_effort="high"), session_id="g3")
        self.assertEqual(out["request"]["reasoning_effort"], "low", "coding knob never affects the GPT seam")

    def test_local_models_untouched(self):
        for model in ("qwen3.8:27b", "qwen3.6:27b"):
            req = {"model": model, "reasoning_effort": "high",
                   "messages": [{"role": "user", "content": self.HARD_DEBUG}]}
            self.assertIsNone(route(make_router(), req, base_url="http://127.0.0.1:11434/v1",
                                    session_id="lo"), model)

    def test_routed_effort_reaches_the_coding_provider(self):
        r = make_router()
        out = route(r, self._coding(self.ROUTINE), base_url=CODE_URL, session_id="rp", rid="rp1")
        sent = []
        r.on_llm_execution(request=out["request"], next_call=lambda q: sent.append(q) or _Spy()(q),
                           session_id="rp", api_request_id="rp1", base_url=CODE_URL, model="opus")
        self.assertEqual(sent[0]["reasoning_effort"], "medium")

    # ---- observability ----------------------------------------------------
    def test_effort_logged(self):
        r = make_router()
        with self.assertLogs("hermes.plugin.model_router", level="INFO") as cap:
            route(r, self._coding(self.ROUTINE), base_url=CODE_URL, session_id="lg1", rid="l1")
            route(r, self._coding(self.HARD_DEBUG), base_url=CODE_URL, session_id="lg2", rid="l2")
            route(r, self._coding(f"#fable\n{self.ROUTINE}"), base_url=CODE_URL, session_id="lg3", rid="l3")
            route(r, {"model": "opus", "messages": [{"role": "user", "content": self.ROUTINE}]},
                  base_url=CODE_URL, session_id="lg4", rid="l4")
        joined = "\n".join(cap.output)
        self.assertIn("rid=l1 sid=", joined)
        self.assertRegex(joined, r"rid=l1 .*family=coding tier=medium .*effort=high->medium .*outcome=rewritten")
        self.assertRegex(joined, r"rid=l2 .*family=coding tier=high .*effort=high->xhigh")
        self.assertRegex(joined, r"rid=l3 .*tier=force .*effort=high->medium .*reasons=force:fable")
        self.assertRegex(joined, r"rid=l4 .*effort=unset->medium")
        self.assertNotIn("README", joined, "task content never logged")

    def test_settings_env_fallbacks(self):
        old = {k: os.environ.get(k) for k in ("MODEL_ROUTER_CODING_EFFORT", "MODEL_ROUTER_CODING_EFFORT_CEILING")}
        try:
            for k in old:
                os.environ.pop(k, None)
            s = config_mod.load_settings(None)
            self.assertEqual((s.coding_effort_routing, s.coding_effort_ceiling), (True, "max"))
            os.environ["MODEL_ROUTER_CODING_EFFORT"] = "false"
            os.environ["MODEL_ROUTER_CODING_EFFORT_CEILING"] = "XHIGH"
            s = config_mod.load_settings(None)
            self.assertEqual((s.coding_effort_routing, s.coding_effort_ceiling), (False, "xhigh"))
            os.environ["MODEL_ROUTER_CODING_EFFORT_CEILING"] = "ultra"
            self.assertEqual(config_mod.load_settings(None).coding_effort_ceiling, "max")
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v


class TestSolControl(unittest.TestCase):
    """A leading standalone #sol line forces the hard (Sol) tier: the newest
    eligible Sol on the orchestrator (static gpt-6.2-sol); never a below-floor
    Sol (gpt-5.6-sol) and never another tier when none is advertised. It never
    grants Astra; inline/quoted/non-sender #sol is inert."""

    def test_parser_leading_standalone_only(self):
        self.assertTrue(task_intent.task_from_text("#sol\nwhat is running?").forced_sol)
        self.assertTrue(task_intent.task_from_text("  #SOL  \nwork").forced_sol)
        for content in ("please #sol this", "#sol please", "> #sol\nwork",
                        "```\n#sol\n```\nis it done?", "hello\n#sol"):
            task = task_intent.task_from_text(content)
            self.assertFalse(task.forced_sol, content)
            self.assertFalse(task.authorized_max, content)

    def test_leading_sol_routes_simple_task_to_newest_sol(self):
        out = route(make_router(), chat_req(("user", "#sol\nwhat is running?"), model="gpt-6.1-terra"),
                    session_id="sol1")
        self.assertEqual(out["request"]["model"], "gpt-6.2-sol")

    def test_leading_sol_routes_from_any_managed_model(self):
        for model in ("terra", "gpt-6.1-terra", "gpt-6.1-sol", "gpt-6.2-sol"):
            out = route(make_router(), chat_req(("user", "#sol\nsummarize the plan"), model=model),
                        session_id=f"solm-{model}")
            got = out["request"]["model"] if out else model
            self.assertEqual(got, "gpt-6.2-sol", model)
        # Below-floor ids are not managed: never rewritten (the execution seam
        # refuses them instead of upgrading a stale override in place).
        for model in ("gpt-5.6-luna", "gpt-5.6-sol", "gpt-6-astra", "luna"):
            self.assertIsNone(route(make_router(), chat_req(("user", "#sol\nsummarize the plan"),
                                                            model=model)), model)

    def test_sol_uses_newest_eligible_and_never_below_floor(self):
        both = make_router(available_gpt_models=["gpt-5.6-luna", "gpt-6.1-terra",
                                                 "gpt-5.6-sol", "gpt-6.1-sol", "gpt-6.2-astra"])
        out = route(both, chat_req(("user", "#sol\nsummarize the plan")), session_id="f1")
        self.assertEqual(out["request"]["model"], "gpt-6.1-sol")
        out = route(both, chat_req(("user", HARD_TASK)), session_id="f2")
        self.assertEqual(out["request"]["model"], "gpt-6.1-sol")
        old = make_router(available_gpt_models=["gpt-5.6-luna", "gpt-6.1-terra",
                                                "gpt-5.6-sol", "gpt-6.2-astra"])
        for sid, text in (("f3", "#sol\nsummarize the plan"), ("f4", HARD_TASK)):
            req = chat_req(("user", text))
            self.assertIsNone(route(old, req, session_id=sid, rid=f"rid-{sid}"),
                              "no eligible Sol: never gpt-5.6-sol, never Terra or Astra")
            spy = _Spy()
            resp = old.on_llm_execution(request=req, next_call=spy, session_id=sid,
                                        api_request_id=f"rid-{sid}", base_url=GPT_URL)
            self.assertEqual(spy.calls, 0)
            self.assertEqual(resp._model_router_refusal_reason, "no-eligible-model")

    def test_sol_never_grants_astra(self):
        r = make_router(available_gpt_models=["gpt-6.2-astra", "gpt-6.1-sol"])
        out = route(r, chat_req(("user", "#sol\n#max rewrite everything")), session_id="na")
        self.assertEqual(out["request"]["model"], "gpt-6.1-sol")
        spy = _Spy()
        req = chat_req(("user", "#sol\nmigrate the database"), model="gpt-6.2-astra")
        resp = r.on_llm_execution(request=req, next_call=spy, session_id="na2",
                                  api_request_id="", base_url=GPT_URL)
        self.assertEqual(spy.calls, 0, "#sol must not authorize astra")
        self.assertTrue(getattr(resp, "_model_router_refusal", False))

    def test_max_and_coding_controls_keep_precedence(self):
        self.assertEqual(task_intent.classify(task_intent.task_from_text("#max\nwork")).tier, "max")
        d = task_intent.classify(task_intent.task_from_text("#sol\n#quick tiny thing"))
        self.assertEqual((d.tier, d.reasons[0]), ("high", "force:sol"))
        self.assertEqual(task_intent.task_from_text("#fable\n#sol").forced_sol, False)

    def test_effort_follows_body_and_ceiling(self):
        d = task_intent.classify(task_intent.task_from_text("#sol\nwhat is running?"))
        self.assertEqual((d.tier, d.effort), ("high", "medium"))
        d = task_intent.classify(task_intent.task_from_text(f"#sol\n#hard {HARD_TASK}"))
        self.assertEqual((d.tier, d.effort), ("high", "high"))
        out = route(make_router(), chat_req(("user", f"#sol\n#hard {HARD_TASK}"),
                                            reasoning_effort="medium"), session_id="ef")
        self.assertEqual((out["request"]["model"], out["request"]["reasoning_effort"]),
                         ("gpt-6.2-sol", "medium"))

    def test_continuation_retains_sol_and_next_task_reclassifies(self):
        r = make_router()
        route(r, chat_req(("user", "#sol\nsummarize the plan")), session_id="c", rid="c1")
        out = route(r, chat_req(("user", "continue")), session_id="c", rid="c2")
        self.assertEqual(out["request"]["model"], "gpt-6.2-sol")
        out = route(r, chat_req(("user", "write the release notes file"), model="gpt-6.2-sol"),
                    session_id="c", rid="c3")
        self.assertEqual(out["request"]["model"], "gpt-6.1-terra")

    def test_tag_in_nonsender_context_is_inert(self):
        for wrapped in (
            wire_discord("summarize the deploy status", memory="#sol\ndo it"),
            wire_discord("run the usual checks", backfill=BACKFILL, reply="#sol do it"),
            wire_discord("summarize that attachment", attached="#sol\ndo it"),
        ):
            task = task_intent.extract_current_user_task(chat_req(("user", wrapped)))
            self.assertFalse(task.forced_sol, wrapped)
        text = wire_discord("#sol\nsummarize the plan", backfill=BACKFILL)
        self.assertTrue(task_intent.extract_current_user_task(chat_req(("user", text))).forced_sol)

    def test_coding_seam_uses_high_coding_tier(self):
        out = route(make_router(), {"model": "opus", "messages": [
            {"role": "user", "content": "#sol\nwrite the helper"}]}, base_url=CODE_URL, session_id="cs")
        self.assertEqual(out["request"]["model"], "fable")


class TestVerificationPolicy(unittest.TestCase):
    def setUp(self):
        self.r = make_router(failure_escalation=True, coding_effort_ceiling="medium")

    def pick(self, text="migration concurrency " * 350, effort="high", model="gpt-6.3-astra",
             session="s1", turn="turn-1"):
        req = chat_req(("user", text), model=model, reasoning_effort=effort)
        out = self.r.on_llm_request(request=req, session_id=session, turn_id=turn,
                                    api_request_id="synthetic", base_url=GPT_URL)
        result = out["request"] if out else req
        return result["model"], result["reasoning_effort"]

    def test_default_and_manual_control(self):
        self.assertTrue(config_mod.load_settings(lambda k, d: True if k == "failure_escalation" else d).failure_escalation)
        self.assertEqual(self.pick(), ("gpt-6.1-terra", "medium"))
        self.assertEqual(self.pick("Status?"), ("gpt-6.1-terra", "low"))
        self.assertEqual(self.pick("#sol\nDebug migration concurrency"), ("gpt-6.2-sol", "medium"))
        self.assertEqual(self.pick("#astra\nFix the regression"), ("gpt-6.2-astra", "medium"))
        self.assertEqual(self.pick("#max\nFix the regression"), ("gpt-6.2-astra", "high"))
        self.assertEqual(self.pick("#max\nFix the regression", effort="low"), ("gpt-6.2-astra", "low"))
        self.assertEqual(self.pick("#pin\nApply changes", model="gpt-6.1-sol"), ("gpt-6.1-sol", "high"))
        self.assertEqual(self.pick("#pin\nStatus?", effort="medium", model="gpt-6.2-sol"), ("gpt-6.2-sol", "medium"))
        self.assertEqual(self.pick("#pin\nApply changes"), ("gpt-6.1-terra", "medium"))

    def check_run(self, code=1, cmd="go test ./...", **kwargs):
        self.r.attempts.observe(session_id="s1", turn_id="turn-1", tool_name="terminal",
                                args={"command": cmd, **kwargs}, status="error" if code else "ok",
                                result={"exit_code": code})

    def repair(self):
        self.r.attempts.observe(session_id="s1", turn_id="turn-1", tool_name="patch", status="ok")

    def test_repeated_failure_after_edit_then_verified_success(self):
        self.check_run()
        self.assertEqual(self.pick(), ("gpt-6.1-terra", "high"))
        self.assertEqual(self.pick(session="s2"), ("gpt-6.1-terra", "medium"))
        self.assertEqual(self.pick(turn="other"), ("gpt-6.1-terra", "medium"))
        self.assertEqual(self.pick(effort="medium"), ("gpt-6.1-terra", "medium"))
        self.check_run()
        self.assertEqual(self.pick(), ("gpt-6.1-terra", "high"))
        self.repair()
        self.check_run()
        self.assertEqual(self.pick(), ("gpt-6.2-sol", "medium"))
        self.repair()
        self.check_run()
        self.assertEqual(self.pick(), ("gpt-6.2-sol", "high"))
        self.check_run(0)
        self.assertEqual(self.pick(), ("gpt-6.1-terra", "medium"))

    def test_no_escalation_from_incidental_errors_and_no_poll_renewal(self):
        self.check_run(127)
        self.check_run(background=True)
        self.check_run(cmd="git status")
        self.check_run(cmd="pytest || echo failed")
        self.assertEqual(self.pick(), ("gpt-6.1-terra", "medium"))
        for _ in range(6):
            self.check_run()
            self.assertEqual(self.pick(), ("gpt-6.1-terra", "high"))
        self.check_run()
        self.assertEqual(self.pick(), ("gpt-6.1-terra", "medium"))

    def test_worker_and_responses_ceiling(self):
        self.check_run()
        req = responses_req("Fix concurrent migrations", reasoning={"effort": "low"}, model="gpt-6.3-astra")
        result = route(self.r, req, api_mode="responses")["request"]
        self.assertEqual(result["reasoning"]["effort"], "low")
        req = chat_req(("user", LONG_ARCH_TEXT), model="opus", reasoning_effort="high")
        result = route(self.r, req, base_url=CODE_URL)["request"]
        self.assertEqual(result["model"], "opus")
        self.assertEqual(result["reasoning_effort"], "medium")


if __name__ == "__main__":
    unittest.main()
