"""Connect a controller decision to the fixed Qwen3.5 GUI backend."""

from __future__ import annotations

from typing import Any

from .contracts import ControllerDecision, DecisionKind, SessionTrace
from .gui import GuiActionRequest, GuiExecutor, GuiObservation


def dispatch_to_gui_executor(
    decision: ControllerDecision,
    backend: GuiExecutor,
    *,
    current_task: str,
    operation: str,
    observation: str | GuiObservation,
    history: list[str],
    history_limit: int | None = 8,
    history_heading: str = "RECENT ACTIONS",
    wire_api: str = "chat",
    action_space: str = "browser",
    trace: SessionTrace | None = None,
) -> tuple[dict[str, Any], str] | None:
    """Run the fixed executor only when the paradigm has yielded the floor."""

    if decision.kind != DecisionKind.DELEGATE:
        return None
    task = decision.delegate_task.strip() or current_task
    normalized_observation = (
        observation
        if isinstance(observation, GuiObservation)
        else GuiObservation(text=observation)
    )
    visible_history = history if history_limit is None else history[-history_limit:]
    prompt = f"""TASK TYPE: {operation}

CURRENT TASK:
{task}

{history_heading}:
{chr(10).join(visible_history) if visible_history else '(none)'}"""
    execution = backend.execute(
        GuiActionRequest(
            prompt=prompt,
            operation=operation,
            observation=normalized_observation,
            action_space=action_space,
            wire_api=wire_api,
        )
    )
    result = execution.action, execution.raw_text
    if trace is not None:
        trace.record_backend_action(result[0], timestamp=decision.timestamp)
    return result


# Compatibility name for historical runners; new code should use executor terminology.
dispatch_to_gui_backend = dispatch_to_gui_executor
