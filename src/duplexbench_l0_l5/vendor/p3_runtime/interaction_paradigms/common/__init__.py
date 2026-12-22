"""Shared contracts for all interaction paradigms."""

from .contracts import (
    ControllerDecision,
    DecisionKind,
    Frame,
    InteractionController,
    InteractionEvent,
    SessionTrace,
)
from .gui import GuiActionRequest, GuiActionResult, GuiExecutor, GuiObservation

__all__ = [
    "ControllerDecision",
    "DecisionKind",
    "Frame",
    "InteractionController",
    "InteractionEvent",
    "SessionTrace",
    "GuiActionRequest",
    "GuiActionResult",
    "GuiExecutor",
    "GuiObservation",
]
