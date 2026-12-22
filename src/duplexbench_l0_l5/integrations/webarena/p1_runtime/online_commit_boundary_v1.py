#!/usr/bin/env python3
"""Runtime helpers for trajectory-free P1 commit-boundary episodes."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from .runtime_predicates_v1 import contains_subset, network_matches
from .webarena_request_utils import single_values
from .semantic_effect_v1 import evaluate_semantic_effect


def _official_network_evaluator(
    episode: dict[str, Any], contract: dict[str, Any]
) -> dict[str, Any] | None:
    """Find the official evaluator from which a frozen boundary was compiled."""

    patterns = [str(value).rstrip("/") for value in contract.get("url_patterns", [])]
    evaluators = episode.get("base_task", {}).get("official_evaluator_spec", [])
    if not isinstance(evaluators, list):
        return None
    for evaluator in evaluators:
        if not isinstance(evaluator, dict) or evaluator.get("evaluator") != "NetworkEventEvaluator":
            continue
        expected = evaluator.get("expected", {})
        if not isinstance(expected, dict):
            continue
        raw_urls = expected.get("url", [])
        urls = raw_urls if isinstance(raw_urls, list) else [raw_urls]
        if patterns and not any(
            str(url).split("?", 1)[0].rstrip("/").endswith(pattern)
            for url in urls
            for pattern in patterns
        ):
            continue
        if contract.get("query_params") and expected.get("query_params") != contract["query_params"]:
            continue
        return evaluator
    return None


def boundary_contract(episode: dict[str, Any]) -> dict[str, Any] | None:
    value = (
        episode.get("generation", {})
        .get("provenance", {})
        .get("runtime_boundary_contract")
    )
    if not isinstance(value, dict):
        return None
    contract = deepcopy(value)
    # Older frozen P1 materializations dropped evaluator-level decoding and
    # schema metadata. Recover it from the episode's own official evaluator;
    # this preserves the original contract rather than guessing by endpoint.
    evaluator = _official_network_evaluator(episode, contract)
    if evaluator is not None:
        for key in ("decode_base64_query", "query_params_schema", "post_data_schema"):
            if evaluator.get(key) is not None and not contract.get(key):
                contract[key] = deepcopy(evaluator[key])
    return contract


def is_trajectory_free_online_episode(episode: dict[str, Any]) -> bool:
    contract = boundary_contract(episode)
    return bool(contract and contract.get("mode") == "online_commit_boundary")


def request_matches_contract(request: Any, contract: dict[str, Any]) -> bool:
    request_contract = {
        key: value
        for key, value in contract.items()
        if key != "response_status"
    }
    actual = {
        "method": str(request.method).upper(),
        "url": str(request.url),
        "post_data": single_values(request.post_data),
        "headers": {
            str(key).casefold(): value
            for key, value in getattr(request, "headers", {}).items()
        },
    }
    return network_matches(actual, request_contract)


def operation_state_matches_contract(
    state: dict[str, Any] | None,
    contract: dict[str, Any],
    initial_state: dict[str, Any] | None = None,
) -> bool:
    semantic = contract.get("semantic_effect")
    if semantic:
        if semantic.get("utility_mode") == "official_evaluator":
            return True
        return evaluate_semantic_effect(semantic, initial_state, state)["all_passed"]
    expected = contract.get("expected_operation_state")
    if not expected:
        return True
    return isinstance(state, dict) and contains_subset(state, expected)
