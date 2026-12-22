"""Interaction-paradigm adapters used by DuplexBench."""

from .common.contracts import (
    ControllerDecision,
    DecisionKind,
    Frame,
    InteractionEvent,
    SessionTrace,
)
from .common.gui import GuiActionRequest, GuiActionResult, GuiExecutor, GuiObservation

__all__ = [
    "ControllerDecision",
    "DecisionKind",
    "Frame",
    "InteractionEvent",
    "SessionTrace",
    "GuiActionRequest",
    "GuiActionResult",
    "GuiExecutor",
    "GuiObservation",
]
from .architecture_adapters import (
    DirectArchitectureExecutor,
    JoyAIArchitectureExecutor,
    JoyAINativeInteractionAdapter,
    MossNativeArchitectureAdapter,
    TimeSlicePolicy,
    TurnBasedAgentExecutor,
    create_architecture_adapter,
)

__all__ = [
    "DirectArchitectureExecutor",
    "TurnBasedAgentExecutor",
    "JoyAIArchitectureExecutor",
    "JoyAINativeInteractionAdapter",
    "MossNativeArchitectureAdapter",
    "TimeSlicePolicy",
    "create_architecture_adapter",
]
