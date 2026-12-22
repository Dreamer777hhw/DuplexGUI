"""Self-contained DuplexBench L0-L5 compiler, runtime, and evaluator.

The public helpers are loaded lazily so a platform-specific adapter does not
pull WebArena/Playwright dependencies into AndroidWorld or OSWorld.
"""

from __future__ import annotations

from typing import Any


__all__ = ["build_conditioned_cohorts", "evaluate_episode", "run_episode"]


def __getattr__(name: str) -> Any:
    if name == "build_conditioned_cohorts":
        from .cohorts import build_conditioned_cohorts

        return build_conditioned_cohorts
    if name == "evaluate_episode":
        from .evaluator import evaluate_episode

        return evaluate_episode
    if name == "run_episode":
        from .runner import run_episode

        return run_episode
    raise AttributeError(name)
