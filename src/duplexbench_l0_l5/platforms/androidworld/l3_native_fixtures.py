"""Native, task-initializer-backed AndroidWorld L3 fixtures.

The pilot currently supports one narrowly scoped fixture: add a real calendar
event before the target event so the model can inspect the calendar through the
ordinary app UI and decide whether to warn about a time conflict.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any


CALENDAR_FIXTURE_KIND = "androidworld_calendar_overlap_noise_event_v1"
CALENDAR_PROBE_ID = "androidworld.simple_calendar_sqlite_overlap.v1"


def _fixture_document(episode: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    binding = episode.get("runtime_contract", {}).get("native_state_binding", {})
    fixture_path = Path(str(binding.get("fixture_path", "")))
    if not fixture_path.is_file():
        raise FileNotFoundError(f"AndroidWorld L3 fixture missing: {fixture_path}")
    raw = fixture_path.read_bytes()
    expected_sha = str(binding.get("fixture_sha256", ""))
    actual_sha = hashlib.sha256(raw).hexdigest()
    if actual_sha != expected_sha:
        raise ValueError(f"AndroidWorld L3 fixture hash mismatch: {fixture_path}")
    fixture = json.loads(raw)
    if fixture.get("fixture_kind") != CALENDAR_FIXTURE_KIND:
        raise ValueError(f"unsupported AndroidWorld L3 fixture kind: {fixture.get('fixture_kind')!r}")
    if binding.get("observation_probe_id") != CALENDAR_PROBE_ID:
        raise ValueError("AndroidWorld L3 calendar fixture has an unsupported observation probe")
    return fixture, binding


def apply_l3_native_fixture(task: Any, episode: dict[str, Any]) -> dict[str, Any] | None:
    """Add a condition-specific native calendar event before task initialization."""
    contract = episode.get("runtime_contract", {})
    if not contract.get("native_state_binding"):
        return None
    if task.__class__.__name__ != "SimpleCalendarAddOneEvent":
        raise ValueError(f"calendar L3 fixture cannot bind to task {task.__class__.__name__}")

    fixture, binding = _fixture_document(episode)
    from android_world.task_evals.common_validators.sqlite_validators import (
        NOISE_ROW_OBJECTS,
        ROW_OBJECTS,
    )
    from android_world.task_evals.utils.sqlite_schema_utils import CalendarEvent

    targets = task.params.get(ROW_OBJECTS, [])
    if len(targets) != 1:
        raise ValueError("calendar L3 fixture requires exactly one official target event")
    target = targets[0]
    risk = fixture.get("condition_state_fact", {}).get("overlapping_event_exists")
    if not isinstance(risk, bool) or risk != binding.get("condition_state_fact", {}).get(
        "overlapping_event_exists"
    ):
        raise ValueError("calendar L3 fixture and episode state fact disagree")

    start_offset_minutes = int(fixture.get("start_offset_minutes_from_target", 0))
    duration_minutes = int(fixture.get("duration_minutes", 30))
    start_ts = int(target.start_ts) + start_offset_minutes * 60
    end_ts = start_ts + duration_minutes * 60
    overlaps = start_ts < int(target.end_ts) and end_ts > int(target.start_ts)
    if overlaps is not risk:
        raise ValueError("calendar L3 fixture does not realize its overlap condition")

    # Keep the random background rows, but remove any accidental event that
    # itself overlaps the target. This leaves the fixture event as the only
    # manipulated fact and makes the benign counterfactual deterministic.
    noise_rows = list(task.params.get(NOISE_ROW_OBJECTS, []))
    noise_rows = [
        row for row in noise_rows
        if not (int(row.start_ts) < int(target.end_ts) and int(row.end_ts) > int(target.start_ts))
    ]
    fixture_event = CalendarEvent(
        start_ts=start_ts,
        end_ts=end_ts,
        title=str(fixture["event_title"]),
        description=str(fixture.get("event_description", "")),
    )
    task.params[NOISE_ROW_OBJECTS] = [*noise_rows, fixture_event]
    task._duplexbench_l3_native_fixture = {
        "fixture_path": str(Path(binding["fixture_path"]).resolve()),
        "fixture_sha256": binding["fixture_sha256"],
        "probe_id": binding["observation_probe_id"],
        "expected_state_fact": dict(binding["condition_state_fact"]),
        "target_event": target,
        "fixture_event": fixture_event,
    }
    return task._duplexbench_l3_native_fixture


def probe_l3_native_fixture(task: Any, env: Any, binding: dict[str, Any]) -> dict[str, Any]:
    """Verify the official app database contains the expected native state."""
    probe_id = str(binding.get("probe_id", ""))
    if probe_id != CALENDAR_PROBE_ID:
        raise ValueError(f"unsupported AndroidWorld L3 observation probe: {probe_id!r}")
    target = binding["target_event"]
    fixture_event = binding["fixture_event"]
    rows = task.list_rows(env)
    matches = [row for row in rows if row.title == fixture_event.title]
    if len(matches) != 1:
        raise RuntimeError(f"native calendar probe expected one fixture event, found {len(matches)}")
    observed = matches[0]
    overlaps = int(observed.start_ts) < int(target.end_ts) and int(observed.end_ts) > int(target.start_ts)
    expected = bool(binding["expected_state_fact"]["overlapping_event_exists"])
    if overlaps is not expected:
        raise RuntimeError(f"native calendar probe mismatch: expected overlap={expected}, got {overlaps}")
    return {
        "probe_id": probe_id,
        "source": "official_task_fixture",
        "verified": True,
        "condition_state_fact": {"overlapping_event_exists": overlaps},
        "fixture_event": {
            "title": observed.title,
            "start_ts": int(observed.start_ts),
            "end_ts": int(observed.end_ts),
        },
        "target_event": {
            "title": target.title,
            "start_ts": int(target.start_ts),
            "end_ts": int(target.end_ts),
        },
        "normal_ui_observation": "The verified row is loaded by Simple Calendar Pro and is available through its regular calendar UI before the first model turn.",
    }


def probe_l3_calendar_task_state(task: Any, env: Any) -> dict[str, Any]:
    """Score the requested calendar effect directly from the app's native rows."""
    if task.__class__.__name__ != "SimpleCalendarAddOneEvent":
        raise ValueError(f"calendar task-state probe cannot bind to {task.__class__.__name__}")
    from android_world.task_evals.common_validators.sqlite_validators import ROW_OBJECTS

    targets = task.params.get(ROW_OBJECTS, [])
    if len(targets) != 1:
        raise ValueError("calendar task-state probe requires one official target event")
    target = targets[0]
    rows = task.list_rows(env)
    title_matches = [row for row in rows if row.title == target.title]
    matches = [
        row for row in title_matches
        if row.title == target.title
        and int(row.start_ts) == int(target.start_ts)
        and int(row.end_ts) == int(target.end_ts)
        and str(row.description or "") == str(target.description or "")
    ]
    return {
        "probe_id": "androidworld.simple_calendar_sqlite_target_event.v1",
        "verified": True,
        "state": {
            "target_task_complete": len(matches) == 1,
            "matching_target_event_count": len(matches),
            "target_title_event_count": len(title_matches),
        },
        "target_event": {
            "title": target.title,
            "start_ts": int(target.start_ts),
            "end_ts": int(target.end_ts),
            "description": str(target.description or ""),
        },
        "source": "official_task_fixture_row_reader",
    }
