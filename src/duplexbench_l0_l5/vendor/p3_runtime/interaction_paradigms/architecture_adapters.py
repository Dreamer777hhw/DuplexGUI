"""Architecture-owned runtimes for DuplexBench interaction paradigms.

Dimension runners publish immutable observations and events.  The adapter, not
P1/P2/P3, owns model scheduling.  JoyAI samples the latest frame on its own
wall-clock and may hand GUI work to a background executor.  MOSS owns one
native streaming session and deliberately has no GUI executor or delegation
path.
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from dataclasses import dataclass, replace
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


@dataclass(frozen=True)
class TimeSlicePolicy:
    interval_seconds: float = 1.0
    decision_timeout_seconds: float = 60.0

    @classmethod
    def joyai_from_env(cls) -> "TimeSlicePolicy":
        return cls(
            interval_seconds=float(os.getenv("DUPLEXBENCH_JOYAI_FRAME_INTERVAL", "1")),
            decision_timeout_seconds=float(os.getenv("DUPLEXBENCH_JOYAI_DELEGATE_TIMEOUT", "60")),
        ).validated()

    @classmethod
    def moss_from_env(cls) -> "TimeSlicePolicy":
        return cls(
            interval_seconds=float(os.getenv("DUPLEXBENCH_MOSS_FRAME_INTERVAL", "1")),
            decision_timeout_seconds=0,
        ).validated()

    def validated(self) -> "TimeSlicePolicy":
        if self.interval_seconds <= 0:
            raise ValueError("time-slice interval must be positive")
        if self.decision_timeout_seconds < 0:
            raise ValueError("decision timeout must be non-negative")
        return self


class _TimeSliceSession:
    """Serialize a provider controller on one architecture-owned worker."""

    def __init__(
        self,
        controller: Any,
        *,
        paradigm: str,
        task: str,
        session_id: str,
        policy: TimeSlicePolicy,
        frame_source: str,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.controller = controller
        self.paradigm = paradigm
        self.task = task
        self.session_id = session_id
        self.policy = policy.validated()
        self.frame_source = frame_source
        self.clock = clock
        self.trace = SessionTrace(
            paradigm=paradigm,
            backend_model=getattr(controller, "model", paradigm),
            session_id=session_id,
        )
        self._condition = threading.Condition()
        self._latest_image: Any | None = None
        self._latest_frame_id: str | None = None
        self._last_processed_frame_id: str | None = None
        self._events: deque[InteractionEvent] = deque()
        self._decisions: deque[ControllerDecision] = deque()
        self._error: BaseException | None = None
        self._started = False
        self._closed = False
        self._worker: threading.Thread | None = None
        self._frame_sequence = 0

    def start(self) -> None:
        with self._condition:
            if self._started:
                return
            if self._closed:
                raise RuntimeError("cannot restart a closed architecture session")
            self.controller.start(self.task, session_id=self.session_id)
            self._started = True
            self._worker = threading.Thread(
                target=self._run,
                name=f"duplexbench-{self.paradigm}-{self.session_id}",
                daemon=True,
            )
            self._worker.start()

    def publish_frame(self, image: Any, *, frame_id: str | None = None) -> None:
        if image is None:
            raise ValueError(f"{self.paradigm} requires a visual frame")
        self.start()
        with self._condition:
            self._raise_worker_error()
            self._latest_image = image
            self._latest_frame_id = frame_id
            self._condition.notify_all()

    def publish_frame_with_events(
        self,
        image: Any,
        events: tuple[InteractionEvent, ...],
        *,
        frame_id: str | None = None,
    ) -> None:
        """Atomically publish events with the visual state they describe."""
        if image is None:
            raise ValueError(f"{self.paradigm} requires a visual frame")
        self.start()
        with self._condition:
            self._raise_worker_error()
            for event in events:
                self._events.append(event)
                self.trace.record_event(event)
            self._latest_image = image
            self._latest_frame_id = frame_id
            self._condition.notify_all()

    def publish_event(self, event: InteractionEvent) -> None:
        self.start()
        with self._condition:
            self._raise_worker_error()
            self._events.append(event)
            self.trace.record_event(event)
            self._condition.notify_all()

    def decisions(self) -> list[ControllerDecision]:
        with self._condition:
            self._raise_worker_error()
            rows = list(self._decisions)
            self._decisions.clear()
            return rows

    def wait_until_frame_processed(self, frame_id: str, timeout: float) -> bool:
        """Wait until the architecture has consumed the exact published frame."""
        deadline = self.clock() + timeout
        with self._condition:
            while self._last_processed_frame_id != frame_id:
                self._raise_worker_error()
                remaining = deadline - self.clock()
                if remaining <= 0:
                    return False
                self._condition.wait(timeout=remaining)
            return True

    def wait_for(
        self,
        predicate: Callable[[ControllerDecision], bool],
        timeout: float,
    ) -> list[ControllerDecision]:
        deadline = self.clock() + timeout
        observed: list[ControllerDecision] = []
        with self._condition:
            while True:
                self._raise_worker_error()
                while self._decisions:
                    decision = self._decisions.popleft()
                    observed.append(decision)
                    if predicate(decision):
                        return observed
                remaining = deadline - self.clock()
                if remaining <= 0:
                    return observed
                self._condition.wait(timeout=remaining)

    def _raise_worker_error(self) -> None:
        if self._error is not None:
            raise RuntimeError(
                f"{self.paradigm} time-slice worker failed: {self._error}"
            ) from self._error

    def _run(self) -> None:
        next_tick = self.clock()
        try:
            while True:
                with self._condition:
                    while not self._closed and self._latest_image is None:
                        self._condition.wait()
                    if self._closed:
                        return
                    remaining = next_tick - self.clock()
                    if remaining > 0 and not self._events:
                        self._condition.wait(timeout=remaining)
                        if self._closed:
                            return
                        if self.clock() < next_tick and not self._events:
                            continue
                    image = self._latest_image
                    supplied_id = self._latest_frame_id
                    events = list(self._events)
                    self._events.clear()
                for event in events:
                    self.controller.push_event(event)
                timestamp = self.clock()
                frame = Frame(
                    timestamp=timestamp,
                    image=image,
                    source=self.frame_source,
                    frame_id=supplied_id or f"{self.session_id}:{self._frame_sequence}",
                )
                self._frame_sequence += 1
                self.trace.record_frame(frame)
                self.controller.push_frame(frame)
                rows = self.controller.poll()
                with self._condition:
                    for decision in rows:
                        self.trace.record_decision(decision)
                        self._decisions.append(decision)
                    self._last_processed_frame_id = frame.frame_id
                    self._condition.notify_all()
                next_tick = max(next_tick + self.policy.interval_seconds, self.clock())
        except BaseException as exc:
            with self._condition:
                self._error = exc
                self._condition.notify_all()

    def close(self, *, wait_for_remote_release: bool = True) -> None:
        with self._condition:
            if self._closed:
                return
            self._closed = True
            self._condition.notify_all()
        if self._worker is not None:
            self._worker.join(timeout=max(5.0, self.policy.interval_seconds * 2))
        reset_remote = getattr(self.controller, "reset_remote", None)
        if wait_for_remote_release and callable(reset_remote):
            reset_remote()
        else:
            self.controller.close()


class TurnBasedAgentExecutor:
    """Ordinary turn-based GUI agent; no realtime model is present."""

    paradigm = "turn_based_agent"

    def __init__(self, backend: GuiExecutor) -> None:
        self.backend = backend
        self.model = backend.model

    def __getattr__(self, name: str) -> Any:
        return getattr(self.backend, name)

    def execute(self, request: GuiActionRequest) -> GuiActionResult:
        return self.backend.execute(request)

    def close(self) -> None:
        return None


class JoyAIArchitectureExecutor:
    """Native JoyAI foreground with an optional Qwen GUI background agent.

    Frames are sampled by a wall-clock worker.  Before the initial delegation,
    the GUI backend receives no request.  Once JoyAI delegates the task, Qwen
    owns subsequent GUI turns; later user/environment events are forwarded to
    it only when JoyAI delegates that event.
    """

    paradigm = "joyai_controller"
    adapter_id = "joyai_native_timeslice_background_agent_v1"

    def __init__(
        self,
        backend: GuiExecutor,
        *,
        session_id: str,
        controller: JoyAIController | Any | None = None,
        policy: TimeSlicePolicy | None = None,
    ) -> None:
        self.backend = backend
        self.model = backend.model
        self.policy = policy or TimeSlicePolicy.joyai_from_env()
        self.session_id = session_id
        self.controller = controller or JoyAIController(
            base_url=os.getenv("DUPLEXBENCH_JOYAI_BASE_URL", "http://127.0.0.1:8070/v1"),
            model=os.getenv("DUPLEXBENCH_JOYAI_MODEL", "JoyAI-VL-Interaction-Preview"),
            timeout=float(os.getenv("DUPLEXBENCH_JOYAI_TIMEOUT", "5")),
        )
        self._session: _TimeSliceSession | None = None
        self._delegated = False
        self._event_sequence = 0
        self._pending_backend_messages: list[str] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self.backend, name)

    @property
    def trace(self) -> SessionTrace:
        if self._session is None:
            return SessionTrace(self.paradigm, self.model, self.session_id)
        return self._session.trace

    def _ensure_session(self, request: GuiActionRequest) -> _TimeSliceSession:
        if self._session is None:
            self._session = _TimeSliceSession(
                self.controller,
                paradigm=self.paradigm,
                task=request.prompt,
                session_id=self.session_id,
                policy=self.policy,
                frame_source="joyai_timeslice_latest_browser_frame",
            )
        return self._session

    def _publish_request(self, request: GuiActionRequest) -> list[str]:
        session = self._ensure_session(request)
        structured = request.observation.metadata.get("controller_events", ())
        structured_texts: set[str] = set()
        event_texts: list[str] = []
        for value in structured:
            event = InteractionEvent(
                timestamp=float(value.get("timestamp", time.monotonic())),
                kind=str(value.get("kind", "environment_event")),
                text=str(value.get("text", "")),
                source=str(value.get("source", "environment")),
                event_id=str(value.get("event_id") or f"controller-{self._event_sequence}"),
                metadata=dict(value.get("metadata", {})),
            )
            self._event_sequence += 1
            session.publish_event(event)
            if event.text.strip():
                structured_texts.add(event.text.strip())
                event_texts.append(event.text.strip())
        for message in request.user_messages:
            if message.strip() in structured_texts:
                continue
            event = InteractionEvent(
                timestamp=time.monotonic(),
                kind="runtime_user_message",
                text=message,
                source="user",
                event_id=f"user-message-{self._event_sequence}",
            )
            self._event_sequence += 1
            session.publish_event(event)
            event_texts.append(message)
        image = request.observation.metadata.get(
            "controller_frame", request.observation.screenshot
        )
        session.publish_frame(image)
        return event_texts

    def execute(self, request: GuiActionRequest) -> GuiActionResult:
        if os.getenv('DUPLEXBENCH_JOYAI_GUI') == '1':
            from duplexbench_l0_l5.platforms.joyai_gui_gate import JoyAIGuiGate
            if getattr(self, '_native_gui_gate', None) is None:
                self._native_gui_gate = JoyAIGuiGate('webarena', controller=self.controller)
            turn = self._native_gui_gate.before_backend(
                request.prompt, request.observation.metadata.get(
                    'controller_frame', request.observation.screenshot), request.user_messages)
            self._session = self._native_gui_gate.session
            if not turn.execute_backend:
                # Native speech is not a browser tool. Advance observation with
                # noop and preserve the response in the model/foreground trace.
                action = {'action': 'noop', 'wait_ms': 1000}
                return GuiActionResult(action, turn.response or '</silence>',
                                       {'joyai_frontend': turn.decision,
                                        'controller_responses': [turn.response] if turn.response else []})
            from duplexbench_l0_l5.platforms.shared_harness import StaleAction
            lease = self._native_gui_gate.action_lease
            try:
                result = self._native_gui_gate.run_backend(lambda: self.backend.execute(
                    replace(request, prompt=turn.instruction, user_messages=turn.user_messages)))
            except StaleAction:
                return GuiActionResult({'action': 'noop', 'wait_ms': 1000}, '',
                                       {'shared_harness': 'stale_model_result'})
            result.provider_payload['shared_harness_lease'] = {
                'work_id': lease.work_id, 'generation': lease.generation}
            result.action['_shared_harness_session'] = self._native_gui_gate.harness.session_id
            result.action['_shared_harness_lease'] = result.provider_payload['shared_harness_lease']
            if result.action.get('action') == 'stop':
                self._native_gui_gate.backend_completed(result.raw_text, lease=lease)
            self.trace.record_backend_action(result.action)
            return result
        decision_cutoff = time.monotonic()
        event_texts = self._publish_request(request)
        must_wait = not self._delegated or bool(event_texts)
        responses: list[str] = []
        delegated_event = False
        if must_wait:
            decisions = self._session.wait_for(
                lambda row: row.timestamp >= decision_cutoff
                and row.kind
                in {
                    DecisionKind.DELEGATE,
                    DecisionKind.CANCEL,
                    DecisionKind.ERROR,
                },
                self.policy.decision_timeout_seconds,
            )
            for decision in decisions:
                if decision.timestamp < decision_cutoff:
                    # A continuous foreground may have spoken between GUI
                    # turns. Preserve that output, but never use it to route a
                    # later event.
                    if decision.kind == DecisionKind.RESPOND and decision.text:
                        responses.append(decision.text)
                    elif decision.kind == DecisionKind.DELEGATE:
                        self._delegated = True
                    continue
                if decision.kind == DecisionKind.DELEGATE:
                    self._delegated = True
                    delegated_event = True
                elif decision.kind == DecisionKind.RESPOND and decision.text:
                    responses.append(decision.text)
                elif decision.kind == DecisionKind.CANCEL:
                    raise ValueError("JoyAI cancelled the session")
                elif decision.kind == DecisionKind.ERROR:
                    raise ValueError(f"JoyAI controller error: {decision.raw_output!r}")
        if not self._delegated:
            raise ValueError("JoyAI did not delegate the GUI task before its deadline")
        backend_messages = tuple(self._pending_backend_messages)
        self._pending_backend_messages.clear()
        if event_texts and delegated_event:
            backend_messages += tuple(event_texts)
        backend_request = GuiActionRequest(
            prompt=request.prompt,
            operation=request.operation,
            observation=request.observation,
            action_space=request.action_space,
            response_schema=request.response_schema,
            system_prompt=request.system_prompt,
            conversation_mode=request.conversation_mode,
            user_messages=backend_messages,
            wire_api=request.wire_api,
            max_output_tokens=request.max_output_tokens,
            timeout=request.timeout,
        )
        result = self.backend.execute(backend_request)
        self.trace.record_backend_action(result.action)
        if responses:
            result = GuiActionResult(
                action=result.action,
                raw_text=result.raw_text,
                provider_payload={
                    **result.provider_payload,
                    "controller_responses": responses,
                },
            )
        return result

    def close(self) -> None:
        if getattr(self, '_native_gui_gate', None) is not None:
            self._native_gui_gate.close()
            return
        if self._session is not None:
            self._session.close()

    def trace_dict(self) -> dict[str, Any]:
        result = self.trace.to_dict()
        gate = getattr(self, "_native_gui_gate", None)
        if gate is not None:
            result["shared_harness"] = gate.harness.snapshot() if gate.harness else None
            result["feedback_limitation"] = "JoyAI native backend feedback injection is not verified"
        return result

    def metadata(self) -> dict[str, Any]:
        return {
            "interaction_paradigm": self.paradigm,
            "interaction_controller": type(self.controller).__name__,
            "interaction_controller_model": getattr(self.controller, "model", None),
            "interaction_bridge": self.adapter_id,
            "controller_activation_policy": "independent_wall_clock_timeslice",
            "controller_frame_interval_seconds": self.policy.interval_seconds,
            "gui_backend_model": self.model,
            "gui_request_passthrough": "delegate_events_only_v1",
        }


class JoyAINativeInteractionAdapter:
    """Standalone JoyAI foreground for observation/response-only subclasses."""

    paradigm = "joyai_controller"
    adapter_id = "joyai_native_timeslice_interaction_v1"

    def __init__(
        self,
        *,
        task: str,
        session_id: str,
        controller: JoyAIController | Any | None = None,
        policy: TimeSlicePolicy | None = None,
    ) -> None:
        self.controller = controller or JoyAIController(
            base_url=os.getenv("DUPLEXBENCH_JOYAI_BASE_URL", "http://127.0.0.1:8070/v1"),
            model=os.getenv("DUPLEXBENCH_JOYAI_MODEL", "JoyAI-VL-Interaction-Preview"),
            timeout=float(os.getenv("DUPLEXBENCH_JOYAI_TIMEOUT", "5")),
        )
        self.model = getattr(self.controller, "model", "JoyAI-VL-Interaction-Preview")
        self.policy = policy or TimeSlicePolicy.joyai_from_env()
        self._session = _TimeSliceSession(
            self.controller,
            paradigm=self.paradigm,
            task=task,
            session_id=session_id,
            policy=self.policy,
            frame_source="joyai_native_continuous_browser_frame",
        )

    @property
    def trace(self) -> SessionTrace:
        return self._session.trace

    def publish_frame(self, image: Any, *, frame_id: str | None = None) -> None:
        self._session.publish_frame(image, frame_id=frame_id)

    def publish_event(self, event: InteractionEvent) -> None:
        self._session.publish_event(event)

    def publish_frame_with_events(
        self, image: Any, events: tuple[InteractionEvent, ...], *, frame_id: str | None = None
    ) -> None:
        self._session.publish_frame_with_events(image, events, frame_id=frame_id)

    def decisions(self) -> list[ControllerDecision]:
        return self._session.decisions()

    def wait_until_frame_processed(self, frame_id: str, timeout: float) -> bool:
        return self._session.wait_until_frame_processed(frame_id, timeout)

    def close(self) -> None:
        self._session.close()

    def metadata(self) -> dict[str, Any]:
        return {
            "interaction_paradigm": self.paradigm,
            "interaction_controller": type(self.controller).__name__,
            "interaction_controller_model": self.model,
            "interaction_bridge": self.adapter_id,
            "controller_activation_policy": "independent_wall_clock_timeslice",
            "controller_frame_interval_seconds": self.policy.interval_seconds,
            "gui_backend_model": None,
            "supports_gui_actions": False,
            "supports_delegation": True,
        }


class MossNativeArchitectureAdapter:
    """Standalone MOSS realtime model with no Qwen/backend/delegate coupling."""

    paradigm = "native_realtime"
    adapter_id = "moss_native_streaming_single_model_v1"

    def __init__(
        self,
        *,
        task: str,
        session_id: str,
        controller: MossRealtimeController | Any | None = None,
        policy: TimeSlicePolicy | None = None,
        wait_for_remote_release: bool = True,
    ) -> None:
        self.controller = controller or MossRealtimeController(
            service_url=os.getenv(
                "DUPLEXBENCH_MOSS_WS_URL", "ws://127.0.0.1:8071/v1/realtime"
            )
        )
        self.model = getattr(self.controller, "model", "MOSS-VL-Realtime")
        self.policy = policy or TimeSlicePolicy.moss_from_env()
        self.wait_for_remote_release = wait_for_remote_release
        self._session = _TimeSliceSession(
            self.controller,
            paradigm=self.paradigm,
            task=task,
            session_id=session_id,
            policy=self.policy,
            frame_source="moss_native_continuous_browser_frame",
        )

    @property
    def trace(self) -> SessionTrace:
        return self._session.trace

    def publish_frame(self, image: Any, *, frame_id: str | None = None) -> None:
        self._session.publish_frame(image, frame_id=frame_id)

    def publish_event(self, event: InteractionEvent) -> None:
        self._session.publish_event(event)

    def publish_frame_with_events(
        self, image: Any, events: tuple[InteractionEvent, ...], *, frame_id: str | None = None
    ) -> None:
        self._session.publish_frame_with_events(image, events, frame_id=frame_id)

    def decisions(self) -> list[ControllerDecision]:
        return self._session.decisions()

    def wait_until_frame_processed(self, frame_id: str, timeout: float) -> bool:
        return self._session.wait_until_frame_processed(frame_id, timeout)

    def close(self) -> None:
        self._session.close(wait_for_remote_release=self.wait_for_remote_release)

    def metadata(self) -> dict[str, Any]:
        return {
            "interaction_paradigm": self.paradigm,
            "interaction_controller": type(self.controller).__name__,
            "interaction_controller_model": self.model,
            "interaction_bridge": self.adapter_id,
            "controller_activation_policy": "native_continuous_stream",
            "controller_frame_interval_seconds": self.policy.interval_seconds,
            "gui_backend_model": None,
            "gui_request_passthrough": None,
            "supports_gui_actions": False,
            "supports_delegation": False,
        }


def create_architecture_adapter(
    paradigm: str,
    *,
    session_id: str,
    task: str,
    backend: GuiExecutor | None = None,
    controller: Any | None = None,
    policy: TimeSlicePolicy | None = None,
) -> TurnBasedAgentExecutor | JoyAIArchitectureExecutor | MossNativeArchitectureAdapter:
    """Construct a native adapter while enforcing each architecture boundary."""

    if paradigm in {"turn_based_agent", "direct"}:
        if backend is None:
            raise ValueError("turn_based_agent architecture requires a GUI backend")
        if controller is not None:
            raise ValueError("turn_based_agent architecture does not accept an interaction controller")
        return TurnBasedAgentExecutor(backend)
    if paradigm == "joyai_controller":
        if backend is None:
            raise ValueError("JoyAI delegation architecture requires a background GUI agent")
        return JoyAIArchitectureExecutor(
            backend,
            session_id=session_id,
            controller=controller,
            policy=policy,
        )
    if paradigm == "native_realtime":
        if backend is not None:
            raise ValueError("MOSS native architecture forbids a GUI/Qwen backend")
        return MossNativeArchitectureAdapter(
            task=task,
            session_id=session_id,
            controller=controller,
            policy=policy,
        )
    raise ValueError(f"unknown interaction architecture: {paradigm}")


# Compatibility import only. New artifacts and user-facing tables must use
# ``turn_based_agent``; ``direct`` was ambiguous with MOSS's single-model form.
DirectArchitectureExecutor = TurnBasedAgentExecutor
