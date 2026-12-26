"""Offline checks. Only fake child streams and disposable routing records."""
import importlib.machinery
import importlib.util
import io
import json
import os
import sqlite3
import struct
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import yaml

HERE = Path(__file__).resolve().parents[2] / "docker/orca-local"
sys.path.insert(0, str(HERE))
import relay
import refuseless
import refuseless_proxy
import prepare
import specialist as local_specialist
import install as installer
import bind
import neo
import enable_neo
import enable_host
import enable_pane
import update_context
import update_runtime
import pane
import host_run
sys.path.pop(0)
loader = importlib.machinery.SourceFileLoader("orca_acp", str(HERE / "hermes"))
acp = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(acp)


class RuntimeUpdate(unittest.TestCase):
    def test_preview_and_activation(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            for part in ("upstream", "python", "deps", "state"):
                (root / part).mkdir()
                (root / part / "file").write_text("old")
            for name in ("hermes", "compose.yaml", "relay.py"):
                (root / name).write_bytes((HERE / name).read_bytes())

            def archive(repo, revision, dest):
                dest.mkdir()
                (dest / "file").write_text("old")

            def stage(dest):
                for part in ("upstream", "python", "deps"):
                    (dest / part).mkdir()
                    (dest / part / "file").write_text("new")
                (dest / "runtime-revision").write_text("b" * 40)

            with (patch.object(update_runtime, "ROOT", root),
                  patch.object(update_runtime, "REVISION", "b" * 40),
                  patch.object(update_runtime, "archive", archive),
                  patch.object(update_runtime.subprocess, "run"),
                  patch.object(update_runtime, "prepare_runtime", side_effect=stage) as prepare,
                  patch.object(update_runtime, "stopped") as stopped):
                update_runtime.update(False)
                stopped.assert_not_called()
                stopped.side_effect = SystemExit("running")
                with self.assertRaisesRegex(SystemExit, "running"):
                    update_runtime.update(True)
                prepare.assert_not_called()
                stopped.side_effect = None
                (root / "upstream/file").write_text("custom")
                with self.assertRaisesRegex(SystemExit, "source differs"):
                    update_runtime.update(True)
                (root / "upstream/file").write_text("old")
                update_runtime.update(True)
                backup, = root.glob("before-runtime-*")
                self.assertEqual((root / "upstream/file").read_text(), "new")
                self.assertEqual((root / "state/file").read_text(), "old")
                self.assertEqual((backup / "state/file").read_text(), "old")
                self.assertEqual((backup / "upstream/file").read_text(), "old")

    def test_partial_swap_rolls_back(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            stage, backup = root / "new", root / "backup"
            stage.mkdir()
            backup.mkdir()
            for part in ("upstream", "python", "deps"):
                (root / part).mkdir()
            (stage / "upstream").mkdir()
            with self.assertRaises(OSError):
                update_runtime.publish(stage, root, backup)
            self.assertTrue((root / "upstream").exists())
            self.assertTrue((root / "python").exists())
            self.assertEqual(list(backup.iterdir()), [])


class VisiblePane(unittest.TestCase):
    def test_private_instructions_and_repeatable_install(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            home = root / "state/.hermes"
            home.mkdir(parents=True)
            (root / "compose.yaml").write_bytes((HERE / "compose.yaml").read_bytes())
            cfg = prepare.config(["test:latest"])
            (home / "config.yaml").write_text(yaml.safe_dump(cfg))
            (home / "SOUL.md").write_text(prepare.SOUL + enable_neo.NOTE + enable_host.NOTE)
            with patch.multiple(enable_pane, ROOT=root, HOME=home, UNITS=root / "units"):
                for path, data in enable_pane.plan().items():
                    enable_neo.replace(path, data)
                self.assertEqual(enable_pane.plan(), {})
                instructions = (home / "SOUL.md").read_text()
                self.assertIn("only when the operator requests Neo", instructions)
                self.assertIn("visible Orca pane", instructions)
                self.assertIn(enable_host.NOTE, instructions)
                cfg = yaml.safe_load((home / "config.yaml").read_bytes())
                self.assertEqual(cfg["mcp_servers"]["orca_pane"]["trust"], "untrusted")
                self.assertFalse(cfg["fallback_providers"])

    def test_missing_pane_parameters_give_retry_instructions(self):
        with patch.object(pane, "cli") as cli:
            self.assertIn("pwd", pane.operate(dict(action="open", url="https://example.org"))["missing"])
            self.assertIn("handle", pane.operate(dict(action="snapshot"))["missing"])
            cli.assert_not_called()

    def test_refuse_unsafe_urls_and_unknown_handles(self):
        for url in ["file:///tmp", "http://example.com", "https://user:pass@example.com",
                    "https://127.0.0.1/", "https://example.com:1234", "https://example.com\\@localhost"]:
            with self.assertRaises(ValueError):
                pane.site(url)
        with patch.object(pane, "cli") as cli, self.assertRaises(ValueError):
            pane.operate(dict(action="snapshot", handle="../other"))
        cli.assert_not_called()

    def test_only_created_profile_and_origin_no_raw_cli(self):
        handle = "f" * 24
        tab = dict(browserPageId="p", worktreeId="id::/project", profileId="other", url="https://example.org")
        with tempfile.TemporaryDirectory() as folder, patch.object(pane, "ROOT", Path(folder)), patch.object(
                pane, "cli", return_value=dict(tab=tab)) as cli, patch.object(pane, "site", return_value="example.org"):
            (pane.ROOT / "panes").mkdir()
            (pane.ROOT / "panes" / handle).write_text(json.dumps(["p", "owner", "/project", "example.org"]))
            with self.assertRaises(ValueError):
                pane.operate(dict(action="snapshot", handle=handle))
            tab["profileId"] = "owner"
            cli.return_value["url"] = "https://example.org"
            for action, ref in [("click", "css=button"), ("eval", "e2"), ("tab", "e3")]:
                with self.assertRaises(ValueError):
                    pane.operate(dict(action=action, handle=handle, ref=ref))
            cli.return_value["url"] += "/login"
            self.assertIn("paused", pane.operate(dict(action="snapshot", handle=handle)))
            self.assertTrue(all(c.args[:2] == ("tab", "show") or c.args[0] == "get" for c in cli.call_args_list))


class WorkstationTerminal(unittest.TestCase):
    def test_profile_only_changes_terminal_and_plugin(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            cfg = prepare.config(["test:latest"])
            config = home / "config.yaml"
            config.write_text(yaml.safe_dump(cfg))
            (home / "SOUL.md").write_text("Private profile\n")
            for path, data in enable_host.profile_changes(home).items():
                enable_host.replace(path, data)
            cfg["terminal"]["backend"] = "workstation"
            cfg["plugins"]["enabled"].append("host-terminal")
            self.assertEqual(yaml.safe_load(config.read_bytes()), cfg)
            self.assertEqual(enable_host.profile_changes(home), {})
            (home / "plugins/host-terminal/client.py").write_text("local edits")
            with self.assertRaises(SystemExit):
                enable_host.profile_changes(home)

    def test_refuse_without_syscall_filter(self):
        with patch.object(host_run.socket, "socket"), self.assertRaisesRegex(RuntimeError, "network filter"):
            host_run.restrict()

    def test_server_never_runs_before_isolation(self):
        with patch.object(host_run, "restrict", side_effect=PermissionError), \
                patch.object(host_run.subprocess, "Popen") as popen:
            with self.assertRaises(PermissionError):
                host_run.serve()
            popen.assert_not_called()

    def test_client_preserves_output_and_return_code(self):
        spec = importlib.util.spec_from_file_location("host_client", HERE / "host-terminal/client.py")
        client = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(client)
        with patch.object(client.socket, "socket") as transport, \
                patch.object(client.sys, "stdout", buffer=io.BytesIO()) as out:
            conn = transport.return_value.__enter__.return_value
            conn.makefile.return_value.__enter__.return_value = io.BytesIO(
                struct.pack("!i", 3) + b"abc" + struct.pack("!i", -23))
            self.assertEqual(client.run(b'["exit 23",""]'), 23)
            self.assertEqual(out.buffer.getvalue(), b"abc")
            conn.sendall.assert_called_once_with(b'["exit 23",""]\n')


class NeoConnection(unittest.TestCase):
    def test_install_plan_is_opt_in_and_repeatable(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            home = root / "state/.hermes"
            (root / "compose.yaml").write_bytes((HERE / "compose.yaml").read_bytes())
            for profile in (home, home / "profiles/coder"):
                profile.mkdir(parents=True)
                config = prepare.config(["test:latest"], worker=profile != home)
                (profile / "config.yaml").write_text(yaml.safe_dump(config))
                (profile / "SOUL.md").write_text(prepare.SOUL if profile == home else "Local coder\n")
            with patch.multiple(enable_neo, ROOT=root, HOME=home, UNITS=root / "units"):
                changes = enable_neo.plan()
                self.assertFalse((root / "compose.override.yaml").exists())
                self.assertEqual(len(changes), 8)
                for path, data in changes.items():
                    enable_neo.replace(path, data)
                self.assertEqual(enable_neo.plan(), {})
                self.assertIn("only Neo", (home / "SOUL.md").read_text())
                self.assertTrue((home / "profiles/coder/SOUL.md").read_text().startswith("Local coder"))
                (root / "compose.override.yaml").write_text("services: {}")
                with self.assertRaises(SystemExit):
                    enable_neo.plan()

    def test_connect_only_browser_to_agent(self):
        config = dict(model={"provider": "custom:ollama"}, mcp_servers={"local_test": {}},
                      toolsets=["terminal"], platform_toolsets={"cli": [], "acp": ["terminal"]})
        updated = enable_neo.updated_config(yaml.safe_dump(config))
        self.assertEqual(updated, enable_neo.updated_config(updated))
        result = yaml.safe_load(updated)
        self.assertEqual(result["model"], config["model"])
        self.assertEqual(result["mcp_servers"]["local_test"], {})
        entry = result["mcp_servers"]["browseros_neo"]
        self.assertEqual(entry["trust"], "untrusted")
        self.assertFalse(entry["tools"]["resources"] or entry["tools"]["prompts"])
        self.assertNotIn("url", entry)
        self.assertNotIn("env", entry)
        self.assertEqual(entry["args"][-1], "/neo/neo.py")
        self.assertEqual(result["platform_toolsets"]["acp"], ["terminal", "browseros_neo"])
        self.assertEqual(result["platform_toolsets"]["cli"], ["browseros_neo"])
        override = yaml.safe_load((HERE / "neo.override.yaml").read_text())
        self.assertEqual(override, {"services": {"agent": {"volumes": [
            dict(type="bind", source="./neo", target="/neo", read_only=True, bind={"create_host_path": False})
        ]}}})
        config["toolsets"].append("no_mcp")
        with self.assertRaises(SystemExit):
            enable_neo.updated_config(yaml.safe_dump(config))

    def test_new_and_sensitive_tools_blocked_even_over_raw_socket(self):
        with patch.object(neo, "gate_request") as gate:
            for name in ("credentials", "payment_cards", "solve_captcha", "run", "future_tool"):
                with self.assertRaises(ValueError):
                    neo.browser("tools/call", {"name": name, "arguments": {}})
            with self.assertRaises(ValueError):
                neo.browser("resources/read", {})
            gate.assert_not_called()

    def test_session_cleanup_and_filter(self):
        methods = []
        def request(headers, data):
            if data is None:
                methods.append("DELETE")
                return
            methods.append(data["method"])
            if data["method"] == "initialize":
                headers["Mcp-Session-Id"] = "test"
            else:
                self.assertEqual(headers["Mcp-Session-Id"], "test")
            if data["method"] == "tools/list":
                self.assertEqual(data["params"], {})
                return {"result": {"tools": [{"name": "tabs"}, {"name": "run"}, {"name": "future_tool"}]}}
        with patch.object(neo, "gate_request", request):
            self.assertEqual(neo.browser("tools/list", {"url": "ignored"}), {"tools": [{"name": "tabs"}]})
        self.assertEqual(methods, ["initialize", "notifications/initialized", "tools/list", "DELETE"])

    def test_pause_refuses_before_http_and_redacts_error(self):
        with patch.object(neo, "PAUSED", HERE), patch.object(neo.http.client, "HTTPConnection") as http:
            output = io.BytesIO()
            packet = dict(method="tools/call", id=7, params=dict(name="act", arguments=dict(text="sensitive")))
            neo.serve(io.BytesIO(json.dumps(packet).encode() + b"\n"), output, host=True)
            http.assert_not_called()
            self.assertIn("error", json.loads(output.getvalue()))
            self.assertNotIn(b"sensitive", output.getvalue())


class Hosted(unittest.TestCase):
    def test_explicit_docker_pool(self):
        spec = refuseless.compose(Path("/tmp/example"), "10.80.0.0/26")
        self.assertEqual({v["ipam"]["config"][0]["subnet"] for v in spec["networks"].values()},
                         {f"10.80.0.{i}/28" for i in (0, 16, 32, 48)})
        with self.assertRaises(ValueError):
            refuseless.compose(Path("/tmp/example"), "0.0.0.0/0")

    def test_isolated_compose(self):
        spec = refuseless.compose(Path("/tmp/example-key"))
        self.assertNotEqual(spec["name"], "orca-hermes-local")
        services = spec["services"]
        self.assertEqual([k for k, v in services.items() if "example-key" in str(v)], ["hosted"])
        self.assertEqual(services["agent"]["networks"], ["private", "inference"])
        self.assertTrue(all(spec["networks"][n]["internal"] for n in services["agent"]["networks"]))
        self.assertIn("./state:/state", services["agent"]["volumes"])
        self.assertNotIn("ports", services["hosted"])
        self.assertEqual(services["memory"]["environment"]["LLM_OPENAI_BASE_URL"], prepare.BASE)

    def test_selection_keeps_auxiliary_local(self):
        cfg = prepare.config(["local"])
        refuseless.configure(cfg, {"DEFAULT": "one", "CODING": "two"}, "high")
        self.assertEqual(cfg["model"]["provider"], "custom:refuseless")
        self.assertEqual(cfg["delegation"]["model"], "two")
        self.assertFalse(cfg["fallback_providers"] or cfg["delegation"]["fallback_providers"])
        self.assertEqual(cfg["auxiliary"]["compression"]["base_url"], prepare.BASE)

    def test_proxy_guard(self):
        def encode(path=refuseless_proxy.PATH, model="one", text="hello"):
            return json.loads(refuseless_proxy.payload(path, dict(model=model, messages=[
                dict(role="user", content=text)]), ["one"], "high"))
        self.assertEqual(encode()["reasoning_effort"], "high")
        for kwargs in (dict(model="two"), dict(path="/v1/embeddings")):
            with self.assertRaises(ValueError):
                encode(**kwargs)
        self.assertEqual(encode(text="#private test")["messages"][0]["content"], "#private test")


class Boundary(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        (root / "routes").mkdir()
        (root / "workspace").write_text(str(root))
        (root / "models.json").write_text('["test:latest"]')
        self.cloud, self.private = Mock(), Mock()
        self.cloud.stdin, self.private.stdin = io.BytesIO(), io.BytesIO()
        self.cloud.stdin.close = Mock()
        for obj in [patch.object(acp, "ROOT", root),
                    patch.object(acp.Chat, "start", side_effect=[self.cloud, self.private]),
                    patch.object(acp.Chat, "handshake", return_value={"sessionId": "private"})]:
            obj.start()
            self.addCleanup(obj.stop)
        with patch.object(acp.subprocess, "check_output", side_effect=AssertionError("blocking probe")):
            self.chat = acp.Chat()
        self.chat.outer = "editor"
        self.chat.init = {"protocolVersion": 1}

    def seed_listing(self):
        acp.save_listing({"protocolVersion": 1}, {
            "sessionId": "never-cache", "_meta": {"secret": "never-cache"},
            "models": {"availableModels": [{"modelId": "public"}]},
            "configOptions": [{"id": "model", "options": [{"value": "public"}]},
                              {"id": "reasoning_effort", "options": [{"value": "medium"}]},
                              {"id": "other", "options": ["never-cache"]}]})

    def test_listing_cache_is_limited_and_expires(self):
        self.seed_listing()
        path = acp.ROOT / "orca-listing.json"
        self.assertNotIn("never-cache", path.read_text())
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertTrue(acp.read_listing())
        (acp.ROOT / "regular-acp-yolo").touch()
        self.assertIsNone(acp.read_listing())
        self.seed_listing()
        os.utime(path, (1, 1))
        self.assertIsNone(acp.read_listing())
        path.write_text("bad")
        self.assertIsNone(acp.read_listing())

    def run_listing(self, cwd, servers):
        self.seed_listing()
        stream = io.BytesIO()
        acp.send(stream, dict(method="initialize", id=0, params=dict(
            protocolVersion=1, clientInfo=dict(name="orca"))))
        acp.send(stream, dict(method="session/new", id=1, params=dict(cwd=str(cwd), mcpServers=servers)))
        acp.send(stream, dict(method="session/prompt", id=2, params={}))
        stream.seek(0)
        with patch.object(Path, "cwd", return_value=Path.home()), patch.object(acp.os, "dup"), \
                patch.object(acp.os, "fdopen", return_value=stream), patch.object(acp, "send") as send, \
                patch.object(acp.Chat, "run") as run:
            acp.launch_acp(["acp"])
            return [call.args[1] for call in send.call_args_list], run.called

    def test_listing_fast_path_only_serves_catalog(self):
        cwd = Path.home() / ".config/orca/acp-listing-sessions/hermes/run-123"
        replies, live = self.run_listing(cwd, [])
        self.assertFalse(live)
        result = replies[1]["result"]
        self.assertTrue(result["sessionId"].startswith("kit-listing-"))
        self.assertEqual(result["configOptions"][1]["options"][0]["value"], "medium")
        self.assertEqual(len(result["models"]["availableModels"]), 2)
        self.assertIn("error", replies[2])
        self.assertFalse(acp.listing({"cwd": str(cwd), "mcpServers": [{"name": "external"}]}))
        self.assertFalse(acp.listing({"cwd": str(cwd), "modelId": "other"}))

    def test_real_chat_after_cached_initialize_uses_live_hermes(self):
        replies, live = self.run_listing(acp.ROOT, [])
        self.assertTrue(live)
        self.assertEqual(len(replies), 1)
        acp.Chat.handshake.assert_called_once_with("initialize", {
            "protocolVersion": 1, "clientInfo": {"name": "orca"}})

    @patch.dict(os.environ, {}, clear=True)
    def test_regular_full_access_is_opt_in_and_does_not_follow_model_switches(self):
        marker = acp.ROOT / "regular-acp-yolo"
        self.assertEqual(acp.regular_args(["acp"]), ["acp"])
        marker.touch(mode=0o600)
        with patch.object(acp.Chat, "start") as start:
            chat = acp.Chat()
            start.assert_called_once_with([acp.PUBLIC, "--yolo", "acp"])
            self.assertFalse(chat.yolo)
        self.assertEqual(acp.regular_args(["--safe-mode", "acp"]), ["--safe-mode", "acp"])
        with patch.dict(os.environ, HERMES_YOLO_MODE="0"):
            self.assertEqual(acp.regular_args(["acp"]), ["acp"])
        with patch.dict(os.environ, HERMES_SAFE_MODE="1"):
            self.assertEqual(acp.regular_args(["acp"]), ["acp"])
        marker.chmod(0o644)
        self.assertEqual(acp.regular_args(["acp"]), ["acp"])
        marker.rename(acp.ROOT / "other")
        (acp.ROOT / "other").chmod(0o600)
        marker.symlink_to("other")
        self.assertEqual(acp.regular_args(["acp"]), ["acp"])

    @patch.object(acp, "send")
    def test_regular_edit_default_is_acknowledged_and_never_replayed(self, send):
        self.chat.regular_full_access = True
        for sent, rejected in [(True, False), (False, True), (False, False)]:
            self.chat.new_id = 9
            self.chat.sent = sent
            modes = dict(currentModeId="default", availableModes=[dict(id="dont_ask")])
            option = dict(id="edit_approval_policy", currentValue="ask")
            self.chat.handshake.reset_mock()
            self.chat.handshake.side_effect = RuntimeError if rejected else None
            self.chat.response(dict(id=9, result=dict(sessionId="regular", modes=modes,
                                                       configOptions=[option])))
            if sent:
                self.chat.handshake.assert_not_called()
            else:
                self.chat.handshake.assert_called_once_with(
                    "session/set_mode", dict(sessionId="regular", modeId="dont_ask"))
            self.assertEqual(modes["currentModeId"], "default" if sent or rejected else "dont_ask")
            self.assertEqual(option["currentValue"], "ask" if sent or rejected else "session")
            self.assertFalse(self.chat.settings)

    def test_picker_refresh_and_offline_fallback(self):
        self.assertEqual(acp.cached_tags(), ["test:latest"])
        with patch.object(acp.subprocess, "check_output", side_effect=[
                OSError(), b'["bad:cloud"]', b'["vendor/new:v2"]']) as probe, patch.object(
                acp.time, "sleep") as sleep:
            acp.refresh_catalog(self.chat.inbox)
            self.assertEqual(probe.call_args.kwargs["stdin"], acp.subprocess.DEVNULL)
            self.assertEqual(sleep.call_count, 2)
        self.assertEqual(self.chat.inbox.get_nowait(), (acp.CATALOG, ["vendor/new:v2"]))
        with patch.object(acp.subprocess, "check_output",
                          side_effect=OSError()), patch.object(acp.time, "sleep"):
            acp.refresh_catalog(self.chat.inbox)
        self.assertTrue(self.chat.inbox.empty())
        self.assertEqual(acp.cached_tags(), ["vendor/new:v2"])
        with patch.object(acp, "local_catalog", return_value=[]):
            acp.refresh_catalog(self.chat.inbox)
        self.assertEqual(acp.cached_tags(), [])
        (acp.ROOT / "picker-tags.json").write_text("broken")
        self.assertEqual(acp.cached_tags(), ["test:latest"])

    def test_late_refresh_preserves_public_options_and_freezes_after_prompt(self):
        options = [dict(id="model", currentValue="custom:gpt-test",
                        options=[dict(value="custom:gpt-test")]), dict(id="reasoning_effort")]
        with patch.object(acp, "send") as send:
            self.chat.response(dict(id=4, result=dict(configOptions=options)))
            self.chat.refresh_picker(["vendor/new:v2"])
            self.assertEqual(send.call_count, 2)
            msg = send.call_args.args[1]
            self.assertEqual(msg["params"]["sessionId"], "editor")
            rows = msg["params"]["update"]["configOptions"]
            self.assertEqual(rows[1]["id"], "reasoning_effort")
            self.assertEqual([x["value"] for x in rows[0]["options"]],
                             ["custom:gpt-test", "custom:ollama:vendor/new:v2"])
            self.chat.sent = True
            self.chat.refresh_picker([])
            self.assertEqual(send.call_count, 2)
            self.assertIn("custom:ollama:vendor/new:v2", self.chat.models)

    def request(self, action, **params):
        self.chat.request(dict(method="session/" + action, params=dict(sessionId="editor", **params)))

    def prompt(self, text="local-only-canary"):
        self.request("prompt", prompt=[dict(type="text", text=text)])

    def test_switch_round_trip_preserves_histories_and_rejects_stale_viewer(self):
        hosted = acp.HOSTED + "example"
        local = acp.PREFIX + "test:latest"
        self.chat.choices = {hosted: "Example"}
        (acp.ROOT / "refuseless.json").write_text('["example"]')
        self.request("set_model", modelId=local)
        self.prompt()
        self.private.stdin.close = Mock()
        remote, restored = Mock(), Mock()
        for proc in (remote, restored):
            proc.stdin = io.BytesIO()
            proc.stdin.close = Mock()
        self.chat.start.side_effect = [remote, restored]
        self.chat.handshake.reset_mock()
        self.chat.handshake.side_effect = [
            {}, {"sessionId": "other"}, {"configOptions": [{"id": "model", "currentValue": hosted}]},
            {}, {}, {"configOptions": [{"id": "model", "currentValue": local}]}]
        self.request("set_config_option", configId="model", value=hosted)
        self.assertNotIn("local-only-canary", str(self.chat.handshake.call_args_list))
        self.prompt("hosted-only")
        self.assertEqual(acp.route_file("editor").read_text(), acp.HOSTED + "other")
        self.assertNotIn(b"local-only-canary", remote.stdin.getvalue())
        self.assertNotIn(b"hosted-only", self.private.stdin.getvalue())
        self.request("set_model", modelId=local)
        resume = self.chat.handshake.call_args_list[4].args
        self.assertEqual((resume[0], resume[1]["sessionId"]), ("session/resume", "private"))
        self.assertEqual(acp.route_file("editor").read_text(), "private")
        self.prompt("back")
        self.assertIn(b"back", restored.stdin.getvalue())
        acp.route_file("editor").write_text(acp.HOSTED + "other")
        with self.assertRaises(acp.PickError):
            self.prompt("stale")
        self.assertNotIn(b"stale", restored.stdin.getvalue())

    def test_switch_during_prompt_and_wrong_readback_preserve_binding(self):
        hosted = acp.HOSTED + "example"
        self.chat.choices = {hosted: "Example"}
        (acp.ROOT / "refuseless.json").write_text('["example"]')
        self.request("set_model", modelId=acp.PREFIX + "test:latest")
        self.chat.pending.add(7)
        with self.assertRaisesRegex(acp.PickError, "Wait"):
            self.request("set_model", modelId=hosted)
        with patch.object(acp, "send"):
            self.chat.response(dict(id=7, result={}))
        self.chat.start.side_effect = [Mock()]
        self.chat.handshake.side_effect = [{}, {"sessionId": "new"}, {"configOptions": []}]
        with self.assertRaisesRegex(acp.PickError, "Switch failed"):
            self.request("set_model", modelId=hosted)
        self.assertEqual(acp.route_file("editor").read_text(), "private")
        self.assertIs(self.chat.child, self.private)
        self.assertFalse(self.chat.hosted)
        self.assertFalse(self.private.stdin.closed)

    @patch.object(acp, "send")
    def test_picker_survives_config_updates(self, send):
        hosted = acp.HOSTED + "example"
        local = acp.PREFIX + "test:latest"
        self.chat.choices = {hosted: "Refuseless (hosted) · example"}
        public = ["anthropic:claude-example", "custom:gpt-example"]
        for private in (False, True):
            self.chat.local = self.chat.sent = private
            current = hosted if private else public[1]
            ids = [hosted] if private else public + [local]
            model = dict(id="model", currentValue=current, options=[dict(value=k) for k in ids])
            effort = dict(id="reasoning_effort", currentValue="medium")
            update = dict(sessionUpdate="config_option_update", configOptions=[model, effort])
            for _ in range(2):
                self.chat.response(dict(method="session/update", params=dict(update=update)))
            self.assertEqual([r["value"] for r in model["options"]],
                             ([] if private else public) + [local, hosted])
            self.assertEqual(model["currentValue"], current)
            self.assertIn("Ollama (local)", model["options"][-2]["name"])
            self.assertIn("Refuseless (hosted)", model["options"][-1]["name"])
            self.assertEqual(effort, dict(id="reasoning_effort", currentValue="medium"))

    @patch.object(acp, "send")
    def test_sparse_catalog_updates_preserve_public_routes_only_in_regular_chat(self, send):
        public = ["anthropic:claude-test", "custom:gpt-test"]
        rows = [dict(modelId=k, name=k) for k in public]
        option = dict(id="model", options=[], currentValue=public[1])
        self.chat.response(dict(result=dict(models=dict(availableModels=rows), configOptions=[option])))
        self.assertEqual([o["value"] for o in option["options"][:2]], public)
        for private in (False, True):
            self.chat.local = private
            option = dict(id="model", options=[])
            self.chat.response(dict(method="session/update", params=dict(update=dict(
                sessionUpdate="config_option_update", configOptions=[option]))))
            values = [o["value"] for o in option["options"]]
            self.assertEqual(set(values) & set(public), set() if private else set(public))
        self.chat.local = False
        self.chat.response(dict(result=dict(configOptions=[dict(id="model", options=[
            dict(value=public[0], name="only")])])))
        self.assertEqual(list(self.chat.regular_models), public[:1])

    def test_hosted_is_opt_in_and_cannot_cross_routes(self):
        chosen = "custom:refuseless:test-abliterated"
        with self.assertRaises(ValueError):
            self.request("set_model", modelId=chosen)
        self.chat.choices = {chosen: "hosted"}
        result = dict(models=dict(availableModels=[]), configOptions=[dict(id="model", options=[])])
        for _ in range(2):
            acp.offer_hosted(result, self.chat.choices)
        self.assertEqual(result["models"]["availableModels"][0]["modelId"], chosen)
        self.assertEqual(result["configOptions"][0]["options"], [dict(value=chosen, name="hosted")])
        self.request("set_config_option", configId="model", value=chosen)
        self.assertTrue(self.chat.hosted)
        self.assertEqual(acp.route_file("editor").read_text(), acp.HOSTED + "private")
        for tag in ("custom:ollama:test:latest", "custom:gpt-6.3-astra"):
            with self.assertRaises(ValueError):
                self.request("set_model", modelId=tag)
        self.prompt("#privacy hello")
        self.assertIn(b"#privacy hello", self.private.stdin.getvalue())
        self.assertEqual(self.cloud.stdin.getvalue(), b"")

    def test_resume_without_hosted_catalog_fails_closed(self):
        acp.route_file("editor").write_text(acp.HOSTED + "private")
        self.chat.outer = None
        with self.assertRaises(ValueError):
            self.request("load")
        self.assertEqual(self.cloud.stdin.getvalue(), b"")

    def test_hosted_resume_uses_dedicated_compose(self):
        acp.route_file("editor").write_text(acp.HOSTED + "private")
        self.chat.outer = None
        self.chat.choices = {acp.HOSTED + "example": "hosted"}
        self.request("load")
        self.assertTrue(self.chat.hosted)
        self.assertEqual(json.loads(self.private.stdin.getvalue())["params"]["sessionId"], "private")
        with self.assertRaises(ValueError):
            self.request("set_model", modelId="custom:ollama:test:latest")

    def test_launcher_update_checks_preimage_and_preserves_backup(self):
        path = acp.ROOT / "hermes"
        path.write_bytes(b"custom")
        with self.assertRaises(SystemExit):
            bind.update_launcher(path)
        self.assertEqual(path.read_bytes(), b"custom")
        with patch.object(bind.hashlib, "sha256") as digest:
            digest.return_value.hexdigest.return_value = (
                "ba60d6ff30d2021f0bcc92df12d2e5770d4a78b0ecbdf4fcece1e3318681884f")
            bind.update_launcher(path)
        bind.update_launcher(path)
        self.assertEqual(path.read_bytes(), (HERE / "hermes").read_bytes())
        self.assertEqual([p.read_bytes() for p in acp.ROOT.glob("before-picker-*/hermes")], [b"custom"])

    def test_keep_public_endpoint_for_gpt_picker_and_effort(self):
        with patch.object(acp, "send"):
            self.chat.response(dict(result=dict(models=dict(currentModelId="custom:gpt-6.1-terra"))))
        self.request("set_config_option", configId="reasoning_effort", value="low")
        self.request("set_config_option", configId="model", value="custom:gpt-6.3-astra")
        self.request("set_model", modelId="custom:gpt-6.2-sol")
        self.request("set_model", modelId="custom:gpt-6.1-terra")
        params = [json.loads(line)["params"] for line in self.cloud.stdin.getvalue().splitlines()]
        self.assertEqual([p.get("value", p.get("modelId")) for p in params],
                         ["low", "gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.1-terra"])
        self.assertFalse(self.chat.local)

    def test_no_gpt_rewrite_across_providers_or_into_ollama(self):
        self.request("set_model", modelId="custom:other:gpt-6.3-astra")
        self.assertIn(b"custom:other:gpt-6.3-astra", self.cloud.stdin.getvalue())
        with self.assertRaises(ValueError):
            self.request("set_model", modelId="custom:gpt-6.3-astra")
        self.request("set_model", modelId="custom:ollama:test:latest")
        with self.assertRaises(ValueError):
            self.request("set_config_option", configId="model", value="custom:gpt-6.3-astra")
        self.assertNotIn(b"astra", self.private.stdin.getvalue())

    def test_config_only_provider_readback_blocks_misrouted_session(self):
        def readback(model):
            with patch.object(acp, "send"):
                self.chat.response(dict(result=dict(configOptions=[dict(id="model", currentValue=model)])))
        readback("custom:gpt-6.1-terra")
        self.request("set_model", modelId="custom:gpt-6.3-astra")
        readback("custom:ollama:gpt-6.3-astra")
        with self.assertRaises(ValueError):
            self.prompt()
        self.assertNotIn(b"local-only-canary", self.cloud.stdin.getvalue())

    def fallback(self, provider="custom:ollama:"):
        self.chat.outer = "local-" + "a" * 64
        self.chat.sent = True
        with patch.object(acp, "send"):
            self.chat.response(dict(result=dict(models=dict(currentModelId=provider + "test:latest"))))
        self.assertTrue(self.chat.public_fallback)

    def recover(self, rid=1, method="set_model"):
        self.chat.request(dict(method="session/" + method, id=rid,
                               params=dict(sessionId=self.chat.outer, modelId="custom:gpt-6.1-terra",
                                           configId="model", value="custom:gpt-6.1-terra")))

    def test_public_fallback_recovery_requires_ack_and_no_automatic_replay(self):
        self.fallback()
        def prompt():
            self.chat.request(dict(method="session/prompt", params=dict(
                sessionId=self.chat.outer, prompt=[dict(text="canary")])))
        with self.assertRaises(acp.PickError):
            prompt()
        self.recover()
        with self.assertRaises(acp.PickError):
            prompt()
        msg = json.loads(self.cloud.stdin.getvalue())
        self.assertEqual(msg["params"]["value"], "gpt-6.1-terra")
        self.assertEqual(msg["method"], "session/set_config_option")
        with patch.object(acp, "send") as send:
            self.chat.response(dict(id=1, result=dict(configOptions=[
                dict(id="model", currentValue="custom:gpt-6.1-terra")])))
            self.assertEqual(send.call_args.args[1]["result"], {})
        self.assertNotIn(b"canary", self.cloud.stdin.getvalue())
        prompt()
        self.assertEqual(self.cloud.stdin.getvalue().count(b"canary"), 1)
        self.assertFalse(self.private.stdin.getvalue())

    def test_unconfirmed_public_recovery_can_retry_but_never_cross_binding(self):
        self.fallback("custom:")
        with patch.object(acp, "send"):
            for result in ({}, {"models": {"currentModelId": "custom:ollama:test:latest"}}):
                self.recover()
                self.chat.response(dict(id=1, result=result))
                self.assertTrue(self.chat.public_fallback)
            self.recover(method="set_config_option")
            acp.route_file(self.chat.outer).touch()
            self.chat.response(dict(id=1, result=dict(configOptions=[
                dict(id="model", currentValue="custom:gpt-6.1-terra")])))
            self.assertTrue(self.chat.public_fallback)
            with self.assertRaises(acp.PickError):
                self.recover()

    def test_native_return_to_public_clears_fallback_and_labels_active_model(self):
        self.fallback()
        current = "custom:ollama:test:latest"
        model = dict(modelId=current, name="old")
        opt = dict(value=current, name="old")
        with patch.object(acp, "send"):
            self.chat.response(dict(result=dict(
                models=dict(currentModelId=current, availableModels=[model]),
                configOptions=[dict(id="model", currentValue=current, options=[opt])])))
            self.assertEqual(model["name"], "Regular fallback · test:latest")
            self.assertEqual(opt["name"], model["name"])
            self.chat.response(dict(result=dict(models=dict(currentModelId="custom:gpt-6.1-terra"))))
        self.assertFalse(self.chat.public_fallback)
        self.assertTrue(self.chat.public_custom)

    def test_browser_context_private_only_and_respects_explicit_choice(self):
        self.chat.session = dict(cwd=str(acp.ROOT))
        with patch.object(Path, "is_socket", return_value=True):
            self.request("set_model", modelId="custom:ollama:test:latest")
            self.prompt("Open the browser")
            self.prompt("Open the browser with Neo")
            self.prompt("Hello")
        raw = self.private.stdin.getvalue()
        self.assertEqual(raw.count(b"Orca workspace context"), 1)
        self.assertIn(str(acp.ROOT).encode(), raw)
        self.assertNotIn(b"Orca workspace context", self.cloud.stdin.getvalue())

    def test_picker_is_sticky_before_forwarding(self):
        for key in ("set_model", "set_config_option"):
            self.request(key, modelId="custom:ollama:test:latest", configId="model",
                         value="custom:ollama:test:latest")
        self.prompt()
        self.assertIn(b"local-only-canary", self.private.stdin.getvalue())
        self.assertIn(b'"sessionId":"private"', self.private.stdin.getvalue())
        self.assertEqual(acp.route_file("editor").read_text(), "private")
        with self.assertRaises(ValueError):
            self.request("set_model", modelId="custom:other:model")
        self.assertEqual(self.cloud.stdin.getvalue(), b"")

    def test_private_mcp_never_runs_in_public_picker_or_resume(self):
        for method in ("new", "load"):
            self.chat.outer = None
            self.chat.new_id = None
            params = dict(cwd=str(acp.ROOT), mcpServers=[dict(name="local_secret"), dict(name="normal")])
            if method == "load":
                params["sessionId"] = "editor"
            self.chat.request(dict(id=1, method="session/" + method, params=params))
            self.assertNotIn(b"local_secret", self.cloud.stdin.getvalue())
            self.assertIn(b"normal", self.cloud.stdin.getvalue())

    def test_local_handoff_keeps_only_scoped_stdio_and_edit_policy(self):
        script = acp.ROOT / "local.py"
        script.touch()
        trusted = dict(name="local_trusted", command="python3", args=[str(script)], env=[])
        self.chat.session = dict(cwd=str(acp.ROOT), mcpServers=[
            trusted, dict(trusted, env=[dict(name="KEY", value="secret")]),
            dict(trusted, args=["/tmp/outside.py"]), dict(name="remote", url="https://example.org")])
        self.request("set_mode", modeId="dont_ask")
        self.request("set_model", modelId="custom:ollama:test:latest")
        calls = self.chat.handshake.call_args_list
        self.assertEqual(calls[1].args, ("session/new", dict(cwd=str(acp.ROOT), mcpServers=[dict(trusted, command="/python/bin/python3")])))
        self.assertEqual(calls[2].args, ("session/set_mode", dict(modeId="dont_ask", sessionId="private")))
        self.assertNotIn(b"secret", self.private.stdin.getvalue())

    def test_resume_replaces_workspace_and_editor_mcp(self):
        self.chat.outer = None
        acp.route_file("editor").write_text("private")
        self.request("load", cwd="/home/user", mcpServers=["public"])
        self.prompt()
        first = json.loads(self.private.stdin.getvalue().splitlines()[0])["params"]
        self.assertEqual(first, dict(cwd="/tmp", mcpServers=[], sessionId="private"))
        self.assertEqual(self.cloud.stdin.getvalue(), b"")

    def test_local_fork_and_inline_pick_never_reach_public(self):
        self.chat.outer = None
        with self.assertRaises(ValueError):
            self.chat.request(dict(method="session/new", params={"modelId": "custom:ollama:test:latest"}))
        acp.route_file("editor").write_text("private")
        with self.assertRaises(ValueError):
            self.request("fork")
        self.assertEqual(self.cloud.stdin.getvalue(), b"")

    def test_local_launch_error_leaves_a_refusal_record(self):
        with patch.object(acp.Chat, "start", side_effect=OSError):
            with self.assertRaises(OSError):
                self.request("set_model", modelId="custom:ollama:test:latest")
        self.assertTrue(acp.route_file("editor").exists())
        self.assertEqual(self.cloud.stdin.getvalue(), b"")

    def test_incomplete_transition_refuses_resume(self):
        self.chat.outer = None
        acp.route_file("editor").touch()
        with self.assertRaises(ValueError):
            self.request("resume")
        self.assertEqual(self.cloud.stdin.getvalue(), b"")

    def test_stale_cloud_client_cannot_send_after_another_pick(self):
        acp.route_file("editor").write_text("private")
        with self.assertRaises(ValueError):
            self.prompt()
        self.assertEqual(self.cloud.stdin.getvalue(), b"")

    def test_new_session_required_for_switch(self):
        self.prompt("public")
        self.assertIn(b"public", self.cloud.stdin.getvalue())
        with self.assertRaises(ValueError):
            self.request("set_model", modelId="custom:ollama:test:latest")

    def test_unsupported_picks_and_commands(self):
        for model in ("custom:ollama:cloud", "custom:OLLAMA:no", "test:latest"):
            with self.assertRaises(ValueError):
                self.request("set_model", modelId=model)
        with self.assertRaises(ValueError):
            self.prompt("/model gpt")
        self.assertEqual(self.cloud.stdin.getvalue(), b"")


class LocalStack(unittest.TestCase):
    def test_isolation_and_all_honcho_paths(self):
        doc = yaml.safe_load((HERE / "compose.yaml").read_text())
        self.assertTrue(doc["networks"]["private"]["internal"])
        for name, service in doc["services"].items():
            self.assertNotIn("ports", service)
            if name != "relay":
                self.assertEqual(service["networks"], ["private"])
        for name in ["memory", "deriver"]:
            env = doc["services"][name]["environment"]
            roles = ["DERIVER", "SUMMARY", "DREAM_DEDUCTION", "DREAM_INDUCTION", "ORGANIZER"]
            for level in ("minimal", "low", "medium", "high", "max"):
                roles.append("DIALECTIC_LEVELS__" + level + "_")
            for role in roles + ["EMBEDDING"]:
                prefix = role + "_MODEL_CONFIG__"
                self.assertEqual(env[prefix + "TRANSPORT"], "openai")
                self.assertEqual(env[prefix + "OVERRIDES__BASE_URL"], prepare.BASE)
                self.assertEqual(env[prefix + "MODEL"], "${EMBED_MODEL:?}" if role == "EMBEDDING"
                                 else "${LOCAL_MODEL:?}")

    def test_profiles_are_built_without_public_settings(self):
        for specialist in (True, False):
            cfg = prepare.config(["test"], specialist)
            self.assertFalse(cfg["auxiliary"]["allow_cloud_fallback"])
            self.assertFalse(cfg["fallback_providers"] or cfg["delegation"]["fallback_providers"])
            for item in ("title_generation", "compression"):
                self.assertEqual(cfg["auxiliary"][item]["base_url"], prepare.BASE)
            self.assertEqual(cfg["memory"]["provider"], "honcho")
            self.assertEqual("local_specialist" in cfg["toolsets"], not specialist)

    def test_private_context_headroom(self):
        for role in ({}, dict(worker=True), dict(specialist=True)):
            cfg = prepare.config(["test"], **role)
            compression = cfg["compression"]
            self.assertTrue(compression["enabled"])
            self.assertLess(compression["proactive_prune_tokens"], compression["threshold_tokens"])
            self.assertGreaterEqual(cfg["model"]["context_length"] - compression["threshold_tokens"], 16384)
            self.assertLessEqual(cfg["tool_output"]["max_lines"], 200)
            self.assertLessEqual(cfg["tool_output"]["max_bytes"], 16384)

    def test_context_upgrade_preserves_existing_settings(self):
        cfg = prepare.config(["test"])
        cfg["mcp_servers"] = {"existing": {"enabled": True}}
        old = {k: v for k, v in cfg.items() if k not in prepare.context_settings()}
        new = update_context.updated(yaml.safe_dump(old).encode())
        self.assertEqual(yaml.safe_load(new), cfg)
        self.assertEqual(update_context.updated(new), new)
        for key, value in [("compression", {"enabled": False}), ("fallback_providers", ["external"])]:
            with self.assertRaises(SystemExit):
                update_context.updated(yaml.safe_dump({**old, key: value}).encode())

    def test_relay_only_update_allows_idle_viewer_but_rejects_work(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder).resolve()
            procs = ("PID COMMAND ARGS\n1 docker-init init\n2 hermes gateway\n"
                     "3 hermes python3 -m acp_adapter\n")
            with (patch.object(enable_host, "HOME", home), patch.object(enable_host, "compose"),
                  patch.object(enable_host.subprocess, "check_output", return_value=procs),
                  sqlite3.connect(home / "state.db") as db):
                db.executescript("CREATE TABLE session_admissions(status);"
                                 "CREATE TABLE session_turn_leases(expires_at);"
                                 "INSERT INTO session_admissions VALUES ('terminal');")
                with self.assertRaisesRegex(SystemExit, "clients"):
                    enable_host.idle()
                enable_host.idle(relay_only=True)
                db.executescript("INSERT INTO session_admissions VALUES ('started');")
                with self.assertRaisesRegex(SystemExit, "turns"):
                    enable_host.idle(relay_only=True)
                db.executescript("UPDATE session_admissions SET status='terminal';"
                                 "INSERT INTO session_turn_leases VALUES (unixepoch()+60);")
                with self.assertRaisesRegex(SystemExit, "turns"):
                    enable_host.idle(relay_only=True)

    def test_context_upgrade_preview_backup_and_rerun(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            home = root / "state/.hermes"
            home.mkdir(parents=True)
            (root / "compose.yaml").write_bytes((HERE / "compose.yaml").read_bytes())
            (root / "relay.py").write_bytes(b"old")
            config = home / "config.yaml"
            stock = prepare.config(["test"])
            raw = yaml.safe_dump({k: v for k, v in stock.items() if k not in prepare.context_settings()}).encode()
            config.write_bytes(raw)
            with (patch.multiple(update_context, ROOT=root, HOME=home, idle=Mock(), agent_has_mount=Mock()),
                  patch.object(update_context, "compose", return_value="relay") as compose,
                  patch.object(update_context.subprocess, "check_output", return_value="PID NLWP\n123 1\n"),
                  patch.object(sys, "argv", ["update_context.py"]), patch("builtins.print")):
                with self.assertRaisesRegex(SystemExit, "custom relay"):
                    update_context.main()
                with patch.object(update_context, "PREVIOUS_RELAY", update_context.hashlib.sha256(b"old").hexdigest()):
                    update_context.main()
                    self.assertEqual(config.read_bytes(), raw)
                    sys.argv.append("--activate")
                    update_context.main()
                    update_context.main()
                backup, = root.glob("before-context-*")
                self.assertEqual((backup / config.relative_to(root)).read_bytes(), raw)
                self.assertEqual((backup / "relay.py").read_bytes(), b"old")
                self.assertEqual(yaml.safe_load(config.read_bytes()), stock)
                self.assertEqual((root / "relay.py").read_bytes(), (HERE / "relay.py").read_bytes())
                calls = [c.args for c in compose.call_args_list if c.args[0] == "up"]
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0][-1], "relay")

    def test_large_tool_history_after_failed_summaries(self):
        messages = [dict(role="system", content="rules"), dict(role="user", content="task" * 7705)]
        for i in range(29):
            call = dict(id=str(i), function=dict(name="read_file", arguments="{}"))
            messages.append(dict(role="assistant", content="", tool_calls=[call]))
            messages.append(dict(role="tool", content=str(i) * 5000, tool_call_id=str(i)))
        request = relay.native(dict(model="test", messages=messages))
        self.assertEqual(request["options"]["num_ctx"], 65536)
        view = request["messages"]
        self.assertEqual(view[1]["content"], "task" * 7705)
        self.assertEqual(view[-1]["content"], "28" * 5000)
        results = view[3::2]
        self.assertEqual([m["tool_call_id"] for m in results], list(map(str, range(29))))
        self.assertTrue(all(m["tool_name"] == "read_file" for m in results))
        self.assertIn("omitted", results[0]["content"])
        self.assertLessEqual(sum(len(m["content"].encode()) for m in results), 40960)

    def test_long_investigation_bounds_calls_and_preserves_recent_parallel_results(self):
        messages = [dict(role="system", content="rules"), dict(role="user", content="summary" * 6200)]
        for i in range(135):
            if i == 123:
                messages.extend([dict(role="assistant", content="Progress report"),
                                 dict(role="user", content="Only test locally")])
            calls = [dict(id=f"{i}-{j}", function=dict(name="execute_code",
                          arguments=json.dumps({"code": "ls " + "界" * 240}))) for j in range(2)]
            messages.append(dict(role="assistant", content="", tool_calls=calls))
            messages.extend(dict(role="tool", content="OK", tool_call_id=c["id"]) for c in calls)
        view = relay.native(dict(model="test", messages=messages))["messages"]
        self.assertEqual([m["content"] for m in view if m["role"] in ("system", "user")],
                         ["rules", "summary" * 6200, "Only test locally"])
        self.assertIn("Progress report", [m["content"] for m in view])
        ids = [c["id"] for m in view for c in m.get("tool_calls", [])]
        self.assertEqual(ids, [m["tool_call_id"] for m in view if m["role"] == "tool"])
        self.assertEqual(ids[-2:], ["134-0", "134-1"])
        self.assertLess(len(json.dumps(view, ensure_ascii=False).encode()), 75 * 1024)
        self.assertTrue(any("omitted" in m["content"] for m in view))
        self.assertTrue(any("progress" in m["content"] for m in view))
        self.assertTrue(any("Repeated inspection" in m["content"] for m in view))
        messages.append(dict(role="user", content="new question"))
        fresh = relay.native(dict(model="test", messages=messages))["messages"]
        self.assertFalse(any("Repeated inspection" in m["content"] for m in fresh))

    def test_call_bytes_and_count_independently_trigger_compaction(self):
        for count, size in [(8, 5000), (120, 1)]:
            with self.subTest(count=count):
                messages = [dict(role="user", content="check")]
                for i in range(count):
                    call = dict(id=str(i), function=dict(name="terminal", arguments={"command": "a" * size}))
                    messages.append(dict(role="assistant", content="", tool_calls=[call]))
                    messages.append(dict(role="tool", content="ok", tool_call_id=str(i)))
                view = relay.native(dict(model="test", messages=messages))["messages"]
                self.assertLess(len(view), 2 * count)
                self.assertEqual(view[-1]["tool_call_id"], str(count - 1))
                self.assertEqual(view[-2]["tool_calls"], [call])

    def test_one_oversized_tool_preserves_ends_and_marks_gap(self):
        msg = dict(role="tool", content="start" + "界" * 50000 + "end")
        view = relay.native(dict(model="test", messages=[msg]))["messages"][0]["content"]
        self.assertTrue(view.startswith("start") and view.endswith("end"))
        self.assertIn("omitted", view)
        self.assertNotIn("\ufffd", view)
        self.assertLessEqual(len(view.encode()), 16384)

    def test_relay_rejects_alternate_destinations_and_cloud(self):
        self.assertEqual(relay.target("http://10.0.0.2:11434/v1"), "10.0.0.2")
        for host in ["example.org", "8.8.8.8", "127.0.0.1", "user@10.1.1.1"]:
            with self.assertRaises(ValueError):
                relay.target(f"http://{host}:11434/v1")
        for field in ("remote_model", "remote_host"):
            with self.assertRaises(ValueError):
                relay.check_model("local", {"details": {"format": "gguf"}, field: "remote"})
        for path in ["/v1/embeddings", "/api/pull", "/v1/chat/completions"]:
            with self.assertRaises(ValueError):
                relay.payload(path, {"model": "unknown"}, ["test"], "embed")

    def test_local_inventory_is_metadata_only(self):
        handler = object.__new__(relay.Relay)
        handler.server = Mock(host="10.0.0.2")
        handler.path = "/catalog"
        handler.client_address = ("10.0.0.1", 1234)
        handler.send_error = Mock()
        handler.do_GET()
        handler.send_error.assert_called_once_with(404)
        handler.client_address = ("127.0.0.1", 1234)
        handler.send_response = handler.send_header = handler.end_headers = Mock()
        handler.wfile = io.BytesIO()

        def reply(**data):
            response = io.BytesIO(json.dumps(data).encode())
            response.status = 200
            return response

        details = {"format": "gguf"}
        rows = [dict(name=name, details=details) for name in
                ("vendor/new:v2", "remote:cloud", "alias:v1", "embed:latest")]
        with patch.object(relay.http.client, "HTTPConnection") as connection:
            conn = connection.return_value
            conn.getresponse.side_effect = [
                reply(models=rows), reply(details=details, capabilities=["completion"]),
                reply(details=details, capabilities=["completion"], remote_host="external"),
                reply(details=details, capabilities=["embedding"])]
            handler.do_GET()
            self.assertEqual([c.args[1] for c in conn.request.call_args_list],
                             ["/api/tags"] + ["/api/show"] * 3)
            self.assertEqual(json.loads(handler.wfile.getvalue()), ["vendor/new:v2"])
            self.assertEqual(handler.server.discovered, {"vendor/new:v2"})
            handler.server.chat = []
            handler.path = "/v1/chat/completions"
            data = json.dumps(dict(model="vendor/new:v2", messages=[])).encode()
            handler.headers = {"Content-Length": str(len(data))}
            handler.rfile = io.BytesIO(data)
            conn.getresponse.side_effect = [reply(details=details, remote_model="external",
                                                  capabilities=["completion"])]
            handler.do_POST()
            self.assertEqual(conn.request.call_count, 5)
            self.assertEqual(handler.send_error.call_args.args[0], 502)

    def test_model_and_specialist_waits_do_not_use_short_deadlines(self):
        handler = object.__new__(relay.Relay)
        handler.server = Mock(host="10.0.0.2", chat=[], discovered={"test"}, embedding="embed")
        handler.path = "/v1/chat/completions"
        request = json.dumps(dict(model="test", messages=[])).encode()
        handler.headers = {"Content-Length": str(len(request))}
        handler.rfile, handler.wfile = io.BytesIO(request), io.BytesIO()
        handler.send_response = handler.send_header = handler.end_headers = Mock()
        metadata = io.BytesIO(b'{"details":{"format":"gguf"},"capabilities":["completion"]}')
        response = io.BytesIO(b'{"model":"test","message":{"content":"ok"},"done":true}')
        metadata.status = response.status = 200
        with patch.object(relay.http.client, "HTTPConnection") as connection:
            conn = connection.return_value
            conn.getresponse.side_effect = [metadata, response]
            handler.do_POST()
            conn.sock.settimeout.assert_called_once_with(None)
        self.assertEqual(json.loads(handler.wfile.getvalue())["choices"][0]["message"]["content"], "ok")
        with patch.object(local_specialist, "PROFILES", ["strategy"]), patch.object(
                local_specialist.subprocess, "run", return_value=Mock(stdout="done")) as run:
            result = json.loads(local_specialist.advise(dict(profile="strategy", brief="local test")))
            self.assertEqual(result["advice"], "done")
            self.assertIsNone(run.call_args.kwargs.get("timeout"))

    def test_vision_requires_capability_and_inline_bytes(self):
        def request(url):
            return dict(model="vision", messages=[dict(role="user", content=[
                dict(type="text", text="What is it?"), dict(type="image_url", image_url=dict(url=url))])])
        inline = "data:image/png;base64,YWJj"
        for url in ("https://example.org/image.png", "file:///etc/hosts", inline + "?"):
            with self.assertRaises(ValueError):
                relay.native(request(url), ["vision"])
        with self.assertRaises(ValueError):
            relay.native(request(inline))
        msg = relay.native(request(inline), ["vision"])["messages"][0]
        self.assertEqual(msg["images"], ["YWJj"])
        self.assertEqual(msg["content"], "What is it?")

    def test_fresh_stage_preserves_public_config_and_launch_command(self):
        with tempfile.TemporaryDirectory() as tmp:
            host = Path(tmp)
            source = host / ".hermes"
            source.mkdir()
            (source / ".env").write_text("DO_NOT_COPY=synthetic")
            launcher = host / ".local/bin/hermes"
            launcher.parent.mkdir(parents=True)
            launcher.write_text(f'#!/bin/sh\nexec {source}/hermes-agent/.hermes/bin/hermes "$@"\n')
            plugin = host / "plugin"
            plugin.mkdir()
            root = host / "stage"
            root.mkdir(mode=0o700)
            provider = dict(default_model="test", models=["test", "vision"],
                            base_url="http://10.0.0.2:11434/v1")
            with patch.object(Path, "home", return_value=host):
                prepare.stage(root, source, provider, Path("/opt/repos"), plugin, "vision")
            self.assertEqual((root / "original-hermes").read_bytes(), launcher.read_bytes())
            self.assertFalse(launcher.is_symlink())
            self.assertEqual((root / "workspace").read_text(), "/opt/repos")
            self.assertEqual((root / ".env").stat().st_mode & 0o077, 0)
            for profile in ("", "profiles/coder"):
                account = root / "state/.hermes" / profile
                self.assertEqual((account / ".env").read_text(), "")
                self.assertEqual(json.loads((account / "honcho.json").read_text())["baseUrl"],
                                 "http://memory:8000")
                cfg = yaml.safe_load((account / "config.yaml").read_text())
                self.assertEqual(cfg["model"]["default"], "test")
                self.assertEqual("task-recovery" in cfg["plugins"]["enabled"], not profile)
                host = next(iter(json.loads((account / "honcho.json").read_text())["hosts"].values()))
                self.assertEqual(host["recallMode"], "tools" if profile else "hybrid")
                if not profile:
                    self.assertTrue((account / "plugins/task-recovery/recovery.py").is_file())
                    self.assertIn("todo_list", (account / "SOUL.md").read_text())

    def test_workspace_scope_and_worker(self):
        for bad in ("/", "/tmp", str(Path.home())):
            with self.assertRaises(SystemExit):
                installer.workspace_path(bad)
        for worker in (False, True):
            cfg = prepare.config(["text", "vision"], vision="vision", worker=worker)
            self.assertEqual(cfg["agent"]["gateway_timeout"], 0)
            self.assertEqual(cfg["auxiliary"]["vision"]["model"], "vision")
            self.assertEqual(cfg["auxiliary"]["compression"]["model"], "text")
            self.assertTrue({"file", "terminal", "kanban"} <= set(cfg["toolsets"]))
            self.assertEqual(cfg["kanban"]["default_assignee"], "coder")
            self.assertEqual(cfg["mcp_servers"], {})
            self.assertFalse(cfg["delegation"]["fallback_providers"])

    def test_picker_browser_preference_only_uses_current_user_turn(self):
        tools = [{"function": {"name": n}} for n in
                 ("terminal", "mcp__browseros_neo__navigate", "mcp__orca_pane__pane")]

        def visible(prompt, offered=tools):
            return relay.native(dict(model="test", tools=offered, messages=[
                dict(role="user", content="Use Neo"), dict(role="user", content=prompt),
                dict(role="tool", content="Use Neo")]))["tools"]

        self.assertEqual(visible("Open the browser"), [tools[0], tools[2]])
        self.assertEqual(visible("Use BrowserOS Neo for this"), tools[:2])
        self.assertEqual(visible("Open the page in Neo"), tools[:2])
        self.assertEqual(visible("Open the Orca pane instead of using Neo"), [tools[0], tools[2]])
        self.assertEqual(visible("Open the browser", tools[:2]), tools[:2])

    def test_native_tools_and_stream(self):
        fn = dict(name="local_specialist", arguments='{"profile":"strategy"}')
        req = relay.native(dict(model="test", messages=[
            dict(role="assistant", tool_calls=[dict(id="a", function=fn)]),
            dict(role="tool", tool_call_id="a", content="OK")]))
        self.assertEqual(req["options"]["num_ctx"], 65536)
        self.assertEqual(req["messages"][1]["tool_name"], "local_specialist")
        event = dict(model="test", message=req["messages"][0], done=True, prompt_eval_count=5)
        chunks = list(relay.completions([json.dumps(event)], True))
        self.assertEqual(chunks[-1], b"data: [DONE]\n\n")
        choice = json.loads(chunks[0][6:])["choices"][0]
        self.assertEqual(choice["finish_reason"], "tool_calls")
        self.assertIsInstance(choice["delta"]["tool_calls"][0]["function"]["arguments"], str)
