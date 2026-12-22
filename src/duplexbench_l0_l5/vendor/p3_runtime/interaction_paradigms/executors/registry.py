"""Registry for model-specific GUI executor adapters."""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from interaction_paradigms.common.gui import GuiExecutor


ExecutorFactory = Callable[..., GuiExecutor]
_FACTORIES: dict[str, ExecutorFactory] = {}
_ALIASES: dict[str, str] = {}


def register_gui_executor(
    name: str, factory: ExecutorFactory, *, aliases: tuple[str, ...] = ()
) -> None:
    canonical = name.strip().casefold()
    if not canonical:
        raise ValueError("GUI executor name must not be empty")
    if canonical in _FACTORIES:
        raise ValueError(f"GUI executor already registered: {canonical}")
    _FACTORIES[canonical] = factory
    for alias in aliases:
        normalized = alias.strip().casefold()
        if normalized in _ALIASES or normalized in _FACTORIES:
            raise ValueError(f"GUI executor alias already registered: {normalized}")
        _ALIASES[normalized] = canonical


def available_gui_executors() -> tuple[str, ...]:
    return tuple(sorted(_FACTORIES))


def create_gui_executor(name: str | None = None, **kwargs: Any) -> GuiExecutor:
    selected = (
        name or os.getenv("DUPLEXBENCH_GUI_EXECUTOR") or "auto"
    ).strip().casefold()
    if selected == "auto":
        model = str(getattr(kwargs.get("client"), "model", "")).casefold()
        if model.startswith("gpt"):
            raise ValueError("Custom GPT GUI adapters were removed; use an upstream agent runner.")
        selected = "qwen35"
    canonical = _ALIASES.get(selected, selected)
    try:
        factory = _FACTORIES[canonical]
    except KeyError as exc:
        choices = ", ".join(available_gui_executors()) or "(none)"
        raise ValueError(
            f"Unknown GUI executor {selected!r}; available executors: {choices}"
        ) from exc
    return factory(**kwargs)
