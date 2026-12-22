"""Model-independent session contracts for paradigm comparisons."""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Protocol


class DecisionKind(str, Enum):
    """Normalized interaction decisions emitted by every controller."""

    WAIT = "wait"
    RESPOND = "respond"
    DELEGATE = "delegate"
    CANCEL = "cancel"
    ERROR = "error"


@dataclass(frozen=True)
class Frame:
    """One timestamped visual observation.

    ``image`` remains provider-native. JoyAI accepts a path/bytes/PIL image;
    MOSS expects a PIL-compatible image. The benchmark records only metadata,
    never image bytes, in the normalized trace.
    """

    timestamp: float
    image: Any
    source: str = "screen"
    frame_id: str | None = None


@dataclass(frozen=True)
class InteractionEvent:
    """A user or environment event delivered to a controller."""

    timestamp: float
    kind: str
    text: str
    source: str = "user"
    event_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ControllerDecision:
    """Provider output normalized for the fixed GUI backend."""

    kind: DecisionKind
    timestamp: float
    text: str = ""
    delegate_task: str = ""
    raw_output: Any = None
    metadata: dict[str, Any] = field(default_factory=dict)


class InteractionController(Protocol):
    """Smallest common protocol shared by all four paradigms."""

    paradigm: str

    def start(self, task: str, *, session_id: str | None = None) -> None: ...

    def push_event(self, event: InteractionEvent) -> None: ...

    def push_frame(self, frame: Frame) -> None: ...

    def poll(self) -> list[ControllerDecision]: ...

    def close(self) -> None: ...


@dataclass
class SessionTrace:
    """Append-only normalized trace shared by controllers and evaluators."""

    paradigm: str
    backend_model: str = "Qwen3.5-9B"
    session_id: str | None = None
    started_at: float = field(default_factory=time.time)
    records: list[dict[str, Any]] = field(default_factory=list)

    def record_event(self, event: InteractionEvent) -> None:
        self.records.append({"type": "event", **asdict(event)})

    def record_frame(self, frame: Frame) -> None:
        self.records.append(
            {
                "type": "frame",
                "timestamp": frame.timestamp,
                "source": frame.source,
                "frame_id": frame.frame_id,
            }
        )

    def record_decision(self, decision: ControllerDecision) -> None:
        row = asdict(decision)
        row["kind"] = decision.kind.value
        self.records.append({"type": "decision", **row})

    def record_backend_action(
        self, action: dict[str, Any], *, timestamp: float | None = None
    ) -> None:
        self.records.append(
            {
                "type": "backend_action",
                "timestamp": timestamp if timestamp is not None else time.time(),
                "action": action,
            }
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
