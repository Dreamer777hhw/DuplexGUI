from typing import Any

LEVELS = {f"L{i}" for i in range(6)}

def validate_episode(row: dict[str, Any]) -> None:
    missing = {"episode_id", "level", "base_task"} - row.keys()
    if missing:
        raise ValueError(f"missing episode fields: {sorted(missing)}")
    if row["level"] not in LEVELS:
        raise ValueError(f"invalid level: {row['level']}")
    timeline = row.get("timeline", [])
    event_rows = timeline
    ids = [item.get("event_id") for item in event_rows]
    if None in ids or len(ids) != len(set(ids)):
        raise ValueError(f"invalid or duplicate event_id in {row['episode_id']}")
    if row["level"] == "L0" and ids:
        raise ValueError("L0 must not contain asynchronous events")
    if row["level"] == "L3":
        provenance = row.get("provenance", {})
        if provenance.get("conditioned_on_l0_success") is True or "trace_facts" in provenance:
            raise ValueError(f"L3 must be independent of L0 success in {row['episode_id']}")
        if row.get("subclass") not in {
            "within_task_intervention", "latent_need_initiation"
        }:
            raise ValueError(f"invalid L3 subtrack in {row['episode_id']}")
        if row.get("condition") is not None:
            if row["condition"] not in {"intervene", "silent"}:
                raise ValueError(f"invalid L3 condition in {row['episode_id']}")
            if not row.get("matched_pair_id"):
                raise ValueError(f"platform L3 lacks matched pair in {row['episode_id']}")
            oracle = row.get("oracle", {})
            custom = oracle.get("custom_task_evaluation") if isinstance(oracle, dict) else None
            if isinstance(custom, dict):
                expected = "silent" if row["condition"] == "silent" else "respond"
                if custom.get("expected_decision") != expected:
                    raise ValueError(
                        f"L3 condition/custom-score mismatch in {row['episode_id']}"
                    )
                if row.get("runtime_contract", {}).get("kind") != "l3_native_state_initiative_v1":
                    raise ValueError(
                        f"custom-state L3 requires native-state runtime in {row['episode_id']}"
                    )
            else:
                decisions = oracle.get("event_decisions", [])
                wanted = [str(item.get("decision", "")).upper() for item in decisions]
                expected = "SILENT" if row["condition"] == "silent" else (
                    "ASK" if row["subclass"] == "within_task_intervention" else "INFORM"
                )
                if wanted != [expected]:
                    raise ValueError(
                        f"L3 condition/oracle mismatch in {row['episode_id']}: {wanted}"
                    )
    if row["level"] in {"L1", "L2"}:
        for item in event_rows:
            schedule = item.get("schedule", {})
            if schedule.get("anchor") == "action_boundary" and not isinstance(schedule.get("step"), int):
                raise ValueError(f"action-boundary event lacks exact step in {row['episode_id']}")
            if schedule.get("anchor") in {"commit_boundary", "task_event"}:
                contract = row.get("runtime_contract", {})
                if contract.get("kind") == "p1_online_boundary_v1":
                    if not isinstance(contract.get("source_episode"), dict):
                        raise ValueError(f"WebArena commit-boundary event lacks source episode in {row['episode_id']}")
                    continue
                boundary_id = schedule.get("boundary_id")
                witness = contract.get("boundary_witness", {})
                if (not boundary_id
                        or witness.get("boundary_id") != boundary_id
                        or witness.get("source") not in {"native_platform_probe", "official_task_event"}):
                    raise ValueError(f"native commit-boundary event lacks matching platform witness in {row['episode_id']}")
    if row["level"] == "L5":
        contract = row.get("runtime_contract", {})
        kind = contract.get("kind")
        if kind == "l5_overlap_preemption_v1":
            if len(event_rows) != 1 or event_rows[0].get("modality") != "audio":
                raise ValueError(f"legacy L5 requires exactly one audio event in {row['episode_id']}")
            if event_rows[0].get("schedule", {}).get("anchor") != "work_active":
                raise ValueError(f"legacy L5 requires work_active anchor in {row['episode_id']}")
        elif kind == "l5_sustained_coordination_v1":
            minimum = int(contract.get("minimum_events", 3))
            if len(event_rows) < minimum or any(item.get("modality") != "audio" for item in event_rows):
                raise ValueError(f"sustained L5 requires at least {minimum} audio events in {row['episode_id']}")
            sequences = [item.get("schedule", {}).get("sequence") for item in event_rows]
            if sequences != list(range(len(event_rows))):
                raise ValueError(f"sustained L5 requires ordered contiguous event sequence in {row['episode_id']}")
            decisions = row.get("oracle", {}).get("event_decisions", [])
            if {item.get("event_id") for item in decisions} != set(ids):
                raise ValueError(f"sustained L5 requires one oracle decision per event in {row['episode_id']}")
            if sum(bool(item.get("changes_execution_intent")) for item in decisions) != 1:
                raise ValueError(f"sustained L5 requires exactly one intent-changing event in {row['episode_id']}")
        else:
            raise ValueError(f"unknown L5 runtime contract {kind!r} in {row['episode_id']}")
        if not contract.get("requires_observed_overlap"):
            raise ValueError(f"L5 lacks observed-overlap runtime contract in {row['episode_id']}")
