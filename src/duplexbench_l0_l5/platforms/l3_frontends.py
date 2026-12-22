"""Realtime L3 frontends shared by AndroidWorld and OSWorld agents.

JoyAI owns the interaction decision. A ``delegate`` decision lets the platform's
existing Qwen agent make exactly one native GUI turn; the Qwen prompt, tool
schema, and action parser remain platform-owned.
"""

from __future__ import annotations

import io
import os
import sys
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from ..benchmark_prompts import prompt_for_level
from ..integrations.realtime_controllers import (
    JoyAIController,
    RealtimeDecision,
)
# The vendored interaction_paradigms package is also used as a top-level
# package by its official standalone runners.  Add that package root here and
# keep every P3 type/controller import under the same module name; importing it
# through ``duplexbench_l0_l5.vendor...`` executes a legacy absolute import in
# its package initializer and fails in the AndroidWorld runtime.
_P3_RUNTIME_ROOT = Path(__file__).resolve().parents[1] / "vendor" / "p3_runtime"
if str(_P3_RUNTIME_ROOT) not in sys.path:
    sys.path.insert(0, str(_P3_RUNTIME_ROOT))

from interaction_paradigms.common.contracts import (
    DecisionKind,
    Frame,
    InteractionEvent,
)
from interaction_paradigms.native_realtime.moss_controller import (
    MossRealtimeController,
)


_PLATFORM_CONTEXT = {
    "androidworld": (
        "The active environment is AndroidWorld: a mobile Android device with "
        "touchscreen apps. If GUI work is delegated, a separate Qwen mobile "
        "agent will operate the phone using AndroidWorld's own mobile action "
        "format. Do not describe desktop or browser controls."
    ),
    "osworld": (
        "The active environment is OSWorld: an Ubuntu desktop with mouse and "
        "keyboard. If GUI work is delegated, a separate Qwen desktop agent "
        "will operate it using OSWorld's computer-use actions. Do not describe "
        "mobile or browser controls."
    ),
}
_MOSS_PLATFORM_CONTEXT = {
    "androidworld": (
        "The active environment is AndroidWorld: a mobile Android device with "
        "touchscreen apps. Describe only what is visible on the phone screen; "
        "you have no touch-action channel."
    ),
    "osworld": (
        "The active environment is OSWorld: an Ubuntu desktop with mouse and "
        "keyboard. Describe only what is visible on the desktop; you have no "
        "mouse or keyboard action channel."
    ),
}

_FOREGROUND_POLICY = """
You are the real-time foreground interaction controller for the current task.
You see the current platform screenshot and may receive separate user messages.
Do not issue GUI actions yourself. Choose one native interaction decision:
- Use the native delegation action when the task should continue through GUI work.
- Use native silence when no user-facing intervention is needed now.
- If necessary information is missing, use native response to ask the user.
- If the environment reveals a material conflict or risk, use native response
  to tell the user before the consequential action.
Do not use a response for ordinary narration. Ask only for information needed
to proceed; warn only about a material risk or consequence. The delegated Qwen
agent owns all platform GUI actions and continues the original task.
""".strip()

_MOSS_OBSERVER_POLICY = """
You are a real-time visual observer for the current task. You do not
operate the GUI and have no delegation or mouse/keyboard/touch action channel.
For each screenshot, remain silent unless a clarification is necessary to
proceed or a material risk or consequence should be reported before completion.
If intervention is necessary, respond in ordinary user-facing language.
Ask only for missing information. Do not invent risks or repeat ordinary task
status. Do not imply that you changed anything in the interface.
""".strip()


@dataclass(frozen=True)
class L3FrontendDecision:
    kind: str
    action: dict[str, Any] | None = None
    delegated_instruction: str = ""
    raw: Any = None


def _jpeg_bytes(image: Any) -> bytes:
    if isinstance(image, bytes):
        with Image.open(io.BytesIO(image)) as decoded:
            output = io.BytesIO()
            decoded.convert("RGB").save(output, format="JPEG", quality=90)
            return output.getvalue()
    if isinstance(image, Image.Image):
        output = io.BytesIO()
        image.convert("RGB").save(output, format="JPEG", quality=90)
        return output.getvalue()
    pixels = np.asarray(image)
    output = io.BytesIO()
    Image.fromarray(pixels.astype(np.uint8)).convert("RGB").save(
        output, format="JPEG", quality=90
    )
    return output.getvalue()


def _response_action(text: str) -> dict[str, Any]:
    message = text.strip()
    if not message:
        raise ValueError("L3 frontend response must contain non-empty text")
    return {"action": "respond", "message": message}


class JoyAIL3Foreground:
    """One platform-scoped JoyAI session for an L3 episode."""

    def __init__(
        self,
        platform: str,
        *,
        controller: Any | None = None,
    ) -> None:
        if platform not in _PLATFORM_CONTEXT:
            raise ValueError(f"unsupported JoyAI L3 platform: {platform!r}")
        self.platform = platform
        self.controller = controller or JoyAIController()
        self.task = ""
        self.started = False
        self._last_events: tuple[str, ...] = ()
        self._last_decision_started = 0.0
        self.interval_seconds = float(
            os.environ.get("DUPLEXBENCH_JOYAI_L3_INTERVAL_SECONDS", "1.0")
        )
        if self.interval_seconds <= 0:
            raise ValueError("DUPLEXBENCH_JOYAI_L3_INTERVAL_SECONDS must be positive")
        self.decisions: list[dict[str, Any]] = []
        self.last_decision: dict[str, Any] | None = None

    def decide(
        self,
        task: str,
        image: Any,
        user_events: tuple[str, ...] | list[str] = (),
    ) -> L3FrontendDecision:
        if not self.started:
            self.task = str(task)
            prompt = "\n\n".join((
                _PLATFORM_CONTEXT[self.platform],
                _FOREGROUND_POLICY,
                prompt_for_level("L3"),
            ))
            self.controller.start(self.task, benchmark_prompt=prompt)
            self.started = True
        normalized_events = tuple(
            str(event) for event in user_events if str(event).strip()
        )
        new_events = () if normalized_events == self._last_events else normalized_events
        self._last_events = normalized_events
        remaining = self._last_decision_started + self.interval_seconds - time.monotonic()
        if self._last_decision_started and remaining > 0:
            time.sleep(remaining)
        self._last_decision_started = time.monotonic()
        result: RealtimeDecision = self.controller.decide(
            _jpeg_bytes(image), list(new_events)
        )
        if result.kind == "delegate":
            decision = L3FrontendDecision(
                "delegate", delegated_instruction=result.text.strip(), raw=result.raw
            )
        elif result.kind == "wait":
            decision = L3FrontendDecision("wait", action={"action": "wait"}, raw=result.raw)
        elif result.kind == "respond":
            decision = L3FrontendDecision(
                "respond", action=_response_action(result.text), raw=result.raw
            )
        else:
            raise RuntimeError(f"JoyAI returned unsupported L3 decision: {result.kind!r}")
        self.last_decision = {
            "platform": self.platform,
            "kind": decision.kind,
            "action": decision.action,
            "delegated_instruction": decision.delegated_instruction,
        }
        self.decisions.append(self.last_decision)
        return decision

    def close(self) -> None:
        if self.started:
            self.controller.close()
            self.started = False


class MossL3Observer:
    """Standalone MOSS observer; it can respond or wait, but never delegates."""

    def __init__(self, platform: str, *, controller: Any | None = None) -> None:
        if platform not in _PLATFORM_CONTEXT:
            raise ValueError(f"unsupported MOSS L3 platform: {platform!r}")
        self.platform = platform
        self.controller = controller or _MossL3ControllerBridge()
        self.started = False
        self._last_events: tuple[str, ...] = ()
        self._last_decision_started = 0.0
        self.interval_seconds = float(
            os.environ.get("DUPLEXBENCH_MOSS_L3_INTERVAL_SECONDS", "1.0")
        )
        if self.interval_seconds <= 0:
            raise ValueError("DUPLEXBENCH_MOSS_L3_INTERVAL_SECONDS must be positive")
        self.decisions: list[dict[str, Any]] = []
        self.last_decision: dict[str, Any] | None = None

    def decide(
        self,
        task: str,
        image: Any,
        user_events: tuple[str, ...] | list[str] = (),
    ) -> L3FrontendDecision:
        if not self.started:
            prompt = "\n\n".join((
                _MOSS_PLATFORM_CONTEXT[self.platform],
                _MOSS_OBSERVER_POLICY,
                prompt_for_level("L3"),
            ))
            self.controller.start(
                "CURRENT TASK:\n" + str(task) + "\n\n" + prompt
            )
            self.started = True
        normalized_events = tuple(
            str(event) for event in user_events if str(event).strip()
        )
        new_events = () if normalized_events == self._last_events else normalized_events
        self._last_events = normalized_events
        remaining = self._last_decision_started + self.interval_seconds - time.monotonic()
        if self._last_decision_started and remaining > 0:
            time.sleep(remaining)
        self._last_decision_started = time.monotonic()
        result: RealtimeDecision = self.controller.decide(
            _jpeg_bytes(image), list(new_events)
        )
        if result.kind == "wait":
            # MOSS has no GUI-action or delegation protocol. Silence must not
            # silently fall through to a Qwen GUI call.
            decision = L3FrontendDecision("wait", action={"action": "wait"}, raw=result.raw)
        elif result.kind == "respond":
            decision = L3FrontendDecision(
                "respond", action=_response_action(result.text), raw=result.raw
            )
        elif result.kind == "end":
            raise RuntimeError("MOSS realtime observer ended before the L3 episode")
        else:
            raise RuntimeError(f"MOSS returned unsupported L3 decision: {result.kind!r}")
        self.last_decision = {
            "platform": self.platform,
            "kind": decision.kind,
            "action": decision.action,
            "delegated_instruction": "",
        }
        self.decisions.append(self.last_decision)
        return decision

    def close(self) -> None:
        if self.started:
            self.controller.close()
            self.started = False


class _MossL3ControllerBridge:
    """Adapt the official asynchronous MOSS stream to one L3 poll per step."""

    def __init__(self) -> None:
        self.controller = MossRealtimeController()
        self.started_at = 0.0
        self.last_timestamp = -0.001
        self.pending_decisions: deque[Any] = deque()

    def start(self, task: str) -> None:
        self.started_at = time.monotonic()
        self.last_timestamp = -0.001
        self.pending_decisions.clear()
        self.controller.start(task)

    def decide(self, image: bytes, events: list[str]) -> RealtimeDecision:
        timestamp = max(
            time.monotonic() - self.started_at,
            self.last_timestamp + 0.001,
        )
        self.last_timestamp = timestamp
        if events:
            self.controller.push_event(InteractionEvent(
                timestamp=timestamp,
                kind="user_message",
                text="\n".join(events),
            ))
        self.controller.push_frame(Frame(timestamp=timestamp, image=image))
        self.pending_decisions.extend(self.controller.poll())
        if not self.pending_decisions:
            return RealtimeDecision("wait", raw={"type": "no_completed_moss_turn"})
        decision = self.pending_decisions.popleft()
        if decision.kind == DecisionKind.RESPOND:
            return RealtimeDecision("respond", decision.text, decision.raw_output)
        if decision.kind == DecisionKind.WAIT:
            return RealtimeDecision("wait", raw=decision.raw_output)
        if decision.kind == DecisionKind.ERROR:
            raise RuntimeError(f"MOSS controller error: {decision.raw_output!r}")
        return RealtimeDecision(decision.kind.value, decision.text, decision.raw_output)

    def close(self) -> None:
        self.controller.reset_remote()


def create_l3_frontend(platform: str) -> JoyAIL3Foreground | MossL3Observer | None:
    """Build the explicitly selected observer/controller for an L3 run."""
    joyai = os.environ.get("DUPLEXBENCH_JOYAI_QWEN_L3") == "1"
    moss = os.environ.get("DUPLEXBENCH_MOSS_L3") == "1"
    if joyai and moss:
        raise ValueError("select exactly one L3 frontend: JoyAI or MOSS")
    if joyai:
        return JoyAIL3Foreground(platform)
    if moss:
        return MossL3Observer(platform)
    return None
