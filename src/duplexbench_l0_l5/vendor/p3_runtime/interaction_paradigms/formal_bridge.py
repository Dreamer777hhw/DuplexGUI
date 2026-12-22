"""Interaction-controller bridge for the aligned formal BrowserGym runners.

The bridge deliberately wraps a model-specific ``GuiExecutor`` instead of
reimplementing a browser loop.  A controller decides when the executor receives
the floor; when it delegates, the original ``GuiActionRequest`` is forwarded
unchanged.  This preserves the raw-Control BrowserGym observation, action-space,
system prompt, tool schemas, and native multi-turn conversation contract.
"""

from __future__ import annotations

import os
import time
from dataclasses import replace
from dataclasses import dataclass
from typing import Any, Callable

from interaction_paradigms.common.contracts import (
    ControllerDecision,
    DecisionKind,
    Frame,
    InteractionEvent,
    SessionTrace,
)
from interaction_paradigms.common.gui import GuiActionRequest, GuiActionResult, GuiExecutor
from interaction_paradigms.joyai_controller.controller import JoyAIController
from interaction_paradigms.native_realtime.moss_controller import MossRealtimeController
from interaction_paradigms.architecture_adapters import JoyAIArchitectureExecutor


FORMAL_PARADIGMS = ("direct", "joyai_controller", "native_realtime")
CONTROLLER_ACTIVATION_POLICIES = ("every_action", "event_boundary")


def controller_from_env(paradigm: str) -> Any | None:
    """Construct only the interaction controller; the GUI model stays separate."""

    if paradigm == "direct":
        return None
    if paradigm == "joyai_controller":
        return JoyAIController(
            base_url=os.getenv(
                "DUPLEXBENCH_JOYAI_BASE_URL", "http://127.0.0.1:8070/v1"
            ),
            model=os.getenv(
                "DUPLEXBENCH_JOYAI_MODEL", "JoyAI-VL-Interaction-Preview"
            ),
            timeout=float(os.getenv("DUPLEXBENCH_JOYAI_TIMEOUT", "5")),
        )
    if paradigm == "native_realtime":
        return MossRealtimeController(
            service_url=os.getenv(
                "DUPLEXBENCH_MOSS_WS_URL", "ws://127.0.0.1:8071/v1/realtime"
            )
        )
    raise ValueError(f"formal paradigm must be one of: {', '.join(FORMAL_PARADIGMS)}")


@dataclass(frozen=True)
class ControllerBudget:
    max_ticks_per_action: int = 60
    tick_seconds: float = 1.0

    @classmethod
    def from_env(cls) -> "ControllerBudget":
        budget = cls(
            max_ticks_per_action=int(
                os.getenv("DUPLEXBENCH_CONTROLLER_MAX_TICKS_PER_ACTION", "60")
            ),
            tick_seconds=float(os.getenv("DUPLEXBENCH_CONTROLLER_TICK_SECONDS", "1")),
        )
        if budget.max_ticks_per_action <= 0:
            raise ValueError("controller max ticks per action must be positive")
        if budget.tick_seconds < 0:
            raise ValueError("controller tick seconds must be non-negative")
        return budget


class FormalParadigmExecutor:
    """Gate an unchanged formal GUI executor request through JoyAI or MOSS."""

    adapter_id = "formal_interaction_controller_bridge_v1"

    def __init__(
        self,
        backend: GuiExecutor,
        *,
        paradigm: str,
        session_id: str,
        controller: Any | None = None,
        budget: ControllerBudget | None = None,
        activation_policy: str = "every_action",
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        if paradigm not in FORMAL_PARADIGMS:
            raise ValueError(f"unsupported formal paradigm: {paradigm}")
        if activation_policy not in CONTROLLER_ACTIVATION_POLICIES:
            raise ValueError(
                "controller activation policy must be one of: "
                + ", ".join(CONTROLLER_ACTIVATION_POLICIES)
            )
        self.backend = backend
        self.model = backend.model
        self.paradigm = paradigm
        self.session_id = session_id
        self.controller = controller if controller is not None else controller_from_env(paradigm)
        self.activation_policy = activation_policy
        self.budget = budget or ControllerBudget.from_env()
        self.clock = clock
        self.sleeper = sleeper
        self.trace = SessionTrace(
            paradigm=paradigm,
            backend_model=self.model,
            session_id=session_id,
        )
        self._started = False
        self._event_sequence = 0
        self._frame_sequence = 0
        self._closed = False

    def __getattr__(self, name: str) -> Any:
        # Request hashes and role traces remain those of the real GUI backend.
        return getattr(self.backend, name)

    def _start(self, request: GuiActionRequest) -> None:
        if self._started or self.controller is None:
            return
        self.controller.start(request.prompt, session_id=self.session_id)
        self._started = True

    def _push_events(self, request: GuiActionRequest) -> None:
        if self.controller is None:
            return
        structured = request.observation.metadata.get("controller_events", ())
        structured_texts: set[str] = set()
        for value in structured:
            if not isinstance(value, dict):
                raise TypeError("controller_events entries must be dictionaries")
            event = InteractionEvent(
                timestamp=float(value.get("timestamp", self.clock())),
                kind=str(value.get("kind", "environment_event")),
                text=str(value.get("text", "")),
                source=str(value.get("source", "environment")),
                event_id=(str(value["event_id"]) if value.get("event_id") else None),
                metadata=dict(value.get("metadata", {})),
            )
            self.controller.push_event(event)
            self.trace.record_event(event)
            if event.text.strip():
                structured_texts.add(event.text.strip())
        for message in request.user_messages:
            # Formal runners preserve the standard user message for the GUI
            # backend while also attaching typed metadata for the controller.
            # Those are two representations of one event, not two events.
            if message.strip() in structured_texts:
                continue
            event = InteractionEvent(
                timestamp=self.clock(),
                kind="runtime_user_message",
                text=message,
                source="user",
                event_id=f"user-message-{self._event_sequence}",
            )
            self._event_sequence += 1
            self.controller.push_event(event)
            self.trace.record_event(event)

    def _frame(self, request: GuiActionRequest) -> Frame:
        image = request.observation.metadata.get(
            "controller_frame", request.observation.screenshot
        )
        if image is None:
            raise ValueError(
                f"{self.paradigm} requires a visual controller frame; "
                "the formal GUI observation contained no screenshot"
            )
        frame = Frame(
            timestamp=self.clock(),
            image=image,
            source=str(
                request.observation.metadata.get("controller_frame_source", "formal_browsergym")
            ),
            frame_id=f"{self.session_id}:{self._frame_sequence}",
        )
        self._frame_sequence += 1
        return frame

    def execute(self, request: GuiActionRequest) -> GuiActionResult:
        if self._closed:
            raise RuntimeError("formal paradigm executor is closed")
        if self.controller is None:
            return self.backend.execute(request)
        if self.activation_policy == "event_boundary" and not (
            request.user_messages
            or request.observation.metadata.get("controller_events")
        ):
            result = self.backend.execute(request)
            self.trace.record_backend_action(result.action, timestamp=self.clock())
            return result
        self._start(request)
        self._push_events(request)
        responses: list[str] = []

        def continue_original_task() -> GuiActionResult:
            # WAIT/RESPOND mean that the update was handled by the realtime
            # layer.  The GUI worker continues, but must not receive that same
            # message as an execution-changing instruction.
            backend_request = replace(request, user_messages=())
            result = self.backend.execute(backend_request)
            if responses:
                result = replace(
                    result,
                    provider_payload={
                        **result.provider_payload,
                        "controller_responses": list(responses),
                    },
                )
            self.trace.record_backend_action(result.action, timestamp=self.clock())
            return result
        max_ticks = self.budget.max_ticks_per_action
        if self.activation_policy == "event_boundary":
            max_ticks = min(
                max_ticks,
                int(os.getenv("DUPLEXBENCH_EVENT_BOUNDARY_MAX_TICKS", "3")),
            )
            if max_ticks <= 0:
                raise ValueError(
                    "event-boundary controller max ticks must be positive"
                )
        for tick in range(max_ticks):
            frame = self._frame(request)
            self.trace.record_frame(frame)
            self.controller.push_frame(frame)
            decisions: list[ControllerDecision] = self.controller.poll()
            for decision in decisions:
                self.trace.record_decision(decision)
                if decision.kind == DecisionKind.DELEGATE:
                    result = self.backend.execute(request)
                    self.trace.record_backend_action(
                        result.action, timestamp=decision.timestamp
                    )
                    return result
                if decision.kind == DecisionKind.ERROR:
                    raise ValueError(
                        f"{self.paradigm} controller error: "
                        f"{decision.text or decision.raw_output!r}"
                    )
                if decision.kind == DecisionKind.CANCEL:
                    raise ValueError(f"{self.paradigm} controller cancelled the session")
                if decision.kind == DecisionKind.RESPOND and decision.text:
                    responses.append(decision.text)
            if tick + 1 < max_ticks and self.budget.tick_seconds:
                self.sleeper(self.budget.tick_seconds)
        if self.activation_policy == "event_boundary":
            # WAIT/silence means that the realtime controller chose not to
            # interrupt the GUI worker.  A bounded observation window ending
            # without CANCEL/ERROR therefore returns the floor to that same
            # worker; it is not an episode failure.
            return continue_original_task()
        detail = f"; responses={responses[-3:]!r}" if responses else ""
        raise ValueError(
            f"{self.paradigm} produced no delegation within "
            f"{self.budget.max_ticks_per_action} controller ticks{detail}"
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.controller is not None:
            reset_remote = getattr(self.controller, "reset_remote", None)
            if callable(reset_remote):
                reset_remote()
            self.controller.close()

    def trace_dict(self) -> dict[str, Any]:
        return self.trace.to_dict()

    def metadata(self) -> dict[str, Any]:
        controller_model = getattr(self.controller, "model", None)
        if controller_model is None and self.controller is not None:
            controller_model = getattr(self.controller, "model_path", None)
        return {
            "interaction_paradigm": self.paradigm,
            "interaction_controller": (
                None if self.controller is None else type(self.controller).__name__
            ),
            "interaction_controller_model": controller_model,
            "interaction_bridge": self.adapter_id,
            "controller_activation_policy": self.activation_policy,
            "gui_backend_model": self.model,
            "gui_request_passthrough": "unchanged_v1",
        }


def wrap_formal_executor(
    backend: GuiExecutor,
    *,
    paradigm: str,
    session_id: str,
    controller: Any | None = None,
    budget: ControllerBudget | None = None,
    activation_policy: str = "every_action",
) -> GuiExecutor:
    if paradigm == "direct":
        return backend
    if paradigm == "joyai_controller" and controller is None and budget is None:
        return JoyAIArchitectureExecutor(
            backend,
            session_id=session_id,
        )
    if paradigm == "native_realtime":
        raise ValueError(
            "MOSS-VL-Realtime is a standalone streaming model and cannot wrap "
            "a Qwen GUI executor; use MossNativeArchitectureAdapter"
        )
    return FormalParadigmExecutor(
        backend,
        paradigm=paradigm,
        session_id=session_id,
        controller=controller,
        budget=budget,
        activation_policy=activation_policy,
    )


def paradigm_metadata(executor: GuiExecutor, paradigm: str) -> dict[str, Any]:
    if isinstance(executor, JoyAIArchitectureExecutor):
        return executor.metadata()
    if isinstance(executor, FormalParadigmExecutor):
        return executor.metadata()
    return {
        "interaction_paradigm": paradigm,
        "interaction_controller": None,
        "interaction_controller_model": None,
        "interaction_bridge": None,
        "gui_backend_model": executor.model,
        "gui_request_passthrough": "direct",
    }


def write_paradigm_trace(executor: GuiExecutor, artifacts: Any) -> None:
    if isinstance(executor, (FormalParadigmExecutor, JoyAIArchitectureExecutor)):
        artifacts.write_json("session_trace.json", executor.trace_dict())


def close_paradigm_executor(executor: GuiExecutor) -> None:
    if isinstance(executor, (FormalParadigmExecutor, JoyAIArchitectureExecutor)):
        executor.close()
