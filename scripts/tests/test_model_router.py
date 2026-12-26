"""Unit tests for the model-router plugin.

Run: python3 -m unittest discover -s scripts/tests -p 'test_*.py'

No real secrets or providers are used.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(__file__))
from _loader import load_plugin, submodule  # noqa: E402

complexity = submodule("complexity")
router_mod = submodule("router")
config_mod = submodule("router_config")
local_backend = submodule("local_backend")


def req(*user_texts, system=None, tool=None):
    msgs = []
    if system:
        msgs.append({"role": "system", "content": system})
    for t in user_texts:
        msgs.append({"role": "user", "content": t})
    if tool:
        msgs.append({"role": "tool", "tool_call_id": "c1", "content": tool})
    return {"model": "gpt-6.1-terra", "messages": msgs}


class TestRegistration(unittest.TestCase):
    def test_register_logs_coding_effort_state(self):
        for settings, label in (({}, "coding_effort=off"),
                                ({"complexity_routing": True}, "coding_effort=auto/max"),
                                ({"complexity_routing": True, "coding_effort_ceiling": "high"}, "coding_effort=auto/high"),
                                ({"coding_effort_routing": False}, "coding_effort=off")):
            ctx = SimpleNamespace(get_config=lambda k, d=None, s=settings: s.get(k, d), profile_name="default",
                                  register_middleware=lambda *a: None, register_hook=lambda *a: None)
            with self.assertLogs("hermes.plugin.model_router", level="INFO") as logs:
                load_plugin().register(ctx)
            self.assertIn(label, "\n".join(logs.output))


class PickerTests(unittest.TestCase):
    def register(self, **settings):
        seen = {}
        hooks = {}
        ctx = SimpleNamespace(get_config=settings.get, profile_name="default",
                              register_middleware=seen.__setitem__, register_hook=hooks.__setitem__)
        load_plugin().register(ctx)
        self.assertEqual(set(seen), {"llm_execution"})
        self.assertNotIn("post_tool_call", hooks)
        self.assertIsNone(seen["llm_execution"].__self__._gpt_catalog)
        return seen["llm_execution"]

    def test_no_escalation_and_outcome_logging(self):
        execute = self.register(complexity_routing=False, failure_escalation=True)
        for model, fields in (
            ("gpt-6.1-terra", {"reasoning_effort": "medium"}),
            ("gpt-7.1-sol", {"reasoning": {"effort": "low"}}),
            ("gpt-7-astra", {"extra_body": {"reasoning": {"effort": "high"}}}),
            ("claude-future", {"reasoning_effort": "medium"}),
            ("opus", {}),
        ):
            with self.subTest(model=model):
                request = dict(req("#max\n" + "migration " * 200), model=model, **fields)
                saved = json.dumps(request)
                sent = []
                with self.assertLogs("hermes.plugin.model_router", "INFO") as logs:
                    execute(model=model, request=request, next_call=lambda x: sent.append(x) or {"model": model})
                self.assertEqual([json.dumps(x) for x in sent], [saved])
                self.assertIn("served=" + model, str(logs.output))
                self.assertIn("effort=", str(logs.output))
                self.assertNotIn("migration", str(logs.output))

    def test_policy_still_applies(self):
        for policy, selected, model, text in (
            ("task", "gpt-6.1-terra", "gpt-7-astra", "#max"),
            ("never", "gpt-7-astra", "gpt-7-astra", "hello"),
            ("task", "gpt-5.1-terra", "gpt-5.1-terra", "hello"),
        ):
            with self.subTest(model=model, policy=policy, selected=selected):
                execute = self.register(astra_policy=policy, ollama_base_url="")
                sent = []
                execute(model=selected, request=dict(req(text), model=model), next_call=sent.append)
                self.assertEqual(sent, [])


class TestComplexity(unittest.TestCase):
    def test_routine(self):
        self.assertEqual(complexity.score_request(req("hi there")).tier, "routine")

    def test_high_keyword_needs_substance(self):
        # Two distinct hard categories (arch + refactor scope) -> high (Sol),
        # never max without explicit authorization.
        self.assertEqual(
            complexity.score_request(req("refactor the architecture across the codebase")).tier,
            "high",
        )

    def test_single_keyword_is_not_sol(self):
        # One keyword alone is ambiguous work, not Sol-hard.
        self.assertEqual(complexity.score_request(req("please debug this small helper")).tier, "medium")
        self.assertEqual(complexity.score_request(req("plan the migration")).tier, "elevated")

    def test_forced_tags(self):
        # Explicit max authorization = LEADING STANDALONE control line only.
        self.assertEqual(complexity.score_request(req("#max\nsimple thing")).tier, "max")
        self.assertEqual(complexity.score_request(req("#astra\nsimple thing")).tier, "max")
        # Inline #max is a hard-work hint (Sol at most), never an Astra grant.
        self.assertEqual(complexity.score_request(req("#max simple thing")).tier, "high")
        # #deep / #hard alone no longer grant Astra either.
        self.assertEqual(complexity.score_request(req("#deep think about this")).tier, "high")
        self.assertEqual(complexity.score_request(req("#quick big architecture migration rewrite")).tier, "routine")

    def test_gpt_tier_models(self):
        # Floor policy: Terra covers routine, ordinary execution and
        # ambiguous/planning; Sol (newest eligible) the hard tier; Astra
        # (newest eligible) explicit-only. Nothing below 6.1 or below Terra.
        self.assertEqual(complexity.resolve_model("routine", family="gpt"), "gpt-6.1-terra")
        self.assertEqual(complexity.resolve_model("medium", family="gpt"), "gpt-6.1-terra")
        self.assertEqual(complexity.resolve_model("elevated", family="gpt"), "gpt-6.1-terra")
        self.assertEqual(complexity.resolve_model("high", family="gpt"), "gpt-6.2-sol")
        # Without explicit authorization the max tier clamps to the Sol ceiling.
        self.assertEqual(complexity.resolve_model("max", family="gpt"), "gpt-6.2-sol")
        self.assertEqual(complexity.resolve_model("max", family="gpt", allow_max=True), "gpt-6.2-astra")
        for model in complexity.GPT_TIER_MODELS.values():
            self.assertTrue(complexity.gpt_model_eligible(model), model)

    def test_coding_tier_models(self):
        self.assertEqual(complexity.resolve_model("routine", family="coding"), "opus")
        self.assertEqual(complexity.resolve_model("medium", family="coding"), "opus")
        self.assertEqual(complexity.resolve_model("high", family="coding"), "fable")

    def test_degraded_catalog_refuses_instead_of_degrading(self):
        # Authorized Astra with no eligible Astra advertised: None (refuse),
        # never a Sol or Terra stand-in.
        self.assertIsNone(complexity.resolve_model(
            "max", family="gpt", allow_max=True, available=["gpt-6.1-terra", "gpt-6.1-sol", "gpt-6-astra"]))

    def test_sol_prefers_newest_eligible(self):
        live = ["gpt-5.6-luna", "gpt-6.1-terra", "gpt-5.6-sol", "gpt-6.1-sol", "gpt-6.2-sol", "gpt-6-astra"]
        self.assertEqual(complexity.resolve_model("high", family="gpt", available=live), "gpt-6.2-sol")
        self.assertEqual(complexity.resolve_model("max", family="gpt", available=live), "gpt-6.2-sol")
        self.assertEqual(complexity.resolve_model("high", family="gpt",
                                                  available=["gpt-6.1-terra", "gpt-6.1-sol"]), "gpt-6.1-sol")

    def test_no_below_floor_fallback_for_any_tier(self):
        old = ["gpt-5.6-luna", "gpt-5.6-terra", "gpt-5.6-sol", "gpt-6-astra", "gpt-6.0-sol", "gpt-6.1-luna"]
        for tier in complexity.TIERS:
            for allow in (False, True):
                with self.subTest(tier=tier, allow_max=allow):
                    self.assertIsNone(complexity.resolve_model(tier, family="gpt", available=old,
                                                               allow_max=allow))
        # Terra absent: ordinary work is refused, not moved up to Sol or Astra.
        for tier in ("routine", "medium", "elevated"):
            self.assertIsNone(complexity.resolve_model(tier, family="gpt",
                                                       available=["gpt-6.2-sol", "gpt-6.2-astra"],
                                                       allow_max=True))
        # Sol absent: hard work is refused, not moved down to Terra.
        self.assertIsNone(complexity.resolve_model("high", family="gpt", available=["gpt-6.1-terra"]))
        # Coding family is unchanged and ignores GPT ids.
        self.assertIsNone(complexity.resolve_model("high", family="coding", available=["gpt-5.6-sol"]))

    def test_terra_is_pinned_not_upgraded(self):
        live = ["gpt-6.1-terra", "gpt-6.2-terra", "gpt-6.2-sol"]
        for tier in ("routine", "medium", "elevated"):
            with self.subTest(tier=tier):
                self.assertEqual(complexity.resolve_model(tier, family="gpt", available=live), "gpt-6.1-terra")

    def test_missing_lower_models_never_upshift_to_astra(self):
        self.assertIsNone(complexity.resolve_model("routine", family="gpt", available=["gpt-6.2-astra"]))
        self.assertIsNone(complexity.resolve_model("high", family="gpt", available=["gpt-6.2-astra"]))
        # Even authorized, a routine task never upshifts to Astra by availability.
        self.assertIsNone(complexity.resolve_model("routine", family="gpt", available=["gpt-6.2-astra"],
                                                   allow_max=True))

    def test_eligibility_floor(self):
        for ok in ("gpt-6.1-terra", "gpt-6.1-sol", "gpt-6.2-sol", "gpt-6.2-astra", "gpt-7-terra",
                   "gpt-6.10-sol"):
            self.assertTrue(complexity.gpt_model_eligible(ok), ok)
            self.assertFalse(complexity.gpt_below_floor(ok), ok)
        for bad in ("gpt-5.6-luna", "gpt-5.6-terra", "gpt-5.6-sol", "gpt-6-astra", "gpt-6.0-sol",
                    "gpt-6.1-luna", "gpt-6-1-terra", "GPT-6.1-TERRA", "gpt-6.1-terra-preview",
                    "openai/gpt-5.6-sol", "openai/GPT-6.1-terra", "gpt-4o", "luna"):
            self.assertFalse(complexity.gpt_model_eligible(bad), bad)
            self.assertTrue(complexity.gpt_below_floor(bad), bad)
        # Unrelated local ids that merely start with "gpt" are not OpenAI GPT ids.
        for other in ("opus", "fable", "qwen3.5:27b", "terra", "sol", "astra", "", "gpt4all",
                      "gpt4all-13b-snoozy", "ollama/gpt4all", "gpt-oss:20b", "gptq-llama"):
            self.assertFalse(complexity.gpt_below_floor(other), other)
        # A provider-prefixed id at or above the floor is kept literally: not
        # refused, not normalized, and not treated as a routable family id.
        for kept in ("openai/gpt-6.1-terra", "openrouter/gpt-6.2-sol"):
            self.assertFalse(complexity.gpt_below_floor(kept), kept)
            self.assertFalse(complexity.gpt_model_eligible(kept), kept)
            self.assertIsNone(complexity.alias_to_tier(kept), kept)

    def test_alias_to_tier(self):
        self.assertEqual(complexity.alias_to_tier("gpt-6.1-terra"), "elevated")
        self.assertEqual(complexity.alias_to_tier("terra"), "elevated")
        self.assertEqual(complexity.alias_to_tier("gpt-6.1-sol"), "high")
        self.assertEqual(complexity.alias_to_tier("gpt-6.2-sol"), "high")
        self.assertEqual(complexity.alias_to_tier("sol"), "high")
        self.assertEqual(complexity.alias_to_tier("gpt-6.2-astra"), "max")
        self.assertEqual(complexity.alias_to_tier("fable"), "high")
        # Below-floor ids are not managed (refused at the execution seam).
        for legacy in ("gpt-5.6-luna", "luna", "gpt-5.6-terra", "gpt-5.6-sol", "gpt-6-astra",
                       "gpt-6-1-terra"):
            self.assertIsNone(complexity.alias_to_tier(legacy), legacy)
        self.assertIsNone(complexity.alias_to_tier("some-unknown-model"))


class _Spy:
    """Stands in for the cloud provider. Records every byte it would receive."""

    def __init__(self):
        self.calls = 0
        self.bytes = 0

    def __call__(self, request):
        self.calls += 1
        self.bytes += len(str(request).encode("utf-8"))
        return SimpleNamespace(model="CLOUD", choices=[SimpleNamespace(
            message=SimpleNamespace(content="cloud-answer"))], usage=None)


def _router(**settings):
    base = dict(complexity_routing=True,
                ollama_base_url="", ollama_model="")
    base.update(settings)
    return router_mod.Router(config_mod.RouterSettings(**base))


class TestPrivacyTagsAreText(unittest.TestCase):
    """The selected model decides where a request goes; #privacy and #private do nothing."""

    def test_tagged_requests_and_history_pass_through_unchanged(self):
        for routing in (False, True):
            for tag in ("#privacy", "#private"):
                with self.subTest(routing=routing, tag=tag):
                    request = req(f"{tag} earlier note", f"{tag}\nreview this")
                    seen = []
                    out = _router(complexity_routing=routing).on_llm_execution(
                        request=request, next_call=lambda r: seen.append(r) or "SENT", session_id="s",
                        base_url="http://127.0.0.1:8317/v1", model=request["model"])
                    self.assertEqual(out, "SENT")
                    self.assertIs(seen[0], request)

    def test_malformed_request_does_not_raise(self):
        spy = _Spy()
        self.assertIsNotNone(_router().on_llm_execution(request=None, next_call=spy, session_id="s5"))


class TestProviderExceptionBoundary(unittest.TestCase):
    def test_provider_errors_propagate_unchanged_once(self):
        for enabled in (False, True):
            for error in (RuntimeError("synthetic provider failure"),
                          TimeoutError("synthetic timeout")):
                with self.subTest(routing=enabled, error=type(error).__name__):
                    router = _router(complexity_routing=enabled)
                    request = req("hello")
                    calls = []

                    def downstream(received):
                        calls.append(received)
                        raise error

                    with self.assertRaises(type(error)) as caught:
                        router.on_llm_execution(request=request, next_call=downstream)
                    self.assertIs(caught.exception, error)
                    self.assertEqual(len(calls), 1)
                    self.assertIs(calls[0], request)


class TestRefusalIsTerminal(unittest.TestCase):
    """Incident regression: a refusal carrying finish_reason=content_filter made
    Hermes activate its fallback chain. A refusal must be final."""

    def test_no_refusal_path_signals_content_filter(self):
        cases = {
            "astra-unauthorized": (_router(astra_policy="never"),
                                   {"model": "gpt-6.2-astra", "messages": [{"role": "user", "content": "hi"}]}),
            "model-below-floor": (_router(),
                                  {"model": "gpt-5.6-luna", "messages": [{"role": "user", "content": "hi"}]}),
        }
        for reason, (router, request) in cases.items():
            with self.subTest(reason=reason):
                spy = _Spy()
                resp = router.on_llm_execution(request=request, next_call=spy, session_id=reason)
                self.assertEqual(spy.calls, 0)
                self.assertTrue(resp._model_router_refusal)
                self.assertEqual(resp._model_router_refusal_reason, reason)
                self.assertNotEqual(resp.choices[0].finish_reason, "content_filter")
                self.assertTrue(resp.choices[0].message.content.strip())

    def test_model_floor_gate_at_execution_seam(self):
        # Main-loop provider fallback swaps agent.model in place and re-enters
        # llm_execution: a below-floor or unknown GPT fallback is refused unsent,
        # with routing on or off, whatever the request shape.
        msgs = [{"role": "user", "content": "hi"}]
        refused = {
            "gpt-5.6-sol": {"model": "gpt-5.6-sol", "messages": msgs},
            "openai/gpt-5.6-luna": {"model": "openai/gpt-5.6-luna", "messages": msgs},
            "gpt-6-1-terra": {"model": "gpt-6-1-terra", "messages": msgs},
            "GPT-6.1-TERRA": {"model": "GPT-6.1-TERRA", "messages": msgs},
            "openrouter/openai/gpt-5.6-sol": {"model": "openrouter/openai/gpt-5.6-sol", "messages": msgs},
            "openrouter/openai/gpt-5.4-mini": {"model": "openrouter/openai/gpt-5.4-mini", "messages": msgs},
            "openai:gpt-5.6-luna": {"model": "openai:gpt-5.6-luna", "messages": msgs},
            "azure-gpt-4o": {"model": "azure-gpt-4o", "messages": msgs},
            "gpt-latest": {"model": "gpt-latest", "messages": msgs},
        }
        for routing in (True, False):
            for name, request in refused.items():
                with self.subTest(model=name, routing=routing):
                    spy = _Spy()
                    resp = _router(complexity_routing=routing).on_llm_execution(
                        request=dict(request), next_call=spy, session_id="fb",
                        base_url="http://127.0.0.1:8317/v1", model=name)
                    self.assertEqual(spy.calls, 0)
                    self.assertEqual(resp._model_router_refusal_reason, "model-below-floor")
            # A non-dict request (other API shapes) is judged by the agent model.
            spy = _Spy()
            resp = _router(complexity_routing=routing).on_llm_execution(
                request=SimpleNamespace(messages=msgs), next_call=spy, session_id="nd",
                base_url="http://127.0.0.1:8317/v1", model="gpt-5.6-luna")
            self.assertEqual(spy.calls, 0)
            self.assertEqual(resp._model_router_refusal_reason, "model-below-floor")
        # Eligible, wrapped eligible, Claude and local ids pass through unchanged
        # (as written: no prefix stripped, no proxy capability assumed).
        for model in ("gpt-6.1-terra", "openai/gpt-6.1-terra", "openrouter/openai/gpt-6.2-sol",
                      "azure:gpt-6.1-terra", "opus", "gpt4all", "gpt-oss:20b", "ollama/gpt-oss:20b"):
            with self.subTest(model=model):
                seen = []
                out = _router(complexity_routing=False).on_llm_execution(
                    request={"model": model, "messages": msgs}, next_call=lambda p: seen.append(p) or "OK",
                    session_id="ok", base_url="http://127.0.0.1:8317/v1", model=model)
                self.assertEqual(out, "OK")
                self.assertEqual(seen[0]["model"], model)

    def test_empty_local_content_is_a_local_failure_not_an_answer(self):
        body = b'{"model": "qwen3.5:27b", "choices": [{"message": {"content": "  "}}]}'

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return body

        backend = local_backend.LocalBackend("http://127.0.0.1:11434/v1", "qwen3.5:27b")
        original = local_backend._OPENER
        local_backend._OPENER = SimpleNamespace(open=lambda *a, **k: _Resp())
        try:
            with self.assertRaises(local_backend.LocalUnavailable) as caught:
                backend.chat([{"role": "user", "content": "x"}])
        finally:
            local_backend._OPENER = original
        self.assertEqual(caught.exception.kind, "shape")


AGENT_DIR = os.environ.get("HERMES_AGENT_DIR") or os.path.expanduser("~/.hermes/hermes-agent")
VENV_PY = os.path.join(AGENT_DIR, "venv", "bin", "python")

# Runs inside the Hermes venv: the router as registered llm_execution middleware,
# the real middleware chain, and Hermes' own response checks.
_CORE_SEAM = r"""
import json, os, sys, tempfile
os.environ["HERMES_HOME"] = tempfile.mkdtemp()
sys.path[:0] = [os.environ["HERMES_AGENT_DIR"], os.environ["TESTS_DIR"]]
from types import SimpleNamespace
from _loader import submodule
router_mod, config_mod, lb = submodule("router"), submodule("router_config"), submodule("local_backend")
from hermes_cli.middleware import LLM_EXECUTION_MIDDLEWARE, run_llm_execution_middleware
from hermes_cli.plugins import get_plugin_manager
from agent.transports import get_transport
from agent.turn_recovery import validate_response_shape
from agent.turn_response_check import _derive_finish_reason

out = {}
def run(request, terminal):
    s = config_mod.RouterSettings(complexity_routing=True)
    mw = get_plugin_manager()._middleware
    mw[LLM_EXECUTION_MIDDLEWARE] = [router_mod.Router(s).on_llm_execution]
    return run_llm_execution_middleware(request, terminal, session_id="seam", model=request["model"],
                                        base_url="http://127.0.0.1:8317/v1", api_mode="chat_completions")

cloud = []
refused = {"model": "gpt-5.6-luna", "messages": [{"role": "user", "content": "hello"}]}
resp = run(refused, lambda p: cloud.append(p))
agent = SimpleNamespace(api_mode="chat_completions", _get_transport=lambda: get_transport("chat_completions"),
                        _should_treat_stop_as_truncated=lambda *a, **k: False)
out["cloud_calls"] = len(cloud)
out["refusal"] = bool(getattr(resp, "_model_router_refusal", False))
out["shape_invalid"] = validate_response_shape(agent, resp)[0]
out["finish_reason"] = _derive_finish_reason(agent, resp, refused["messages"])
legacy = lb.make_response("x", model="m", finish_reason="content_filter")
out["legacy_finish_reason"] = _derive_finish_reason(agent, legacy, refused["messages"])

sent = []
run({"model": "gpt-6.1-terra", "messages": [{"role": "user", "content": "#privacy hello"}]},
    lambda p: sent.append(p) or lb.make_response("cloud", model="c"))
out["tagged_calls"] = len(sent)

err = TimeoutError("synthetic provider timeout")
def boom(p):
    raise err
try:
    run({"model": "gpt-6.1-terra", "messages": [{"role": "user", "content": "hello"}]}, boom)
    out["exc"] = "none"
except TimeoutError as caught:
    out["exc"] = "same" if caught is err else "different"
print(json.dumps(out))
"""


@unittest.skipUnless(os.path.exists(VENV_PY), "Hermes venv not installed")
class TestHermesCoreSeam(unittest.TestCase):
    """The refusal as installed Hermes sees it through the real middleware chain."""

    def test_refusal_is_terminal_in_hermes_core(self):
        r = subprocess.run([VENV_PY, "-c", _CORE_SEAM], capture_output=True, text=True, timeout=180,
                           env=dict(os.environ, HERMES_AGENT_DIR=AGENT_DIR,
                                    TESTS_DIR=os.path.dirname(os.path.abspath(__file__))))
        self.assertEqual(r.returncode, 0, r.stderr[-2000:])
        out = json.loads(r.stdout.strip().splitlines()[-1])
        self.assertEqual(out["cloud_calls"], 0)
        self.assertTrue(out["refusal"])
        self.assertFalse(out["shape_invalid"])  # an invalid shape also triggers eager fallback
        self.assertEqual(out["finish_reason"], "stop")
        # Why the old shape leaked: core routes content_filter to its fallback handler.
        self.assertEqual(out["legacy_finish_reason"], "content_filter")
        self.assertEqual(out["tagged_calls"], 1)
        self.assertEqual(out["exc"], "same")


class TestComplexityRewrite(unittest.TestCase):
    def test_orchestrator_upgrades_high(self):
        r = _router()
        out = r.on_llm_request(
            request=req("refactor the whole architecture and migrate the schema end-to-end"),
            base_url="http://127.0.0.1:8317/v1",
        )
        self.assertIsNotNone(out)
        self.assertEqual(out["request"]["model"], "gpt-6.2-sol")

    def test_coding_family_high_picks_fable(self):
        r = _router()
        request = {"model": "opus",
                   "messages": [{"role": "user", "content": "refactor architecture, migrate schema, rewrite module"}]}
        out = r.on_llm_request(request=request, base_url="http://127.0.0.1:3456/v1")
        self.assertIsNotNone(out)
        self.assertEqual(out["request"]["model"], "fable")

    def test_unmanaged_model_untouched(self):
        r = _router()
        request = {"model": "some-custom-id", "messages": [{"role": "user", "content": "hi"}]}
        self.assertIsNone(r.on_llm_request(request=request, base_url="http://127.0.0.1:8317/v1"))

    def test_disabled_complexity_noop(self):
        r = _router(complexity_routing=False)
        self.assertIsNone(r.on_llm_request(request=req("#max huge"), base_url="http://127.0.0.1:8317/v1"))


if __name__ == "__main__":
    unittest.main()
