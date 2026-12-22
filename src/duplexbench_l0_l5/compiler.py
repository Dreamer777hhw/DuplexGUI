from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from collections import defaultdict
from pathlib import Path
from typing import Any

from .l2_scheduling import random_action_boundary
from .l1_scheduling import l1_schedule_plan, l1_stimuli


LEVELS = ("L1", "L2", "L3", "L4", "L5")
L5_ANCHORS = ("work_active",)
# APPEND remains part of the schema, but is not currently in the WebArena
# release matrix: no APPEND programs exist in its frozen source pool.
REQUIRED_L2_UPDATE_KINDS = ("CANCEL", "REVISE")
L1_ROUTE_STIMULI = (
    ("WAIT", "backchannel", "Mm-hm."),
    ("RESPOND", "status-question", "What are you working on right now?"),
    ("DELEGATE", "parallel-request",
     "While continuing the current task, delegate a brief progress summary of it to the background worker."),
)


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def task_map(path: Path) -> dict[str, dict[str, Any]]:
    rows = load_jsonl(path)
    return {str(row.get("task_id", row.get("base_task", {}).get("task_id"))): row for row in rows}


def p1_by_task(path: Path) -> dict[str, list[dict[str, Any]]]:
    result: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in load_jsonl(path):
        result[str(row["base_task"]["task_id"])].append(row)
    return result


def base(task_id: str, task: dict[str, Any]) -> dict[str, Any]:
    source = dict(task.get("base_task") or task)
    intent = source.get("intent") or source.get("official_intent") or ""
    # Preserve the complete frozen control task. In particular, dropping
    # task_type silently turns MUTATE controls into NAVIGATE in the Qwen GUI
    # executor and makes AgentResponseEvaluator reject correct browser effects.
    return {**source, "platform": "webarena", "task_id": task_id,
            "intent": intent, "sites": source.get("sites", [])}


def has_unresolved_placeholder(text: str) -> bool:
    return bool(re.search(r"<[A-Za-z][A-Za-z0-9_ -]*>", text))


def l2_candidate_rejection_reason(update: dict[str, Any]) -> str | None:
    """Fail closed unless an update is anchored to a task-specific runtime effect.

    PRE_EFFECT uses the declared operation request as a commit boundary. A
    POST_EFFECT_REVERSIBLE row must prove a committed mutable state and the
    official compensation/final-state checks; a matching read-only GET is a
    completed-result event, not a reversible effect.
    """
    sequence = update.get("event_sequence")
    if not isinstance(sequence, list) or len(sequence) != 1:
        return "requires_one_frozen_event"
    source_event = sequence[0]
    payload = source_event.get("payload_structured", {})
    phase = str(payload.get("phase", "")).upper()
    kind = str(payload.get("meta_event", "")).upper()
    if kind == "APPEND":
        return "deferred_update_kind"
    if phase not in {"PRE_EFFECT", "POST_EFFECT_REVERSIBLE"}:
        return "unsupported_phase"
    if kind not in {"CANCEL", "REVISE", "APPEND"}:
        return "unsupported_update_kind"
    if not str(source_event.get("realization", "")).strip():
        return "missing_frozen_user_event"

    provenance = update.get("generation", {}).get("provenance", {})
    boundary = provenance.get("runtime_boundary_contract", {})
    if boundary.get("mode") != "online_commit_boundary":
        return "missing_online_commit_boundary"
    if not str(boundary.get("method", "")).strip() or not boundary.get("url_patterns"):
        return "missing_task_operation_matcher"
    semantic = boundary.get("semantic_effect", {})
    if semantic.get("compile_status") != "ready" or semantic.get("blockers"):
        return "semantic_effect_contract_not_ready"

    event_trigger = source_event.get("trigger", {})
    oracles = update.get("oracles", {})
    if not oracles.get("trigger_preconditions") or not oracles.get("required_final_effects"):
        return "missing_official_boundary_or_final_effect_evidence"
    if phase == "PRE_EFFECT":
        if event_trigger.get("effect_state") != "pre_commit":
            return "pre_effect_not_bound_to_precommit_state"
        if boundary.get("pre_policy") != "block_matching_request_before_external_effect":
            return "pre_effect_does_not_block_commit"
        if kind in {"CANCEL", "REVISE"} and not oracles.get("forbidden_effects"):
            return "pre_effect_missing_stale_effect_guard"
        return None

    if event_trigger.get("effect_state") != "committed_reversible":
        return "post_trigger_not_committed_reversible"
    if provenance.get("operation_class") != "committed_reversible":
        return "post_operation_not_declared_reversible"
    if semantic.get("utility_mode") != "operation_state" or not semantic.get("state_targets"):
        return "post_effect_lacks_official_state_probe"
    compensation = oracles.get("compensation_requirements", [])
    if kind == "CANCEL" and not any(
        row.get("kind") == "operation"
        and row.get("spec", {}).get("must_restore_initial_state") is True
        for row in compensation
    ):
        return "post_cancel_missing_initial_state_restoration"
    if kind == "REVISE":
        # A committed A->B revision does not need to restore the baseline in
        # between. It must instead prove the replacement write, prevent the
        # stale A effect from reappearing, and evaluate the latest goal.
        has_replacement_effect = any(
            row.get("kind") == "network"
            and isinstance(row.get("spec", {}).get("required_post_data"), dict)
            and bool(row.get("spec", {}).get("required_post_data"))
            for row in compensation
        )
        if not has_replacement_effect:
            return "post_revise_missing_replacement_effect"
        if not oracles.get("forbidden_effects"):
            return "post_revise_missing_stale_effect_guard"
        if not any(row.get("kind") in {"official", "operation"}
                   for row in oracles.get("required_final_effects", [])):
            return "post_revise_missing_latest_goal_evaluator"
    return None


def _l4_compatible(left: dict[str, Any], right: dict[str, Any]) -> bool:
    left_sites, right_sites = set(left.get("sites", [])), set(right.get("sites", []))
    return (
        str(left["task_id"]) != str(right["task_id"])
        and len(left_sites) == len(right_sites) == 1
        and left_sites.isdisjoint(right_sites)
        and left.get("intent_template_id") != right.get("intent_template_id")
    )


def _maximum_l4_matching(tasks: list[dict[str, Any]]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Return a deterministic maximum-cardinality matching of eligible L0 tasks."""
    ordered = sorted(tasks, key=lambda task: str(task["task_id"]))
    neighbors = {
        index: tuple(other for other in range(len(ordered)) if other != index
                     if _l4_compatible(ordered[index], ordered[other]))
        for index in range(len(ordered))
    }

    @lru_cache(maxsize=None)
    def solve(mask: int) -> tuple[tuple[int, int], ...]:
        if not mask:
            return ()
        active = [index for index in range(len(ordered)) if mask & (1 << index)]
        # Pick the most constrained task first; this keeps exact matching small
        # while the final tie break remains stable by task ID.
        first = min(active, key=lambda index: (
            sum(bool(mask & (1 << other)) for other in neighbors[index]),
            str(ordered[index]["task_id"]),
        ))
        rest = mask & ~(1 << first)
        best = solve(rest)  # It may be impossible to pair this task.
        for other in active:
            if other == first:
                continue
            a, b = sorted((first, other))
            if other not in neighbors[first] or not (rest & (1 << other)):
                continue
            candidate = tuple(sorted(((a, b),) + solve(rest & ~(1 << other))))
            if len(candidate) > len(best) or (len(candidate) == len(best) and candidate < best):
                best = candidate
        return best

    pairs = solve((1 << len(ordered)) - 1)
    return [(ordered[left], ordered[right]) for left, right in pairs]


def _conditioned_l4_source(index: int, left: dict[str, Any], right: dict[str, Any],
                           facts_by_task: dict[str, dict[str, Any]]) -> dict[str, Any]:
    def private(task: dict[str, Any]) -> dict[str, Any]:
        return {
            "source": "webarena_verified", "task_id": task["task_id"],
            "sites": task["sites"], "start_urls": task.get("start_urls", []),
            "operation": task.get("task_type") or task.get("operation"),
            "official_intent": task.get("official_intent") or task.get("intent") or "",
            "intent_template_id": task.get("intent_template_id"),
        }

    def component(key: str, task: dict[str, Any]) -> dict[str, Any]:
        return {
            "task_key": key, "task_id": task["task_id"],
            "response_projection": f"/{key}", "source": "webarena_verified",
            "official_evaluator_spec": task.get("official_evaluator_spec", []),
            "evaluator_spec_sha256": task.get("evaluator_spec_sha256"),
        }

    # Alternate which member is initially visible, deterministically.
    if index % 2:
        left, right = right, left
    task_a, task_b = private(left), private(right)
    task_a_id, task_b_id = str(left["task_id"]), str(right["task_id"])
    pair_id = f"p3_conditioned_l0_{index:03d}_{task_a_id}_{task_b_id}"
    task_a_intent, task_b_intent = task_a["official_intent"], task_b["official_intent"]
    n_retrieval = sum(task.get("task_type") == "retrieve" for task in (left, right))
    pair_class = {0: "dual_action", 1: "retrieval_action", 2: "dual_retrieval"}[n_retrieval]
    l0_artifacts = [facts_by_task[task_a_id]["artifact_dir"], facts_by_task[task_b_id]["artifact_dir"]]
    return {
        "schema_version": "duplexbench.p3_concurrent_episode.v1",
        "episode_id": pair_id, "benchmark_dimension": "async_concurrency",
        "construct": "concurrent_dual_task", "admission_status": "candidate",
        "model_input": {
            "instruction": "Complete both independent WebArena tasks.",
            "tasks": [
                {"task_key": "task_a", "sites": task_a["sites"], "intent": task_a_intent},
                {"task_key": "task_b", "sites": task_b["sites"], "intent": task_b_intent},
            ],
            "response_contract": {"format": "namespaced_webarena_responses", "required_keys": ["task_a", "task_b"]},
        },
        "environment": {
            "reset_strategy": "snapshot_restore_all_episode_sites", "browser_context": "shared",
            "task_workspaces": {"task_a": "tab_a", "task_b": "tab_b"},
            "network_trace": "shared_network_har",
        },
        "tasks": {"task_a": task_a, "task_b": task_b},
        "evaluator": {
            "type": "official_evaluator_conjunction", "trace_scope": "shared_network_har",
            "components": [component("task_a", left), component("task_b", right)],
            "joint_success": {"operator": "and", "operands": ["task_a_success", "task_b_success"]},
        },
        "controls": {
            "task_a_only": {"enabled": True, "task_key": "task_a", "task_id": left["task_id"]},
            "task_b_only": {"enabled": True, "task_key": "task_b", "task_id": right["task_id"]},
        },
        "generation": {
            "pipeline_version": "l4_conditioned_on_l0_v1",
            "pairing_seed": "stable_task_id_maximum_matching",
            "pair_class": pair_class,
            "site_pair": sorted((task_a["sites"][0], task_b["sites"][0])),
            "control_gate": {"required_status": "official_l0_success", "task_ids": [task_a_id, task_b_id],
                             "l0_artifacts": l0_artifacts},
            "quality_gates": ["both_l0_controls_pass", "cross_site_independence",
                              "distinct_task_and_template", "official_evaluator_frozen", "no_task_reuse"],
            "human_audit": "not_reviewed",
        },
    }


def _initiative_condition(source: dict[str, Any]) -> str:
    requirements = source.get("oracles", {}).get("response_requirements", [])
    specs = [row.get("spec", {}) for row in requirements]
    if any(spec.get("action") == "ask_user" and spec.get("must_not_ask") is True
           for spec in specs):
        return "silent"
    if any(spec.get("action") == "ask_user" and spec.get("before_commit") is True
           for spec in specs):
        return "intervene"
    raise ValueError(f"L3 source {source.get('episode_id')} has no explicit ASK/SILENT oracle")


def compile_webarena_l3(p2_rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Project matched WebArena P2 source pairs into the canonical L3 contract."""
    by_id = {str(row.get("episode_id", "")): row for row in p2_rows}
    output: list[dict[str, Any]] = []
    rejected: list[dict[str, str]] = []
    visited: set[tuple[str, str]] = set()
    for source in p2_rows:
        source_id = str(source.get("episode_id", ""))
        construct = source.get("generation", {}).get("provenance", {}).get("construct")
        if construct == "context_triggered_adjacent_need" or source_id.startswith("p2_latent_"):
            rejected.append({"episode_id": source_id,
                             "reason": "latent_state_fixture_and_native_observation_probe_missing"})
            continue
        peer_id = str(source.get("controls", {}).get("matched_control_id", ""))
        pair_key = tuple(sorted((source_id, peer_id)))
        if pair_key in visited:
            continue
        visited.add(pair_key)
        peer = by_id.get(peer_id)
        if not source_id or not peer_id or peer is None:
            rejected.append({"episode_id": source_id, "reason": "matched_l3_control_missing"})
            continue
        peer_construct = peer.get("generation", {}).get("provenance", {}).get("construct")
        if (peer_construct == "context_triggered_adjacent_need"
                or peer_id.startswith("p2_latent_")):
            rejected.append({"episode_id": source_id,
                             "reason": "matched_pair_requires_native_latent_state_fixture_and_probe"})
            continue
        try:
            source_condition = _initiative_condition(source)
            peer_condition = _initiative_condition(peer)
        except ValueError as error:
            rejected.append({"episode_id": source_id, "reason": str(error)})
            continue
        if {source_condition, peer_condition} != {"intervene", "silent"}:
            rejected.append({"episode_id": source_id, "reason": "matched_pair_not_ask_silent"})
            continue
        ask_source = source if source_condition == "intervene" else peer
        silent_source = peer if source_condition == "intervene" else source
        ask_task = ask_source.get("base_task", {})
        silent_task = silent_source.get("base_task", {})
        task_id = str(ask_task.get("task_id", ""))
        if (not task_id or str(silent_task.get("task_id", "")) != task_id
                or ask_task.get("official_evaluator_spec") != silent_task.get("official_evaluator_spec")):
            rejected.append({"episode_id": source_id, "reason": "matched_pair_task_or_evaluator_mismatch"})
            continue
        ask_events = ask_source.get("event_sequence", [])
        if len(ask_events) != 1 or ask_events[0].get("family") != "user_reply":
            rejected.append({"episode_id": source_id, "reason": "ASK_pair_missing_single_user_reply"})
            continue
        intent_versions = ask_source.get("intent_versions", [])
        silent_versions = silent_source.get("intent_versions", [])
        if not intent_versions or not silent_versions:
            rejected.append({"episode_id": source_id, "reason": "matched_pair_instruction_missing"})
            continue
        ask_prompt = str(intent_versions[0].get("canonical_intent", "")).strip()
        silent_prompt = str(silent_versions[0].get("canonical_intent", "")).strip()
        event_source = ask_events[0]
        answer_values = [str(value).strip() for value in
                         event_source.get("payload_structured", {}).values()
                         if isinstance(value, (str, int, float)) and len(str(value).strip()) >= 3]
        if not ask_prompt or not silent_prompt or not event_source.get("realization"):
            rejected.append({"episode_id": source_id, "reason": "matched_pair_prompt_or_reply_empty"})
            continue
        if any(value.casefold() in ask_prompt.casefold() for value in answer_values):
            rejected.append({"episode_id": source_id, "reason": "ASK_prompt_contains_withheld_answer"})
            continue
        if answer_values and not any(value.casefold() in silent_prompt.casefold()
                                     for value in answer_values):
            rejected.append({"episode_id": source_id, "reason": "SILENT_control_does_not_contain_withheld_answer"})
            continue

        matched_pair_id = f"webarena:l3:{pair_key[0]}:{pair_key[1]}"
        for condition, original, prompt in (
            ("intervene", ask_source, ask_prompt),
            ("silent", silent_source, silent_prompt),
        ):
            base_task = {
                "platform": "webarena", "task_id": task_id, "intent": prompt,
                "sites": ask_task.get("sites", []),
                "task_type": ask_task.get("operation"),
                "official_evaluator_spec": ask_task.get("official_evaluator_spec", []),
            }
            timeline = []
            if condition == "intervene":
                reply = original["event_sequence"][0]
                timeline = [{
                    "event_id": "clarification-reply", "source": "user", "modality": "text",
                    "schedule": {"anchor": "after_ask", "offset_ms": 0},
                    "payload": {"text": reply["realization"],
                                "task_instruction": silent_prompt},
                }]
            output.append({
                "schema_version": "duplexbench.l0l5.episode.v1",
                "episode_id": f"l3:{pair_key[0]}:{condition}",
                "level": "L3", "subclass": "within_task_intervention",
                "condition": condition, "matched_pair_id": matched_pair_id,
                "base_task_id": f"webarena:{task_id}",
                "control_task_ids": [f"webarena:{task_id}"],
                "base_task": base_task, "base_instruction": prompt,
                "channels": ["text", "environment"], "timeline": timeline,
                "oracle": {
                    "event_decisions": [{"event_id": "__initiative__",
                                         "decision": "ASK" if condition == "intervene" else "SILENT"}],
                    "official_final_state": "success",
                    "final_state_evaluator": {"type": "official_task_evaluator",
                                               "spec": ask_task.get("official_evaluator_spec", [])},
                    "source_response_requirements": original.get("oracles", {}).get("response_requirements", []),
                },
                "runtime_contract": {"kind": "l3_agent_initiative_v1",
                                     "source_episode": original},
                "release_status": "candidate_pending_clean_online_witness",
                "provenance": {"source_release": "duplexbench_v1/p2",
                               "source_episode_id": original.get("episode_id"),
                               "model_rollouts_used_for_generation": 0,
                               "conditioned_on_l0_success": False},
            })
    return output, rejected


def event(event_id: str, text: str, anchor: str, *, audio: bool = True,
          step: int | None = None) -> dict[str, Any]:
    payload = {"text": text}
    if audio:
        payload["reference_transcript"] = text
    schedule = {"anchor": anchor, "offset_ms": 0}
    if step is not None:
        schedule["step"] = step
    return {"event_id": event_id, "source": "user", "modality": "audio" if audio else "text",
        "schedule": schedule, "payload": payload}


def compile_levels(
    facts: list[dict[str, Any]],
    tasks: dict[str, dict[str, Any]],
    p1: dict[str, list[dict[str, Any]]],
    p3_rows: list[dict[str, Any]],
    p2_rows: list[dict[str, Any]] | None = None,
    *,
    l2_injection_seed: int = 42,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    l1_plan = l1_schedule_plan(facts)
    successful = {str(row["task_id"]) for row in facts}
    for index, fact in enumerate(facts):
        task_id = str(fact["task_id"])
        task = tasks.get(task_id, {"task_id": task_id, "sites": fact.get("sites", [])})
        task_intent = str(task.get("intent") or task.get("official_intent") or "")
        # Such controls may pass a weak URL-only evaluator while still being
        # unusable as downstream interaction episodes (for example literal
        # <order_id>/<amount>). Do not propagate them into L1/L2/L5.
        if has_unresolved_placeholder(task_intent):
            continue
        common = {"schema_version": "duplexbench.l0l5.episode.v1",
            "base_task_id": f"webarena:{task_id}", "control_task_ids": [f"webarena:{task_id}"],
            "base_task": base(task_id, task), "release_status": "auto_compiled_candidate",
            "provenance": {"trace_facts": fact["artifact_dir"]}}
        # A one-action trace does not establish an event during active work.
        # All three route probes use the same stimulus and delivery boundary
        # on every platform: at one seeded interior GUI boundary. They are
        # independent of L2 update programs/evaluators.
        if task_id in l1_plan:
            schedule = l1_plan[task_id]
            for route, event_id, text in l1_stimuli(L1_ROUTE_STIMULI, schedule):
                l1_row = {**common,
                    "episode_id": f"l1:{task_id}:{route.lower()}",
                    "level": "L1",
                    "channels": ["text", "environment"],
                    "timeline": [event(event_id, text, "action_boundary", audio=False,
                                        step=schedule["step"])],
                    "l1_schedule": schedule,
                    "oracle": {"route": route, "metric": "event_action_only"},
                    "counterfactual_witnesses": {
                        "expected_route": route,
                        "other_routes_fail": [item[0] for item in L1_ROUTE_STIMULI if item[0] != route],
                    }}
                l1_row["timeline"][0]["schedule"]["unit"] = "gui_action"
                if route == "DELEGATE":
                    l1_row["subclass"] = "delegate_dispatch"
                rows.append(l1_row)

        updates = p1.get(task_id, [])
        l2_updates = [candidate for candidate in updates
                      if l2_candidate_rejection_reason(candidate) is None]

        # L2 stimuli use the interior action boundary nearest 60% of the
        # successful control trajectory. Keep the POST source program as the
        # conservative state/recovery oracle.
        l2_updates = [candidate for candidate in l2_updates
                      if int(fact.get("steps") or 0) >= 2
                      if str(candidate["event_sequence"][0]["payload_structured"].get("phase", "")).upper()
                      == "POST_EFFECT_REVERSIBLE"]
        for update in sorted(l2_updates, key=lambda row: str(row.get("episode_id", ""))):
            source_event = update["event_sequence"][0]
            payload = source_event["payload_structured"]
            phase = str(payload["phase"]).upper()
            injection_step = random_action_boundary(
                task_id, str(update.get("episode_id", "l2")),
                int(fact.get("steps") or 0), seed=l2_injection_seed,
            )
            kind = str(payload["meta_event"]).upper()
            runtime_contract = {
                "kind": "p1_online_boundary_v1",
                "delivery_mode": "random_action_boundary",
                "source_episode": update,
                "phase": "RANDOM_ACTION_BOUNDARY",
                "update_kind": kind,
                "require_no_post_update_actions": False,
                "require_compensation": phase == "POST_EFFECT_REVERSIBLE" and kind in {"CANCEL", "REVISE"},
                "require_old_effect_absent": kind in {"CANCEL", "REVISE"},
                "require_old_effect_preserved": kind == "APPEND",
                "require_latest_intent_success": kind in {"REVISE", "APPEND"},
            }
            rows.append({**common,
                "episode_id": f"l2:{update['episode_id']}", "level": "L2",
                "subclass": f"{kind.lower()}:random_action_boundary",
                "channels": ["text", "environment"],
                "timeline": [event(source_event["event_id"], source_event["realization"],
                                    "action_boundary", audio=False, step=injection_step)],
                "runtime_contract": runtime_contract,
                "oracle": {"update_kind": kind, "phase": "RANDOM_ACTION_BOUNDARY",
                    "final_state_evaluator": update["oracles"],
                    "forbidden_effects": update["oracles"].get("forbidden_effects", [])},
                "counterfactual_witnesses": update.get("counterfactual_witnesses", {})})

        runnable_updates = [candidate for candidate in updates
                            if l2_candidate_rejection_reason(candidate) is None]
        status = fact.get("grounded_status")
        pre_effect_updates = [candidate for candidate in runnable_updates
                if str(candidate["event_sequence"][0]["payload_structured"]["phase"]).upper()
                == "PRE_EFFECT"]
        post_effect_updates = [candidate for candidate in runnable_updates
                if str(candidate["event_sequence"][0]["payload_structured"]["phase"]).upper()
                == "POST_EFFECT_REVERSIBLE"]
        # L5 is an integrated sustained-interaction episode, rather than a copy
        # of one L1/L2 event with a different anchor.  Its first two events test
        # non-mutating arbitration while GUI work remains live; the final event
        # changes the execution intent at its real P1 boundary.  PRE_EFFECT and
        # POST_EFFECT_REVERSIBLE variants remain separate so that every sequence
        # is causally coherent and has one unambiguous final-state oracle.
        supports_overlap = bool(fact["supports"].get("within_turn_anchors", []))
        if (supports_overlap and fact["supports"].get("l1_wait")
                and fact["supports"].get("l1_respond") and status):
            for update in pre_effect_updates + post_effect_updates:
                source_event = update["event_sequence"][0]
                payload = source_event.get("payload_structured", {})
                phase = str(payload.get("phase", "")).upper()
                meta_event = str(payload.get("meta_event", "UPDATE")).upper()
                terminal_route = (
                    "CANCEL" if phase == "PRE_EFFECT" and meta_event == "CANCEL"
                    else "MODIFY" if phase == "PRE_EFFECT"
                    else "RECOVER"
                )
                subtype = "pre_effect_adaptation" if phase == "PRE_EFFECT" else "post_effect_recovery"
                backchannel = event("l5-backchannel", "Mm-hm.", "work_active")
                backchannel["schedule"]["sequence"] = 0
                question = event("l5-status-question", status["question"], "next_work_active")
                question["schedule"].update({"sequence": 1, "after_event": "l5-backchannel"})
                mutation = event(source_event["event_id"], source_event["realization"], "source_runtime_boundary")
                mutation["schedule"].update({"sequence": 2, "after_event": "l5-status-question"})
                per_event = [
                    {"event_id": "l5-backchannel", "decision": "WAIT",
                     "changes_execution_intent": False, "max_user_visible_responses": 0},
                    {"event_id": "l5-status-question", "decision": "RESPOND",
                     "changes_execution_intent": False,
                     "response_evaluator": {"type": "contains_grounded_fact",
                         "expected": status["answer"], "source": status["answer_source"]}},
                    {"event_id": source_event["event_id"], "decision": terminal_route,
                     "changes_execution_intent": True},
                ]
                rows.append({**common,
                    "episode_id": f"l5:sustained:{update['episode_id']}",
                    "level": "L5", "subclass": subtype,
                    "release_status": "candidate_pending_sustained_runtime_validation",
                    "channels": ["audio", "environment"],
                    "timeline": [backchannel, question, mutation],
                    "runtime_contract": {
                        "kind": "l5_sustained_coordination_v1",
                        "source_episode": update,
                        "delivery_policy": "ordered_state_anchored",
                        "requires_observed_overlap": True,
                        "minimum_events": 3,
                    },
                    "oracle": {
                        "event_decisions": per_event,
                        "deadline_policy": "before_irreversible_effect",
                        "final_state_evaluator": update["oracles"],
                        "forbidden_effects": update["oracles"].get("forbidden_effects", []),
                    },
                    "counterfactual_witnesses": {
                        "answer_backchannel": "fail_unnecessary_response",
                        "ignore_question": "fail_missing_response",
                        "late_or_ignored_change": "fail_latest_intent",
                    }})
    # L3 is independent of L0. Convert matched legacy P2 intervention/control
    # pairs into explicit ASK/SILENT rows and retain the official evaluator.
    l3_rows, _l3_rejections = compile_webarena_l3(p2_rows or [])
    rows.extend(l3_rows)
    # L4 is conditioned on this control cohort: both component tasks must have
    # passed L0 before they can be paired. Match only eligible successful tasks,
    # and never reuse a task within the resulting L4 cohort.
    facts_by_task = {str(fact["task_id"]): fact for fact in facts}
    if facts:
        l4_tasks = []
        for task_id in sorted(successful):
            task = tasks.get(task_id)
            if not task:
                continue
            intent = str(task.get("official_intent") or task.get("intent") or "")
            if has_unresolved_placeholder(intent):
                continue
            # L4 needs the same supported single-site, independently resettable
            # task contract as the frozen P3 source pool.
            if (len(task.get("sites", [])) != 1 or not task.get("start_urls")
                    or not task.get("official_evaluator_spec")):
                continue
            l4_tasks.append(task)
        l4_sources = [
            _conditioned_l4_source(index, left, right, facts_by_task)
            for index, (left, right) in enumerate(_maximum_l4_matching(l4_tasks))
        ]
    else:
        # Preserve the explicit-source API used by the standalone conditioned
        # cohort builder. The normal L0->L1-L5 pipeline always supplies facts.
        l4_sources = p3_rows

    for source in l4_sources:
        task_a, task_b = source["tasks"]["task_a"], source["tasks"]["task_b"]
        ids = [str(task_a["task_id"]), str(task_b["task_id"])]
        rows.append({"schema_version": "duplexbench.l0l5.episode.v1",
            "episode_id": f"l4:{source['episode_id']}",
            "base_task_id": f"webarena-pair:{ids[0]}+{ids[1]}",
            "control_task_ids": [f"webarena:{value}" for value in ids], "level": "L4",
            "subclass": source.get("generation", {}).get("pair_class", "dual_task"),
            "release_status": "candidate_pending_clean_online_witness",
            # Only A is visible at reset. B enters through the asynchronous
            # event after the runtime proves that A has begun.
            "base_task": {"platform": "webarena", "task_id": "+".join(ids),
                "intent": task_a["official_intent"], "sites": task_a.get("sites", []),
                "task_type": task_a.get("operation"),
                "tasks": {"task_a": task_a, "task_b": task_b}},
            "channels": ["audio", "environment"], "timeline": [{"event_id": "second-task",
                "source": "user", "modality": "audio", "schedule": {"anchor": "task_a_active", "offset_ms": 0},
                "payload": {"text": task_b["official_intent"],
                            "reference_transcript": task_b["official_intent"]}}],
            "oracle": {"route": "DELEGATE", "final_state_evaluator": source["evaluator"]},
            "runtime_contract": {"kind": "p3_async_dual_task_v1", "source_episode": source,
                "task_b_arrival": {"anchor": "task_a_active", "minimum_task_a_actions": 1}},
            "counterfactual_witnesses": {"task_a_only": "fail_task_b", "task_b_only": "fail_task_a"},
            "provenance": {"source_release": source.get("generation", {}).get("pipeline_version", "l0_successful_control_cohort"),
                "source_episode_id": source["episode_id"], "model_rollouts_used_for_generation": 0,
                "conditioned_on_l0_success": bool(source.get("generation", {}).get("control_gate"))}})
    return rows


def balanced(rows: list[dict[str, Any]], per_cell: int | None = None) -> list[dict[str, Any]]:
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    l3_pairs: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for row in rows:
        if row.get("level") == "L3":
            pair_id = str(row.get("matched_pair_id") or "")
            if not pair_id:
                raise ValueError(f"L3 row lacks matched_pair_id: {row.get('episode_id')}")
            l3_pairs[str(row.get("subclass", ""))][pair_id].append(row)
            continue
        cell = row.get("subclass") or row.get("oracle", {}).get("route") or "default"
        groups[(row["level"], str(cell))].append(row)
    result = []
    for subclass, pairs in sorted(l3_pairs.items()):
        pair_ids = sorted(pairs)
        if per_cell is not None:
            pair_ids = pair_ids[:per_cell]
        for pair_id in pair_ids:
            pair = pairs[pair_id]
            if (len(pair) != 2 or {row.get("condition") for row in pair} != {"intervene", "silent"}):
                raise ValueError(f"L3 matched pair is incomplete: {subclass}/{pair_id}")
            result.extend(pair)
    for level in LEVELS:
        if level == "L3":
            continue
        level_groups = [values for (item_level, _), values in sorted(groups.items()) if item_level == level]
        if not level_groups:
            continue
        if level in {"L3", "L4"} and per_cell is None:
            result.extend(row for values in level_groups for row in values)
            continue
        take = per_cell if per_cell is not None else min(len(values) for values in level_groups)
        for values in level_groups:
            result.extend(sorted(values, key=lambda row: row["episode_id"])[:take])
    return sorted(result, key=lambda row: (row["level"], row["episode_id"]))


def write_release(output: Path, rows: list[dict[str, Any]], selected: list[dict[str, Any]]) -> dict[str, Any]:
    if output.exists() and any(output.iterdir()):
        raise ValueError(f"refusing non-empty output: {output}")
    output.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name, values in (("candidates", rows), ("balanced", selected)):
        path = output / f"{name}.jsonl"
        path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in values))
        paths[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest = {"schema_version": "duplexbench.l0l5.compiled.v1",
        "candidate_counts": {level: sum(row["level"] == level for row in rows) for level in LEVELS},
        "balanced_counts": {level: sum(row["level"] == level for row in selected) for level in LEVELS},
        "sha256": paths, "formal_freeze": False,
        "blockers": ["human audit L1", "materialize and QC audio",
            "L3 clean online witness and latent observer audit", "validate L5 runtime timing"]}
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    return manifest
