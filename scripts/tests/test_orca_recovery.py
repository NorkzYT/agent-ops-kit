"""Exercise both routes with synthetic databases and a recording Orca CLI."""

import importlib.util
import json
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

KIT = Path(__file__).resolve().parents[2]
ROOT = KIT / "scripts/orca-recovery"
sys.path.insert(0, str(ROOT))
import supervise as run

sys.path.pop(0)
sys.path.pop(0)  # supervise's recovery module path
spec = importlib.util.spec_from_file_location(
    "test_recovery_plugin", KIT / "hermes/plugins/task-recovery/__init__.py"
)
plugin = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = plugin
spec.loader.exec_module(plugin)


class Recovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        local = home / "local"
        (local / "routes").mkdir(parents=True)
        patcher = patch.multiple(run, HOME=home, STORE=home / "state", LOCAL=local, ORCA=home / "orca.db")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.chat = str(uuid.uuid4())
        self.sid = "local-" + "a" * 64
        self.record = {
            "sessionId": self.chat,
            "provider": "hermes",
            "options": {"model": "custom:gpt-6.2-astra"},
            "location": {"workspaceId": "test::/work"},
            "permissionMode": "default",
            "providerHandleChain": [
                {"handle": {"transport": "acp", "agent": "hermes", "nativeId": self.sid}}
            ],
            "lastTurn": {"state": "settled", "outcome": "error", "prompt": "goal"},
        }
        self.orca = sqlite3.connect(run.ORCA)
        self.addCleanup(self.orca.close)
        self.orca.execute("CREATE TABLE agent_session_records(session_id TEXT PRIMARY KEY,record_json TEXT)")
        self.sync()
        (home / ".hermes").mkdir()
        self.db = sqlite3.connect(home / ".hermes/state.db")
        self.addCleanup(self.db.close)
        self.db.executescript("""
        CREATE TABLE session_admissions(seq INTEGER PRIMARY KEY,target_session_id,status,outcome,payload_json);
        CREATE TABLE sessions(id,cwd,model,source,ended_at);
        CREATE TABLE async_delegations(parent_session_id,state,delivery_state);
        CREATE TABLE session_turn_leases(conversation_id,expires_at);
        CREATE TABLE state_meta(key,value);
        CREATE TABLE messages(id INTEGER PRIMARY KEY,session_id,role,content,tool_name,
            display_kind,display_metadata,timestamp,_compressed_summary DEFAULT 0,
            active DEFAULT 1, tool_calls, tool_call_id);
        """)
        self.db.execute("INSERT INTO sessions VALUES (?, '/work','opus','local',NULL)", (self.sid,))
        self.error = json.dumps(
            {
                "error": "Prompt used 65532 of 65536 context tokens; no room to answer",
                "error_surface": {"code": "truncated", "retryable": True},
            }
        )
        self.fail_turn("goal")
        self.sent = []
        self.floors = {"private": 0, "regular": 0}
        self.state = "done"

        def cli(command, chat, *args):
            self.assertEqual(chat, self.chat)
            if command == "show":
                return {"places": [{"state": self.state, "orcaSessionId": self.chat}]}
            self.assertEqual(command, "send")
            self.sent.append(args[0])

        self.cli = cli

    def sync(self):
        self.orca.execute(
            "INSERT OR REPLACE INTO agent_session_records VALUES (?,?)", (self.chat, json.dumps(self.record))
        )
        self.orca.commit()

    def fail_turn(self, text):
        self.db.execute(
            "INSERT INTO session_admissions VALUES(NULL,?,'terminal','failed',?)",
            (self.sid, json.dumps({"text": text})),
        )
        for role, content, tool, kind, meta in (
            ("user", text, None, None, None),
            ("tool", "do not copy", "todo_list", None, None),
            ("tool", "private code", "terminal", None, None),
            ("assistant", "error", None, "failed_turn", self.error),
        ):
            self.db.execute(
                "INSERT INTO messages VALUES(NULL,?,?,?,?,?,?,?,0,1,NULL,NULL)",
                (self.sid, role, content, tool, kind, meta, time.time() - 160),
            )
        self.db.commit()
        self.record["lastTurn"]["prompt"] = text[:200]
        self.sync()

    def tick(self):
        with patch.object(run, "cli", self.cli):
            run.monitor(self.record, self.floors, True)

    def test_durable_claim_and_limits(self):
        self.tick()
        self.tick()
        self.assertEqual(self.sent, [run.continuation(1, 4, 1)])
        point = (run.STORE / "regular" / self.chat / "1.json").read_text()
        self.assertEqual(json.loads(point)["checklist"], 2)
        for secret in ("goal", "do not copy", "private code"):
            self.assertNotIn(secret, point + self.sent[0])
        self.fail_turn(self.sent[-1])
        self.tick()
        self.assertEqual(self.sent[-1], run.continuation(2, 8, 2))
        self.fail_turn(self.sent[-1])
        self.tick()
        self.assertEqual(len(self.sent), 2)

    def test_timer_restart_with_real_cli_process_and_disposable_home(self):
        # Run the exact timer entrypoint, with no access to the real Orca CLI.
        target = run.HOME / ".config/orca/agent-session-domain.db"
        target.parent.mkdir(parents=True)
        cli = run.HOME / ".local/bin/orca-ide"
        cli.parent.mkdir(parents=True)
        cli.write_text("""#!/usr/bin/python3
import json, pathlib, sys
assert sys.argv[1] == 'agent' and sys.argv[-3:] == ['--environment', 'local', '--json']
chat = sys.argv[3]
if sys.argv[2] == 'send':
    with (pathlib.Path.home()/'sent').open('a') as log:
        print(chat,sys.argv[4],file=log)
print(json.dumps({'ok':True,'result':{'places':[{'state':'done','orcaSessionId':chat}]}}))
""")
        cli.chmod(0o700)

        def tick(arg):
            with closing(sqlite3.connect(target)) as dst:
                self.orca.backup(dst)
            subprocess.run(
                [sys.executable, "-IB", ROOT / "supervise.py", arg],
                env={"HOME": str(run.HOME)},
                check=True,
                timeout=10,
            )

        self.record["lastTurn"]["at"] = int(time.time() * 1000)
        self.sync()
        tick("--initialize")
        tick("--run")
        self.assertFalse((run.HOME / "sent").exists())
        self.fail_turn("next job")
        tick("--run")
        tick("--run")
        self.assertEqual(
            (run.HOME / "sent").read_text().splitlines(), [self.chat + " " + run.continuation(2, 8, 1)]
        )

    def test_delivery_acknowledgement_lost(self):
        def lost(*args):
            response = self.cli(*args)
            if args[0] == "send":
                raise TimeoutError()
            return response

        with patch.object(run, "cli", lost), self.assertRaises(TimeoutError):
            run.monitor(self.record, self.floors, True)
        self.tick()
        self.assertEqual(len(self.sent), 1)

    def test_active_job_gets_a_checkpoint_without_a_message(self):
        self.db.execute("UPDATE session_admissions SET status='started', outcome=NULL")
        self.db.execute("DELETE FROM messages WHERE id=4")
        self.db.commit()
        self.record["lastTurn"] = {"state": "open", "prompt": "goal"}
        self.tick()
        checkpoint = json.loads((run.STORE / "regular" / self.chat / "1.json").read_text())
        self.assertEqual((checkpoint["tools"], checkpoint["terminal"]), (2, 3))
        self.assertEqual(self.sent, [])

    def test_private_route_requires_matching_marker_model_and_db(self):
        tag = "orcarouter/qwen:latest"
        self.record["options"]["model"] = "custom:ollama:" + tag
        self.sync()
        with self.assertRaises(ValueError):
            self.tick()
        inner = "local-" + "b" * 64
        (run.LOCAL / "routes" / self.sid).write_text(inner)
        (run.LOCAL / "models.json").write_text(json.dumps([tag]))
        folder = run.LOCAL / "state/.hermes"
        folder.mkdir(parents=True)
        with closing(sqlite3.connect(folder / "state.db")) as db:
            self.db.backup(db)
            db.execute("UPDATE sessions SET id=?,model=?", (inner, tag))
            for table in ("session_admissions", "messages"):
                key = "target_session_id" if table == "session_admissions" else "session_id"
                db.execute(f"UPDATE {table} SET {key}=?", (inner,))
            db.commit()
        self.tick()
        self.assertEqual(len(self.sent), 1)
        self.assertTrue((run.STORE / "private" / self.chat / "1.json").exists())
        self.assertFalse((run.STORE / "regular").exists())

    def test_stop_wait_cancel_approval_and_old_sessions(self):
        self.floors["regular"] = 1
        self.tick()
        self.floors["regular"] = 0
        for self.state in ("working", "waiting", "blocked"):
            self.tick()
        self.state = "done"
        for outcome in ("cancelled", "interrupted", "completed", "unknown"):
            self.db.execute("UPDATE session_admissions SET outcome=?", (outcome,))
            self.db.commit()
            self.tick()
        self.db.execute("UPDATE session_admissions SET outcome='failed'")
        self.db.commit()
        self.record["lastTurn"]["outcome"] = "cancelled"
        self.sync()
        self.tick()
        self.assertFalse(self.sent)

    def test_rejects_wrong_workspace_and_superseded_turns(self):
        self.record["location"]["workspaceId"] = "test::/other"
        self.sync()
        self.tick()
        self.record["location"]["workspaceId"] = "test::/work"
        self.sync()
        self.orca.execute("DELETE FROM agent_session_records")
        self.orca.commit()
        self.tick()
        self.assertFalse(self.sent)

    def test_no_retry_from_chat_text_or_nonretryable_failure(self):
        for meta in (
            None,
            "{}",
            json.dumps({"error_surface": {"code": "auth", "retryable": True}}),
            json.dumps({"error_surface": {"code": "timeout", "retryable": False}}),
        ):
            self.db.execute("UPDATE messages SET display_metadata=? WHERE id=4", (meta,))
            self.db.commit()
            self.tick()
        self.assertFalse(self.sent)
        self.db.execute(
            "UPDATE messages SET display_metadata=? WHERE id=4",
            (json.dumps({"error_surface": {"code": "timeout", "retryable": True}}),),
        )
        self.db.commit()
        self.tick()
        self.assertEqual(len(self.sent), 1)

    def work(self, commands):
        rows = [{"role": "system", "content": "rules"}, {"role": "user", "content": "goal"}]
        for i, (name, command, result) in enumerate(commands):
            key = f"call-{i}"
            fn = {"name": name, "arguments": json.dumps({"code": command})}
            rows.append({"role": "assistant", "tool_calls": [{"id": key, "function": fn}]})
            rows.append({"role": "tool", "tool_call_id": key, "content": json.dumps(result)})
        return rows

    def test_guidance_during_inspection_respects_scope_and_turn_boundaries(self):
        read = ("execute_code", "terminal('ls; grep pytest somefile')", {})
        for count, tag in [(8, "inspection"), (24, "blocked")]:
            rows = self.work([read] * count)
            req = {"messages": rows}
            self.assertIsNone(plugin.compact(req, "elsewhere", "turn"))
            result = plugin.compact(req, self.sid, "turn")["request"]["messages"]
            self.assertEqual(result[2]["role"], "assistant")
            self.assertIn(plugin.HINTS[tag], result[2]["content"])
            self.assertEqual(result[:2] + result[3:], rows)
            rows.append({"role": "user", "content": "a new task"})
            self.assertIsNone(plugin.compact(req, self.sid, "turn2"))
        for step in [
            ("patch", "", {}),
            ("execute_code", "terminal('cd app && python -m pytest')", {}),
            ("process_manage", "", {}),
        ]:
            rows = self.work([read] * 23 + [step])
            self.assertIsNone(plugin.compact({"messages": rows}, self.sid, "turn"))

    def test_failures_and_elapsed_without_an_edit(self):
        error = ("patch", "", {"success": False})
        for n, tag in [(3, "failure"), (6, "blocked")]:
            req = {"messages": self.work([error] * n)}
            note = plugin.compact(req, self.sid, "turn")["request"]["messages"][2]
            self.assertIn(plugin.HINTS[tag], note["content"])
        read = ("read_file", "", {})
        steps = [read, ("todo_list", "", {}), read]
        with patch.object(plugin.time, "monotonic", return_value=100) as clock:
            req = {"messages": self.work([read])}
            self.assertIsNone(plugin.compact(req, self.sid, "timed"))
            clock.return_value += 1800
            req["messages"] = self.work(steps)
            note = plugin.compact(req, self.sid, "timed")["request"]["messages"][2]
            self.assertIn(plugin.HINTS["stalled"], note["content"])
            req["messages"] = self.work(steps + [("patch", "", {})] + steps)
            self.assertIsNone(plugin.compact(req, self.sid, "timed"))

    def test_context_trim_is_request_only_and_keeps_pairings(self):
        rows = self.work([("read_file", "", {"text": "a" * 30000})] * 5)
        view = plugin.compact({"messages": rows}, self.sid, "turn")["request"]["messages"]
        self.assertEqual(view[:2], rows[:2])
        self.assertEqual(view[-4:], rows[-4:])
        self.assertEqual(view[2::2], rows[2::2])
        for old, new in zip(rows[3:-4:2], view[3:-4:2]):
            self.assertGreater(len(old["content"]), 30000)
            self.assertLess(len(new["content"]), 128)
            self.assertEqual(new["tool_call_id"], old["tool_call_id"])

    def test_timer_preserves_milestone_references_only(self):
        self.db.execute("UPDATE session_admissions SET status='started', outcome=NULL")
        self.db.execute("DELETE FROM messages WHERE id=4")
        self.record["lastTurn"] = {"state": "open", "prompt": "goal"}
        rows = self.work(
            [
                ("patch", "", {}),
                ("execute_code", "terminal('pytest')", {"exit_code": 0}),
                ("patch", "", {"error": "sensitive"}),
            ]
            + [("read_file", "", {})] * 8
        )
        for row in rows[2:]:
            self.db.execute(
                "INSERT INTO messages(session_id,role,content,tool_calls,tool_call_id,timestamp) VALUES(?,?,?,?,?,?)",
                (
                    self.sid,
                    row["role"],
                    row.get("content"),
                    json.dumps(row.get("tool_calls")),
                    row.get("tool_call_id"),
                    time.time(),
                ),
            )
        self.db.commit()
        self.tick()
        path = run.STORE / "regular" / self.chat / "1.json"
        point = json.loads(path.read_text())
        self.assertEqual(point["milestones"], [[2, "checklist"], [5, "edit"], [7, "test"]])
        self.assertEqual(point["signal"], "inspection")
        self.assertNotIn("sensitive", path.read_text())
        self.assertNotIn("pytest", path.read_text())
        self.db.execute("UPDATE messages SET active=0 WHERE id<=7")
        self.db.commit()
        self.tick()
        self.assertEqual(json.loads(path.read_text())["milestones"], point["milestones"])
        self.assertEqual(self.sent, [])

    def test_plugin_keeps_goal_and_new_tool_chain(self):
        note = run.continuation(1, 4, 1)
        self.db.execute(
            "INSERT INTO session_admissions VALUES(NULL,?,'started',NULL,?)",
            (self.sid, json.dumps({"text": note})),
        )
        self.db.commit()

        def open_db(_):
            return run.connect(run.HOME / ".hermes/state.db")

        with patch.object(plugin, "connect", open_db):
            self.assertIsNone(plugin.before_turn(self.sid, "turn", note))
            self.db.execute("UPDATE session_admissions SET outcome='interrupted' WHERE seq=1")
            self.db.commit()
            self.assertEqual(plugin.before_turn(self.sid, "other", note)["action"], "block")
        rows = [
            {"role": role, "content": text}
            for role, text in [
                ("system", "rules"),
                ("user", "goal"),
                ("assistant", "old"),
                ("tool", "old data"),
                ("user", note),
                ("assistant", "new call"),
                ("tool", "success"),
            ]
        ]
        request = {"model": "test", "messages": rows}
        self.assertIsNone(plugin.compact(request, self.sid, "other"))
        result = plugin.compact(request, self.sid, "turn")["request"]
        self.assertEqual(result["messages"], rows[:2] + rows[4:])
        self.assertEqual(len(request["messages"]), 7)
        self.assertEqual(result["model"], "test")

    def test_checklist_retains_tool_role_and_only_latest_matching_pair(self):
        steps = self.work([("todo_list", "", {"todo": "old"}), ("terminal", "", {}),
                           ("todo", "", {"todo": "latest"})])
        self.assertEqual(plugin.handoff(steps), steps[:2] + steps[-2:])
        steps[-1]["content"] = "x" * 20000
        self.assertEqual(plugin.handoff(steps), steps[:2])

    def test_paused_goal_lease_delegation_and_reset_disable_send(self):
        for setup, clear in [
            ("INSERT INTO state_meta VALUES ('goal:' || ?, '{\"status\":\"paused\"}')", "DELETE FROM state_meta"),
            ("INSERT INTO state_meta VALUES ('goal:' || ?, '{\"status\":\"active\"}')", "DELETE FROM state_meta"),
            ("INSERT INTO session_turn_leases VALUES (?,unixepoch()+30)", "DELETE FROM session_turn_leases"),
            ("INSERT INTO async_delegations VALUES (?,'running','pending')", "DELETE FROM async_delegations"),
            ("INSERT INTO async_delegations VALUES (?,'completed','pending')", "DELETE FROM async_delegations"),
            ("UPDATE sessions SET ended_at=1 WHERE id=?", "UPDATE sessions SET ended_at=NULL"),
        ]:
            self.db.execute(setup, (self.sid,))
            self.db.commit()
            self.tick()
            self.assertFalse(self.sent)
            self.db.execute(clear)
        self.db.commit()
        self.tick()
        self.assertEqual(len(self.sent), 1)

    def test_only_typed_preflight_error_and_live_session(self):
        error = ("Context compression could not bring this session under the model's context window "
                 "(~155,473 tokens vs 65,536). The provider call was not sent. Start a new session with /new; "
                 "this session is too large to compress further.")
        for code in ("admitted_turn_failed", "auth", "context_compression_timeout"):
            metadata = json.dumps({"error": error, "error_surface": {"code": code}})
            self.db.execute("UPDATE messages SET display_metadata=? WHERE id=4", (metadata,))
            self.db.commit()
            self.tick()
            self.assertEqual(len(self.sent), int(code == "context_compression_timeout"))

    def test_private_status_has_no_db_access_or_untrusted_labels(self):
        path = run.STORE / "private" / self.chat / "1.json"
        run.save(path, dict(session="secret", updated=100, failure="secret", milestones=[[3, "secret"]]))
        with patch.object(run, "connect", side_effect=AssertionError), patch("builtins.print") as out:
            run.private_status()
        self.assertIn("checkpoints=1", str(out.call_args_list))
        for key in ("secret", self.chat):
            self.assertNotIn(key, str(out.call_args_list))


class Window(unittest.TestCase):
    def setUp(self):
        # The actual pinned loader is exercised separately by window_smoke.py.
        spec = importlib.util.spec_from_file_location(
            "private_window", KIT / "hermes/plugins/kit-window/__init__.py"
        )
        self.module = importlib.util.module_from_spec(spec)
        from types import SimpleNamespace
        stub = SimpleNamespace(ContextCompressor=object, estimate_messages_tokens_rough=len)
        with patch.dict(sys.modules, {"agent.context_compressor": stub}):
            spec.loader.exec_module(self.module)

    def test_parallel_calls_and_all_instructions_preserved_without_copying_old_output(self):
        old = [
            {"role": "assistant", "tool_calls": [{"id": "old"}]},
            {"role": "tool", "tool_call_id": "old", "content": "private" * 10000},
        ]
        rules = [{"role": role, "content": role} for role in ("system", "developer", "user")]
        batch = [
            {"role": "assistant", "tool_calls": [{"id": "a"}, {"id": "b"}]},
            {"role": "tool", "tool_call_id": "a", "content": "first"},
            {"role": "tool", "tool_call_id": "b", "content": "second"},
        ]
        rows = rules + old + [{"role": "user", "content": "stop after tests"}] + batch
        result = self.module.window(rows)
        self.assertEqual(result[:3], rules)
        self.assertEqual(result[-4:], rows[-4:])
        self.assertNotIn("private", str(result))
        self.assertEqual(len(rows[4]["content"]), 70000)

    def test_rollover_preserves_todo_and_pending_call(self):
        todo = [
            {"role": "assistant", "tool_calls": [{"function": {"name": "todo_list"}, "id": "todo"}]},
            {"role": "tool", "tool_call_id": "todo", "content": "requirements, results, remaining work"},
        ]
        pending = {"role": "assistant", "tool_calls": [{"id": "pending"}]}
        rows = todo + [{"role": "assistant", "content": "x" * 50000}, pending]
        result = self.module.window(rows)
        self.assertEqual(result[:2], todo)
        self.assertEqual(result[-1], pending)
        self.assertIsNone(self.module.window(todo + [pending]))


class InstallerIdle(unittest.TestCase):
    def test_stale_discord_queue_cannot_mask_running_work(self):
        with patch.object(sys, "path", [str(ROOT)] + sys.path):
            spec = importlib.util.spec_from_file_location("recovery_install", ROOT / "install.py")
            installer = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(installer)
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            with closing(sqlite3.connect(home / "state.db")) as db:
                db.executescript("""
                    CREATE TABLE session_turn_leases(expires_at);
                    CREATE TABLE async_delegations(state);
                    CREATE TABLE sessions(id,source);
                    CREATE TABLE session_admissions(target_session_id,status,owner_epoch);
                    INSERT INTO sessions VALUES ('old','discord'),('new','local');
                    INSERT INTO session_admissions VALUES ('old','unknown',1),('old','queued',1),
                                                          ('new','terminal',2);
                """)
                self.assertFalse(installer.busy(home))
                for sql in [
                    "INSERT INTO session_turn_leases VALUES(unixepoch()+10)",
                    "INSERT INTO async_delegations VALUES ('running')",
                    "INSERT INTO session_admissions VALUES ('new','queued',1)",
                    "INSERT INTO session_admissions VALUES ('old','started',1)",
                    "INSERT INTO session_admissions VALUES ('old','queued',2)",
                ]:
                    db.execute(sql)
                    db.commit()
                    self.assertTrue(installer.busy(home))
                    db.execute("DELETE FROM session_turn_leases")
                    db.execute("DELETE FROM async_delegations")
                    db.execute("DELETE FROM session_admissions WHERE rowid>3")
                    db.commit()
                    self.assertFalse(installer.busy(home))

    def test_wait_updates_idle_home_first_and_leaves_shared_files_for_last(self):
        spec = importlib.util.spec_from_file_location("recovery_install", ROOT / "install.py")
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        regular, private, service = map(Path, ("/regular", "/private", "/shared"))
        changes = {regular / "plugin": 1, private / "plugin": 2, service: 3}
        loaded = []
        with patch.object(installer, "busy", lambda h: h == regular and not loaded), \
                patch.object(installer, "reload_plugins", loaded.append), \
                patch.object(installer, "apply_changes") as apply, \
                patch.object(installer.time, "sleep"), patch("builtins.print"):
            installer.install_idle_plugins([regular, private], changes, True)
        self.assertEqual(loaded, [private, regular])
        self.assertEqual(changes, {service: 3})
        self.assertEqual([c.args[0] for c in apply.call_args_list], [{private / "plugin": 2}, {regular / "plugin": 1}])


class GoalGuard(unittest.TestCase):
    def setUp(self):
        from unittest.mock import MagicMock

        self.guard = plugin.goal_guard
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "state.db"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE session_admissions(target_session_id,principal_id,status,payload_json);
            CREATE TABLE messages(id INTEGER PRIMARY KEY,session_id,role,display_kind,content,tool_calls,active DEFAULT 1);
        """)
        self.sid = "local-" + "a" * 64
        route = "agent:main:local:dm:" + self.sid
        self.text = self.guard.HEADER + "\nGoal: Check synthetic fixtures"
        self.meta = dict(owner=self.sid, target=self.sid, route=route,
                         identity=json.dumps(["goal-continuation", route, "request"]))
        for status in ("started", "queued"):
            self.db.execute("INSERT INTO session_admissions VALUES(?,?,?,?)",
                            (self.sid, "automation:" + route, status, self.payload()))
        self.api = MagicMock()
        self.api.count_active_delegations.return_value = 0
        self.api.gather_background_processes.return_value = []
        self.manager = self.api.GoalManager.return_value
        self.manager.is_active.return_value = True
        self.manager.is_waiting.return_value = False
        self.manager.next_continuation_prompt.return_value = self.text
        self.manager.state.turns_used = 8
        self.manager.state.waiting_until = 0
        self.manager.state.waiting_on_session = self.manager.state.waiting_on_pid = None
        self.manager.superseded = False
        self.enterContext(patch.dict(sys.modules, {"hermes_cli.goals": self.api}))
        self.enterContext(patch.object(self.guard, "__file__", str(self.path.parent / "plugins/recovery/goal_guard.py")))

    def payload(self):
        return json.dumps(dict(text=self.text, local_automation_v1=self.meta))

    def row(self, role, text, kind=None, calls=None):
        self.db.execute("INSERT INTO messages(session_id,role,display_kind,content,tool_calls) VALUES(?,?,?,?,?)",
                        (self.sid, role, kind, text, calls))

    def repeat(self, n=3):
        for i in range(n):
            self.row("user", self.text, "internal_notification")
            self.row("assistant", ("**Waiting**" if i % 2 else "Waiting") + " for the same decision.")

    def check(self):
        self.db.commit()
        return plugin.before_turn(self.sid, "turn", self.text)

    def budget(self, initial=500, limit=100):
        self.db.executescript("""
            CREATE TABLE sessions(id,api_call_count);
            CREATE TABLE state_meta(key,value);
        """)
        self.db.execute("INSERT INTO sessions VALUES(?,?)", (self.sid, initial))
        self.manager.state.created_at = 123.5
        self.manager.state.round = 1
        self.manager.state.status = "active"
        self.db.execute("INSERT INTO state_meta VALUES(?,?)", ("goal:" + self.sid,
                        json.dumps(dict(created_at=123.5, round=1, status="active"))))
        self.db.commit()
        from unittest.mock import Mock
        ctx = Mock()
        ctx.get_config.return_value = limit
        plugin.register(ctx)
        hook = ctx.register_hook.call_args.args[1]
        self.assertIsNone(hook(self.sid, "first", "Start work"))
        return hook

    def test_budget_persists_across_turns_and_pauses_only_authenticated_wake(self):
        hook = self.budget()
        self.db.execute("UPDATE sessions SET api_call_count=599")
        self.db.commit()
        self.assertIsNone(hook(self.sid, "second", self.text))
        self.db.execute("UPDATE sessions SET api_call_count=613")
        self.db.commit()
        self.assertIsNone(hook(self.sid, "third", "Status?"))
        self.assertIsNone(hook(self.sid, "child", self.text, parent_session_id="parent"))
        self.manager.pause.assert_not_called()
        result = self.guard.check(self.sid, self.text, self.path, limit=100)
        self.assertEqual(result["action"], "block")
        self.assertIn("113/100", result["message"])
        self.manager.pause.assert_called_once()
        self.assertNotIn(self.sid, str(list((self.path.parent / "goal-usage").iterdir())))

    def test_fresh_round_and_replaced_goal_each_get_fresh_baseline(self):
        hook = self.budget()
        for created, number in ((123.5, 2), (456, 0)):
            self.manager.state.created_at = created
            self.manager.state.round = number
            self.db.execute("UPDATE sessions SET api_call_count=api_call_count+200")
            self.db.execute("UPDATE state_meta SET value=?",
                            (json.dumps(dict(created_at=created, round=number, status="active")),))
            self.db.commit()
            self.assertIsNone(hook(self.sid, "next", self.text))
        self.manager.pause.assert_not_called()

    def test_authenticated_gate_failure_cannot_skip_budget(self):
        hook = self.budget()
        self.text = "[Continuing toward your standing goal — a quality gate failed]\nCheck fixtures"
        self.db.execute("UPDATE sessions SET api_call_count=600")
        self.db.execute("UPDATE session_admissions SET payload_json=?", (self.payload(),))
        self.db.commit()
        result = hook(self.sid, "gate", self.text)
        self.assertIn("100/100", result["message"])
        self.manager.pause.assert_called_once()

    def test_monitor_only_creates_no_checkpoint(self):
        hook = self.budget(limit=0)
        self.assertIsNone(hook(self.sid, "next", self.text))
        self.assertFalse((self.path.parent / "goal-usage").exists())

    def test_missing_counter_does_not_block_a_manual_turn(self):
        hook = self.budget()
        self.db.execute("UPDATE sessions SET api_call_count=10")
        self.db.commit()
        self.assertIsNone(hook(self.sid, "user", "hello"))
        self.assertEqual(hook(self.sid, "wake", self.text)["action"], "block")
        self.manager.pause.assert_not_called()

    def test_redirect_once_then_pause_without_retry(self):
        self.repeat(1)
        self.assertIsNone(self.check())
        self.repeat(1)
        self.assertEqual(self.check(), {"context": self.guard.REDIRECT})
        self.manager.pause.assert_not_called()
        self.repeat(1)
        self.row("user", self.text, "internal_notification")  # already persisted
        self.assertEqual(self.check()["action"], "block")
        self.manager.pause.assert_called_once_with(self.guard.PAUSE)
        self.manager.state.status = "paused"
        self.manager.state.paused_reason = self.guard.PAUSE
        self.assertEqual(self.check()["action"], "block")
        self.manager.pause.assert_called_once()

    def test_wait_for_live_work_only_in_this_session(self):
        self.repeat()
        self.api.count_active_delegations.return_value = 2
        self.assertEqual(self.check()["action"], "block")
        self.manager.wait_for_seconds.assert_called_once_with(180, self.guard.WAIT, on_delegations=2)
        self.api.count_active_delegations.return_value = 0
        self.api.gather_background_processes.return_value = [{"status": "running"}]
        self.assertEqual(self.check()["action"], "block")
        self.api.gather_background_processes.assert_called_once_with(owner_task_id=self.sid)
        self.manager.pause.assert_not_called()

    def test_progress_or_real_input_resets_run(self):
        for role, text, kind, calls in [
            ("tool", "test failed", None, None),
            ("user", self.text, None, None),
            ("user", "worker finished", "internal_notification", None),
            ("assistant", "Waiting for the same decision.", None, '[{"id":"call"}]'),
            ("assistant", "Deployment confirmed.", None, None),
        ]:
            with self.subTest(role=role, kind=kind):
                self.repeat()
                self.row(role, text, kind, calls)
                self.repeat(1)
                self.assertIsNone(self.check())

    def test_unrelated_wait_is_preserved_and_queued_wake_does_not_extend_our_wait(self):
        self.repeat()
        self.manager.state.waiting_until = 12345
        self.assertIsNone(self.check())
        self.manager.is_waiting.assert_not_called()
        self.manager.state.waiting_reason = self.guard.WAIT
        self.manager.is_waiting.return_value = True
        self.assertEqual(self.check()["action"], "block")
        self.manager.wait_for_seconds.assert_not_called()
        self.manager.pause.assert_not_called()

    def test_new_counts_in_similar_replies_are_progress(self):
        for n in (10, 20, 30):
            self.row("user", self.text, "internal_notification")
            self.row("assistant", f"The test suite has completed {n} cases so far and the rest are still pending.")
        self.assertIsNone(self.check())

    def test_queued_wake_after_any_pause_or_completion(self):
        for status in ("paused", "done"):
            self.manager.state.status = status
            self.manager.state.paused_reason = "blocked after checks"
            self.manager.is_active.return_value = False
            self.assertEqual(self.check()["action"], "block")
        self.db.execute("UPDATE session_admissions SET principal_id='user'")
        self.assertIsNone(self.check())

    def test_resumed_or_replaced_goal(self):
        self.repeat()
        self.manager.state.turns_used = 0
        self.assertIsNone(self.check())
        self.manager.state.turns_used = 4
        self.manager.next_continuation_prompt.return_value = "different goal"
        self.assertIsNone(self.check())
        self.manager.pause.assert_not_called()

    def test_typed_marker_or_other_automation_is_not_a_goal_turn(self):
        self.repeat()
        self.assertIsNone(plugin.before_turn(self.sid, "turn", self.text, parent_session_id="parent"))
        self.db.execute("UPDATE session_admissions SET principal_id='user'")
        self.assertIsNone(self.check())
        self.meta["identity"] = json.dumps(["heartbeat", self.meta["route"], "request"])
        self.db.execute("UPDATE session_admissions SET principal_id=?,payload_json=?",
                        ("automation:" + self.meta["route"], self.payload()))
        self.assertIsNone(self.check())
        self.api.GoalManager.assert_not_called()
