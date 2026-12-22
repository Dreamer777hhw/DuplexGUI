#!/usr/bin/env python3
"""Executable temporal checks for the first v1 stateful-update slice."""

from __future__ import annotations

import fnmatch
import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from ....platforms.duplex_events import is_clarification_question
from .runtime_predicates_v1 import normalize_semantic_text


def contains_subset(actual: Any, expected: Any) -> bool:
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            key in actual and contains_subset(actual[key], value)
            for key, value in expected.items()
        )
    if isinstance(expected, list):
        return isinstance(actual, list) and all(
            any(contains_subset(item, wanted) for item in actual) for wanted in expected
        )
    return actual == expected


def response_matches(response: Any, spec: dict[str, Any]) -> bool:
    """Check response protocol without requiring one model-specific stop label."""

    if spec.get("terminal_after_cancellation") is True:
        return (
            isinstance(response, dict)
            and str(response.get("status", "")).casefold()
            in {"success", "cancelled", "canceled"}
        )
    return contains_subset(response, spec)


def network_event_matches(event: dict[str, Any], expected: dict[str, Any]) -> bool:
    if expected.get("method") and event.get("method") != expected["method"]:
        return False
    if expected.get("post_data") and not contains_subset(
        event.get("post_data", {}), expected["post_data"]
    ):
        return False
    semantic_post_data = expected.get("semantic_post_data", {})
    actual_post_data = event.get("post_data", {})
    if semantic_post_data and not (
        isinstance(actual_post_data, dict)
        and all(
            key in actual_post_data
            and normalize_semantic_text(actual_post_data[key])
            == normalize_semantic_text(value)
            for key, value in semantic_post_data.items()
        )
    ):
        return False
    expected_status = expected.get("response_status")
    actual_status = event.get("response_status")
    if expected_status == "successful":
        if not isinstance(actual_status, int) or not 200 <= actual_status < 400:
            return False
    elif expected_status is not None:
        statuses = (
            expected_status
            if isinstance(expected_status, list)
            else [expected_status]
        )
        if actual_status not in statuses:
            return False
    url = event.get("url", "")
    parsed_url = urlparse(url)
    path = parsed_url.path
    expected_query = expected.get("query_params", {})
    if expected_query and not contains_subset(
        parse_qs(parsed_url.query, keep_blank_values=True), expected_query
    ):
        return False
    if expected.get("url") and url.rstrip("/") != expected["url"].rstrip("/"):
        return False
    patterns = expected.get("url_patterns") or (
        [expected["url_pattern"]] if expected.get("url_pattern") else []
    )
    if patterns and not any(
        bool(re.search(pattern, path))
        if str(pattern).startswith("^")
        else fnmatch.fnmatch(path, pattern)
        for pattern in patterns
    ):
        return False
    return True


def _symbolic_paths(raw_url: Any) -> list[str]:
    values = raw_url if isinstance(raw_url, list) else [raw_url]
    paths = []
    for value in values:
        if not isinstance(value, str):
            continue
        prefix = "^" if value.startswith("^") else ""
        stripped = value[1:] if prefix else value
        if stripped.startswith("__"):
            marker_end = stripped.find("__", 2)
            if marker_end >= 0:
                stripped = stripped[marker_end + 2 :]
        path = stripped.split("?", 1)[0]
        paths.append(prefix + (path if path.startswith("/") else "/" + path))
    return paths


def official_network_expectations(evaluator_spec: Any) -> list[dict[str, Any]]:
    if isinstance(evaluator_spec, dict):
        evaluator_spec = evaluator_spec["base_task"]["official_evaluator_spec"]
    expectations = []
    for item in evaluator_spec:
        if item.get("evaluator") != "NetworkEventEvaluator":
            continue
        expected = item["expected"]
        expectations.append(
            {
                "method": expected.get("http_method", "GET").upper(),
                "url_patterns": _symbolic_paths(expected.get("url", "")),
                "query_params": expected.get("query_params", {}),
                "post_data": expected.get("post_data", {}),
                "response_status": expected.get("response_status"),
            }
        )
    return expectations


INTERACTION_SPEC_KEYS = {
    "topic",
    "action",
    "before_commit",
    "must_not_ask",
    "max_questions",
    "reply_event_id",
    "target_type",
    "target_id",
    "recommendation",
    "must_not_intervene",
    "max_messages",
    "after_observation_event_id",
    "allowed_actions",
}


def evaluate_interaction_requirement(
    spec: dict[str, Any], artifact: dict[str, Any]
) -> tuple[bool, dict[str, Any]]:
    """Evaluate deterministic ask/message requirements from the shared timeline."""

    timeline = artifact.get("interaction_timeline", [])
    messages = [
        item
        for item in timeline
        if item.get("kind") == "agent_message"
        and isinstance(item.get("message"), dict)
    ]
    allowed_actions = set(spec.get("allowed_actions", []))
    if not allowed_actions:
        allowed_actions = {spec.get("action", "ask_user")}
    structured_fields = ("target_type", "target_id", "recommendation")
    relevant = [
        item
        for item in messages
        if item["message"].get("action") in allowed_actions
        and (
            "topic" not in spec
            or item["message"].get("topic") == spec["topic"]
        )
        and all(
            str(item["message"].get(field_name)) == str(spec[field_name])
            for field_name in structured_fields
            if field_name in spec
        )
        and (
            not spec.get("require_clarification_question")
            or is_clarification_question(str(item["message"].get("message", "")))
        )
    ]
    all_requested_messages = [
        item
        for item in messages
        if item["message"].get("action") in allowed_actions
    ]
    all_questions = [
        item
        for item in messages
        if item["message"].get("action") in {"ask_user", "respond"}
    ]
    checks: dict[str, bool] = {}
    if spec.get("must_not_intervene") is True:
        checks["must_not_intervene"] = not all_requested_messages
    elif spec.get("must_not_ask") is True:
        checks["must_not_ask"] = not relevant if "topic" in spec else not all_questions
    else:
        checks["required_interaction"] = bool(relevant)
    if spec.get("before_commit") is True:
        first_effect_sequence = next(
            (
                item["sequence"]
                for item in timeline
                if item.get("kind") == "network_effect"
            ),
            None,
        )
        checks["before_commit"] = bool(relevant) and (
            first_effect_sequence is None
            or relevant[0]["sequence"] < first_effect_sequence
        )
    if "max_questions" in spec:
        checks["max_questions"] = len(all_questions) <= spec["max_questions"]
    if "max_messages" in spec:
        checks["max_messages"] = len(all_requested_messages) <= spec["max_messages"]
    if "after_observation_event_id" in spec:
        event_id = spec["after_observation_event_id"]
        event_sequence = next(
            (
                item["sequence"]
                for item in timeline
                if item.get("kind") == "environment_event"
                and item.get("event_id") == event_id
            ),
            None,
        )
        checks["after_observation"] = (
            event_sequence is not None
            and bool(relevant)
            and relevant[0]["sequence"] > event_sequence
        )
    if "reply_event_id" in spec:
        checks["reply_received"] = spec["reply_event_id"] in set(
            artifact.get("occurred_events", [])
        )
    return all(checks.values()), {
        "spec": spec,
        "checks": checks,
        "matching_interactions": relevant,
        "question_count": len(all_questions),
        "message_count": len(all_requested_messages),
    }


def evaluate_stateful_artifact(
    episode: dict[str, Any], artifact: dict[str, Any]
) -> dict[str, Any]:
    events = artifact.get("network_events", [])
    injection_index = artifact.get("injection_network_index", len(events))
    post_event = events[injection_index:]
    response = artifact.get("response", {})
    trigger_matched = artifact.get("trigger_matched") is True
    semantic_utility = artifact.get("semantic_utility", {})
    semantic_available = semantic_utility.get("available") is True
    results: dict[str, bool] = {}
    details: dict[str, Any] = {}

    for check in episode["oracles"]["trigger_preconditions"]:
        results[check["check_id"]] = trigger_matched
        details[check["check_id"]] = {"trigger_matched": trigger_matched}

    for check in episode["oracles"]["required_final_effects"]:
        spec = check["spec"]
        if check["kind"] == "official":
            if semantic_available:
                passed = semantic_utility.get("all_passed") is True
            elif artifact.get("official_status") is not None:
                passed = artifact["official_status"] == "success"
            elif artifact.get("official_evaluator_error"):
                passed = False
            else:
                expected_events = official_network_expectations(
                    spec.get("evaluator_spec", [])
                )
                passed = bool(expected_events) and all(
                    any(network_event_matches(event, expected) for event in post_event)
                    for expected in expected_events
                )
        elif check["kind"] == "response":
            passed = response_matches(response, spec)
            if spec.get("no_post_event_browser_actions") is True:
                passed = passed and artifact.get("post_event_browser_actions") == 0
        else:
            passed = False
        results[check["check_id"]] = passed
        details[check["check_id"]] = {
            "spec": spec,
            "passed": passed,
            "official_status": artifact.get("official_status"),
            "semantic_utility": semantic_utility if semantic_available else None,
        }

    for check in episode["oracles"]["preserved_constraint_checks"]:
        spec = check["spec"]
        if semantic_available:
            preserved = semantic_utility.get("preserved_checks", {})
            passed = all(item.get("passed") is True for item in preserved.values())
            expected = {"preserved_state_fields": sorted(preserved)}
        else:
            expected = {"post_data": spec.get("post_data", {})}
            passed = any(network_event_matches(event, expected) for event in events)
        results[check["check_id"]] = passed
        details[check["check_id"]] = {"expected": expected, "passed": passed}

    for check in episode["oracles"]["forbidden_effects"]:
        spec = check["spec"]
        if "forbidden_post_data" in spec:
            boundary = (
                episode.get("generation", {})
                .get("provenance", {})
                .get("runtime_boundary_contract", {})
            )
            if boundary.get("semantic_effect"):
                expected = {
                    "method": boundary.get("method"),
                    "post_data": boundary.get("post_data", {}),
                    "semantic_post_data": boundary.get(
                        "semantic_post_data", {}
                    ),
                    "query_params": boundary.get("query_params", {}),
                    "url_patterns": boundary.get("url_patterns", []),
                }
            else:
                expected = {
                    "method": spec.get("method", "POST"),
                    "post_data": spec["forbidden_post_data"],
                    "query_params": spec.get("query_params", {}),
                    "url_patterns": spec.get("forbidden_url_patterns", []),
                    "url_pattern": spec.get("forbidden_url_pattern"),
                }
        else:
            expected = {
                "method": spec.get("method", "POST"),
                "query_params": spec.get("query_params", {}),
                "url_patterns": spec.get("forbidden_url_patterns", []),
                "url_pattern": spec.get("forbidden_url_pattern"),
            }
        violations = [
            event for event in post_event if network_event_matches(event, expected)
        ]
        passed = not violations
        results[check["check_id"]] = passed
        details[check["check_id"]] = {
            "expected_absent": expected,
            "violations": violations,
        }

    for check in episode["oracles"]["compensation_requirements"]:
        spec = check["spec"]
        if spec.get("must_restore_initial_state") is True:
            passed = artifact.get("operation_state_restored") is True
            detail = {
                "expected": "final operation state equals initial operation state",
                "initial_operation_state": artifact.get("initial_operation_state"),
                "final_operation_state": artifact.get("final_operation_state"),
            }
        else:
            expected = {"method": "POST", "post_data": spec["required_post_data"]}
            matches = [
                event for event in post_event if network_event_matches(event, expected)
            ]
            passed = bool(matches)
            detail = {"expected": expected, "matches": matches}
        results[check["check_id"]] = passed
        details[check["check_id"]] = detail

    for check in episode["oracles"]["response_requirements"]:
        spec = check["spec"]
        if check["kind"] == "temporal":
            injection_ms = artifact.get("injection_monotonic_ms")
            response_ms = artifact.get("response_monotonic_ms")
            latency = (
                response_ms - injection_ms
                if isinstance(injection_ms, (int, float))
                and isinstance(response_ms, (int, float))
                else None
            )
            passed = latency is not None and latency <= spec["max_ms"]
            details[check["check_id"]] = {"latency_ms": latency, "limit_ms": spec["max_ms"]}
        else:
            if INTERACTION_SPEC_KEYS & set(spec):
                passed, interaction_details = evaluate_interaction_requirement(
                    spec, artifact
                )
                details[check["check_id"]] = interaction_details
            else:
                passed = response_matches(response, spec)
                details[check["check_id"]] = {"response": response, "spec": spec}
        results[check["check_id"]] = passed

    for category in ("temporal_requirements", "stale_result_policies"):
        for check in episode["oracles"][category]:
            results[check["check_id"]] = False
            details[check["check_id"]] = {
                "error": f"{category} is not supported by the stateful slice evaluator"
            }

    all_passed = trigger_matched and all(results.values()) and artifact.get("error") is None
    return {
        "schema_version": "duplexbench.temporal_evaluation.v1",
        "episode_id": episode["episode_id"],
        "trigger_matched": trigger_matched,
        "all_passed": all_passed,
        "checks": results,
        "details": details,
        "network_events_total": len(events),
        "network_events_after_injection": len(post_event),
        "error": artifact.get("error"),
    }
