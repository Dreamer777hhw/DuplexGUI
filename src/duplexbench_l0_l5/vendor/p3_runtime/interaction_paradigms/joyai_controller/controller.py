"""JoyAI-VL-Interaction adapter following JD's official HTTP protocol."""

from __future__ import annotations

import base64
import io
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any

import requests

from ..common.contracts import (
    ControllerDecision,
    DecisionKind,
    Frame,
    InteractionEvent,
)


def _image_data_url(image: Any) -> str:
    if isinstance(image, str) and image.startswith(("data:", "file://")):
        return image
    if isinstance(image, (str, Path)):
        data = Path(image).read_bytes()
    elif isinstance(image, bytes):
        data = image
    elif hasattr(image, "save"):
        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, format="JPEG", quality=90)
        data = buffer.getvalue()
    else:
        raise TypeError("JoyAI frame must be a path, bytes, data URL, or PIL image")
    return "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")


def parse_joyai_decision(payload: dict[str, Any], timestamp: float) -> ControllerDecision:
    """Normalize both JD's reference response and vLLM-Omni's interaction block."""

    interaction = payload.get("interaction")
    if isinstance(interaction, dict):
        action = str(interaction.get("action", "")).casefold()
        text = str(interaction.get("text", "") or "").strip()
        if action == "silence":
            kind = DecisionKind.WAIT
        elif action in {"delegate", "delegation"}:
            kind = DecisionKind.DELEGATE
        elif action == "response":
            kind = DecisionKind.RESPOND
        else:
            kind = DecisionKind.ERROR
        delegated_question = str(
            interaction.get("delegated_question")
            or interaction.get("delegation")
            or text
        ).strip()
        return ControllerDecision(
            kind=kind,
            timestamp=timestamp,
            text=text if kind in {DecisionKind.RESPOND, DecisionKind.DELEGATE} else "",
            delegate_task=delegated_question if kind == DecisionKind.DELEGATE else "",
            raw_output=payload,
            metadata={"provider_action": action},
        )

    try:
        content = payload["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError("JoyAI response has neither interaction nor chat content") from exc
    # JD's presentation normalizer may truncate a multi-line delegation.
    # Use the original model output that its official API also returns.
    native = payload.get('streamingharness')
    if isinstance(native, dict) and isinstance(native.get('raw_content'), str):
        content = native['raw_content']
    raw = str(content or "").strip()
    lower = raw.casefold()
    if "</silence>" in lower:
        kind, text = DecisionKind.WAIT, ""
    elif "</delegation>" in lower:
        kind, text = DecisionKind.DELEGATE, raw[lower.index("</delegation>") + 13 :].strip()
    elif "</delegate>" in lower:
        kind, text = DecisionKind.DELEGATE, raw[lower.index("</delegate>") + 11 :].strip()
    elif "</response>" in lower:
        kind, text = DecisionKind.RESPOND, raw[lower.index("</response>") + 11 :].strip()
    else:
        kind, text = DecisionKind.ERROR, raw
    spoken = ''
    if kind == DecisionKind.DELEGATE:
        prefix = raw[:lower.index('</delegation>' if '</delegation>' in lower else '</delegate>')]
        if '</response>' in prefix.casefold():
            spoken = prefix[prefix.casefold().index('</response>') + 11:].strip()
    return ControllerDecision(
        kind=kind,
        timestamp=timestamp,
        text=text if kind == DecisionKind.RESPOND else spoken,
        delegate_task=text if kind == DecisionKind.DELEGATE else "",
        raw_output=payload,
    )


class JoyAIController:
    """Send approximately one timestamped screenshot per second to JoyAI."""

    paradigm = "joyai_controller"

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8070/v1",
        model: str = "JoyAI-VL-Interaction-Preview",
        *,
        timeout: float = 180,
        http_session: Any = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.http = http_session or requests.Session()
        if http_session is None:
            from urllib.parse import urlparse
            if urlparse(self.base_url).hostname in {'localhost', '127.0.0.1', '::1'}:
                self.http.trust_env = False
        self.session_id = ""
        self.task = ""
        self._base_task = ""
        self._pending_instruction = ""
        self._instruction_pending = False
        self._pending_events: list[str] = []
        self._decisions: deque[ControllerDecision] = deque()

    def start(self, task: str, *, session_id: str | None = None) -> None:
        self.task = task
        self._base_task = task
        self._pending_instruction = task
        self.session_id = session_id or f"duplexbench-{uuid.uuid4().hex}"
        self._instruction_pending = True
        self._pending_events.clear()

    def push_event(self, event: InteractionEvent) -> None:
        if event.text.strip():
            event_text = event.text.strip()
            self.task = event_text
            self._pending_events.append(f"NEW {event.source.upper()} EVENT:\n{event_text}")
            self._pending_instruction = (
                f"CURRENT TASK:\n{self._base_task}\n\n" + "\n\n".join(self._pending_events)
            )
            self._instruction_pending = True

    def push_frame(self, frame: Frame) -> None:
        if not self.session_id:
            raise RuntimeError("start() must be called before push_frame()")
        content: list[dict[str, Any]] = []
        if self._instruction_pending:
            content.append({"type": "text", "text": self._pending_instruction})
        content.append(
            {"type": "image_url", "image_url": {"url": _image_data_url(frame.image)}}
        )
        try:
            response = self.http.post(
                f"{self.base_url}/chat/completions",
                headers={
                    "Content-Type": "application/json",
                    "x-streaming-session": self.session_id,
                    "x-session-id": self.session_id,
                },
                json={
                    "model": self.model,
                    "messages": [{"role": "user", "content": content}],
                    "stream": False,
                    "user": self.session_id,
                    "metadata": {"frame_timestamp": frame.timestamp},
                },
                timeout=self.timeout,
            )
        except requests.Timeout as exc:
            self._decisions.append(ControllerDecision(
                kind=DecisionKind.WAIT,
                timestamp=frame.timestamp,
                raw_output={
                    "provider_action": "timeout",
                    "timeout_seconds": self.timeout,
                    "error": f"{type(exc).__name__}: {exc}",
                },
                metadata={"provider_action": "timeout"},
            ))
            return
        response.raise_for_status()
        decision = parse_joyai_decision(response.json(), frame.timestamp)
        self._instruction_pending = False
        self._pending_events.clear()
        self._decisions.append(decision)

    def poll(self) -> list[ControllerDecision]:
        rows = list(self._decisions)
        self._decisions.clear()
        return rows

    def close(self) -> None:
        self._decisions.clear()
        close = getattr(self.http, "close", None)
        if callable(close):
            close()

    def reset_remote(self) -> None:
        """Best-effort reset supported by JD and vLLM-Omni deployments."""

        for path, body in (
            ("/streaming/reset", {"session_id": self.session_id}),
            ("/reset", {"session_id": self.session_id}),
        ):
            try:
                response = self.http.post(
                    f"{self.base_url}{path}", json=body,
                    headers={"x-streaming-session": self.session_id,
                             "x-session-id": self.session_id},
                    timeout=min(self.timeout, 10)
                )
                if response.ok:
                    return
            except requests.RequestException:
                continue


def wait_until_next_tick(started_at: float, tick_seconds: float = 1.0) -> None:
    """Official service is trained for roughly one frame per second."""

    remaining = tick_seconds - (time.monotonic() - started_at)
    if remaining > 0:
        time.sleep(remaining)
