"""Standard WebArena environment lifecycle."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from .contracts import InfrastructureError, RuntimePolicy, RuntimeStage


Resetter = Callable[..., dict[str, Any]]


class EnvironmentPreparationError(InfrastructureError):
    pass


@dataclass
class WebArenaEnvironment:
    """Restores all sites required by one episode and records every result."""

    config: dict[str, Any]
    resetter: Resetter

    def prepare(
        self, sites: Iterable[str], policy: RuntimePolicy
    ) -> list[dict[str, Any]]:
        unique_sites = sorted(set(sites))
        if not unique_sites:
            raise EnvironmentPreparationError("episode requires at least one site")
        if policy.skip_reset:
            return [
                {
                    "site": site,
                    "strategy": "skipped",
                    "database_restored_from_image": False,
                    "success": True,
                    "diagnostic_only": True,
                }
                for site in unique_sites
            ]

        audits: list[dict[str, Any]] = []
        for site in unique_sites:
            try:
                audit = self.resetter(
                    site,
                    self.config,
                    strategy=policy.reset_strategy,
                )
                if not isinstance(audit, dict):
                    raise TypeError("resetter must return an audit object")
                audits.append(audit)
                if audit.get("success") is not True:
                    raise RuntimeError("reset audit did not confirm success")
                if (
                    policy.profile.value == "formal"
                    and audit.get("database_restored_from_image") is not True
                ):
                    raise RuntimeError(
                        "formal reset audit did not confirm database image restoration"
                    )
            except Exception as exc:
                if not audits or audits[-1].get("site") != site:
                    audits.append(
                        {
                            "site": site,
                            "strategy": policy.reset_strategy,
                            "success": False,
                        }
                    )
                audits[-1]["success"] = False
                audits[-1]["error"] = f"{type(exc).__name__}: {exc}"
                raise EnvironmentPreparationError(
                    f"failed to prepare WebArena site {site}: {type(exc).__name__}: {exc}",
                    stage=RuntimeStage.PREPARE,
                    details={"reset_audits": audits},
                ) from exc
        return audits

    async def prepare_async(
        self, sites: Iterable[str], policy: RuntimePolicy
    ) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self.prepare, sites, policy)
