from __future__ import annotations

import base64
import hashlib
import time
import wave
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

import requests


@dataclass(frozen=True)
class ASRResult:
    text: str
    language: str | None
    latency_ms: int
    audio_duration_ms: int
    audio_sha256: str
    model: str
    protocol: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def clean_qwen3_asr_text(raw: str) -> str:
    text = raw or ""
    marker = text.rfind("<asr_text>")
    if marker >= 0:
        text = text[marker + len("<asr_text>"):]
    return text.replace("</asr_text>", "").strip()


def wav_duration_ms(path: Path) -> int:
    with wave.open(str(path), "rb") as wav:
        return round(1000 * wav.getnframes() / wav.getframerate())


class Qwen3ASRClient:
    """OpenAI-compatible Qwen3-ASR client; audio is the sole semantic input."""

    def __init__(self, base_url: str, model: str = "qwen3-asr", *, api_key: str = "local",
                 protocol: Literal["transcriptions", "chat"] = "transcriptions", timeout: float = 180) -> None:
        if protocol not in {"transcriptions", "chat"}:
            raise ValueError("ASR protocol must be 'transcriptions' or 'chat'")
        self.base_url = base_url.rstrip("/")
        self.model, self.api_key, self.protocol, self.timeout = model, api_key, protocol, timeout

    def transcribe(self, audio_path: str | Path, language: str | None = None) -> ASRResult:
        path = Path(audio_path)
        audio = path.read_bytes()
        started = time.monotonic_ns()
        headers = {"Authorization": f"Bearer {self.api_key}"}
        if self.protocol == "transcriptions":
            data = {"model": self.model}
            if language:
                data["language"] = language
            response = requests.post(f"{self.base_url}/audio/transcriptions", headers=headers,
                                     files={"file": (path.name, audio, "audio/wav")}, data=data, timeout=self.timeout)
            response.raise_for_status()
            payload = response.json()
            raw = str(payload.get("text") or "")
            detected = payload.get("language") or language
        else:
            body = {"model": self.model, "messages": [{"role": "user", "content": [
                {"type": "input_audio", "input_audio": {"data": base64.b64encode(audio).decode("ascii"), "format": "wav"}},
                {"type": "text", "text": "Transcribe the audio."}]}], "temperature": 0.0, "max_tokens": 256}
            response = requests.post(f"{self.base_url}/chat/completions", headers={**headers, "Content-Type": "application/json"},
                                     json=body, timeout=self.timeout)
            response.raise_for_status()
            payload = response.json()
            raw = str(payload["choices"][0]["message"].get("content") or "")
            detected = language
        text = clean_qwen3_asr_text(raw)
        if not text:
            raise RuntimeError("Qwen3-ASR returned an empty transcript")
        return ASRResult(text, detected, round((time.monotonic_ns() - started) / 1_000_000),
                         wav_duration_ms(path), hashlib.sha256(audio).hexdigest(), self.model, self.protocol)
