"""External-clock controller for the current time-based Qwen3.5 baseline."""

from __future__ import annotations

from collections import deque

from ..common.contracts import (
    ControllerDecision,
    DecisionKind,
    Frame,
    InteractionEvent,
)


class TimeBasedController:
    paradigm = "time_based"

    def __init__(self, tick_seconds: float = 1.0) -> None:
        if tick_seconds <= 0:
            raise ValueError("tick_seconds must be positive")
        self.tick_seconds = tick_seconds
        self.task = ""
        self._dirty = False
        self._last_decision_at: float | None = None
        self._decisions: deque[ControllerDecision] = deque()

    def start(self, task: str, *, session_id: str | None = None) -> None:
        self.task = task
        self._dirty = True

    def push_event(self, event: InteractionEvent) -> None:
        if event.text.strip():
            self.task = event.text.strip()
        self._dirty = True
        self.advance(event.timestamp, trigger=f"event:{event.kind}")

    def push_frame(self, frame: Frame) -> None:
        self.advance(frame.timestamp, trigger="external_clock")

    def advance(self, timestamp: float, *, trigger: str = "external_clock") -> None:
        due = (
            self._last_decision_at is None
            or timestamp - self._last_decision_at >= self.tick_seconds
        )
        if self._dirty and due:
            self._decisions.append(
                ControllerDecision(
                    kind=DecisionKind.DELEGATE,
                    timestamp=timestamp,
                    delegate_task=self.task,
                    metadata={"trigger": trigger, "tick_seconds": self.tick_seconds},
                )
            )
            self._last_decision_at = timestamp
            self._dirty = False

    def mark_environment_changed(self) -> None:
        self._dirty = True

    def poll(self) -> list[ControllerDecision]:
        rows = list(self._decisions)
        self._decisions.clear()
        return rows

    def close(self) -> None:
        self._decisions.clear()
