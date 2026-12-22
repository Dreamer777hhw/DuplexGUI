from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class Observation:
    text: str
    url: str = ""
    screenshot: bytes | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AgentTurn:
    action: dict[str, Any]
    raw_output: str
    response: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class AgentAdapter(Protocol):
    adapter_id: str
    def start(self, task: dict[str, Any]) -> None: ...
    def act(self, observation: Observation, events: tuple[dict[str, Any], ...]) -> AgentTurn: ...
    def close(self) -> None: ...


class EnvironmentAdapter(Protocol):
    adapter_id: str
    def reset(self, task: dict[str, Any], seed: int) -> Observation: ...
    def step(self, action: dict[str, Any]) -> tuple[Observation, bool]: ...
    def snapshot(self) -> dict[str, Any]: ...
    def close(self) -> None: ...


class EventTransport(Protocol):
    transport_id: str
    def deliver(self, event: dict[str, Any]) -> dict[str, Any]: ...


@dataclass(frozen=True)
class RealtimeEmission:
    """Timestamped evidence emitted by an architecture-specific realtime adapter."""
    kind: str
    monotonic_ms: int
    intent_version: int
    payload: dict[str, Any] = field(default_factory=dict)


class RealtimeAgentAdapter(Protocol):
    """Architecture-neutral L5 boundary; implementations decide how to preempt."""
    adapter_id: str
    def start(self, task: dict[str, Any]) -> None: ...
    def push_observation(self, observation: Observation, timestamp_ms: int) -> None: ...
    def push_event(self, event: dict[str, Any], timestamp_ms: int) -> None: ...
    def poll(self) -> tuple[RealtimeEmission, ...]: ...
    def is_work_active(self) -> bool: ...
    def close(self) -> None: ...
