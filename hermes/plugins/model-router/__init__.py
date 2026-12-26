"""Keep Hermes model selection intact while recording outcomes and enforcing configured guards.

Task-based rewriting is an opt-in compatibility mode. Specialist advice is independent.
"""

from __future__ import annotations

import logging

from . import caveman
from . import chat_model
from . import model_catalog
from .router import Router
from .router_config import load_settings
from .specialist_hook import SpecialistHook

logger = logging.getLogger("hermes.plugin.model_router")


def register(ctx) -> None:
    settings = load_settings(getattr(ctx, "get_config", None))
    catalog = model_catalog.from_settings(settings) if settings.complexity_routing else None
    router = Router(settings, gpt_catalog=catalog)
    if settings.complexity_routing:
        ctx.register_middleware("llm_request", router.on_llm_request)
    else:
        logger.info("model_router: picker controls model and effort, usage monitoring enabled")
    ctx.register_middleware("llm_execution", router.on_llm_execution)
    if settings.complexity_routing and settings.failure_escalation:
        ctx.register_hook("post_tool_call", router.attempts.observe)
        logger.info("model_router: verification-based escalation enabled")
    profile = str(getattr(ctx, "profile_name", "") or "default")
    if profile == "default" and caveman.regular():
        ctx.register_hook("transform_tool_result", caveman.tool_result)
        ctx.register_hook("pre_llm_call", caveman.concise)
    specialists = SpecialistHook(settings, profile_name=profile)
    if specialists.active:
        ctx.register_hook("pre_llm_call", specialists.on_pre_llm_call)
    chat_model.register_delegation(ctx)
    register_command = getattr(ctx, "register_command", None)
    if callable(register_command):
        register_command("route-specialists", specialists.dry_run,
                         description="Dry-run the specialist router for a task (nothing dispatched)",
                         args_hint="<task>")
    logger.info(
        "model_router registered (complexity=%s local=%s specialists=%s mode=%s) "
        "local_models=routine:%s,fallback:%s,agent:%s classifier=%s coding_effort=%s gpt_catalog=%s",
        settings.complexity_routing,
        "configured" if (settings.ollama_base_url and settings.local_chain("routine")) else "unset",
        "on" if specialists.active else "off",
        specialists.settings.selection_mode,
        settings.local_model("routine") or "-",
        settings.local_model("fallback") or "-",
        settings.local_model("agent") or "-",
        (f"cliproxy:{settings.specialist_classifier_model}/{settings.specialist_classifier_effort}"
         if settings.specialist_classifier == "cliproxy" else settings.specialist_classifier)
        if specialists.classifier_ready or settings.specialist_classifier == "none"
        else f"{settings.specialist_classifier}-unavailable",
        f"auto/{settings.coding_effort_ceiling}" if settings.complexity_routing and settings.coding_effort_routing else "off",
        settings.gpt_catalog,
    )


__all__ = ["register", "Router", "load_settings"]
