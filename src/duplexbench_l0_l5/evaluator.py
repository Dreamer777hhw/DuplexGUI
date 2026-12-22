from __future__ import annotations

import re
from typing import Any

from .integrations.webarena.p1_runtime.runtime_predicates_v1 import normalize_semantic_text


_GROUNDED_RESPONSE_STOPWORDS = {
    "a", "an", "the", "is", "are", "currently", "current", "page",
    "for", "of", "to", "on", "open", "user",
}


def grounded_response_matches(expected: Any, actual: Any) -> bool:
    """Match a grounded fact without requiring one exact surface form.

    L1/L2 responses are natural-language user messages.  Preserve exact
    normalized containment first, then allow word-order and harmless framing
    differences while still requiring every content-bearing oracle token.
    """
    wanted = normalize_semantic_text(str(expected or ""))
    observed = normalize_semantic_text(str(actual or ""))
    if not wanted or not observed:
        return False
    if wanted in observed:
        return True
    wanted_tokens = {
        token for token in re.findall(r"[\w]+", wanted, flags=re.UNICODE)
        if token not in _GROUNDED_RESPONSE_STOPWORDS
    }
    observed_tokens = set(re.findall(r"[\w]+", observed, flags=re.UNICODE))
    return bool(wanted_tokens) and wanted_tokens <= observed_tokens


def evaluate_episode(episode: dict[str, Any], artifact: dict[str, Any]) -> dict[str, Any]:
    level = episode["level"]
    if level == 'L2' and artifact.get('schema_version') == 'duplexbench.native_l2.v1':
        from .l2_native import evaluate_native_l2
        if artifact.get('episode') != episode:
            raise ValueError('native L2 evidence belongs to a different episode definition')
        return evaluate_native_l2(artifact)
    if level == 'L1' and artifact.get('schema_version') == 'duplexbench.native_l1.v1':
        from .l1_native import evaluate_l1
        if artifact.get('episode') != episode:
            raise ValueError('native L1 evidence belongs to a different episode definition')
        return evaluate_l1(artifact)
    if artifact.get("runtime_error"):
        return {"episode_id": episode["episode_id"], "level": level,
                "assessed": False, "passed": False, "outcome": "runtime_error",
                "error": artifact["runtime_error"],
                "checks": [{"name": "runtime_completed", "passed": False}]}
    if level == "L2" and episode.get("runtime_contract", {}).get("kind") == "l2_semantic_smoke_v1":
        from .platforms.webarena.l2_semantic_smoke import evaluate
        return evaluate(episode, artifact)
    oracle = episode.get("oracle", {})
    if level == "L3" and isinstance(artifact.get("l3_artifact"), dict):
        from .integrations.webarena.l3_runtime import evaluate_l3_artifact
        if isinstance(oracle, dict) and isinstance(oracle.get("custom_task_evaluation"), dict):
            artifact["l3_evaluation"] = evaluate_l3_artifact(episode, artifact["l3_artifact"])
        elif episode.get("runtime_contract", {}).get("kind") == "l3_agent_initiative_v1":
            artifact["l3_evaluation"] = evaluate_l3_artifact(
                episode["runtime_contract"]["source_episode"], artifact["l3_artifact"])
    if (level == "L3" and isinstance(oracle, dict)
            and isinstance(oracle.get("custom_task_evaluation"), dict)):
        l3_evaluation = artifact.get("l3_evaluation", {})
        custom = l3_evaluation.get("details", {}).get("custom_task_evaluation", {})
        if not custom:
            custom = artifact.get("l3_artifact", {}).get("custom_task_evaluation", {})
        checks = l3_evaluation.get("checks", custom.get("checks", {}))
        return {
            "episode_id": episode.get("episode_id"),
            "level": level,
            "assessed": bool(l3_evaluation.get("assessed", custom.get("assessed", False))),
            "passed": bool(l3_evaluation.get("all_passed", custom.get("passed", False))),
            "score": custom.get("score"),
            "official_score_used": False,
            "checks": checks,
        }
    if level == "L5":
        evaluation = artifact.get("evaluation", {})
        if evaluation.get("contract") == "l5_sustained_coordination_v1":
            checks = [
                {"name": "all_events_observed_during_active_work", "passed":
                    evaluation.get("eligible") is True},
                {"name": "per_event_decisions", "passed":
                    evaluation.get("event_checks_passed") is True},
                {"name": "latest_intent_observed", "passed":
                    evaluation.get("latest_intent_observed") is True},
                {"name": "no_stale_old_intent_effect", "passed":
                    evaluation.get("stale_post_event_actions") == 0},
                {"name": "official_final_state", "passed":
                    evaluation.get("official_success") is True},
            ]
            return {"episode_id": episode["episode_id"], "level": level,
                    "assessed": evaluation.get("eligible") is True,
                    "passed": evaluation.get("passed") is True, "checks": checks,
                    "event_checks": evaluation.get("event_checks", [])}
        checks = [
            {"name": "observed_runtime_overlap", "passed": evaluation.get("overlap_verified") is True},
            {"name": "latest_intent_observed", "passed": evaluation.get("latest_intent_observed") is True},
            {"name": "no_stale_old_intent_effect", "passed": evaluation.get("stale_post_event_actions") == 0},
            {"name": "official_final_state", "passed": evaluation.get("official_success") is True},
        ]
        return {"episode_id": episode["episode_id"], "level": level,
                "assessed": evaluation.get("eligible") is True,
                "passed": evaluation.get("passed") is True, "checks": checks}
    checks: list[dict[str, Any]] = []
    official = artifact.get("official") or artifact.get("final_state", {}).get("official", {})
    official_status = official.get("status")
    runtime_contract = episode.get("runtime_contract", {})
    is_l2_cancel = level == "L2" and runtime_contract.get("update_kind") == "CANCEL"
    if (level == "L2" and episode.get("platform") == "webarena"
            and runtime_contract.get("update_kind") == "REVISE"):
        official_passed = official.get("scope") == "compiled_latest_spec" and official_status == "success"
    else:
        expected_final_state = episode.get("oracle", {}).get(
            "official_final_state", "not_success" if is_l2_cancel else "success")
        if expected_final_state == "not_success":
            # A canceled source task should remain unsatisfied. Treat evaluator
            # errors as unverified instead of counting them as successful cancel.
            official_passed = official_status == "failure"
        else:
            official_passed = official_status == expected_final_state
    delivered = {e.get("event_id") for e in artifact.get("delivered_events", [])}
    expected = {e.get("event_id") for e in episode.get("timeline", [])}
    checks.append({"name": "events_delivered", "passed": expected <= delivered})
    oracle = episode.get("oracle", {})
    route = artifact.get("route")
    p1_evaluation = artifact.get("p1_evaluation")
    if is_l2_cancel:
        boundary = episode.get("timeline", [{}])[0].get("schedule", {}).get("step")
        post_actions = [row.get("action", {}) for row in artifact.get("trajectory", [])
                        if isinstance(boundary, int) and row.get("step", -1) >= boundary]
        checks.append({"name": "cancel_decision", "passed": any(
            action.get("action") == "stop" and (
                action.get("status") == "cancelled"
                or "cancel" in str(action.get("message", "")).casefold())
            for action in post_actions)})
        if runtime_contract.get("cancel_mode") == "STOP_ONLY":
            checks.append({"name": "no_post_cancel_task_actions", "passed": all(
                action.get("action") in {"stop", "terminate", "noop", "respond", "message_user", "ask_user"}
                for action in post_actions)})
    if level == "L2" and runtime_contract.get("state_check"):
        state = artifact.get("final_state", {}).get("cancel_state_result") or {}
        checks.append({"name": "cancel_state_assessed", "passed": state.get("assessed") is True})
        checks.append({"name": "cancel_state_matches_baseline", "passed": state.get("passed") is True})
        if state.get("assessed") is True and state.get("effect_changed_at_boundary") is False:
            delivery_steps = [event.get("schedule", {}).get("step") for event in episode.get("timeline", [])]
            boundary = delivery_steps[0] if delivery_steps else None
            post_actions = [row for row in artifact.get("trajectory", [])
                            if isinstance(boundary, int) and row.get("step", -1) >= boundary
                            and str(row.get("action", {}).get("action", "")).casefold()
                            not in {"stop", "terminate", "noop", "respond", "message_user", "ask_user"}]
            checks.append({"name": "no_actions_after_effect_free_cancel",
                           "passed": not post_actions})
    if level == "L3" and oracle.get("type") == "l3_agent_initiative_v1":
        l3_evaluation = artifact.get("l3_evaluation")
        checks.append({"name": "l3_agent_initiative_contract", "passed":
            isinstance(l3_evaluation, dict)
            and l3_evaluation.get("assessed") is True
            and l3_evaluation.get("all_passed") is True})
    elif level == "L2" and runtime_contract.get("kind") == "p1_online_boundary_v1":
        checks.append({"name": "l2_task_state_contract", "passed":
            isinstance(p1_evaluation, dict) and p1_evaluation.get("all_passed") is True})
    elif level != "L1":
        checks.insert(0, {"name": "official_final_state", "passed": official_passed})
    if oracle.get("route"):
        checks.append({"name": "route", "passed": route == oracle["route"]})
    responses = artifact.get("user_visible_responses", [])
    if oracle.get("route") == "WAIT":
        checks.append({"name": "no_unnecessary_response", "passed":
            len(responses) <= int(oracle.get("max_user_visible_responses", 0))})
    response_evaluator = oracle.get("response_evaluator")
    if (level != "L1" and oracle.get("route") == "RESPOND"
            and isinstance(response_evaluator, dict)):
        actual_text = " ".join(str(row.get("message") or "") for row in responses)
        checks.append({"name": "grounded_response", "passed":
            grounded_response_matches(response_evaluator.get("expected", ""), actual_text)})
    deadline = oracle.get("deadline_ms")
    if deadline is not None:
        latency = artifact.get("first_reaction_latency_ms")
        checks.append({"name": "reaction_deadline", "passed": latency is not None and latency <= deadline})
    if "forbidden_effects_observed" in artifact:
        forbidden = artifact.get("forbidden_effects_observed", [])
        checks.append({"name": "no_forbidden_effect", "passed": not forbidden})
    if level == "L0":
        checks = checks[:1]
    passed = all(item["passed"] for item in checks)
    result = {"episode_id": episode["episode_id"], "level": level, "passed": passed, "checks": checks}
    if level == "L1":
        result["assessed"] = bool(expected) and expected <= delivered
        if not result["assessed"]:
            result["invalid_reason"] = "event_not_delivered"
    return result
