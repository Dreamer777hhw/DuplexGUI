from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class TraceEvent:
    kind: str
    monotonic_ms: int
    payload: dict[str, Any] = field(default_factory=dict)


class TraceRecorder:
    def __init__(self) -> None:
        self.started_ns = time.monotonic_ns()
        self.events: list[TraceEvent] = []

    def record(self, kind: str, **payload: Any) -> TraceEvent:
        item = TraceEvent(kind, (time.monotonic_ns() - self.started_ns) // 1_000_000, payload)
        self.events.append(item)
        return item

    def as_dicts(self) -> list[dict[str, Any]]:
        return [asdict(item) for item in self.events]

