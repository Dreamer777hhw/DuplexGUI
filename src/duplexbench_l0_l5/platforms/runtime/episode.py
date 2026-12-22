"""Episode lifecycle shared by all benchmark scenarios."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .artifacts import EpisodeArtifacts
from .contracts import RuntimePolicy
from .environment import EnvironmentPreparationError, WebArenaEnvironment


@dataclass
class EpisodeRuntime:
    episode_id: str
    scenario: str
    output_dir: Path
    sites: tuple[str, ...]
    environment: WebArenaEnvironment
    policy: RuntimePolicy = field(default_factory=RuntimePolicy)
    started_at: float = field(default_factory=time.time)
    reset_audits: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.sites = tuple(sorted(set(self.sites)))
        self.artifacts = EpisodeArtifacts(self.output_dir)

    def prepare(self, *, clear: Iterable[str] = ()) -> list[dict[str, Any]]:
        self.artifacts.prepare(clear=clear)
        try:
            self.reset_audits = self.environment.prepare(self.sites, self.policy)
        except EnvironmentPreparationError as exc:
            self.reset_audits = list(exc.details.get("reset_audits", []))
            self.artifacts.write_reset_audit(self.reset_audits)
            raise
        self.artifacts.write_reset_audit(self.reset_audits)
        return self.reset_audits

    async def prepare_async(
        self, *, clear: Iterable[str] = ()
    ) -> list[dict[str, Any]]:
        self.artifacts.prepare(clear=clear)
        try:
            self.reset_audits = await self.environment.prepare_async(
                self.sites, self.policy
            )
        except EnvironmentPreparationError as exc:
            self.reset_audits = list(exc.details.get("reset_audits", []))
            self.artifacts.write_reset_audit(self.reset_audits)
            raise
        self.artifacts.write_reset_audit(self.reset_audits)
        return self.reset_audits

    def run_meta(self, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        result: dict[str, Any] = {
            "schema_version": "duplexbench.runtime.v1",
            "episode_id": self.episode_id,
            "scenario": self.scenario,
            "runtime_policy": self.policy.to_dict(),
            "sites": list(self.sites),
            "reset_audits": self.reset_audits,
            "seconds": round(time.time() - self.started_at, 2),
        }
        if extra:
            result.update(extra)
        return result
