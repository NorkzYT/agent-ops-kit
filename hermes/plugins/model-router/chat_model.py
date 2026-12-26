"""What runs under a chat follows the model picked for that chat.

Hermes keeps the live model of a turn in one context value. When it differs from
the configured default, specialists, the specialist classifier and subagents use
it too. On the default model, or when the value cannot be read, nothing changes:
specialists keep their own model and subagents the ``delegation`` route.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, Mapping

logger = logging.getLogger("hermes.plugin.model_router")

BACKEND = "chat-model"
_SAFE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}")


def _live() -> Dict[str, Any]:
    from agent.auxiliary_client import _normalize_main_runtime
    return _normalize_main_runtime(None)


def _config() -> Mapping[str, Any]:
    from hermes_cli.config import load_config
    return load_config() or {}


def _url(value: Any) -> str:
    return str(value or "").strip().rstrip("/").lower()


def current() -> Dict[str, Any]:
    """The picked model as ``model``, ``provider`` (empty: the default one), ``base_url`` and
    ``api_key``; empty when the chat runs on the configured default or it is unknown."""
    try:
        live, config = _live(), _config()
        main = config.get("model") or {}
        if not isinstance(main, Mapping):
            main = {"default": main}
        model, url = str(live.get("model") or ""), _url(live.get("base_url"))
        if not model or not url or not _SAFE.fullmatch(model):
            return {}
        same_place = url == _url(main.get("base_url"))
        if same_place and model == str(main.get("default") or ""):
            return {}
        names = [name for name, row in (config.get("providers") or {}).items()
                 if isinstance(row, Mapping) and _url(row.get("base_url")) == url]
        if not same_place and not names:
            requested = str(live.get("requested_provider") or live.get("provider") or "")
            if not _SAFE.fullmatch(requested) or requested == "custom":
                logger.warning("model_router: the chat model has no named provider; specialists keep their own model")
                return {}
            provider = requested
        else:
            provider = "" if same_place else f"custom:{names[0]}"
        return {"model": model, "provider": provider, "base_url": url, "api_key": live.get("api_key")}
    except Exception as exc:  # advice and routing extras must never break a turn
        logger.warning("model_router: chat model unknown (%s)", type(exc).__name__)
        return {}


def register_delegation(ctx: Any) -> bool:
    """Offer ``delegation.backend: chat-model``. Subagents inherit a picked model, else ``delegation.*``."""
    try:
        from agent.delegation_provider import DelegationProvider
    except ImportError:
        return False
    if not callable(getattr(ctx, "register_delegation_provider", None)):
        return False

    class ChatModel(DelegationProvider):
        name = BACKEND
        display_name = "Chat model"
        summary = "Subagents use the model picked for the chat, else delegation.model / delegation.provider."

        def route_task(self, task: Mapping[str, Any], config: Mapping[str, Any]) -> Dict[str, Any]:
            if current():
                return {}
            return {k: v for k, v in config.items() if k != "service_tier"}

    ctx.register_delegation_provider(ChatModel())
    return True
