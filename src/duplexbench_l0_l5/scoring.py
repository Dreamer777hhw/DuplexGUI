from __future__ import annotations

from collections import defaultdict
from typing import Any

from .cohorts import LEVELS, base_id, control_requirements, passed


def summarize(
    episodes: list[dict[str, Any]],
    results: list[dict[str, Any]],
) -> dict[str, Any]:
    episode_by_id = {row["episode_id"]: row for row in episodes}
    result_by_id = {row["episode_id"]: row for row in results}
    missing = sorted(set(episode_by_id) - set(result_by_id))
    l0_gate = {
        base_id(episode_by_id[episode_id])
        for episode_id, result in result_by_id.items()
        if episode_id in episode_by_id
        and episode_by_id[episode_id]["level"] == "L0"
        and passed(result)
    }
    by_level: dict[str, Any] = {}
    for level in LEVELS:
        level_episodes = [row for row in episodes if row["level"] == level]
        attempted = [row for row in level_episodes if row["episode_id"] in result_by_id]
        successes = sum(passed(result_by_id[row["episode_id"]]) for row in attempted)
        conditioned = [row for row in attempted if control_requirements(row) <= l0_gate]
        conditional_successes = sum(
            passed(result_by_id[row["episode_id"]]) for row in conditioned
        )
        by_level[level] = {
            "fixed_total": len(level_episodes),
            "attempted": len(attempted),
            "successes": successes,
            "unconditional_success": successes / len(level_episodes) if level_episodes else None,
            "l0_conditioned_total": len(conditioned),
            "l0_conditioned_successes": conditional_successes,
            "l0_conditioned_success": conditional_successes / len(conditioned) if conditioned else None,
        }
    diagnostics: dict[str, list[float]] = defaultdict(list)
    for result in results:
        for key in (
            "semantic_evidence_latency_ms",
            "speech_end_latency_ms",
            "preemption_overshoot_ms",
            "stale_intent_action_count",
        ):
            value = result.get(key)
            if isinstance(value, (int, float)):
                diagnostics[key].append(float(value))
    return {
        "schema_version": "duplexbench.l0l5.summary.v1",
        "l0_coverage": len(l0_gate) / sum(row["level"] == "L0" for row in episodes),
        "l0_passed_base_tasks": len(l0_gate),
        "levels": by_level,
        "missing_episode_ids": missing,
        "diagnostic_means": {
            key: sum(values) / len(values) for key, values in diagnostics.items()
        },
    }
