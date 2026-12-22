"""Native transports for the JoyAI and MOSS realtime paradigms."""

from __future__ import annotations

import base64
import json
import os
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any

import requests


@dataclass(frozen=True)
class RealtimeDecision:
    kind: str
    text: str = ""
    raw: Any = None


def parse_joyai(payload: dict[str, Any]) -> RealtimeDecision:
    interaction = payload.get("interaction")
    if isinstance(interaction, dict):
        kind = str(interaction.get("action", "")).casefold()
        kind = {"silence": "wait", "response": "respond", "delegation": "delegate"}.get(kind, kind)
        if kind == "delegate":
            # vLLM-Omni separates the spoken acknowledgement (`text`) from
            # the actual background-agent instruction (`delegated_question`).
            # Passing the acknowledgement made the GUI worker execute e.g.
            # "Let me check that" instead of the user's WebArena task.
            decision_text = (
                interaction.get("delegated_question")
                or interaction.get("delegation")
                or interaction.get("text")
                or ""
            )
        else:
            decision_text = interaction.get("text", "") or ""
        return RealtimeDecision(kind, str(decision_text).strip(), payload)
    content = str(payload.get("choices", [{}])[0].get("message", {}).get("content", "") or "").strip()
    lower = content.casefold()
    for marker, kind in (("</silence>", "wait"), ("</delegation>", "delegate"),
                         ("</delegate>", "delegate"), ("</response>", "respond")):
        if marker in lower:
            return RealtimeDecision(kind, "" if kind == "wait" else content[lower.index(marker) + len(marker):].strip(), payload)
    return RealtimeDecision("error", content, payload)


class JoyAIController:
    """One official JoyAI streaming session; roughly one screenshot per tick."""

    def __init__(self) -> None:
        self.base_url = os.getenv("DUPLEXBENCH_JOYAI_BASE_URL", "http://127.0.0.1:8070/v1").rstrip("/")
        self.model = os.getenv("DUPLEXBENCH_JOYAI_MODEL", "JoyAI-VL-Interaction-Preview")
        self.timeout = float(os.getenv("DUPLEXBENCH_JOYAI_TIMEOUT", "180"))
        self.http = requests.Session()
        self.session_id = ""
        self.task = ""
        self.pending = ""
        self.benchmark_prompt = ""

    def start(self, task: str, benchmark_prompt: str = "") -> None:
        self.task = task
        self.benchmark_prompt = benchmark_prompt.strip()
        self.pending = (
            "CURRENT TASK:\n" + task
            + ("\n\n" + self.benchmark_prompt if self.benchmark_prompt else "")
        )
        self.session_id = f"duplexbench-{uuid.uuid4().hex}"

    def decide(self, image: bytes, events: list[str]) -> RealtimeDecision:
        if events:
            self.pending = (
                "CURRENT TASK:\n" + self.task
                + ("\n\n" + self.benchmark_prompt if self.benchmark_prompt else "")
                + "\n\nNEW USER EVENT:\n" + "\n".join(events)
            )
        content: list[dict[str, Any]] = []
        if self.pending:
            content.append({"type": "text", "text": self.pending})
        content.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(image).decode("ascii")}})
        response = self.http.post(
            f"{self.base_url}/chat/completions",
            headers={"x-streaming-session": self.session_id, "x-session-id": self.session_id},
            json={"model": self.model, "messages": [{"role": "user", "content": content}],
                  "stream": False, "user": self.session_id,
                  "metadata": {"frame_timestamp": time.monotonic()}}, timeout=self.timeout)
        response.raise_for_status()
        self.pending = ""
        return parse_joyai(response.json())

    def close(self) -> None:
        for path in ("/streaming/reset", "/reset"):
            try:
                if self.http.post(f"{self.base_url}{path}", json={"session_id": self.session_id}, timeout=10).ok:
                    break
            except requests.RequestException:
                pass
        self.http.close()


MOSS_TOKENS = re.compile(r"<\|(?:round_start|round_end|response|assistant|silence)\|>|<go>")


def parse_moss(text: str) -> RealtimeDecision:
    cleaned = MOSS_TOKENS.sub("", text).strip()
    return RealtimeDecision("respond" if cleaned else "wait", cleaned, text)


class MossController:
    """One connection to the official standalone MOSS-VL-Realtime service."""

    def __init__(self) -> None:
        self.url = os.getenv("DUPLEXBENCH_MOSS_WS_URL", "ws://127.0.0.1:8071/v1/realtime")
        self.timeout = float(os.getenv("DUPLEXBENCH_MOSS_TIMEOUT", "180"))
        self.socket: Any = None
        self.pending_prompt = ""
        self.ended = False
        self.started_at = 0.0
        self.last_timestamp = -0.001

    def _recv_until(self, expected: str) -> list[str]:
        chunks = []
        while True:
            payload = json.loads(self.socket.recv())
            if payload.get("type") == "error":
                raise RuntimeError(str(payload))
            if payload.get("type") == "output":
                chunks.append(str(payload.get("text", "")))
            if payload.get("type") == "session_end":
                self.ended = True
                return chunks
            if payload.get("type") == expected:
                return chunks

    def start(self, task: str) -> None:
        import websocket
        self.socket = websocket.create_connection(self.url, timeout=self.timeout)
        self.ended = False
        self.started_at = time.monotonic()
        self.last_timestamp = -0.001
        self.socket.send(json.dumps({"type": "start", "prompt": task, "frame_queue_size": 256,
                                     "max_tokens_per_second": 12, "max_new_tokens": 4096,
                                     "do_sample": False, "repetition_penalty": 1.0}))
        self._recv_until("ready")

    def decide(self, image: bytes, events: list[str]) -> RealtimeDecision:
        if self.ended:
            return RealtimeDecision("end", raw={"type": "session_end"})
        if events:
            self.pending_prompt = "\n".join(events)
        timestamp = max(time.monotonic() - self.started_at, self.last_timestamp + 0.001)
        self.last_timestamp = timestamp
        meta: dict[str, Any] = {"type": "frame", "timestamp": timestamp}
        if self.pending_prompt:
            meta["prompt"] = self.pending_prompt
            self.pending_prompt = ""
        try:
            self.socket.send(json.dumps(meta))
        except (BrokenPipeError, OSError):
            self.ended = True
            return RealtimeDecision("end", raw={"type": "session_end", "transport": "closed"})
        try:
            import websocket
            self.socket.send(image, opcode=websocket.ABNF.OPCODE_BINARY)
        except TypeError:
            self.socket.send(image)
        except (BrokenPipeError, OSError):
            self.ended = True
            return RealtimeDecision("end", raw={"type": "session_end", "transport": "closed"})
        text = "".join(self._recv_until("frame_ack"))
        decision = parse_moss(text)
        if self.ended and decision.kind == "wait":
            return RealtimeDecision("end", raw={"type": "session_end", "output": text})
        return decision

    def close(self) -> None:
        if self.socket is None:
            return
        try:
            self.socket.send(json.dumps({"type": "stop"}))
            self._recv_until("stopping")
        except Exception:
            pass
        self.socket.close()
        self.socket = None
