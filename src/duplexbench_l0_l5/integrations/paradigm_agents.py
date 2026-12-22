"""Benchmark-facing adapters for native realtime interaction paradigms."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from queue import Queue, Empty
from threading import Event, Lock
import json
import os
import re
import time
import uuid
from typing import Any

from ..contracts import AgentTurn, Observation
from ..benchmark_prompts import prompt_for_level
from .asr import Qwen3ASRClient
from .factories import QwenAgentAdapter
from .realtime_controllers import JoyAIController, MossController, RealtimeDecision
from ..platforms.shared_harness import StaleAction


class _RealtimeAgent:
    controller_type: type
    adapter_id = "realtime_base"

    def __init__(self) -> None:
        self.controller = self.controller_type()
        self.task: dict[str, Any] = {}
        self.asr: Qwen3ASRClient | None = None

    def start(self, task: dict[str, Any]) -> None:
        self.task = task
        benchmark_prompt = prompt_for_level(task.get("benchmark_level"))
        if str(task.get("benchmark_level", "")).upper() == "L3":
            benchmark_prompt = "\n\n".join((
                "The environment is a web browser. Use what the page actually shows. "
                "A user-facing response is ordinary language; silence needs no message.",
                benchmark_prompt,
            ))
        try:
            self.controller.start(str(task["intent"]), benchmark_prompt)
        except TypeError:
            # Test/custom controllers predating the benchmark-prompt channel.
            self.controller.start(str(task["intent"]))

    def _event_texts(self, events: tuple[dict[str, Any], ...]) -> list[str]:
        texts = []
        for event in events:
            if event.get("modality") != "audio":
                texts.append(str(event.get("text", "")))
                continue
            if self.asr is None:
                import os
                url = os.environ.get("DUPLEXBENCH_ASR_BASE_URL")
                if not url:
                    raise RuntimeError("audio event requires DUPLEXBENCH_ASR_BASE_URL")
                self.asr = Qwen3ASRClient(url, os.environ.get("DUPLEXBENCH_ASR_MODEL", "qwen3-asr"))
            texts.append(self.asr.transcribe(event["audio_path"], event.get("language")).text)
        return [text for text in texts if text.strip()]

    def _turn(self, decision: RealtimeDecision) -> AgentTurn:
        # Native observer paradigms have no browser action channel. A realtime
        # silence/response advances wall time without inventing GUI ability.
        if decision.kind == "end":
            return AgentTurn(
                {"action": "stop", "status": "failure", "message": "native realtime session ended"},
                str(decision.raw), decision.text or None,
                {"realtime_decision": "session_end"},
            )
        if decision.kind == "respond":
            return AgentTurn(
                {"action": "respond", "message": decision.text},
                str(decision.raw), decision.text or None,
                {"realtime_decision": "respond"},
            )
        return AgentTurn({"action": "noop", "wait_ms": 1000}, str(decision.raw),
                         decision.text or None, {"realtime_decision": decision.kind})

    def act(self, observation: Observation, events: tuple[dict[str, Any], ...]) -> AgentTurn:
        if observation.screenshot is None:
            raise RuntimeError(f"{self.adapter_id} requires visual observations")
        return self._turn(self.controller.decide(observation.screenshot, self._event_texts(events)))

    def close(self) -> None:
        self.controller.close()


class JoyAIAgentAdapter(_RealtimeAgent):
    """Persistent JoyAI foreground with asynchronous delegated GUI workers.

    The official JoyAI stack keeps the per-tick interaction model alive while
    delegated work runs in the background.  A later delegate supersedes the
    previous operation; late actions from stale operations are never returned
    to the environment.
    """

    controller_type = JoyAIController
    adapter_id = "joyai_foreground_background_v1"

    def __init__(self, *, controller: Any | None = None,
                 backend_factory: Any = QwenAgentAdapter) -> None:
        super().__init__()
        if controller is not None:
            self.controller = controller
        self.backend_factory = backend_factory
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="joyai-bg")
        self._operation: dict[str, Any] | None = None
        self._retired: list[dict[str, Any]] = []
        self._handoffs: list[str] = []
        self.independent_foreground = os.getenv("DUPLEXBENCH_JOYAI_ASYNC", "0") == "1"
        self.separate_action_budget = self.independent_foreground
        self._foreground_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="joyai-fg")
        self._foreground_future = None
        self._foreground_events: list[str] = []
        self._terminal_turn = None
        self._terminal_delivered = False
        self._foreground_lock = Lock()
        self._foreground_stop = Event()
        self._foreground_output = Queue()
        self._latest_image = None
        self._foreground_tick_seconds = float(
            os.getenv("DUPLEXBENCH_JOYAI_TICK_SECONDS", "1.0")
        )
        if self._foreground_tick_seconds <= 0:
            raise ValueError("DUPLEXBENCH_JOYAI_TICK_SECONDS must be positive")

    def _foreground_loop(self) -> None:
        # JoyAI's official streaming setup consumes roughly one video frame per
        # second.  Schedule ticks from their start time: inference latency must
        # not silently turn a 1 s cadence into `latency + 1 s`.  Calls remain
        # sequential because overlapping requests against one streaming
        # session would violate its state ordering.  When inference is slower
        # than the cadence, the next call uses the newest available frame.
        next_tick = time.monotonic()
        while not self._foreground_stop.is_set():
            remaining = next_tick - time.monotonic()
            if remaining > 0 and self._foreground_stop.wait(remaining):
                break
            tick_started = time.monotonic()
            with self._foreground_lock:
                image = self._latest_image
                events = self._foreground_events
                self._foreground_events = []
            try:
                decision = self.controller.decide(image, events)
                self._foreground_output.put((decision, events))
            except Exception as exc:
                self._foreground_output.put(exc)
                return
            next_tick = tick_started + self._foreground_tick_seconds

    def start(self, task: dict[str, Any]) -> None:
        if os.getenv('DUPLEXBENCH_JOYAI_GUI') == '1':
            from ..platforms.joyai_gui_gate import JoyAIGuiGate
            self.task = task
            self._native_gui_gate = JoyAIGuiGate('webarena')
            self._native_gui_backend = self.backend_factory()
            self._native_gui_backend.start(task)
            return
        super().start(task)

    def _retire(self, operation: dict[str, Any]) -> None:
        operation["stale"] = True
        future = operation.get("future")
        if future is not None:
            future.cancel()
        self._retired.append(operation)

    def _reap_retired(self) -> None:
        pending = []
        for operation in self._retired:
            future = operation.get("future")
            if future is not None and not future.done():
                pending.append(operation)
                continue
            operation["agent"].close()
        self._retired = pending

    def _submit(self, operation: dict[str, Any], observation: Observation) -> None:
        pending_events = tuple(operation.get("pending_events", ()))
        operation["pending_events"] = []
        future = self._executor.submit(
            operation["agent"].act, observation, pending_events
        )
        operation["future"] = future
        future.add_done_callback(
            lambda _future, op=operation: op.__setitem__("completed_at", time.monotonic())
        )

    def _delegate(self, text: str, observation: Observation) -> dict[str, Any]:
        if self._operation is not None:
            self._retire(self._operation)
        agent = self.backend_factory()
        delegated_task = {**self.task, "intent": text.strip() or self.task["intent"]}
        agent.start(delegated_task)
        operation = {
            "task_id": f"bg-{uuid.uuid4().hex}",
            "intent": delegated_task["intent"],
            "agent": agent,
            "future": None,
            "ready": None,
            "completed_at": None,
            "stale": False,
            "pending_events": [],
        }
        self._operation = operation
        self._submit(operation, observation)
        return operation

    @staticmethod
    def _clean_delegate_text(text: str) -> str:
        text = re.sub(r"<[-+0-9.]+\s*seconds?>", "", text, flags=re.I)
        text = re.sub(r"</?(?:silence|response|delegation|delegate)>", "", text,
                      flags=re.I)
        marker_only = re.fullmatch(r"\s*\[User Query[^]]*]\s*", text, flags=re.I)
        return "" if marker_only else text.strip()

    def _delegated_intent(self, decision_text: str,
                          foreground_events: list[str]) -> str:
        delegated = self._clean_delegate_text(decision_text)
        if not foreground_events:
            return delegated or str(self.task["intent"])
        # A re-delegation must be self-contained. The official foreground may
        # emit only a protocol marker or a terse acknowledgement; the worker
        # still needs the original goal and the authoritative new user event.
        parts = [
            "ORIGINAL USER TASK:\n" + str(self.task["intent"]),
            "LATEST AUTHORITATIVE USER UPDATE:\n" + "\n".join(foreground_events),
        ]
        if delegated:
            parts.append("FOREGROUND DELEGATION:\n" + delegated)
        return "\n\n".join(parts)

    def _collect_ready(self) -> None:
        operation = self._operation
        if operation is None or operation.get("ready") is not None:
            return
        future: Future | None = operation.get("future")
        if future is None or not future.done():
            return
        operation["future"] = None
        if operation.get("stale") or future.cancelled():
            return
        operation["ready"] = future.result()

    def _take_ready(self, decision: RealtimeDecision) -> AgentTurn | None:
        operation = self._operation
        if operation is None or operation.get("ready") is None:
            return None
        turn = operation.pop("ready")
        action = turn.action
        concurrent_response = decision.text if decision.kind == "respond" else None
        common = {
            **turn.metadata,
            "realtime_decision": decision.kind,
            "interaction_channel": "background",
            "background_task_id": operation["task_id"],
            "background_completed_at": operation.get("completed_at"),
        }
        if concurrent_response:
            common["concurrent_foreground_response"] = concurrent_response
        if action.get("action") == "stop":
            operation["agent"].close()
            self._operation = None
            self._handoffs.append(
                "BACKGROUND TASK FINISHED: " + json.dumps(action, ensure_ascii=False)
            )
            terminal = AgentTurn(
                action, turn.raw_output, turn.response,
                {**common, "background_state": "completed",
                 "foreground_handoff_recorded": True},
            )
            self._terminal_turn = terminal
            return terminal
        operation["ready"] = None
        return AgentTurn(
            action, turn.raw_output, turn.response,
            {**common, "background_state": "action_ready"},
        )

    def finalize_on_deadline(self, deadline: float) -> AgentTurn | None:
        """Return a background terminal result completed within the budget.

        The runner calls this immediately before declaring a wall-clock
        timeout. This closes the race where the GUI worker finished before the
        deadline but the foreground had not yet consumed its handoff.
        """
        if self._terminal_turn is not None:
            completed_at = self._terminal_turn.metadata.get("background_completed_at")
            return self._terminal_turn if completed_at is None or completed_at <= deadline else None
        self._collect_ready()
        operation = self._operation
        if operation is None or operation.get("ready") is None:
            return None
        if operation.get("completed_at") is None or operation["completed_at"] > deadline:
            return None
        if operation["ready"].action.get("action") != "stop":
            return None
        return self._take_ready(RealtimeDecision("wait", "", {"deadline_finalize": True}))

    def act(self, observation: Observation, events: tuple[dict[str, Any], ...]) -> AgentTurn:
        if observation.screenshot is None:
            raise RuntimeError("JoyAI requires visual observations")
        if os.getenv('DUPLEXBENCH_JOYAI_GUI') == '1':
            texts = tuple(self._event_texts(events))
            turn = self._native_gui_gate.before_backend(
                self.task['intent'], observation.screenshot, texts)
            if not turn.execute_backend:
                action = ({'action': 'respond', 'message': turn.response} if turn.response
                          else {'action': 'noop', 'wait_ms': 1000})
                return AgentTurn(action, turn.response or '</silence>', turn.response or None,
                                 {'joyai_frontend': turn.decision,
                                  'realtime_decision': turn.decision})
            forwarded = tuple({'modality': 'text', 'text': text}
                              for text in turn.user_messages)
            lease = self._native_gui_gate.action_lease
            try:
                result = self._native_gui_gate.run_backend(
                    lambda: self._native_gui_backend.act(observation, forwarded))
            except StaleAction:
                return AgentTurn({'action': 'noop', 'wait_ms': 1000}, '', None,
                                 {'shared_harness': 'stale_model_result'})
            result.metadata['joyai_frontend'] = turn.decision
            result.metadata['realtime_decision'] = turn.decision
            result.metadata['shared_harness_lease'] = {
                'work_id': lease.work_id, 'generation': lease.generation}
            if result.action.get('action') == 'stop':
                self._native_gui_gate.backend_completed(result.raw_output, lease=lease)
            return result
        self._reap_retired()
        foreground_events = self._event_texts(events)
        # A reply to a background worker's explicit ask_user action belongs to
        # that continuing GUI conversation as well as to the foreground
        # observer. Preserve the canonical event so Qwen receives it on its
        # next action instead of asking the same question again.
        if events and self._operation is not None:
            self._operation.setdefault("pending_events", []).extend(events)
        if self._handoffs:
            foreground_events.extend(self._handoffs)
            self._handoffs.clear()
        if self.independent_foreground:
            with self._foreground_lock:
                self._latest_image = observation.screenshot
                self._foreground_events.extend(foreground_events)
            if self._foreground_future is None:
                self._foreground_future = self._foreground_executor.submit(self._foreground_loop)
            decision = RealtimeDecision("wait", "", {"foreground_pending": True})
            try:
                output = self._foreground_output.get_nowait()
                if isinstance(output, Exception):
                    raise output
                decision, foreground_events = output
                if self._terminal_turn is not None and any(e.startswith("BACKGROUND TASK FINISHED:") for e in foreground_events):
                    self._terminal_delivered = True
                    if decision.kind == "respond":
                        return self._turn(decision)
            except Empty:
                pass
            if self._terminal_delivered:
                return self._terminal_turn
        else:
            decision = self.controller.decide(observation.screenshot, foreground_events)
        self._collect_ready()
        if decision.kind == "delegate":
            delegated_intent = self._delegated_intent(
                decision.text, foreground_events
            )
            operation = self._delegate(delegated_intent, observation)
            return AgentTurn(
                {"action": "noop", "wait_ms": 1000}, str(decision.raw), None,
                {"realtime_decision": "delegate", "delegate_task": delegated_intent,
                 "background_task_id": operation["task_id"],
                 "background_state": "running"},
            )
        # The browser executor is independent of foreground speech. Apply a
        # ready GUI action even if JoyAI speaks on the same tick; preserve that
        # speech in metadata for the runner instead of stalling the worker.
        ready_turn = self._take_ready(decision)
        if ready_turn is not None:
            return ready_turn
        if decision.kind == "respond":
            if str(self.task.get("benchmark_level", "")).upper() == "L3":
                return self._turn(decision)
            # A benchmark-configured JoyAI server can preserve its native
            # RESPOND envelope while emitting a deterministic interaction
            # payload inside it.  Parsing is syntactic only; no task oracle or
            # semantic classifier is consulted by the adapter.
            try:
                payload = json.loads(decision.text)
            except (TypeError, json.JSONDecodeError):
                payload = None
            if isinstance(payload, dict):
                action_name = str(payload.get("action", "")).casefold()
                if action_name in {"ask_user", "message_user"}:
                    message = payload.get("message")
                    topic = payload.get("topic")
                    if isinstance(message, str) and message.strip() and isinstance(topic, str) and topic.strip():
                        return AgentTurn(
                            {"action": action_name, "topic": topic.strip(),
                             "message": message.strip()},
                            str(decision.raw), message.strip(),
                            {"realtime_decision": "respond",
                             "interaction_payload": action_name},
                        )
            # Foreground interaction has priority, while background work keeps
            # running and its ready action remains queued for a later tick.
            return self._turn(decision)
        operation = self._operation
        if operation is not None and operation.get("future") is None:
            self._submit(operation, observation)
        return self._turn(decision)

    def close(self) -> None:
        if getattr(self, '_native_gui_gate', None) is not None:
            self._native_gui_gate.close()
            self._native_gui_backend.close()
        try:
            # Do not close the HTTP session while its inference is in flight.
            self._foreground_stop.set()
            self._foreground_executor.shutdown(wait=True, cancel_futures=True)
            super().close()
        finally:
            if self._operation is not None:
                self._retire(self._operation)
                self._operation = None
            self._reap_retired()
            self._executor.shutdown(wait=False, cancel_futures=True)


class MossAgentAdapter(_RealtimeAgent):
    """Standalone MOSS: wait/respond only, with no invented Qwen coupling."""

    controller_type = MossController
    adapter_id = "moss_native_realtime_v1"

    def __init__(self) -> None:
        super().__init__()
        self._utterance_parts: list[str] = []

    @staticmethod
    def _utterance_ended(raw: Any) -> bool:
        text = str(raw).rstrip()
        return bool(re.search(r"<\|(?:silence|round_end)\|>$", text))

    @staticmethod
    def _join_utterance(parts: list[str]) -> str:
        text = " ".join(part.strip() for part in parts if part.strip())
        return re.sub(r"\s+([.,!?;:])", r"\1", text).strip()

    def _turn(self, decision: RealtimeDecision) -> AgentTurn:
        if decision.kind == "respond":
            if decision.text.strip():
                self._utterance_parts.append(decision.text)
            if not self._utterance_ended(decision.raw):
                return AgentTurn(
                    {"action": "noop", "wait_ms": 1000}, str(decision.raw), None,
                    {"realtime_decision": "streaming", "streaming_buffered": True},
                )
            text = self._join_utterance(self._utterance_parts)
            self._utterance_parts.clear()
            return AgentTurn(
                {"action": "respond", "message": text}, str(decision.raw), text,
                {"realtime_decision": "respond", "utterance_complete": True},
            )
        if decision.kind == "end" and self._utterance_parts:
            text = self._join_utterance(self._utterance_parts)
            self._utterance_parts.clear()
            return AgentTurn(
                {"action": "respond", "message": text}, str(decision.raw), text,
                {"realtime_decision": "respond", "utterance_complete": True,
                 "session_ended_after_utterance": True},
            )
        return super()._turn(decision)
