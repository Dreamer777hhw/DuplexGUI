"""Shared I/O rules for L0-conditioned platform L2 candidate compilers."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


def load_successful_controls(
    path: Path, *, reject_infrastructure_error: bool = True
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Read only explicitly assessed, passed L0 controls; never infer success."""
    document = json.loads(path.read_text())
    results = document.get("results")
    if not isinstance(results, list):
        raise ValueError(f"L0 control summary must contain a results list: {path}")
    controls: dict[str, dict[str, Any]] = {}
    for row in results:
        if row.get("assessed") is not True or row.get("passed") is not True:
            continue
        if reject_infrastructure_error and row.get("infrastructure_error"):
            continue
        task_id = row.get("task_id")
        if task_id is None:
            raise ValueError(f"assessed-successful L0 row has no task_id: {path}")
        key = str(task_id)
        if key in controls:
            raise ValueError(f"duplicate successful L0 task_id {key}: {path}")
        controls[key] = row
    return document, controls


def require_empty_output(path: Path) -> None:
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise ValueError(f"refusing to overwrite non-empty output directory: {path}")


def write_episode_jsonl(path: Path, episodes: list[dict[str, Any]]) -> str:
    """Write one canonical episode per line in stable episode_id order."""
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(episodes, key=lambda row: str(row.get("episode_id", "")))
    payload = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in ordered)
    path.write_text(payload)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()
