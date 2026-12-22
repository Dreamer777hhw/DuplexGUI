"""WebSocket client for the official MOSS-VL-Realtime service.

The model stays in its dedicated Python environment. BrowserGym only sends
timestamped PNG/JPEG frames over the protocol published by OpenMOSS.
"""

from __future__ import annotations

import io
import json
import re
import time
import urllib.request
from collections import deque
from pathlib import Path
from typing import Any, Callable

from ..common.contracts import ControllerDecision, DecisionKind, Frame, InteractionEvent


CONTROL_TOKEN_RE = re.compile(
    r"<\|(?:round_start|round_end|response|assistant|silence)\|>|<go>"
)


def parse_moss_output(output: str, timestamp: float) -> ControllerDecision:
    """Map native MOSS silence/text to wait/respond.

    MOSS-VL-Realtime has no delegation protocol.  Earlier benchmark adapters
    treated unmarked text as a hand-off to Qwen; that invented a capability
    outside the official single-model streaming architecture.
    """

    raw = output
    cleaned = CONTROL_TOKEN_RE.sub("", raw).strip()
    if not cleaned:
        return ControllerDecision(
            kind=DecisionKind.WAIT, timestamp=timestamp, raw_output=raw
        )
    return ControllerDecision(
        kind=DecisionKind.RESPOND,
        timestamp=timestamp,
        text=cleaned,
        raw_output=raw,
        metadata={"provider_action": "native_realtime_response"},
    )


def _image_bytes(image: Any) -> bytes:
    if isinstance(image, bytes):
        return image
    if isinstance(image, (str, Path)):
        return Path(image).read_bytes()
    if hasattr(image, "save"):
        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, format="JPEG", quality=90)
        return buffer.getvalue()
    raise TypeError("MOSS frame must be a path, bytes, or PIL image")


class MossRealtimeController:
    """One official WebSocket connection per realtime episode/session."""

    paradigm = "native_realtime"
    model = "MOSS-VL-Realtime"

    def __init__(
        self,
        service_url: str = "ws://127.0.0.1:8071/v1/realtime",
        *,
        timeout: float = 180.0,
        frame_queue_size: int = 256,
        max_tokens_per_turn: int = 12,
        websocket_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.service_url = service_url
        self.timeout = timeout
        self.frame_queue_size = frame_queue_size
        self.max_tokens_per_turn = max_tokens_per_turn
        self.websocket_factory = websocket_factory
        self.task = ""
        self.socket: Any = None
        self._latest_timestamp = 0.0
        self._pending_event: str | None = None
        self._pending_frame_prompt: str | None = None
        self._output_chunks: list[str] = []
        self._decisions: deque[ControllerDecision] = deque()
        self._ended = False

    def _connect(self) -> Any:
        if self.websocket_factory is not None:
            return self.websocket_factory(self.service_url, timeout=self.timeout)
        import websocket

        return websocket.create_connection(self.service_url, timeout=self.timeout)

    def _send_json(self, payload: dict[str, Any]) -> None:
        self.socket.send(json.dumps(payload, ensure_ascii=False))

    def _recv_json(self) -> dict[str, Any]:
        message = self.socket.recv()
        if isinstance(message, bytes):
            raise RuntimeError("MOSS service returned unexpected binary data")
        payload = json.loads(message)
        if not isinstance(payload, dict):
            raise RuntimeError("MOSS service returned a non-object message")
        if payload.get("type") == "error":
            raise RuntimeError(f"MOSS service error: {payload.get('message', payload)}")
        return payload

    def _accept(self, payload: dict[str, Any]) -> None:
        if payload.get("type") != "output":
            return
        self._output_chunks.append(str(payload.get("text", "")))
        joined = "".join(self._output_chunks)
        if "<|round_end|>" not in joined and "<|silence|>" not in joined:
            return
        decision = parse_moss_output(joined, self._latest_timestamp)
        if decision.kind == DecisionKind.RESPOND:
            self._pending_event = None
        self._decisions.append(decision)
        self._output_chunks.clear()

    def _receive_until(self, expected: str) -> None:
        while True:
            payload = self._recv_json()
            self._accept(payload)
            if payload.get("type") == "session_end":
                self._ended = True
                return
            if payload.get("type") == expected:
                return

    def _drain_available(self) -> None:
        if self.socket is None:
            return
        previous_timeout = self.socket.gettimeout()
        self.socket.settimeout(0.0)
        try:
            while True:
                try:
                    payload = self._recv_json()
                    self._accept(payload)
                    if payload.get("type") == "session_end":
                        self._ended = True
                        break
                except (TimeoutError, BlockingIOError):
                    break
                except Exception as exc:
                    if exc.__class__.__name__ in {
                        "WebSocketTimeoutException",
                        "WebSocketConnectionClosedException",
                    }:
                        break
                    raise
        finally:
            self.socket.settimeout(previous_timeout)

    def start(self, task: str, *, session_id: str | None = None) -> None:
        del session_id  # The official protocol scopes a session to its connection.
        if self.socket is not None:
            raise RuntimeError("MOSS realtime session is already started")
        self.task = task
        self._ended = False
        self.socket = self._connect()
        self._send_json(
            {
                "type": "start",
                "prompt": task,
                "frame_queue_size": self.frame_queue_size,
                "max_tokens_per_second": self.max_tokens_per_turn,
                "max_new_tokens": 4096,
                "do_sample": False,
                "repetition_penalty": 1.0,
            }
        )
        self._receive_until("ready")

    def push_event(self, event: InteractionEvent) -> None:
        if self.socket is None:
            raise RuntimeError("start() must be called before push_event()")
        if event.text.strip():
            self.task = event.text.strip()
            self._pending_event = self.task
            # Bind a runtime event to the exact next visual timestamp.  The
            # official service exposes push_prompt_frame for this purpose;
            # sending prompt and frame separately allows an asynchronous old
            # frame to be decoded under the new instruction.
            self._pending_frame_prompt = self.task
        self._latest_timestamp = max(self._latest_timestamp, event.timestamp)

    def push_frame(self, frame: Frame) -> None:
        if self.socket is None:
            raise RuntimeError("start() must be called before push_frame()")
        if self._ended:
            return
        self._latest_timestamp = frame.timestamp
        frame_metadata = {"type": "frame", "timestamp": frame.timestamp}
        if self._pending_frame_prompt:
            frame_metadata["prompt"] = self._pending_frame_prompt
            self._pending_frame_prompt = None
        self._send_json(frame_metadata)
        data = _image_bytes(frame.image)
        try:
            import websocket

            self.socket.send(data, opcode=websocket.ABNF.OPCODE_BINARY)
        except (ImportError, TypeError):
            self.socket.send(data)
        self._receive_until("frame_ack")
        self._drain_available()

    def poll(self) -> list[ControllerDecision]:
        self._drain_available()
        rows = list(self._decisions)
        self._decisions.clear()
        return rows

    def close(self) -> None:
        if self.socket is not None:
            try:
                self._send_json({"type": "stop"})
                # The service acknowledges before its model worker has fully
                # drained. Waiting for that acknowledgement avoids closing the
                # TCP socket before input_loop consumes the stop command.
                self._receive_until("stopping")
            except Exception:
                pass
            self.socket.close()
            self.socket = None
        self._output_chunks.clear()
        self._decisions.clear()

    def reset_remote(self, timeout: float = 40.0) -> None:
        """Wait until the single-session official service releases its lock."""

        self.close()
        health_url = re.sub(r"^ws", "http", self.service_url).split("/v1/", 1)[0] + "/health"
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(health_url, timeout=2.0) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                if payload.get("session_active") is False:
                    return
            except Exception:
                pass
            time.sleep(0.1)
        raise TimeoutError(f"MOSS service did not release its active session within {timeout}s")
