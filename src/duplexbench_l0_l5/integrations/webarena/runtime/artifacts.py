"""Canonical artifact writer for benchmark episodes."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable


CORE_ARTIFACTS = (
    "agent_response.json",
    "trajectory.json",
    "run_meta.json",
    "reset_audit.json",
)


@dataclass(frozen=True)
class EpisodeArtifacts:
    """Owns one episode directory and writes JSON atomically."""

    directory: Path

    def prepare(self, *, clear: Iterable[str] = ()) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        for name in clear:
            path = self.path(name)
            if path.is_file():
                path.unlink()

    def path(self, name: str) -> Path:
        if Path(name).name != name:
            raise ValueError(f"artifact name must be a filename, got {name!r}")
        return self.directory / name

    def write_json(self, name: str, value: Any) -> Path:
        path = self.path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.tmp")
        temporary.write_text(
            json.dumps(value, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temporary.replace(path)
        return path

    def write_text(self, name: str, value: str) -> Path:
        path = self.path(name)
        temporary = path.with_name(f".{path.name}.tmp")
        temporary.write_text(value, encoding="utf-8")
        temporary.replace(path)
        return path

    def write_reset_audit(self, audits: list[dict[str, Any]]) -> Path:
        return self.write_json("reset_audit.json", audits)

    def write_core(
        self,
        *,
        agent_response: dict[str, Any],
        trajectory: list[dict[str, Any]],
        run_meta: dict[str, Any],
    ) -> None:
        self.write_json("agent_response.json", agent_response)
        self.write_json("trajectory.json", trajectory)
        self.write_json("run_meta.json", run_meta)
