from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class EventScheduler:
    timeline: list[dict[str, Any]]

    def __post_init__(self) -> None:
        self.pending = list(self.timeline)

    def due(self, *, anchor: str, step: int, elapsed_ms: int, gui_action_count: int | None = None) -> list[dict[str, Any]]:
        ready = []
        keep = []
        for event in self.pending:
            schedule = event.get("schedule", {})
            matches_anchor = schedule.get("anchor", "action_boundary") == anchor
            boundary_count = (gui_action_count if schedule.get("unit") == "gui_action" else step)
            if boundary_count is None:
                raise ValueError("GUI action schedule requires an actual completed-action count")
            matches_step = int(schedule.get("step", boundary_count)) <= boundary_count
            matches_time = int(schedule.get("offset_ms", 0)) <= elapsed_ms
            (ready if matches_anchor and matches_step and matches_time else keep).append(event)
        self.pending = keep
        return ready

