"""Newest-in-family Sol/Astra routing from the live CLIProxyAPI model catalog.

Run: python3 -m unittest discover -s scripts/tests -p 'test_model_catalog.py'

No network: every catalog fetch goes through an injected fake opener, and the
synthetic bearer value below is not a real credential.
"""

from __future__ import annotations

import io
import json
import logging
import os
import sys
import unittest
import urllib.error
import urllib.request
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from _loader import load_plugin, submodule  # noqa: E402

complexity = submodule("complexity")
try:
    catalog_mod = submodule("model_catalog")
except ModuleNotFoundError:  # RED stage: module not written yet
    catalog_mod = SimpleNamespace(MAX_BYTES=0, MAX_IDS=0)
router_mod = submodule("router")
config_mod = submodule("router_config")

FAKE_KEY = "test-not-a-real-key-0000"
LOGGER = "hermes.plugin.model_router"
LIVE = ["gpt-5.6-luna", "gpt-6.1-terra", "gpt-5.6-sol", "gpt-6.1-sol", "gpt-6.2-sol",
        "gpt-6-astra", "gpt-6.1-astra"]

MALFORMED = [
    "GPT-6.9-SOL", "Gpt-6.9-sol", " gpt-6.9-sol", "gpt-6.9-sol ", "gpt-6.9-sol\n",
    "gpt-6.9-sol-preview", "gpt-6.9-sol-mini", "openai/gpt-6.9-sol", "gpt-6.9.1-sol",
    "gpt-06.9-sol", "gpt-6.09-sol", "gpt-6.-sol", "gpt-.9-sol", "gpt-6.9sol",
    "gpt-6.9_sol", "gpt-6.9-Sol", "gpt-6.9-sols", "gpt6.9-sol", "gpt-6.9-",
    "gpt-1234-sol", "gpt-6.1234-sol", "gpt-６-sol", "gpt-6.9-sol\x00", "",
]


def _user(text):
    return {"model": "gpt-6.1-terra", "messages": [{"role": "user", "content": text}]}


class FakeCatalog:
    """Stand-in live catalog: counts lookups, returns a fixed snapshot."""

    def __init__(self, ids):
        self.ids = None if ids is None else tuple(ids)
        self.calls = 0

    def snapshot(self):
        self.calls += 1
        return self.ids


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    """Records requests; replies with a body, or raises ``exc``."""

    def __init__(self, body=None, exc=None):
        self.body, self.exc, self.requests = body, exc, []

    def open(self, req, timeout=None):
        self.requests.append((req, timeout))
        if self.exc is not None:
            raise self.exc
        raw = self.body if isinstance(self.body, bytes) else json.dumps(self.body).encode()
        return _Resp(raw)


def _models(*ids):
    return {"object": "list", "data": [{"id": i, "object": "model"} for i in ids]}


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _router(catalog=None, **settings):
    base = dict(complexity_routing=True, privacy_routing=True, ollama_base_url="", ollama_model="")
    base.update(settings)
    return router_mod.Router(config_mod.RouterSettings(**base), gpt_catalog=catalog)


def _route(router, text, *, model="gpt-6.1-terra", base_url="http://127.0.0.1:8317/v1", sid="s1", rid=""):
    req = dict(_user(text), model=model)
    out = router.on_llm_request(request=req, base_url=base_url, session_id=sid, api_request_id=rid)
    return (out or {}).get("request", req)["model"]


# --------------------------------------------------------------------- parsing
class TestStrictModelIds(unittest.TestCase):
    def test_parses_canonical_ids(self):
        self.assertEqual(complexity.parse_family_model("gpt-6.2-sol"), ("sol", (6, 2)))
        self.assertEqual(complexity.parse_family_model("gpt-6.10-sol"), ("sol", (6, 10)))
        self.assertEqual(complexity.parse_family_model("gpt-6-astra"), ("astra", (6, 0)))
        self.assertEqual(complexity.parse_family_model("gpt-7-astra"), ("astra", (7, 0)))
        self.assertEqual(complexity.parse_family_model("gpt-5.6-luna"), ("luna", (5, 6)))
        self.assertEqual(complexity.parse_family_model("gpt-6.1-terra"), ("terra", (6, 1)))

    def test_rejects_malformed_variants(self):
        for bad in MALFORMED + [None, 6, b"gpt-6.9-sol", ["gpt-6.9-sol"]]:
            with self.subTest(bad=bad):
                self.assertIsNone(complexity.parse_family_model(bad))


class TestNewestInFamily(unittest.TestCase):
    def test_6_2_beats_6_1(self):
        self.assertEqual(complexity.newest_family_model("sol", ["gpt-6.1-sol", "gpt-6.2-sol"]), "gpt-6.2-sol")
        self.assertEqual(complexity.newest_family_model("sol", ["gpt-6.2-sol", "gpt-6.1-sol"]), "gpt-6.2-sol")

    def test_numeric_not_lexical_ordering(self):
        ids = ["gpt-6.9-sol", "gpt-6.10-sol", "gpt-6.2-sol", "gpt-5.60-sol"]
        self.assertEqual(complexity.newest_family_model("sol", ids), "gpt-6.10-sol")
        self.assertEqual(complexity.newest_family_model("sol", ids + ["gpt-7-sol"]), "gpt-7-sol")
        self.assertEqual(complexity.newest_family_model("astra", ["gpt-6-astra", "gpt-6.1-astra"]),
                         "gpt-6.1-astra")

    def test_malformed_and_other_families_ignored(self):
        ids = ["gpt-6.1-sol"] + [m.replace("6.9", "9.9") for m in MALFORMED] + ["gpt-9-astra", "gpt-9-terra"]
        self.assertEqual(complexity.newest_family_model("sol", ids), "gpt-6.1-sol")
        self.assertIsNone(complexity.newest_family_model("sol", ["gpt-9-astra", "GPT-9-SOL"]))
        self.assertIsNone(complexity.newest_family_model("sol", []))
        self.assertIsNone(complexity.newest_family_model("bogus", ["gpt-6.1-sol"]))


class TestResolveNewest(unittest.TestCase):
    def test_sol_tier_picks_newest_live_sol(self):
        self.assertEqual(complexity.resolve_model("high", family="gpt", available=LIVE), "gpt-6.2-sol")

    def test_authorized_max_picks_newest_live_astra(self):
        self.assertEqual(complexity.resolve_model("max", family="gpt", available=LIVE, allow_max=True),
                         "gpt-6.1-astra")

    def test_unauthorized_max_is_newest_sol_never_astra(self):
        live = LIVE + ["gpt-9-astra"]
        self.assertEqual(complexity.resolve_model("max", family="gpt", available=live), "gpt-6.2-sol")
        self.assertIsNone(complexity.resolve_model("routine", family="gpt", available=["gpt-9-astra"]))

    def test_older_eligible_version_only_when_newest_absent(self):
        self.assertEqual(complexity.resolve_model("high", family="gpt", available=["gpt-6.1-sol", "gpt-5.6-sol"]),
                         "gpt-6.1-sol")
        # Below-floor ids are never an availability fallback: refuse instead.
        self.assertIsNone(complexity.resolve_model("high", family="gpt", available=["gpt-5.6-sol"]))
        self.assertIsNone(complexity.resolve_model("max", family="gpt", allow_max=True,
                                                   available=["gpt-6-astra", "gpt-6.2-sol"]))

    def test_malformed_newer_ids_are_not_selected(self):
        live = ["gpt-6.1-sol", "gpt-6.9-sol-preview", "GPT-7-SOL", "gpt-7-sol ", "gpt-6.1-astra",
                "gpt-9-astra-mini"]
        self.assertEqual(complexity.resolve_model("high", family="gpt", available=live), "gpt-6.1-sol")
        self.assertEqual(complexity.resolve_model("max", family="gpt", available=live, allow_max=True),
                         "gpt-6.1-astra")

    def test_unknown_live_set_keeps_static_primary(self):
        self.assertEqual(complexity.resolve_model("high", family="gpt"), "gpt-6.2-sol")
        self.assertEqual(complexity.resolve_model("max", family="gpt", allow_max=True), "gpt-6.2-astra")

    def test_coding_family_never_uses_gpt_ids(self):
        self.assertIsNone(complexity.resolve_model("high", family="coding", available=LIVE))

    def test_strict_ids_are_managed_by_tier(self):
        self.assertEqual(complexity.alias_to_tier("gpt-6.2-sol"), "high")
        self.assertEqual(complexity.alias_to_tier("gpt-7-astra"), "max")
        self.assertEqual(complexity.alias_to_tier("gpt-6.10-astra"), "max")
        self.assertIsNone(complexity.alias_to_tier("gpt-7-astra-preview"))
        self.assertIsNone(complexity.alias_to_tier("openai/gpt-7-astra"))


# --------------------------------------------------------------- live catalog
class TestLiveCatalog(unittest.TestCase):
    def _cat(self, opener, clock=None, **kw):
        env = mock.patch.dict(os.environ, {"TEST_CATALOG_KEY": FAKE_KEY})
        env.start()
        self.addCleanup(env.stop)
        return catalog_mod.GptModelCatalog("http://127.0.0.1:8317/v1", "TEST_CATALOG_KEY",
                                           opener=opener, clock=clock or Clock(), **kw)

    def test_fetches_models_with_bearer_and_bounded_timeout(self):
        op = FakeOpener(_models(*LIVE))
        self.assertEqual(self._cat(op).snapshot(), tuple(LIVE))
        req, timeout = op.requests[0]
        self.assertEqual(req.full_url, "http://127.0.0.1:8317/v1/models")
        self.assertEqual(req.get_method(), "GET")
        self.assertEqual(req.get_header("Authorization"), f"Bearer {FAKE_KEY}")
        self.assertIsNone(req.data)
        self.assertLessEqual(timeout, 5.0)

    def test_ttl_cache_single_fetch_then_refresh(self):
        clock = Clock()
        op = FakeOpener(_models("gpt-6.1-sol"))
        cat = self._cat(op, clock, ttl=300)
        cat.snapshot(); cat.snapshot()
        self.assertEqual(len(op.requests), 1)
        op.body = _models("gpt-6.1-sol", "gpt-6.2-sol")
        clock.t += 301
        self.assertEqual(cat.snapshot(), ("gpt-6.1-sol", "gpt-6.2-sol"))
        self.assertEqual(len(op.requests), 2)

    def test_failures_are_unavailable(self):
        cases = {
            "http": FakeOpener(exc=urllib.error.HTTPError("u", 401, "no", {}, None)),
            "timeout": FakeOpener(exc=TimeoutError()),
            "connect": FakeOpener(exc=urllib.error.URLError(ConnectionRefusedError())),
            "not-json": FakeOpener(b"<html>"),
            "no-data": FakeOpener({"object": "list"}),
            "data-not-list": FakeOpener({"data": {"id": "gpt-6.2-sol"}}),
            "entry-not-object": FakeOpener({"data": ["gpt-6.2-sol"]}),
            "id-not-string": FakeOpener({"data": [{"id": 6.2}]}),
            "oversized": FakeOpener(b" " * (catalog_mod.MAX_BYTES + 1)),
            "too-many": FakeOpener(_models(*[f"m{i}" for i in range(catalog_mod.MAX_IDS + 1)])),
        }
        for kind, op in cases.items():
            with self.subTest(kind=kind):
                self.assertIsNone(self._cat(op).snapshot())

    def test_failure_is_negatively_cached(self):
        clock = Clock()
        op = FakeOpener(exc=TimeoutError())
        cat = self._cat(op, clock, ttl=300, retry=30)
        cat.snapshot(); cat.snapshot()
        self.assertEqual(len(op.requests), 1)
        clock.t += 31
        cat.snapshot()
        self.assertEqual(len(op.requests), 2)

    def test_last_good_snapshot_survives_a_brief_outage_only(self):
        clock = Clock()
        op = FakeOpener(_models("gpt-6.2-sol"))
        cat = self._cat(op, clock, ttl=300, retry=30, stale=900)
        self.assertEqual(cat.snapshot(), ("gpt-6.2-sol",))
        op.exc = TimeoutError()
        clock.t += 301
        self.assertEqual(cat.snapshot(), ("gpt-6.2-sol",))   # stale but within bound
        clock.t += 900
        self.assertIsNone(cat.snapshot())                     # too old: unavailable

    def test_missing_key_or_bad_url_never_fetches(self):
        op = FakeOpener(_models(*LIVE))
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("TEST_ABSENT_KEY", None)
            cat = catalog_mod.GptModelCatalog("http://127.0.0.1:8317/v1", "TEST_ABSENT_KEY",
                                              opener=op, clock=Clock())
            self.assertIsNone(cat.snapshot())
        bad = catalog_mod.GptModelCatalog("file:///etc", "TEST_ABSENT_KEY", opener=op, clock=Clock())
        self.assertIsNone(bad.snapshot())
        self.assertEqual(op.requests, [])

    def test_logs_carry_outcome_labels_never_key_or_body(self):
        op = FakeOpener(exc=urllib.error.HTTPError("u", 401, f"bad {FAKE_KEY}", {}, None))
        with self.assertLogs(LOGGER, level="INFO") as logs:
            self._cat(op).snapshot()
            self._cat(FakeOpener(_models("gpt-6.2-sol", "secret-ish-model"))).snapshot()
        text = "\n".join(logs.output)
        self.assertIn("unavailable:http", text)
        self.assertNotIn(FAKE_KEY, text)
        self.assertNotIn("secret-ish-model", text)

    def test_default_opener_ignores_env_proxies_and_redirects(self):
        with mock.patch.dict(os.environ, {"http_proxy": "http://proxy.invalid:1",
                                          "HTTP_PROXY": "http://proxy.invalid:1"}):
            opener = catalog_mod._OPENER
        for h in opener.handlers:
            self.assertFalse(getattr(h, "proxies", None), "env proxy must not be used")
        redirect = [h for h in opener.handlers if isinstance(h, urllib.request.HTTPRedirectHandler)]
        self.assertEqual(len(redirect), 1)
        req = urllib.request.Request("http://127.0.0.1:8317/v1/models",
                                     headers={"Authorization": f"Bearer {FAKE_KEY}"})
        self.assertIsNone(redirect[0].redirect_request(req, None, 302, "Found", {}, "http://evil.invalid/"))

    def test_from_settings_respects_off_switch(self):
        s = config_mod.RouterSettings(gpt_catalog="off")
        self.assertIsNone(catalog_mod.from_settings(s))
        s = config_mod.RouterSettings(gpt_catalog="live", gpt_catalog_base_url="http://127.0.0.1:9/v1")
        cat = catalog_mod.from_settings(s)
        self.assertIsInstance(cat, catalog_mod.GptModelCatalog)
        self.assertEqual(cat.url, "http://127.0.0.1:9/v1/models")

    def test_from_settings_never_uses_specialist_classifier_endpoint(self):
        # The classifier endpoint/key are a separate credential boundary: the
        # catalog bearer (gpt_catalog_key_env) must never go to it.
        spec = "http://specialist.invalid:7001/v1"
        env = {"CLIPROXY_BASE_URL": "http://cliproxy.invalid:7002/v1/", "CLIPROXY_PORT": "7003",
               "SYNTH_CATALOG_KEY": "k-catalog", "SYNTH_SPECIALIST_KEY": "k-spec"}
        base = dict(gpt_catalog="live", gpt_catalog_key_env="SYNTH_CATALOG_KEY",
                    specialist_classifier="cliproxy", specialist_classifier_base_url=spec,
                    specialist_classifier_key_env="SYNTH_SPECIALIST_KEY")
        with mock.patch.dict(os.environ, env):
            cat = catalog_mod.from_settings(config_mod.RouterSettings(**base))
            self.assertEqual(cat.url, "http://cliproxy.invalid:7002/v1/models")
            self.assertEqual(cat.key_env, "SYNTH_CATALOG_KEY")
            explicit = catalog_mod.from_settings(config_mod.RouterSettings(
                **base, gpt_catalog_base_url="http://catalog.invalid:7004/v1"))
            self.assertEqual(explicit.url, "http://catalog.invalid:7004/v1/models")
        env.pop("CLIPROXY_BASE_URL")
        with mock.patch.dict(os.environ, env):
            os.environ.pop("CLIPROXY_BASE_URL", None)
            cat = catalog_mod.from_settings(config_mod.RouterSettings(**base))
            self.assertEqual(cat.url, "http://127.0.0.1:7003/v1/models")
            os.environ.pop("CLIPROXY_PORT")
            cat = catalog_mod.from_settings(config_mod.RouterSettings(**base))
            self.assertEqual(cat.url, "http://127.0.0.1:8317/v1/models")
        # The bearer actually sent goes to the CLIProxyAPI host, not the classifier's.
        opener = FakeOpener(_models("gpt-6.2-sol"))
        with mock.patch.dict(os.environ, {**env, "CLIPROXY_BASE_URL": "http://cliproxy.invalid:7002/v1"}):
            cat = catalog_mod.from_settings(config_mod.RouterSettings(**base))
            cat._opener = opener
            self.assertEqual(cat.snapshot(), ("gpt-6.2-sol",))
        self.assertEqual(opener.requests[0][0].full_url, "http://cliproxy.invalid:7002/v1/models")
        self.assertEqual(opener.requests[0][0].get_header("Authorization"), "Bearer k-catalog")

    def test_settings_parse_catalog_knobs(self):
        env = {"MODEL_ROUTER_GPT_CATALOG": "bogus", "MODEL_ROUTER_GPT_CATALOG_TTL": "-5"}
        with mock.patch.dict(os.environ, env):
            s = config_mod.load_settings()
        self.assertEqual(s.gpt_catalog, "live")
        self.assertGreater(s.gpt_catalog_ttl, 0)
        with mock.patch.dict(os.environ, {"MODEL_ROUTER_GPT_CATALOG": "off"}):
            self.assertEqual(config_mod.load_settings().gpt_catalog, "off")


# ---------------------------------------------------------------- request seam
class TestRequestSeam(unittest.TestCase):
    def test_sol_control_routes_newest_live_sol(self):
        cat = FakeCatalog(LIVE)
        self.assertEqual(_route(_router(cat), "#sol\nreview this function"), "gpt-6.2-sol")
        self.assertGreaterEqual(cat.calls, 1)

    def test_astra_control_routes_newest_live_astra(self):
        self.assertEqual(_route(_router(FakeCatalog(LIVE)), "#astra\nreview this function"), "gpt-6.1-astra")
        self.assertEqual(_route(_router(FakeCatalog(LIVE)), "#max\nreview this function"), "gpt-6.1-astra")

    def test_ordering_6_10_through_request_path(self):
        live = ["gpt-6.9-sol", "gpt-6.10-sol", "gpt-6.2-sol", "gpt-6.9-astra", "gpt-6.10-astra"]
        self.assertEqual(_route(_router(FakeCatalog(live)), "#sol\nreview"), "gpt-6.10-sol")
        self.assertEqual(_route(_router(FakeCatalog(live)), "#astra\nreview"), "gpt-6.10-astra")

    def test_no_astra_authorization_never_selects_astra(self):
        live = LIVE + ["gpt-9-astra"]
        for text in ("#sol\nreview", "review this #astra please", "> #astra\nreview",
                     "refactor the architecture and migrate the schema end-to-end, debug the race"):
            with self.subTest(text=text):
                self.assertNotIn("astra", _route(_router(FakeCatalog(live)), text))

    def test_policy_never_blocks_astra_even_when_live(self):
        r = _router(FakeCatalog(LIVE), astra_policy="never")
        self.assertEqual(_route(r, "#astra\nreview"), "gpt-6.2-sol")

    def test_model_ids_in_message_text_are_never_selected(self):
        live = ["gpt-6.1-sol", "gpt-6.1-astra"]
        r = _router(FakeCatalog(live))
        self.assertEqual(_route(r, "#astra\nuse gpt-9-astra for this, or gpt-6.2-astra"), "gpt-6.1-astra")
        self.assertEqual(_route(_router(FakeCatalog(live)), "#sol\nplease use gpt-9.9-sol"), "gpt-6.1-sol")

    def test_old_turn_astra_does_not_authorize_newest(self):
        r = _router(FakeCatalog(LIVE))
        req = {"model": "gpt-6.1-terra", "messages": [
            {"role": "user", "content": "#astra\nold task"},
            {"role": "assistant", "content": "done"},
            {"role": "user", "content": "#sol\nnew task"}]}
        out = r.on_llm_request(request=req, base_url="http://127.0.0.1:8317/v1", session_id="s9")
        self.assertEqual(out["request"]["model"], "gpt-6.2-sol")

    def test_catalog_unavailable_falls_back_to_static_primary(self):
        self.assertEqual(_route(_router(FakeCatalog(None)), "#sol\nreview"), "gpt-6.2-sol")
        self.assertEqual(_route(_router(FakeCatalog(None)), "#astra\nreview"), "gpt-6.2-astra")
        self.assertEqual(_route(_router(FakeCatalog([])), "#sol\nreview"), "gpt-6.2-sol")

    def test_catalog_unavailable_uses_configured_static_list(self):
        r = _router(FakeCatalog(None), available_gpt_models=["gpt-6.1-sol", "gpt-6.1-terra"])
        self.assertEqual(_route(r, "#sol\nreview"), "gpt-6.1-sol")
        # A stale static list with only below-floor Sol: unchanged + refused unsent.
        stale = _router(FakeCatalog(None), available_gpt_models=["gpt-5.6-sol", "gpt-6.1-terra"])
        self.assertEqual(_route(stale, "#sol\nreview", rid="st1"), "gpt-6.1-terra")
        calls = []
        resp = stale.on_llm_execution(request=dict(_user("#sol\nreview"), model="gpt-6.1-terra"),
                                      session_id="s1", api_request_id="st1",
                                      base_url="http://127.0.0.1:8317/v1",
                                      next_call=lambda r: calls.append(r))
        self.assertEqual(calls, [])
        self.assertEqual(resp._model_router_refusal_reason, "no-eligible-model")

    def test_catalog_error_does_not_break_routing(self):
        class Boom:
            def snapshot(self):
                raise RuntimeError("boom")
        self.assertEqual(_route(_router(Boom()), "#sol\nreview"), "gpt-6.2-sol")

    def test_availability_fallback_to_older_only_when_newest_absent(self):
        self.assertEqual(_route(_router(FakeCatalog(["gpt-6.1-sol"])), "#sol\nreview"), "gpt-6.1-sol")
        # Degraded catalog: only a below-floor Astra is live. The authorized
        # request is not rewritten to it (or to Sol) and is refused unsent.
        r = _router(FakeCatalog(["gpt-6-astra", "gpt-6.2-sol"]))
        self.assertEqual(_route(r, "#astra\nreview", rid="dg1"), "gpt-6.1-terra")
        calls = []
        resp = r.on_llm_execution(request=dict(_user("#astra\nreview"), model="gpt-6.1-terra"),
                                  session_id="s1", api_request_id="dg1",
                                  base_url="http://127.0.0.1:8317/v1", next_call=lambda q: calls.append(q))
        self.assertEqual(calls, [])
        self.assertEqual(resp._model_router_refusal_reason, "no-eligible-model")

    def test_private_turn_never_consults_catalog(self):
        cat = FakeCatalog(LIVE)
        _route(_router(cat), "#privacy\n#sol\nreview")
        _route(_router(cat), "#sol\n#privacy review")
        self.assertEqual(cat.calls, 0)

    def test_coding_seam_never_consults_gpt_catalog(self):
        cat = FakeCatalog(LIVE)
        got = _route(_router(cat), "#sol\nreview", model="opus", base_url="http://127.0.0.1:3456/v1")
        self.assertEqual(got, "fable")
        self.assertEqual(cat.calls, 0)

    def test_route_log_has_no_catalog_contents(self):
        with self.assertLogs(LOGGER, level="INFO") as logs:
            _route(_router(FakeCatalog(LIVE + ["private-looking-id"])), "#sol\nreview")
        text = "\n".join(logs.output)
        self.assertIn("catalog=live", text)
        self.assertNotIn("private-looking-id", text)

    def test_live_catalog_end_to_end_through_router(self):
        op = FakeOpener(_models(*LIVE))
        with mock.patch.dict(os.environ, {"TEST_CATALOG_KEY": FAKE_KEY}):
            cat = catalog_mod.GptModelCatalog("http://127.0.0.1:8317/v1", "TEST_CATALOG_KEY",
                                              opener=op, clock=Clock())
            self.assertEqual(_route(_router(cat), "#sol\nreview"), "gpt-6.2-sol")
        self.assertEqual(len(op.requests), 1)


# -------------------------------------------------------------- execution seam
class TestExecutionSeam(unittest.TestCase):
    def _exec(self, router, text, model, rid=""):
        calls = []
        resp = router.on_llm_execution(request=dict(_user(text), model=model), session_id="x",
                                       api_request_id=rid, base_url="http://127.0.0.1:8317/v1",
                                       next_call=lambda r: calls.append(r) or {"model": r["model"]})
        return resp, calls

    def test_unauthorized_newer_astra_is_refused_unsent(self):
        for model in ("gpt-7-astra", "gpt-6.1-astra", "gpt-6.10-astra"):
            with self.subTest(model=model):
                _resp, calls = self._exec(_router(FakeCatalog(LIVE)), "review this", model)
                self.assertEqual(calls, [])

    def test_authorized_newest_astra_is_sent(self):
        r = _router(FakeCatalog(LIVE))
        req = dict(_user("#astra\nreview"))
        out = r.on_llm_request(request=req, base_url="http://127.0.0.1:8317/v1", session_id="x",
                               api_request_id="r1")
        self.assertEqual(out["request"]["model"], "gpt-6.1-astra")
        _resp, calls = self._exec(r, "#astra\nreview", "gpt-6.1-astra", rid="r1")
        self.assertEqual([c["model"] for c in calls], ["gpt-6.1-astra"])


# ------------------------------------------------- transient catalog omission
# A nonempty live catalog that transiently omits the tier's eligible id (here
# the pinned Terra) used to pin a no-eligible-model refusal for the whole TTL.
FULL19 = ["gpt-6.1-terra", "gpt-6.2-sol", "gpt-6.1-sol", "gpt-6.2-astra", "gpt-6.1-astra",
          "gpt-5.6-luna", "gpt-5.6-sol", "gpt-6-astra"] + [f"synthetic-model-{i}" for i in range(11)]
OMIT_TERRA = [m for m in FULL19 if m != "gpt-6.1-terra"]
OMIT_SOL = [m for m in FULL19 if not m.endswith("-sol") or m == "gpt-5.6-sol"]
MEDIUM, ELEVATED = "review this function", "plan the migration"


class SeqOpener:
    """Replies to successive fetches from ``replies`` (last one repeats). A
    reply is a model-id list, raw bytes, a dict body or an exception."""

    def __init__(self, *replies, delay=0.0):
        self.replies, self.delay, self.requests = list(replies), delay, []
        self._lock = __import__("threading").Lock()

    def open(self, req, timeout=None):
        with self._lock:
            self.requests.append((req, timeout))
            reply = self.replies[min(len(self.requests), len(self.replies)) - 1]
        if self.delay:
            __import__("time").sleep(self.delay)
        if isinstance(reply, BaseException):
            raise reply
        if isinstance(reply, list):
            reply = _models(*reply)
        return _Resp(reply if isinstance(reply, bytes) else json.dumps(reply).encode())


class TestTransientCatalogOmission(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, {"TEST_CATALOG_KEY": FAKE_KEY})
        env.start()
        self.addCleanup(env.stop)
        self.clock = Clock()

    def _cat(self, opener, **kw):
        return catalog_mod.GptModelCatalog("http://127.0.0.1:8317/v1", "TEST_CATALOG_KEY",
                                           opener=opener, clock=self.clock, **kw)

    def _turn(self, router, text, rid, sid="s1"):
        """Real request seam, then real execution seam. Returns (response, sent models)."""
        req = _user(text)
        out = router.on_llm_request(request=req, base_url="http://127.0.0.1:8317/v1",
                                    session_id=sid, api_request_id=rid)
        req = (out or {}).get("request", req)
        sent = []
        resp = router.on_llm_execution(request=req, session_id=sid, api_request_id=rid,
                                       base_url="http://127.0.0.1:8317/v1",
                                       next_call=lambda r: sent.append(r["model"]) or {"model": r["model"]})
        return resp, sent

    def _refused(self, resp, sent):
        self.assertEqual(sent, [])
        self.assertEqual(getattr(resp, "_model_router_refusal_reason", None), "no-eligible-model")

    def test_transient_terra_omission_rechecks_once_and_sends_exact_id(self):
        for text in (MEDIUM, ELEVATED):
            with self.subTest(text=text):
                op = SeqOpener(OMIT_TERRA, FULL19)
                r = _router(self._cat(op))
                resp, sent = self._turn(r, text, rid="t1")
                self.assertEqual(sent, ["gpt-6.1-terra"])
                self.assertFalse(getattr(resp, "_model_router_refusal", False))
                self.assertEqual(len(op.requests), 2)      # initial + one recheck
                self.assertEqual(op.requests[1][0].full_url, "http://127.0.0.1:8317/v1/models")
                self.assertEqual(op.requests[1][0].get_header("Authorization"), f"Bearer {FAKE_KEY}")
                # The recovered set is cached: the next turn needs no fetch.
                _resp, sent = self._turn(r, text, rid="t2")
                self.assertEqual(sent, ["gpt-6.1-terra"])
                self.assertEqual(len(op.requests), 2)

    def test_persistent_omission_refuses_with_confirmed_absence_and_bounded_rechecks(self):
        op = SeqOpener(OMIT_TERRA)
        r = _router(self._cat(op, miss_cooldown=15))
        with self.assertLogs(LOGGER, level="INFO") as logs:
            resp, sent = self._turn(r, MEDIUM, rid="p1")
        self._refused(resp, sent)
        self.assertEqual(len(op.requests), 2)
        text = "\n".join(logs.output)
        self.assertIn("miss=confirmed", text)
        self.assertNotIn("synthetic-model", text)
        self.assertIn("not advertised", resp.choices[0].message.content)
        # Within the cooldown a known miss refuses without another fetch.
        with self.assertLogs(LOGGER, level="INFO") as logs:
            resp, sent = self._turn(r, ELEVATED, rid="p2")
        self._refused(resp, sent)
        self.assertEqual(len(op.requests), 2)
        self.assertIn("miss=cooldown", "\n".join(logs.output))
        # After the short cooldown (well inside the 300 s TTL) one more recheck.
        self.clock.t += 16
        op.replies = [FULL19]
        _resp, sent = self._turn(r, MEDIUM, rid="p3")
        self.assertEqual(sent, ["gpt-6.1-terra"])
        self.assertEqual(len(op.requests), 3)

    def test_failed_malformed_or_empty_recheck_keeps_known_miss(self):
        bad = {
            "timeout": TimeoutError(),
            "http": urllib.error.HTTPError("u", 503, "no", {}, None),
            "connect": urllib.error.URLError(ConnectionRefusedError()),
            "malformed": b"<html>",
            "empty": [],
            "oversized": b" " * (catalog_mod.MAX_BYTES + 1),
        }
        for kind, reply in bad.items():
            with self.subTest(kind=kind):
                op = SeqOpener(OMIT_TERRA, reply)
                cat = self._cat(op)
                # A configured static list that names Terra is no bypass either.
                r = _router(cat, available_gpt_models=["gpt-6.1-terra"])
                with self.assertLogs(LOGGER, level="INFO") as logs:
                    resp, sent = self._turn(r, MEDIUM, rid="b1")
                self._refused(resp, sent)
                self.assertIn("miss=recheck-unavailable", "\n".join(logs.output))
                self.assertEqual(len(op.requests), 2)
                # The valid known snapshot is not replaced by the failed recheck.
                self.assertEqual(cat.snapshot(), tuple(OMIT_TERRA))
                self.assertEqual(len(op.requests), 2)

    def test_concurrent_misses_share_one_recheck(self):
        import threading
        for confirm, expect in ((OMIT_TERRA, []), (FULL19, ["gpt-6.1-terra"])):
            with self.subTest(recovered=bool(expect)):
                op = SeqOpener(OMIT_TERRA, confirm, delay=0.05)
                r = _router(self._cat(op))
                results, start = [], threading.Barrier(8)

                def worker(i):
                    start.wait()
                    results.append(self._turn(r, (MEDIUM, ELEVATED)[i % 2], rid=f"c{i}", sid=f"s{i}"))

                threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(10)
                self.assertEqual(len(results), 8)
                self.assertEqual(len(op.requests), 2)       # one fetch + one shared recheck
                for resp, sent in results:
                    if expect:
                        self.assertEqual(sent, expect)
                    else:
                        self._refused(resp, sent)

    def test_private_turn_never_fetches_or_rechecks(self):
        op = SeqOpener(OMIT_TERRA, FULL19)
        r = _router(self._cat(op))
        r.on_llm_request(request=_user("#privacy\n" + MEDIUM), base_url="http://127.0.0.1:8317/v1",
                         session_id="s1", api_request_id="v1")
        self.assertEqual(op.requests, [])

    def test_coding_seam_and_static_paths_never_recheck(self):
        op = SeqOpener(OMIT_TERRA, FULL19)
        r = _router(self._cat(op))
        r.on_llm_request(request=dict(_user(MEDIUM), model="opus"), base_url="http://127.0.0.1:3456/v1",
                         session_id="s1", api_request_id="k1")
        self.assertEqual(op.requests, [])
        # Static list (catalog off) miss: unchanged policy, refused, nothing fetched.
        static = _router(None, available_gpt_models=["gpt-6.2-sol"])
        resp, sent = self._turn(static, MEDIUM, rid="k2")
        self._refused(resp, sent)

    def test_sol_omission_rechecks_but_never_crosses_tier_or_floor(self):
        op = SeqOpener(OMIT_SOL)            # only a below-floor gpt-5.6-sol left
        r = _router(self._cat(op))
        resp, sent = self._turn(r, "#sol\nreview", rid="f1")
        self._refused(resp, sent)           # not Terra, not Astra, not gpt-5.6-sol
        self.assertEqual(len(op.requests), 2)
        op2 = SeqOpener(OMIT_SOL, FULL19)
        r2 = _router(self._cat(op2))
        _resp, sent = self._turn(r2, "#sol\nreview", rid="f2")
        self.assertEqual(sent, ["gpt-6.2-sol"])  # newest eligible Sol after recheck

    def test_below_floor_and_unauthorized_astra_controls_unchanged(self):
        op = SeqOpener(OMIT_TERRA)
        r = _router(self._cat(op))
        sent = []
        resp = r.on_llm_execution(request=dict(_user(MEDIUM), model="gpt-5.6-luna"), session_id="s1",
                                  api_request_id="", base_url="http://127.0.0.1:8317/v1",
                                  next_call=lambda q: sent.append(q))
        self.assertEqual(sent, [])
        self.assertEqual(resp._model_router_refusal_reason, "model-below-floor")
        self.assertEqual(op.requests, [])
        resp = r.on_llm_execution(request=dict(_user(MEDIUM), model="gpt-6.2-astra"), session_id="s1",
                                  api_request_id="", base_url="http://127.0.0.1:8317/v1",
                                  next_call=lambda q: sent.append(q))
        self.assertEqual(sent, [])
        self.assertEqual(resp._model_router_refusal_reason, "astra-unauthorized")

    def test_recheck_internal_error_refuses_as_recheck_unavailable(self):
        """An exception while re-evaluating the recheck result (resolve_model or
        an unexpected revalidate() result) must schedule the refusal, never fall
        through to the hook's generic error path and dispatch unchanged."""
        real_resolve = router_mod.cx.resolve_model

        class _BadEq(str):
            def __eq__(self, other):
                raise RuntimeError(FAKE_KEY)
            __hash__ = str.__hash__

        class _Stub:
            def __init__(self, result=None, exc=None):
                self.result, self.exc = result, exc

            def snapshot(self):
                return tuple(OMIT_TERRA)

            def revalidate(self, seen):
                if self.exc is not None:
                    raise self.exc
                return self.result

        def raising_resolve_after_first(*a, **kw):
            raising_resolve_after_first.n += 1
            if raising_resolve_after_first.n > 1:   # the recheck re-evaluation
                raise RuntimeError(f"boom Bearer {FAKE_KEY}")
            return real_resolve(*a, **kw)

        cases = {
            "resolve-raises": (lambda: self._cat(SeqOpener(OMIT_TERRA, FULL19)), True),
            "ids-not-iterable": (lambda: _Stub(result=(5, "confirmed")), False),
            "label-compare-raises": (lambda: _Stub(result=(FULL19, _BadEq("x"))), False),
            "result-not-a-pair": (lambda: _Stub(result="x"), False),
            "revalidate-raises": (lambda: _Stub(exc=RuntimeError(FAKE_KEY)), False),
        }
        for kind, (make, patch_resolve) in cases.items():
            with self.subTest(kind=kind):
                raising_resolve_after_first.n = 0
                r = _router(make(), available_gpt_models=["gpt-6.1-terra"])
                patcher = (mock.patch.object(router_mod.cx, "resolve_model", raising_resolve_after_first)
                           if patch_resolve else mock.patch.dict({}))
                with patcher, self.assertLogs(LOGGER, level="DEBUG") as logs:
                    resp, sent = self._turn(r, MEDIUM, rid="e1")
                self._refused(resp, sent)
                text = "\n".join(logs.output)
                self.assertIn("outcome=refuse-scheduled", text)
                self.assertIn("miss=recheck-unavailable", text)
                self.assertNotIn("complexity routing skipped", text)
                # Credential non-emission: the synthetic key (also planted in the
                # exception messages) never reaches logs or the refusal text.
                self.assertNotIn(FAKE_KEY, text)
                self.assertNotIn(FAKE_KEY, resp.choices[0].message.content)
                self.assertNotIn("synthetic-model", text)

    def test_recheck_never_fetches_without_key_or_with_bad_url(self):
        op = SeqOpener(FULL19)
        os.environ.pop("TEST_CATALOG_KEY")
        cat = self._cat(op)
        self.assertEqual(cat.revalidate(OMIT_TERRA), (None, "unavailable"))
        bad = catalog_mod.GptModelCatalog("file:///etc", "TEST_CATALOG_KEY", opener=op, clock=self.clock)
        self.assertEqual(bad.revalidate(OMIT_TERRA), (None, "unavailable"))
        self.assertEqual(op.requests, [])


# -------------------------------------------------------------------- wiring
class TestRegisterWiring(unittest.TestCase):
    def _register(self, env):
        plugin = load_plugin()
        seen = {}

        class Ctx:
            profile_name = "default"

            def get_config(self, key, default=None):
                return None

            def register_middleware(self, kind, fn):
                seen[kind] = fn

            def register_hook(self, *a, **k):
                pass

            def register_command(self, *a, **k):
                pass

        with mock.patch.dict(os.environ, env):
            plugin.register(Ctx())
        return seen["llm_request"].__self__

    def test_register_wires_live_catalog_without_fetching(self):
        router = self._register({"MODEL_ROUTER_GPT_CATALOG": "live"})
        self.assertIsInstance(router._gpt_catalog, catalog_mod.GptModelCatalog)
        self.assertEqual(router._gpt_catalog.fetches, 0)

    def test_register_off_switch_leaves_static_routing(self):
        router = self._register({"MODEL_ROUTER_GPT_CATALOG": "off"})
        self.assertIsNone(router._gpt_catalog)



class CiWorkflowDiscoveryTest(unittest.TestCase):
    """Static check: CI's shell-tests job must discover the router suites.

    Parses .github/workflows/ci.yml as text (no YAML dependency, nothing run)
    and matches each `unittest discover -s scripts/tests -p '<pattern>'` step
    in the shell-tests job against the suite file names.
    """

    CI = os.path.join(os.path.dirname(__file__), "..", "..", ".github", "workflows", "ci.yml")

    def _shell_test_patterns(self):
        import re
        with open(self.CI, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        start = lines.index("  shell-tests:")
        job = []
        for line in lines[start + 1:]:
            if re.match(r"^  [A-Za-z0-9_-]+:\s*$", line):
                break
            job.append(line)
        rx = re.compile(r"^\s+- run: python3 -m unittest discover -s scripts/tests -p '([^']+)' -v\s*$")
        return [m.group(1) for m in map(rx.match, job) if m]

    def test_shell_tests_job_discovers_model_router_suites(self):
        import fnmatch
        patterns = self._shell_test_patterns()
        self.assertTrue(patterns, "no unittest discover steps found in shell-tests")
        for suite in ("test_model_catalog.py", "test_model_router.py"):
            self.assertTrue(os.path.isfile(os.path.join(os.path.dirname(__file__), suite)), suite)
            self.assertTrue(any(fnmatch.fnmatch(suite, p) for p in patterns),
                            f"{suite} not discovered by shell-tests patterns {patterns}")


if __name__ == "__main__":
    logging.getLogger(LOGGER).setLevel(logging.INFO)
    unittest.main()
