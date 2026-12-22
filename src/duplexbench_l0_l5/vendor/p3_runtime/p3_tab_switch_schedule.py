"""Deterministic runtime tab-switch conditions for P3 dual-task episodes."""

from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass, field
from typing import Iterable


TASK_KEYS = ("task_a", "task_b")
RUN_CONDITIONS = ("autonomous", "single_switch", "multi_switch")
MIN_SWITCH_GAP = 2
MAX_SWITCH_GAP = 4


def _stable_seed(episode_id: str, seed: int, namespace: str) -> int:
    material = f"{episode_id}:{seed}:{namespace}".encode("utf-8")
    return int.from_bytes(hashlib.sha256(material).digest()[:8], "big")


def opposite_task(task_key: str) -> str:
    if task_key not in TASK_KEYS:
        raise ValueError(f"task_key must be one of {TASK_KEYS}, got {task_key!r}")
    return "task_b" if task_key == "task_a" else "task_a"


@dataclass
class P3TabSwitchSchedule:
    """A paired, reproducible initial focus and external switch schedule."""

    condition: str
    episode_id: str
    seed: int
    max_rounds: int
    initial_task: str
    switch_points: tuple[int, ...]
    fired_points: list[int] = field(default_factory=list)

    @classmethod
    def create(
        cls,
        *,
        condition: str,
        episode_id: str,
        seed: int,
        max_rounds: int,
    ) -> "P3TabSwitchSchedule":
        if condition not in RUN_CONDITIONS:
            raise ValueError(f"condition must be one of {RUN_CONDITIONS}, got {condition!r}")
        if max_rounds <= 0:
            raise ValueError("max_rounds must be positive")

        initial_rng = random.Random(_stable_seed(episode_id, seed, "initial_tab"))
        initial_task = TASK_KEYS[initial_rng.randrange(len(TASK_KEYS))]
        points: list[int] = []
        if condition != "autonomous":
            switch_rng = random.Random(_stable_seed(episode_id, seed, "tab_switches"))
            cursor = 0
            for _ in range(3):
                cursor += switch_rng.randint(MIN_SWITCH_GAP, MAX_SWITCH_GAP)
                if cursor >= max_rounds:
                    break
                points.append(cursor)
            if condition == "single_switch":
                points = points[:1]
            if not points:
                raise ValueError(
                    f"max_rounds={max_rounds} is too small for condition={condition}"
                )
        return cls(
            condition=condition,
            episode_id=episode_id,
            seed=seed,
            max_rounds=max_rounds,
            initial_task=initial_task,
            switch_points=tuple(points),
        )

    def pop_due_switch(
        self, *, browser_action_count: int, unfinished_tasks: Iterable[str]
    ) -> int | None:
        """Consume one due switch while both task goals remain unfinished."""
        if set(unfinished_tasks) != set(TASK_KEYS):
            return None
        next_index = len(self.fired_points)
        if next_index >= len(self.switch_points):
            return None
        point = self.switch_points[next_index]
        if browser_action_count < point:
            return None
        self.fired_points.append(point)
        return point

    def as_dict(self) -> dict[str, object]:
        return {
            "condition": self.condition,
            "seed": self.seed,
            "initial_task": self.initial_task,
            "switch_points": list(self.switch_points),
            "fired_points": list(self.fired_points),
            "unit": "successful_task_browser_actions",
        }
