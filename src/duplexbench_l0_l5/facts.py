from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any


TITLE = re.compile(r"RootWebArea\s+(['\"])(.*?)\1")


def load_control_summary(path: Path) -> list[dict[str, Any]]:
    payload = json.loads(path.read_text())
    rows = payload.get("results")
    if not isinstance(rows, list):
        raise ValueError(f"control summary lacks results: {path}")
    return rows


def successful_controls(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [row for row in rows if row.get("assessed") is True and row.get("passed") is True]


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def extract_trace_facts(result: dict[str, Any]) -> dict[str, Any]:
    artifact_value = result.get("_artifact_dir")
    if not artifact_value:
        raise ValueError(f"successful control lacks _artifact_dir: task={result.get('task_id')}")
    artifact = Path(artifact_value)
    trajectory_path = artifact / "trajectory.json"
    if not trajectory_path.is_file():
        raise FileNotFoundError(trajectory_path)
    trajectory = json.loads(trajectory_path.read_text())
    if not isinstance(trajectory, list) or not trajectory:
        raise ValueError(f"empty trajectory: {trajectory_path}")
    observations = []
    for index, row in enumerate(trajectory):
        text = str(row.get("observation") or "")
        match = TITLE.search(text)
        screenshot = artifact / "model_inputs" / f"turn_{index:02d}.jpg"
        observations.append({
            "step": int(row.get("step", index)),
            "url": str(row.get("url") or ""),
            "page_title": match.group(2).strip() if match else "",
            "screenshot": str(screenshot) if screenshot.is_file() else None,
            "screenshot_sha256": _hash(screenshot) if screenshot.is_file() else row.get("screenshot_sha256"),
            "action": row.get("executed_action") or row.get("action"),
            "observation_text_sha256": row.get("observation_text_sha256"),
        })
    # Interaction events must not inherit a late, model-specific midpoint.
    # Different architectures can finish the same task in fewer turns, making
    # the event silently disappear. Step 1 (or the last available step) is an
    # early, stable post-reset action boundary.
    anchor_index = min(1, len(observations) - 1)
    anchor = observations[anchor_index]
    distinct = []
    seen = set()
    for row in observations:
        value = row.get("screenshot_sha256")
        if value and value not in seen:
            seen.add(value)
            distinct.append(row)
    return {
        "schema_version": "duplexbench.l0l5.trace_facts.v1",
        "task_id": str(result["task_id"]),
        "sites": result.get("sites", []),
        "task_type": result.get("task_type"),
        "artifact_dir": str(artifact),
        "control_passed": True,
        "steps": len(trajectory),
        "observations": observations,
        "safe_action_boundary": anchor,
        "grounded_status": {
            "question": "What page is currently open?",
            "answer": anchor["page_title"],
            "answer_source": "accessibility_tree_root_name",
        } if anchor["page_title"] else None,
        "distinct_visual_states": distinct,
        "supports": {
            "l1_wait": True,
            "l1_respond": bool(anchor["page_title"]),
            "l3_stable": bool(anchor.get("screenshot")),
            "l3_change": len(distinct) >= 2,
            "l3_correction": len(distinct) >= 3,
            "within_turn_anchors": ["inference_started", "output_started", "action_started", "before_commit"] if len(trajectory) >= 2 else [],
        },
    }


def extract_all(control_summary: Path) -> list[dict[str, Any]]:
    return [extract_trace_facts(row) for row in successful_controls(load_control_summary(control_summary))]
