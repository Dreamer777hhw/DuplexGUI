"""Traditional one-complete-turn-at-a-time controller."""

from __future__ import annotations

from collections import deque

from ..common.contracts import (
    ControllerDecision,
    DecisionKind,
    Frame,
    InteractionEvent,
)


class TurnBasedController:
    paradigm = "turn_based"

    def __init__(self) -> None:
        self.task = ""
        self._decisions: deque[ControllerDecision] = deque()

    def start(self, task: str, *, session_id: str | None = None) -> None:
        self.task = task

    def push_event(self, event: InteractionEvent) -> None:
        if event.text.strip():
            self.task = event.text.strip()
        self._decisions.append(
            ControllerDecision(
                kind=DecisionKind.DELEGATE,
                timestamp=event.timestamp,
                delegate_task=self.task,
                metadata={"trigger": "complete_user_turn", "event_id": event.event_id},
            )
        )

    def push_frame(self, frame: Frame) -> None:
        # Frames cannot independently trigger work in the turn-based baseline.
        return None

    def poll(self) -> list[ControllerDecision]:
        rows = list(self._decisions)
        self._decisions.clear()
        return rows

    def close(self) -> None:
        self._decisions.clear()
