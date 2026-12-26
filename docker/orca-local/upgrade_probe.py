"""Run only inside the disposable, network-disabled candidate container."""
import json
import subprocess
import sys
from unittest.mock import patch

import acp
import honcho
import mcp
from hermes_cli.config import load_config
from hermes_cli.lifecycle import invoke_hook
from hermes_cli.plugins import discover_plugins, get_plugin_manager
from tools.registry import registry
from plugins.context_engine import load_context_engine
from plugins.memory import load_memory_provider


def require(ok, message):
    if not ok:
        raise SystemExit(message)


config = load_config()
require(config["model"]["base_url"] == "http://relay:11434/v1"
        and not config["fallback_providers"] and not config["auxiliary"]["allow_cloud_fallback"]
        and config["memory"]["provider"] == "honcho", "Private configuration failed")
discover_plugins()
manager = get_plugin_manager()
for plugin in ("local-specialist", "task-recovery", "honcho"):
    require(plugin in manager._plugins, f"Plugin registration failed for {plugin}")
require(load_context_engine(config["context"]["engine"]) is not None, "Private context engine unavailable")
require(load_memory_provider("honcho") is not None, "Honcho unavailable")
entry = registry.get_entry("local_specialist")
require(entry, "Specialist unavailable")
module = sys.modules[entry.handler.__module__ + ".router"]
with patch.object(module.http.client, "HTTPConnection") as connection:
    response = connection.return_value.getresponse.return_value
    response.status = 200
    result = json.dumps({"profiles": ["software-engineering"]})
    response.read.return_value = json.dumps({"choices": [{"message": {"content": result}}]}).encode()
    routes = invoke_hook("pre_llm_call", session_id="test", turn_id="test", task_id="test",
                         platform="acp", parent_session_id="",
                         user_message="Implement a parser with regression tests for empty input.")
    connection.assert_called_once_with("relay", 11434, timeout=18)
    request = connection.return_value.request.call_args.args
    require(request[:2] == ("POST", "/v1/chat/completions") and json.loads(request[2])["model"] == "test-local"
            and "software-engineering" in str(routes), "Synthetic local routing failed")
print("Private config, plugin registration and simulated specialist routing passed", flush=True)

init = dict(jsonrpc="2.0", method="initialize", id=1, params=dict(protocolVersion=1, clientCapabilities={}))
# ACP cancels pending work on EOF. Keep stdin open through the reply like Orca.
with subprocess.Popen([sys.executable, "-m", "acp_adapter"], stdin=subprocess.PIPE,
                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as process:
    print(json.dumps(init), file=process.stdin, flush=True)
    reply = process.stdout.readline()
    process.stdin.close()
    require(process.wait(timeout=15) == 0 and reply, "ACP exited without a clean handshake")
    row = json.loads(reply)
    require(row.get("id") == 1 and row.get("result", {}).get("protocolVersion") == 1,
            "ACP initialization failed")
print("ACP initialization passed")
