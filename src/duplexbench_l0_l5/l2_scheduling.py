"""Action-boundary placement for L2 updates."""

from __future__ import annotations

import math


def random_action_boundary(task_id: str, episode_id: str, steps: int, *, seed: int = 42) -> int:
    """Choose the interior boundary nearest to 60% L0 progress.

    Task, episode, and seed parameters remain accepted for compiler API
    compatibility; placement is now determined only by the L0 action count.
    """
    if steps < 2:
        raise ValueError("L2 insertion requires at least two L0 control actions")
    return min(steps - 1, max(1, math.floor(steps * 0.6 + 0.5)))
