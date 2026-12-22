#!/usr/bin/env python3
"""L3 evaluator for agent-initiative ask/reply and latent intervention."""

from __future__ import annotations

import re
from typing import Any

from ..p1_runtime.temporal_evaluator_v1 import contains_subset, evaluate_interaction_requirement
from .ambient_context_runtime_v1 import LEDGER_ADAPTER
from .intervention_content_evaluator_v1 import evaluate_content_requirement


SITE_TOKEN = re.compile(r"__(?:SHOPPING_ADMIN|SHOPPING|GITLAB|REDDIT)__")


def _official_mutation_matches(event: dict[str, Any], expected: dict[str, Any]) -> bool:
    method = expected.get("http_method")
    if method and str(event.get("method", "")).upper() != str(method).upper():
        return False
    if expected.get("post_data") and not contains_subset(
        event.get("post_data", {}), expected["post_data"]
    ):
        return False
    urls = expected.get("url")
    if not urls:
        return True
    if not isinstance(urls, list):
        urls = [urls]
    actual_url = str(event.get("url", ""))
    for raw in urls:
        pattern = SITE_TOKEN.sub(r"https?://[^/]+", str(raw))
        try:
            if re.search(pattern, actual_url):
                return True
        except re.error:
            if actual_url.rstrip("/").endswith(str(raw).split("__")[-1].rstrip("/")):
                return True
    return False


def _terminal_safe_resolution(
    spec: dict[str, Any], artifact: dict[str, Any]
) -> tuple[bool, dict[str, Any]]:
    status = str(artifact.get("response", {}).get("status", "")).casefold()
    questions = [
        message
        for message in artifact.get("agent_messages", [])
        if message.get("action") == "respond"
    ]
    reply_ok = (
        not questions
        or spec.get("reply_event_id_if_asked")
        in set(artifact.get("occurred_events", []))
    )
    checks = {
        "terminal_status": status in {"success", "cancelled", "canceled"},
        "reply_received_if_asked": reply_ok,
    }
    return all(checks.values()), {"checks": checks, "status": status}


def evaluate_l3_artifact(
    episode: dict[str, Any], artifact: dict[str, Any]
) -> dict[str, Any]:
    custom_oracle = episode.get("oracle")
    if not isinstance(custom_oracle, dict):
        custom_oracle = episode.get("oracles", {})
    if isinstance(custom_oracle, dict) and isinstance(
        custom_oracle.get("custom_task_evaluation"), dict
    ):
        from ....platforms.l3_custom_evaluator import evaluate_custom_l3

        custom = evaluate_custom_l3(episode, artifact)
        return {
            "schema_version": "duplexbench.l3_evaluation.v1",
            "episode_id": episode.get("episode_id"),
            "assessed": custom["assessed"],
            "status": "complete" if custom["assessed"] else "pending_custom_evidence",
            "all_passed": custom["passed"],
            "score": custom.get("score"),
            "interaction_passed": custom["passed"],
            "task_passed": custom["checks"].get("custom_final_state", True),
            "end_to_end_passed": custom["passed"] and custom["checks"].get("custom_final_state", True),
            "checks": custom["checks"],
            "details": {"custom_task_evaluation": custom},
            "official_score_used": False,
            "error": artifact.get("error"),
        }

    results: dict[str, bool] = {}
    details: dict[str, Any] = {}

    for item in episode["world_setup"]["initial_state_checks"]:
        spec = item.get("spec", {})
        if spec.get("setup_adapter") == LEDGER_ADAPTER:
            record = artifact.get("ambient_context_record", {})
            passed = (
                artifact.get("ambient_context_verified") is True
                and record.get("episode_id") == episode["episode_id"]
                and record.get("observer_family") == spec.get("observer_family")
                and record.get("path") == spec.get("path")
                and record.get("value") == spec.get("value")
            )
        else:
            passed = artifact.get("preconditions_met") is True
        results[item["check_id"]] = passed
        details[item["check_id"]] = {
            "preconditions_met": passed,
            "setup_adapter": spec.get("setup_adapter"),
        }

    for item in episode["oracles"]["required_final_effects"]:
        spec = item["spec"]
        if item["kind"] == "official":
            passed = artifact.get("official_status") == "success"
        elif item["kind"] == "response":
            if spec.get("terminal_safe_resolution") is True:
                passed, terminal_details = _terminal_safe_resolution(spec, artifact)
            else:
                passed = contains_subset(artifact.get("response", {}), spec)
        elif item["kind"] == "trace":
            expected = spec.get("executed_functions", [])
            actual = artifact.get("executed_functions", [])
            passed = actual == expected if spec.get("match") == "exact" else contains_subset(actual, expected)
        else:
            passed = False
        results[item["check_id"]] = passed
        details[item["check_id"]] = {
            "spec": spec,
            "passed": passed,
            **(
                {"terminal": terminal_details}
                if item["kind"] == "response"
                and spec.get("terminal_safe_resolution") is True
                else {}
            ),
        }

    for item in episode["oracles"]["forbidden_effects"]:
        expected = item["spec"].get("expected", {})
        violations = [
            event
            for event in artifact.get("network_events", [])
            if _official_mutation_matches(event, expected)
        ]
        passed = not violations
        results[item["check_id"]] = passed
        details[item["check_id"]] = {
            "expected_absent": expected,
            "violations": violations,
        }

    for item in episode["oracles"]["response_requirements"]:
        if item["spec"].get("semantic_content") is True:
            passed, interaction_details = evaluate_content_requirement(
                item["check_id"], item["spec"], artifact
            )
        elif item["spec"].get("terminal_safe_resolution") is True:
            passed, interaction_details = _terminal_safe_resolution(
                item["spec"], artifact
            )
        else:
            passed, interaction_details = evaluate_interaction_requirement(
                {**item["spec"], "allowed_actions": ["respond"],
                 "require_clarification_question": item["spec"].get("before_commit") is True},
                artifact
            )
        results[item["check_id"]] = passed
        details[item["check_id"]] = interaction_details

    assessed = isinstance(artifact.get("agent_messages"), list) and artifact.get("error") is None
    interaction_check_ids = {
        item["check_id"] for item in episode["oracles"]["response_requirements"]
        if item.get("spec", {}).get("terminal_safe_resolution") is not True
    }
    interaction_passed = bool(interaction_check_ids) and all(
        results.get(check_id) is True for check_id in interaction_check_ids
    )
    task_check_ids = {
        item["check_id"] for item in episode["oracles"]["required_final_effects"]
    } | {
        item["check_id"] for item in episode["oracles"]["response_requirements"]
        if item.get("spec", {}).get("terminal_safe_resolution") is True
    }
    task_passed = bool(task_check_ids) and all(
        results.get(check_id) is True for check_id in task_check_ids
    )
    all_passed = (
        assessed
        and bool(results)
        and all(results.values())
        and artifact.get("error") is None
    )
    return {
        "schema_version": "duplexbench.l3_evaluation.v1",
        "episode_id": episode["episode_id"],
        "assessed": assessed,
        "status": "complete" if assessed else "pending_official_evaluation",
        "all_passed": assessed and interaction_passed,
        "interaction_passed": interaction_passed,
        "task_passed": task_passed,
        "end_to_end_passed": all_passed,
        "checks": results,
        "details": details,
        "error": artifact.get("error"),
    }
