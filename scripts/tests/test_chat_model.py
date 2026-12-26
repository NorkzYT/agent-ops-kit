"""Specialists, their classifier and subagents follow the model picked for the chat. Offline."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import types
import unittest
from unittest import mock

import yaml

sys.path.insert(0, os.path.dirname(__file__))
from _loader import REPO, submodule  # noqa: E402

chat_model = submodule("chat_model")
hook_mod = submodule("specialist_hook")
sp = submodule("specialists")
config_mod = submodule("router_config")
spec = importlib.util.spec_from_file_location("profile_providers", Path(REPO) / "scripts/profile-providers.py")
profile_providers = importlib.util.module_from_spec(spec)
spec.loader.exec_module(profile_providers)

CONFIG = {"model": {"provider": "custom", "default": "gpt-6.1-terra", "base_url": "http://127.0.0.1:8317/v1"},
          "providers": {"local": {"base_url": "http://192.0.2.1:11434/v1", "models": ["org/m:1"]},
                        "claude-max": {"base_url": "http://127.0.0.1:3456/v1"},
                        "claude-hermes": {"base_url": "http://127.0.0.1:3457/v1", "key_env": "K"}}}


def live(model, url, **more):
    return dict(model=model, base_url=url, provider="custom", api_key="secret-key", **more)


OPUS = live("claude-opus-5-6", "http://127.0.0.1:3457/v1/")
LOCAL = live("org/m:1", "http://192.0.2.1:11434/v1")
DEFAULT = live("gpt-6.1-terra", "http://127.0.0.1:8317/v1")


def chat(runtime):
    return mock.patch.multiple(chat_model, _live=lambda: runtime, _config=lambda: CONFIG)


class Current(unittest.TestCase):
    def pick(self, runtime):
        with chat(runtime):
            row = chat_model.current()
        return (row.get("provider"), row.get("model"))

    def test_the_picked_connection_is_found_by_its_address(self):
        self.assertEqual(self.pick(OPUS), ("custom:claude-hermes", "claude-opus-5-6"))
        self.assertEqual(self.pick(dict(OPUS, base_url="http://127.0.0.1:3456/v1")),
                         ("custom:claude-max", "claude-opus-5-6"))
        self.assertEqual(self.pick(LOCAL), ("custom:local", "org/m:1"))
        self.assertEqual(self.pick(dict(DEFAULT, model="gpt-6.2-sol")), ("", "gpt-6.2-sol"))
        self.assertEqual(self.pick(live("m", "https://x.example/v1", requested_provider="openrouter")),
                         ("openrouter", "m"))

    def test_nothing_changes_on_the_default_or_when_unknown(self):
        for runtime in (DEFAULT, {}, live("m", "https://unnamed.example/v1"), dict(OPUS, model="x; rm -rf /")):
            self.assertEqual(self.pick(runtime), (None, None))
        with mock.patch.object(chat_model, "_live", side_effect=ImportError):
            self.assertEqual(chat_model.current(), {})


class Specialists(unittest.TestCase):
    TRACE = {"task": "t", "routes": [{"profile": "strategy", "execution": "short", "reasons": ["ai"],
                                      "knowledge": {"status": "ready"}}]}

    def test_the_plan_names_the_model(self):
        with chat(OPUS):
            plan = sp.render_plan(self.TRACE, chat_model.current())
        self.assertIn("`hermes -p <profile> --provider custom:claude-hermes -m claude-opus-5-6 -z '<brief>' -t skills`", plan)
        self.assertIn("assignee=<profile>, model=claude-opus-5-6, provider=custom:claude-hermes and", plan)
        self.assertNotIn("secret-key", plan)
        self.assertIn("`hermes -p <profile> -z '<brief>' -t skills`", sp.render_plan(self.TRACE))

    def test_the_classifier_never_uses_the_default_cloud_for_another_model(self):
        sent = []

        class Opener:
            def open(self, req, timeout):
                sent.append((req.full_url, req.get_header("Authorization"), json.loads(req.data)))
                raise OSError("down")

        with mock.patch.dict(os.environ, {"CLIPROXY_API_KEY": "cloud"}):
            hook = hook_mod.SpecialistHook(config_mod.RouterSettings(
                specialist_routing=True, specialist_classifier="cliproxy", specialist_selection_mode="hybrid"),
                cloud_opener=Opener())
            task = "I keep going back and forth on what to do next and would like a structured way to think it through."
            for runtime in (LOCAL, OPUS, DEFAULT):
                with chat(runtime):
                    hook.on_pre_llm_call(user_message=task)
        self.assertEqual([(url, auth, body["model"], body["reasoning_effort"]) for url, auth, body in sent], [
            ("http://192.0.2.1:11434/v1/chat/completions", "Bearer secret-key", "org/m:1", "none"),
            ("http://127.0.0.1:3457/v1/chat/completions", "Bearer secret-key", "claude-opus-5-6", "none"),
            ("http://127.0.0.1:8317/v1/chat/completions", "Bearer cloud", "gpt-6.1-terra", "medium")])


class Subagents(unittest.TestCase):
    def test_subagents_inherit_a_picked_model_and_keep_the_coding_route_otherwise(self):
        module = types.ModuleType("agent.delegation_provider")
        module.DelegationProvider = object
        made = []
        ctx = types.SimpleNamespace(register_delegation_provider=made.append)
        with mock.patch.dict(sys.modules, {"agent": types.ModuleType("agent"), "agent.delegation_provider": module}):
            self.assertTrue(chat_model.register_delegation(ctx))
        self.assertEqual(made[0].name, "chat-model")
        route = {"model": "opus", "base_url": "http://127.0.0.1:3456/v1"}
        with chat(OPUS):
            self.assertEqual(made[0].route_task({}, route), {})
        with chat(DEFAULT):
            self.assertEqual(made[0].route_task({}, dict(route, service_tier="fast")), route)

    def test_an_older_hermes_is_left_alone(self):
        with mock.patch.dict(sys.modules, {"agent": None, "agent.delegation_provider": None}):
            self.assertFalse(chat_model.register_delegation(types.SimpleNamespace()))


class ProfileProviders(unittest.TestCase):
    def test_adds_then_refreshes_only_its_own_block(self):
        text = "# mine\nmodel:\n  provider: custom\n  default: a\n"
        block = profile_providers.render(CONFIG)
        new = profile_providers.update(text, block)
        self.assertTrue(new.startswith(text))
        self.assertEqual(yaml.safe_load(new)["providers"], CONFIG["providers"])
        self.assertEqual(profile_providers.update(new, block), new)
        self.assertNotIn("claude-max", profile_providers.update(new, profile_providers.render(
            {"providers": {"local": CONFIG["providers"]["local"]}})))

    def test_leaves_other_profiles_and_inline_keys_alone(self):
        block = profile_providers.render(CONFIG)
        self.assertIsNone(profile_providers.update("model:\n  provider: custom\nproviders:\n  x: {base_url: y}\n", block))
        self.assertIsNone(profile_providers.update("model:\n  provider: custom:private\n", block))
        with self.assertRaises(SystemExit):
            profile_providers.render({"providers": {"x": {"api_key": "s"}}})


if __name__ == "__main__":
    unittest.main()
