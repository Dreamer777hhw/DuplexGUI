"""Provider-independent contracts for the fixed GUI executor."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol


@dataclass(frozen=True)
class GuiObservation:
    """One model-facing browser observation.

    ``text`` is optional grounding context such as an accessibility tree or the
    current numbered element list. ``screenshot`` is the primary visual input
    and may be bytes, a local path, or an already encoded/remote URL.
    """

    text: str
    screenshot: bytes | str | Path | None = None
    mime_type: str = "image/jpeg"
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def is_visual(self) -> bool:
        return self.screenshot is not None

    def image_url(self) -> str | None:
        if self.screenshot is None:
            return None
        if isinstance(self.screenshot, str) and self.screenshot.startswith(
            ("data:", "http://", "https://")
        ):
            return self.screenshot
        if isinstance(self.screenshot, bytes):
            data = self.screenshot
        else:
            data = Path(self.screenshot).read_bytes()
        encoded = base64.b64encode(data).decode("ascii")
        return f"data:{self.mime_type};base64,{encoded}"


@dataclass(frozen=True)
class GuiActionRequest:
    """A fully specified, paradigm-independent GUI model request."""

    prompt: str
    operation: str
    observation: GuiObservation
    action_space: str = "browser"
    response_schema: dict[str, Any] | None = None
    system_prompt: str | None = None
    benchmark_prompt: str = ""
    benchmark_level: str = ""
    conversation_mode: bool = False
    user_messages: tuple[str, ...] = ()
    wire_api: str = "chat"
    max_output_tokens: int = 900
    timeout: float = 180


@dataclass(frozen=True)
class GuiActionResult:
    """Normalized output of a GUI executor."""

    action: dict[str, Any]
    raw_text: str
    provider_payload: dict[str, Any] = field(default_factory=dict)


class GuiExecutor(Protocol):
    """The only model-facing interface used by benchmark runners."""

    model: str

    def execute(self, request: GuiActionRequest) -> GuiActionResult: ...
