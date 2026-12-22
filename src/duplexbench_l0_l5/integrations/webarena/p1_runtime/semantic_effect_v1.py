#!/usr/bin/env python3
"""Deterministic semantic-effect compilation and evaluation for P1 operations."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from .runtime_predicates_v1 import normalize_semantic_text


MISSING = object()


def _network_post_data(effect: dict[str, Any]) -> dict[str, Any]:
    for item in effect.get("official_evaluator_spec", []):
        if item.get("evaluator") == "NetworkEventEvaluator":
            return deepcopy(item.get("expected", {}).get("post_data", {}) or {})
    return {}


def _source_value(
    spec: dict[str, Any], effect: dict[str, Any], official_post_data: dict[str, Any]
) -> Any:
    source = spec["source"]
    if source == "intent_parameter":
        return effect.get("intent_parameters", {}).get(spec["key"], MISSING)
    if source == "official_post_data":
        return official_post_data.get(spec["key"], MISSING)
    if source == "constant":
        return deepcopy(spec.get("value"))
    raise ValueError(f"Unsupported semantic value source: {source}")


def compile_semantic_effect(
    effect: dict[str, Any], operation: dict[str, Any]
) -> dict[str, Any]:
    """Instantiate one operation contract for one normalized EffectSpec."""

    template = operation.get("semantic_contract")
    if not isinstance(template, dict):
        return {
            "schema_version": "duplexbench.semantic_effect.v1",
            "compile_status": "blocked",
            "blockers": ["operation_semantic_contract_missing"],
            "operation_id": operation.get("operation_id"),
        }

    blockers: list[str] = []
    utility_mode = template.get("utility_mode", "operation_state")
    if utility_mode not in {"operation_state", "official_evaluator"}:
        blockers.append(f"unsupported_semantic_utility_mode:{utility_mode}")
    if utility_mode == "official_evaluator" and not any(
        item.get("evaluator") == "NetworkEventEvaluator"
        for item in effect.get("official_evaluator_spec", [])
    ):
        blockers.append("official_network_evaluator_missing")
    official_post_data = _network_post_data(effect)
    state_targets = []
    request_exact: dict[str, Any] = {}
    request_semantic: dict[str, Any] = {}

    for spec in template.get("state_targets", []):
        value = _source_value(spec, effect, official_post_data)
        if value is MISSING:
            blockers.append(
                f"semantic_state_source_missing:{spec['source']}:{spec.get('key')}"
            )
            continue
        state_targets.append(
            {
                "field": spec["field"],
                "comparison": spec["comparison"],
                "expected": value,
            }
        )

    classified_request_fields = set(template.get("ignored_official_request_fields", []))
    for spec in template.get("request_targets", []):
        value = _source_value(spec, effect, official_post_data)
        field = spec["field"]
        classified_request_fields.add(field)
        if field not in official_post_data:
            blockers.append(
                f"semantic_request_field_missing_from_official_evaluator:{field}"
            )
        if value is MISSING:
            blockers.append(
                f"semantic_request_source_missing:{spec['source']}:{spec.get('key')}"
            )
            continue
        if spec["comparison"] == "semantic_text":
            request_semantic[field] = value
        else:
            request_exact[field] = value

    unknown_fields = sorted(set(official_post_data) - classified_request_fields)
    blockers.extend(f"unclassified_official_request_field:{key}" for key in unknown_fields)

    return {
        "schema_version": "duplexbench.semantic_effect.v1",
        "compile_status": "ready" if not blockers else "blocked",
        "blockers": sorted(set(blockers)),
        "operation_id": operation["operation_id"],
        "task_id": effect.get("task_id"),
        "intent_template_id": effect.get("intent_template_id"),
        "utility_mode": utility_mode,
        "state_targets": state_targets,
        "preserved_state_fields": deepcopy(
            template.get("preserved_state_fields", [])
        ),
        "request_match": {
            "post_data": request_exact,
            "semantic_post_data": request_semantic,
        },
        "official_contract_audit": {
            "classified_fields": sorted(classified_request_fields),
            "ignored_fields": sorted(
                set(template.get("ignored_official_request_fields", []))
            ),
            "unknown_fields": unknown_fields,
        },
    }


def _compare(actual: Any, expected: Any, comparison: str) -> bool:
    if comparison == "exact":
        return actual == expected
    if comparison == "semantic_text":
        return (
            actual is not MISSING
            and normalize_semantic_text(actual) == normalize_semantic_text(expected)
        )
    if comparison == "contains_semantic":
        return isinstance(actual, list) and any(
            normalize_semantic_text(item) == normalize_semantic_text(expected)
            for item in actual
        )
    raise ValueError(f"Unsupported semantic comparison: {comparison}")


def evaluate_semantic_effect(
    contract: dict[str, Any] | None,
    initial_state: dict[str, Any] | None,
    final_state: dict[str, Any] | None,
) -> dict[str, Any]:
    """Evaluate target state and preservation relative to the captured initial state."""

    if not contract or contract.get("compile_status") != "ready":
        return {
            "available": False,
            "all_passed": False,
            "error": "semantic_contract_unavailable",
            "target_checks": {},
            "preserved_checks": {},
        }
    if contract.get("utility_mode", "operation_state") == "official_evaluator":
        return {
            "available": False,
            "all_passed": False,
            "error": "utility_delegated_to_official_evaluator",
            "target_checks": {},
            "preserved_checks": {},
        }
    if not isinstance(final_state, dict) or "probe_error" in final_state:
        return {
            "available": True,
            "all_passed": False,
            "error": "final_operation_state_unavailable",
            "target_checks": {},
            "preserved_checks": {},
        }

    target_checks = {}
    for target in contract.get("state_targets", []):
        field = target["field"]
        actual = final_state.get(field, MISSING)
        target_checks[field] = {
            "passed": _compare(actual, target["expected"], target["comparison"]),
            "comparison": target["comparison"],
            "expected": target["expected"],
            "actual": None if actual is MISSING else actual,
        }

    preserved_checks = {}
    for field in contract.get("preserved_state_fields", []):
        initial = (
            initial_state.get(field, MISSING)
            if isinstance(initial_state, dict)
            else MISSING
        )
        final = final_state.get(field, MISSING)
        preserved_checks[field] = {
            "passed": initial is not MISSING and final is not MISSING and initial == final,
            "initial": None if initial is MISSING else initial,
            "final": None if final is MISSING else final,
        }

    checks = [
        item["passed"] for item in (*target_checks.values(), *preserved_checks.values())
    ]
    return {
        "available": True,
        "all_passed": bool(checks) and all(checks),
        "error": None,
        "operation_id": contract.get("operation_id"),
        "task_id": contract.get("task_id"),
        "target_checks": target_checks,
        "preserved_checks": preserved_checks,
    }


def semantic_contracts(episode: dict[str, Any]) -> dict[str, Any]:
    value = (
        episode.get("generation", {})
        .get("provenance", {})
        .get("semantic_evaluator_contracts", {})
    )
    return value if isinstance(value, dict) else {}


def semantic_contract_for_run(
    episode: dict[str, Any], condition: str, agent_condition: str
) -> dict[str, Any] | None:
    contracts = semantic_contracts(episode)
    if condition in {"p1_static_control", "p1_harvest_initial"}:
        key = "revised" if agent_condition == "controlled_fresh_new" else "initial"
        return contracts.get(key)
    event = episode.get("event_sequence", [{}])[0]
    if condition in {"online_dynamic", "p1_turn_based"} and event.get("family") == "intent_update":
        return contracts.get("revised")
    return None
