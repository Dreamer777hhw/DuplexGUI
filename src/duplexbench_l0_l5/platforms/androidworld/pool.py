"""Deterministic AndroidWorld task-pool and control-conditioning utilities."""

from __future__ import annotations

import json
from pathlib import Path
import random
from typing import Any, Iterable

from .client import AndroidWorldClient, AndroidWorldTask


def deterministic_task_order(
    tasks: Iterable[AndroidWorldTask], seed: int = 42
) -> list[AndroidWorldTask]:
    ordered = sorted(tasks, key=lambda task: task.task_id)
    random.Random(seed).shuffle(ordered)
    return ordered


def export_task_pool(
    client: AndroidWorldClient,
    *,
    seed: int = 42,
    n_task_combinations: int = 1,
) -> list[AndroidWorldTask]:
    client.health()
    client.reinitialize_suite(seed=seed, n_task_combinations=n_task_combinations)
    tasks = []
    for task_type in client.task_types():
        for task_idx in range(client.task_length(task_type)):
            tasks.append(client.task(task_type, task_idx, seed=seed))
    return deterministic_task_order(tasks, seed)


def write_task_pool(path: Path, tasks: Iterable[AndroidWorldTask]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(
        "".join(
            json.dumps(task.to_dict(), ensure_ascii=False) + "\n" for task in tasks
        ),
        encoding="utf-8",
    )
    temporary.replace(path)


def _successful_control_ids(control_results: Iterable[dict[str, Any]]) -> set[str]:
    successful = set()
    for row in control_results:
        if row.get("assessed") is True and row.get("passed") is True:
            successful.add(str(row["task_id"]))
    return successful


def build_success_conditioned_cohorts(
    tasks: Iterable[AndroidWorldTask],
    control_results: Iterable[dict[str, Any]],
    *,
    p1_eligible_ids: set[str],
    p1_count: int = 50,
    p2_count: int = 50,
    p3_base_count: int = 50,
    seed: int = 42,
) -> dict[str, list[AndroidWorldTask]]:
    """Apply DuplexBench's P1/P2/P3 denominator contract.

    P1 and P3 draw only from officially assessed original-task successes.
    P1 additionally needs platform-specific update compilation eligibility.
    P2 is sampled directly and must not use the control-success gate.
    P3 pairing compatibility is deliberately left to its later platform
    compiler; this function freezes only the required successful base tasks.
    """

    ordered = deterministic_task_order(tasks, seed)
    if len(ordered) < p2_count:
        raise ValueError(f"P2 requires {p2_count} direct tasks; only {len(ordered)} exist")
    successful = _successful_control_ids(control_results)
    p1_candidates = [
        task
        for task in ordered
        if task.task_id in successful and task.task_id in p1_eligible_ids
    ]
    p3_candidates = [task for task in ordered if task.task_id in successful]
    if len(p1_candidates) < p1_count:
        raise ValueError(
            f"P1 requires {p1_count} compiled original-success tasks; "
            f"only {len(p1_candidates)} qualify"
        )
    if len(p3_candidates) < p3_base_count:
        raise ValueError(
            f"P3 requires {p3_base_count} original-success tasks; "
            f"only {len(p3_candidates)} qualify"
        )
    return {
        "p1": p1_candidates[:p1_count],
        "p2": ordered[:p2_count],
        "p3_base": p3_candidates[:p3_base_count],
    }
