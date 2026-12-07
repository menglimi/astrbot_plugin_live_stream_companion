# -*- coding: utf-8 -*-
"""Centralized compatibility layer for AstrBot 4.16–4.29 and AstrBot 4.30+.

AstrBot 4.30 reorganized internal agent runtime modules, config keys, and
conversation persistence hooks:

1. ``astrbot.core.astr_main_agent`` moved to
   ``astrbot.core.astr_agent_runtime.main_agent``. On in-place upgrades from
   4.29.x to 4.30.x a stale ``astr_main_agent.py`` may remain on disk and fail
   with ``ImportError: cannot import name 'build_begin_dialogs_boundary'``.
   Resolving the 4.30+ module first avoids touching stale files while keeping
   clean fallback to 4.16–4.29.
2. Execution settings migrated across ``cfg["agent"]["config"]["misc"]``
   (4.30+), ``cfg["agent_runner"]["config"]["misc"]`` (4.29), and legacy
   ``cfg["provider_settings"]``.
3. ``build_main_agent`` in 4.30+ attaches a ``ConversationEventWriter`` and
   event sinks to ``ToolLoopAgentRunner`` whenever ``req.conversation`` is set.
   Live danmaku replies intentionally run with an empty ``req.contexts`` so
   private chat history does not bleed into the stream; detaching that writer
   before running ``step_until_done`` preserves 4.29 stateless semantics and
   prevents ``legacy_replace`` from overwriting the bound session's history.
"""

from __future__ import annotations

from collections.abc import Mapping
import importlib
import inspect
from typing import Any

_MAIN_AGENT_CANDIDATES: tuple[tuple[str, str], ...] = (
    ("astrbot.core.astr_agent_runtime.main_agent", "4.30+"),
    ("astrbot.core.astr_main_agent", "legacy"),
)

_MESSAGE_EVENT_RESULT_CANDIDATES: tuple[tuple[str, str], ...] = (
    ("astrbot.api.event", "MessageEventResult"),
    ("astrbot.core.message.message_event_result", "MessageEventResult"),
)

_ASSISTANT_SEGMENT_CANDIDATES: tuple[tuple[str, str], ...] = (
    ("astrbot.core.agent.message", "AssistantMessageSegment"),
)


def _import_attr(
    candidates: tuple[tuple[str, str], ...],
    *,
    required: bool = True,
) -> Any:
    """Import the first available ``(module_name, attr_name)`` symbol."""
    last_error: Exception | None = None
    for module_name, attr_name in candidates:
        try:
            module = importlib.import_module(module_name)
            return getattr(module, attr_name)
        except (ImportError, AttributeError) as exc:
            last_error = exc
    if required:
        tried = ", ".join(f"{mod}.{attr}" for mod, attr in candidates)
        raise ImportError(
            f"Unable to import AstrBot symbol (tried: {tried})"
        ) from last_error
    return None


def resolve_main_agent_api(
    candidates: tuple[tuple[str, str], ...] = _MAIN_AGENT_CANDIDATES,
) -> tuple[Any | None, Any | None, str | None]:
    """Resolve ``(MainAgentBuildConfig, build_main_agent, backend_label)``.

    Prefers AstrBot 4.30+ ``astrbot.core.astr_agent_runtime.main_agent`` and
    falls back to AstrBot 4.16–4.29 ``astrbot.core.astr_main_agent``.
    Returns ``(None, None, None)`` instead of raising at plugin import time if
    neither path is importable.
    """
    for module_name, backend_label in candidates:
        try:
            module = importlib.import_module(module_name)
            config_cls = getattr(module, "MainAgentBuildConfig")
            builder_fn = getattr(module, "build_main_agent")
        except (ImportError, AttributeError):
            continue
        if config_cls is not None and callable(builder_fn):
            return config_cls, builder_fn, backend_label
    return None, None, None


def resolve_message_event_result_cls() -> Any:
    """Resolve ``MessageEventResult`` across AstrBot API/core layouts."""
    return _import_attr(_MESSAGE_EVENT_RESULT_CANDIDATES, required=True)


def _nested_get(mapping: Any, *keys: str) -> Any:
    current = mapping
    for key in keys:
        if not isinstance(current, Mapping):
            return None
        current = current.get(key)
    return current


def _coerce_positive_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, float):
        parsed = int(value)
        return parsed if parsed > 0 else None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            parsed = int(float(text))
        except ValueError:
            return None
        return parsed if parsed > 0 else None
    return None


def resolve_tool_call_timeout(cfg: Any, default: int = 120) -> int:
    """Read ``tool_call_timeout`` across AstrBot 4.30+, 4.29, and legacy layouts."""
    search_paths = (
        ("agent", "config", "misc", "tool_call_timeout"),
        ("agent_runner", "config", "misc", "tool_call_timeout"),
        ("provider_settings", "tool_call_timeout"),
    )
    for path in search_paths:
        parsed = _coerce_positive_int(_nested_get(cfg, *path))
        if parsed is not None:
            return parsed
    return default


def build_main_agent_config(
    cfg: Any,
    *,
    config_cls: Any = None,
    default_tool_call_timeout: int = 120,
    **overrides: Any,
) -> Any:
    """Construct ``MainAgentBuildConfig`` safely across AstrBot versions."""
    target_cls = config_cls if config_cls is not None else MainAgentBuildConfig
    if target_cls is None:
        raise RuntimeError(
            "MainAgentBuildConfig is unavailable in the current AstrBot runtime."
        )

    kwargs = dict(overrides)
    if "tool_call_timeout" not in kwargs:
        kwargs["tool_call_timeout"] = resolve_tool_call_timeout(
            cfg, default=default_tool_call_timeout
        )

    try:
        sig = inspect.signature(target_cls)
    except (TypeError, ValueError):
        return target_cls(**kwargs)

    accepts_var_kw = any(
        param.kind == inspect.Parameter.VAR_KEYWORD
        for param in sig.parameters.values()
    )
    if not accepts_var_kw:
        kwargs = {
            key: value for key, value in kwargs.items() if key in sig.parameters
        }
    return target_cls(**kwargs)


def _clear_attr_if_set(obj: Any, attr: str) -> bool:
    if obj is None or not hasattr(obj, attr):
        return False
    if getattr(obj, attr, None) is None:
        return False
    try:
        setattr(obj, attr, None)
        return True
    except (AttributeError, TypeError):
        return False


def detach_stateless_conversation_writer(build_result: Any) -> bool:
    """Detach AstrBot 4.30+ conversation persistence hooks for stateless runs.

    Live-stream auto-replies intentionally pass an empty ``req.contexts`` alongside
    the bound session's ``req.conversation`` (required so persona/tools apply).
    In AstrBot 4.30+, ``build_main_agent`` attaches a ``ConversationEventWriter``
    whose first runner event flushes ``context.updated (legacy_replace)`` back to
    storage, which would overwrite the bound chat's real history. Detaching the
    writer and runner sinks restores 4.29 stateless behavior while keeping
    ``MainAgentHooks`` (such as ``OnLLMResponseEvent`` for Soullink/L2D) intact.
    """
    if build_result is None:
        return False

    detached = False

    writer = getattr(build_result, "conversation_events", None)
    if writer is not None:
        if hasattr(writer, "closed"):
            try:
                writer.closed = True
                detached = True
            except (AttributeError, TypeError):
                pass
        if _clear_attr_if_set(build_result, "conversation_events"):
            detached = True

    runner = getattr(build_result, "agent_runner", None)
    if runner is not None:
        if _clear_attr_if_set(runner, "_conversation_event_sink"):
            detached = True

        rcm_cfg = getattr(runner, "request_context_manager_config", None)
        if _clear_attr_if_set(rcm_cfg, "request_event_emitter"):
            detached = True

        rcm = getattr(runner, "request_context_manager", None)
        if rcm is not None:
            if _clear_attr_if_set(getattr(rcm, "config", None), "request_event_emitter"):
                detached = True
            if _clear_attr_if_set(
                getattr(rcm, "compressor", None), "request_event_emitter"
            ):
                detached = True

        hooks = getattr(runner, "agent_hooks", None)
        if _clear_attr_if_set(hooks, "_context_observer"):
            detached = True

    return detached


AssistantMessageSegment = _import_attr(_ASSISTANT_SEGMENT_CANDIDATES, required=False)
MainAgentBuildConfig, build_main_agent, MAIN_AGENT_BACKEND = resolve_main_agent_api()

__all__ = [
    "AssistantMessageSegment",
    "MAIN_AGENT_BACKEND",
    "MainAgentBuildConfig",
    "build_main_agent",
    "build_main_agent_config",
    "detach_stateless_conversation_writer",
    "resolve_main_agent_api",
    "resolve_message_event_result_cls",
    "resolve_tool_call_timeout",
]
