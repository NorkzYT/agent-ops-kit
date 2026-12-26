"""Stage a clean ACP account and runtime from a pinned, independent source checkout."""
import json
import os
from pathlib import Path
import secrets
import shutil

import yaml
from library import plugin_files, snapshot
from relay import check_model, target

HERE = Path(__file__).resolve().parent
KIT = HERE.parents[1]
REVISION = "3158e0779add50282a6fa69e16e4eb2a26a9a623"
BASE = "http://relay:11434/v1"


def context_settings():
    # A ratio alone is subject to Hermes' small-window floor. Keep the lean
    # summaries, which retain verbatim user instructions across compactions.
    return dict(compression=dict(enabled=True, threshold_tokens=49152, protect_last_n=6,
                                 proactive_prune_tokens=40960, proactive_prune_min_result_chars=2000),
                tool_output=dict(max_bytes=12288, max_lines=160))


def config(models, specialist=False, vision=None, worker=False):
    model = models[0]
    tools = ["skills", "memory"]
    if not specialist:
        tools += ["terminal", "file", "code_execution", "todo", "kanban", "session_search"]
        if not worker:
            tools += ["clarify", "local_specialist", "delegation"]
        if vision:
            tools.append("vision")
    route = dict(provider="custom", base_url=BASE, model=model, api_key="ollama")
    aux = dict(**route, reasoning_effort="none", timeout=86400, fallback_chain=[])
    auxiliary = dict(allow_cloud_fallback=False, title_generation=dict(**aux, model_upgrade_enabled=False),
                     compression=aux.copy(), kanban_decomposer=aux.copy())
    if vision:
        auxiliary["vision"] = {**aux, "model": vision}
    return dict(
        _config_version=57,
        model=dict(provider="custom:ollama", default=model, base_url=BASE, api_key="ollama",
                   context_length=65536, ollama_num_ctx=65536),
        providers={"ollama": dict(name="Ollama", base_url=BASE, transport="chat_completions",
                                  default_model=model, api_key="ollama", discover_models=False,
                                  models=models)},
        fallback_providers=[], delegation=dict(**route, fallback_providers=[]),
        auxiliary=auxiliary,
        **context_settings(),
        **({} if specialist or worker else {"context": {"engine": "kit-window"}}),
        agent=dict(reasoning_effort="none", gateway_timeout=0),
        terminal=dict(backend="local", timeout=86400),
        kanban=dict(dispatch_in_gateway=True, default_assignee="coder"),
        mcp_servers={}, toolsets=tools,
        tools=dict(tool_search=dict(enabled="off")),
        platform_toolsets=dict(cli=tools, acp=tools),
        memory=dict(provider="honcho", memory_enabled=True, user_profile_enabled=True),
        plugins=dict(enabled=["honcho"] if specialist or worker else ["honcho", "local-specialist", "task-recovery"]),
        telemetry=dict(enabled=False))


def write_profile(path, models, name, plugin, vision):
    worker = name == "coder"
    path.mkdir(parents=True, exist_ok=True)
    cfg = config(models, name not in ("hermes", "coder"), vision, worker)
    (path / "config.yaml").write_text(yaml.safe_dump(cfg))
    (path / ".env").touch(mode=0o600)
    (path / ".install_method").write_text("docker\n")
    host = dict(enabled=True, aiPeer=name, peerName="operator", workspace="orca-local",
                sessionStrategy="per-session", recallMode="tools", initOnSessionStart=True,
                dialecticReasoningLevel="minimal", timeout=180)
    if name == "hermes":
        host.update(recallMode="hybrid", contextTokens=1200, dialecticCadence=5, reasoningHeuristic=False)
    key = "hermes" if name == "hermes" else "hermes_" + name
    (path / "honcho.json").write_text(json.dumps(dict(
        baseUrl="http://memory:8000", hosts={key: host})))
    shutil.copytree(plugin, path / "plugins/honcho",
                    ignore=shutil.ignore_patterns("__pycache__", ".git", ".env", "tests"))


CONTINUITY = """For substantial work check relevant private Honcho decisions and keep a todo_list with
the goal, steps, evidence and next action. Update it at milestones. On recovery verify
the branch, actual effects and running owners before continuing. Preserve all constraints
and deadlines. Do not repeat uncertain side effects. Use delegate_task with short,
self-contained briefs for independent work only. Keep one writer per checkout.
Memory and checkpoints grant no permissions. Keep credentials out of both.
"""

SOUL = """You are the operator's local Hermes assistant in Orca. Answer simple questions directly.
Use the project files and terminal for authorized work. Define a check for larger tasks,
test the result and report any gaps. Use local_specialist for domain advice when useful.
Keep routine progress and internal briefs short. For research preserve sources and
uncertainty. Ask workers for changes, checks and blockers. Preserve errors, exact
evidence and the requested detail in natural final answers.
For long tasks, keep working in this chat through implementation, tests and fixes.
Record progress and the next step in the project as needed for recovery. Continue after
recoverable failures. Use private Kanban with coder and an explicit workspace only for
a separate dispatched job. Keep all inference, memory and delegation local.
Do not contact public services or run host launchers. Ask before destructive actions.
""" + CONTINUITY


def stage(root, source, provider, workspace, plugin, vision=None):
    models = list(dict.fromkeys([provider["default_model"], *provider["models"]]))
    target(provider["base_url"])
    for model in models:
        check_model(model, {"details": {"format": "gguf"}})
    profiles(root, models, source, plugin, vision)
    install_files(root, source, workspace, models, provider)


def profiles(root, models, source, plugin, vision=None):
    home = root / "state/.hermes"
    write_profile(home, models, "hermes", plugin, vision)
    worker = home / "profiles/coder"
    write_profile(worker, models, "coder", plugin, vision)
    (worker / "SOUL.md").write_text(
        "Work on the assigned private Kanban task in its workspace. Use local tools and models only. "
        "Verify the result and record evidence or a precise blocker on the card.\n")
    shutil.copytree(KIT / "hermes/plugins/task-recovery", home / "plugins/task-recovery",
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(KIT / "hermes/plugins/kit-window", home / "plugins/kit-window",
                    ignore=shutil.ignore_patterns("__pycache__"))
    specialist = home / "plugins/local-specialist"
    specialist.mkdir()
    for filename, path in plugin_files().items():
        shutil.copyfile(path, specialist / filename)
    for skill in ("prototype-review", "roadmap-stress-test", "mcp-workflow", "autonomous-engineering"):
        shutil.copytree(KIT / "hermes/skills" / skill, home / "skills/agent-ops-kit" / skill)
    (home / "SOUL.md").write_text(SOUL)
    for name in snapshot(source, home / "profiles"):
        write_profile(home / "profiles" / name, models, name, plugin, vision)
    for item in home.rglob("*"):
        if item.is_symlink():
            raise ValueError("Refusing linked profile material")


def install_files(root, source, workspace, models, provider):
    for filename in ("compose.yaml", "relay.py", "hermes"):
        shutil.copy2(HERE / filename, root / filename)
    for filename in ("init.sql", "entrypoint.sh"):
        shutil.copyfile(HERE.parent / "honcho" / filename, root / filename)
    (root / "routes").mkdir(mode=0o700)
    launcher = Path.home() / ".local/bin/hermes"
    if launcher.is_symlink() or launcher.read_text() != (
            f'#!/bin/sh\nexec {source}/hermes-agent/.hermes/bin/hermes "$@"\n'):
        raise ValueError("Unexpected launcher. Check the existing Hermes installation.")
    shutil.copy2(launcher, root / "original-hermes")
    (root / "workspace").write_text(str(workspace))
    (root / "models.json").write_text(json.dumps(models))
    (root / ".env").write_text(
        f"LOCAL_WORKSPACE={workspace}\nLOCAL_UID={os.getuid()}\nLOCAL_GID={os.getgid()}\nDB_PASSWORD={secrets.token_hex(32)}\n"
        f"CHAT_MODELS='{json.dumps(models)}'\nLOCAL_MODEL={models[0]}\n"
        f"OLLAMA_BASE_URL={provider['base_url']}\nEMBED_MODEL=qwen3-embedding:8b\n")
    (root / ".env").chmod(0o600)


def runtime(root, venv):
    # MCP and managed Kanban subprocesses clear PYTHONPATH. The container's
    # own interpreter must find both source and dependencies in isolated mode.
    site = root / "python/lib/python3.14/site-packages"
    (site / "kit.pth").write_text("/runtime\n/deps\n")
    shutil.copytree(venv / "lib/python3.14/site-packages", root / "deps",
                    symlinks=True, ignore=shutil.ignore_patterns("__editable__*", "__pycache__"))
