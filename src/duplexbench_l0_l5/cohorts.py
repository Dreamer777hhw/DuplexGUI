from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Iterable

LEVELS = ("L0", "L1", "L2", "L3", "L4", "L5")


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows))


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def passed(row: dict[str, Any]) -> bool:
    for key in ("passed", "model_passed", "success", "final_success"):
        if key in row:
            return row[key] is True
    raise ValueError(f"control result has no success field: {row}")


def base_id(row: dict[str, Any]) -> str:
    value = row.get("base_task_id", row.get("task_id"))
    if value is None and isinstance(row.get("source"), dict):
        value = row["source"].get("base_task_id", row["source"].get("task_id"))
    if value is None:
        raise ValueError(f"row has no base task identifier: {row}")
    return str(value)


def control_requirements(row: dict[str, Any]) -> set[str]:
    values = row.get("control_task_ids")
    if values is None:
        return {base_id(row)}
    if not isinstance(values, list) or not values:
        raise ValueError(f"invalid control_task_ids: {values!r}")
    return {str(value) for value in values}


def validate_pool(episodes: list[dict[str, Any]]) -> None:
    seen: set[str] = set()
    l0: set[str] = set()
    for row in episodes:
        if row.get("schema_version") != "duplexbench.l0l5.episode.v1":
            raise ValueError(f"unsupported episode schema: {row.get('schema_version')}")
        if row.get("level") not in LEVELS:
            raise ValueError(f"invalid level: {row.get('level')}")
        episode_id = str(row.get("episode_id") or "")
        if not episode_id or episode_id in seen:
            raise ValueError(f"missing or duplicate episode_id: {episode_id!r}")
        seen.add(episode_id)
        if row["level"] == "L0":
            l0.add(base_id(row))
    missing = sorted(set().union(*(control_requirements(row) for row in episodes)) - l0)
    if missing:
        raise ValueError(f"variants lack paired L0 controls: {missing[:20]}")


def build_conditioned_cohorts(
    episodes: list[dict[str, Any]],
    control_results: dict[str, list[dict[str, Any]]],
) -> tuple[dict[str, dict[str, list[dict[str, Any]]]], set[str]]:
    validate_pool(episodes)
    pool_ids = {base_id(row) for row in episodes if row["level"] == "L0"}
    gates: dict[str, set[str]] = {}
    for model, rows in control_results.items():
        result_ids = {base_id(row) for row in rows}
        unknown = result_ids - pool_ids
        if unknown:
            raise ValueError(f"{model} control results contain unknown tasks: {sorted(unknown)[:20]}")
        gates[model] = {base_id(row) for row in rows if passed(row)}
    common = set.intersection(*gates.values()) if gates else set()
    cohorts: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for model, gate in gates.items():
        cohorts[model] = {
            level: [
                row for row in episodes
                if row["level"] == level and control_requirements(row) <= gate
            ]
            for level in LEVELS[1:]
        }
    return cohorts, common


def materialize(
    episodes_path: Path,
    result_paths: dict[str, Path],
    output: Path,
) -> dict[str, Any]:
    if output.exists() and any(output.iterdir()):
        raise ValueError(f"refusing non-empty output: {output}")
    output.mkdir(parents=True, exist_ok=True)
    episodes = read_jsonl(episodes_path)
    results = {name: read_jsonl(path) for name, path in result_paths.items()}
    cohorts, common = build_conditioned_cohorts(episodes, results)
    artifacts: dict[str, str] = {}
    for model, by_level in cohorts.items():
        for level, rows in by_level.items():
            path = output / "per_model" / model / f"{level}.jsonl"
            write_jsonl(path, rows)
            artifacts[str(path.relative_to(output))] = file_hash(path)
    for level in LEVELS[1:]:
        rows = [
            row for row in episodes
            if row["level"] == level and control_requirements(row) <= common
        ]
        path = output / "common_intersection" / f"{level}.jsonl"
        write_jsonl(path, rows)
        artifacts[str(path.relative_to(output))] = file_hash(path)
    manifest = {
        "schema_version": "duplexbench.l0l5.cohorts.v1",
        "fixed_pool": str(episodes_path),
        "fixed_pool_sha256": file_hash(episodes_path),
        "models": {
            model: {
                "control_results": str(result_paths[model]),
                "control_results_sha256": file_hash(result_paths[model]),
                "l0_attempted": len(results[model]),
                "l0_passed": sum(passed(row) for row in results[model]),
                "conditional_counts": {level: len(rows) for level, rows in cohorts[model].items()},
            }
            for model in sorted(results)
        },
        "common_intersection_base_tasks": len(common),
        "comparison_set": sorted(results),
        "artifacts": artifacts,
    }
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    return manifest
