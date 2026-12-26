"""Run inside a fresh agent process with synthetic input, without using chat or memory."""
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time
import tempfile


def verify_route(module, invoke_hook, profiles):
    # Only this isolated smoke process gets retries. Do not repeat real turns,
    # model learning, or writes to the installed profile on a transient failure.
    original = module.classify
    attempts = []
    def observe(*args, **kwargs):
        try:
            selected = original(*args, **kwargs)
        except Exception as exc:
            # Never include prompts, responses or exception text.
            attempts.append(type(exc).__name__)
            raise
        attempts.append("ok")
        return selected

    module.classify = observe
    try:
        for i in range(3):
            attempts.clear()
            results = invoke_hook("pre_llm_call", session_id="local-smoke", turn_id=f"smoke-{i}",
                                  task_id="smoke", platform="acp", parent_session_id="",
                                  user_message="Implement a parser with regression tests for empty input.")
            if "software-engineering" in profiles and not any("software-engineering" in str(x) for x in results):
                raise SystemExit("Missing engineering route")
            if attempts == ["ok"]:
                return
            if len(attempts) != 1:
                raise SystemExit("Expected one local classifier call per synthetic turn")
            print(f"Local classifier check {i + 1}/3 failed ({attempts[0]})", flush=True)
            if i < 2:
                time.sleep(2 ** (i + 1))
        raise SystemExit("Local classifier verification failed after three attempts")
    finally:
        module.classify = original


def main():
    home = Path("/state/.hermes")
    # This process never starts a chat, loads memory or invokes an agent.
    # Exercise the same plugin loader as the gateway in a throwaway home.
    with tempfile.TemporaryDirectory() as temp:
        isolated = Path(temp)
        os.environ.update(HOME=temp, HERMES_HOME=temp)
        plugins = isolated / "plugins"
        plugins.mkdir()
        shutil.copytree(home / "plugins/local-specialist", plugins / "local-specialist")
        (isolated / "config.yaml").write_text("plugins:\n  enabled: [local-specialist]\n")
        from hermes_cli.plugins import discover_plugins, get_plugin_manager
        discover_plugins()
        manager = get_plugin_manager()
        if "local-specialist" not in manager._plugins:
            raise SystemExit("Private specialist registration failed")
        from tools.registry import registry
        entry = registry.get_entry("local_specialist")
        if not entry:
            raise SystemExit("Private specialist tool unavailable")
        profiles = entry.schema["parameters"]["properties"]["profile"]["enum"]
        if not profiles:
            raise SystemExit("No private profiles")
        name = "software-engineering" if "software-engineering" in profiles else profiles[0]
        from tools.skills_tool import skill_view
        skill = name + "-knowledge"
        base = Path("skills/knowledge") / skill
        shutil.copytree(home / "profiles" / name / base, isolated / base)
        def view(path):
            result = json.loads(skill_view(skill, file_path=path, preprocess=False))
            if not result.get("success"):
                raise SystemExit("Skill lookup failed")
            return result["content"]
        index = view("references/kit-books.md")
        page = re.search(r"books/[a-f0-9]+/1.md", index)
        if not page or not view(page.group()):
            raise SystemExit("Book lookup failed")
        del index
        print(f"Registered {len(profiles)} profiles. {name} index and source passage readable.", flush=True)
        from hermes_cli.lifecycle import invoke_hook
        # Only the router runs in this isolated process. Keep the test out of real diagnostics.
        module = sys.modules[entry.handler.__module__ + ".router"]
        module.HOME = isolated
        verify_route(module, invoke_hook, profiles)
        print("Private Ollama classification and engineering route passed")


if __name__ == "__main__":
    main()
