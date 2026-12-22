"""Browser recording configuration shared by Playwright and BrowserGym."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class BrowserRecordingSpec:
    output_dir: Path
    headers: dict[str, str] = field(default_factory=dict)
    viewport_width: int = 1280
    viewport_height: int = 800
    har_filename: str = "network.har"
    har_content: str = "embed"

    @property
    def har_path(self) -> Path:
        return self.output_dir / self.har_filename

    def playwright_kwargs(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "viewport": {
                "width": self.viewport_width,
                "height": self.viewport_height,
            },
            "record_har_path": str(self.har_path),
            "record_har_content": self.har_content,
        }
        if self.headers:
            result["extra_http_headers"] = self.headers
        return result

    def browsergym_context_kwargs(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "record_har_path": str(self.har_path),
            "record_har_content": self.har_content,
        }
        if self.headers:
            result["extra_http_headers"] = self.headers
        return result
