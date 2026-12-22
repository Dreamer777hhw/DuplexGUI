"""Normalized browser action accounting."""

from __future__ import annotations

from typing import Any, Iterable


DEFAULT_NON_TASK_ACTIONS = frozenset(
    {"tab_focus", "switch_tab", "new_tab", "tab_close", "complete_task", "stop"}
)


def action_error(observation: dict[str, Any]) -> str | None:
    value: Any = observation.get("last_action_error")
    if hasattr(value, "tolist"):
        value = value.tolist()
    while isinstance(value, (list, tuple)) and len(value) == 1:
        value = value[0]
    if value is None:
        return None
    normalized = str(value).strip()
    return None if normalized.casefold() in {"", "none", "(none)"} else normalized


def counts_as_successful_task_action(
    action: dict[str, Any],
    *,
    observation_after: dict[str, Any] | None = None,
    execution_error: str | None = None,
    non_task_actions: Iterable[str] = DEFAULT_NON_TASK_ACTIONS,
) -> bool:
    kind = str(action.get("action", "")).casefold()
    if not kind or kind in set(non_task_actions):
        return False
    if execution_error:
        return False
    return observation_after is None or action_error(observation_after) is None
