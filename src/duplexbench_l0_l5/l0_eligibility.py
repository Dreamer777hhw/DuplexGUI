"""Fail-closed source qualification for L0 task pools.

This module checks that each source item has a concrete, official evaluator
contract that resolves in the platform's own evaluator implementation. It
does not use model success as an eligibility criterion and does not claim that
the evaluator has already executed successfully in a live environment.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any, Iterable


_DOUBLE_BRACE_TEMPLATE = re.compile(r"\{\{[^{}]+\}\}")
_UNRESOLVED_WEBARENA_FIELDS = re.compile(r"<(?:order_id|amount)>", re.IGNORECASE)
_NONEMPTY_URL = re.compile(r"\S")


def canonical_json_sha256(value: Any) -> str:
    payload = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _duplicate_ids(rows: Iterable[dict[str, Any]], key_fn) -> set[str]:
    counts = Counter(key_fn(row) for row in rows)
    return {key for key, count in counts.items() if count > 1}


def _decision(
    platform: str,
    task_id: str,
    reasons: list[str],
    *,
    evidence: dict[str, Any] | None = None,
    traits: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "platform": platform,
        "task_id": task_id,
        "eligible": not reasons,
        "reason_codes": reasons,
        "evidence": evidence or {},
        "traits": traits or [],
    }


def qualify_webarena(
    rows: list[dict[str, Any]],
    official_rows: dict[int, dict[str, Any]],
    official_evaluator_names: set[str],
) -> list[dict[str, Any]]:
    duplicates = _duplicate_ids(rows, lambda row: str(row.get("task_id", "")))
    decisions = []
    for row in rows:
        raw_id = row.get("task_id")
        task_id = str(raw_id)
        reasons: list[str] = []
        evidence: dict[str, Any] = {}

        if not isinstance(raw_id, int) or isinstance(raw_id, bool):
            reasons.append("INVALID_TASK_ID")
            official = None
        else:
            official = official_rows.get(raw_id)
            if official is None:
                reasons.append("NOT_IN_OFFICIAL_DATASET")
        if task_id in duplicates:
            reasons.append("DUPLICATE_TASK_ID")
        if row.get("source") != "webarena_verified":
            reasons.append("UNEXPECTED_SOURCE")
        if not isinstance(row.get("sites"), list) or not row["sites"]:
            reasons.append("MISSING_SITE")
        if not isinstance(row.get("start_urls"), list) or not row["start_urls"]:
            reasons.append("MISSING_START_URL")

        intent = row.get("official_intent")
        if not isinstance(intent, str) or not intent.strip():
            reasons.append("MISSING_INTENT")
        elif _UNRESOLVED_WEBARENA_FIELDS.search(intent):
            reasons.append("UNRESOLVED_INTENT_PLACEHOLDER")
        elif _DOUBLE_BRACE_TEMPLATE.search(intent):
            reasons.append("UNRESOLVED_INTENT_TEMPLATE")

        evaluator_spec = row.get("official_evaluator_spec")
        if not isinstance(evaluator_spec, list) or not evaluator_spec:
            reasons.append("MISSING_OFFICIAL_EVALUATOR_SPEC")
            evaluator_spec = []
        if official is not None and evaluator_spec != official.get("eval"):
            reasons.append("EVALUATOR_SPEC_DIFFERS_FROM_OFFICIAL_SOURCE")
        expected_hash = row.get("evaluator_spec_sha256")
        actual_hash = canonical_json_sha256(evaluator_spec)
        if not isinstance(expected_hash, str) or expected_hash != actual_hash:
            reasons.append("EVALUATOR_SPEC_HASH_MISMATCH")

        resolved_names: list[str] = []
        for index, item in enumerate(evaluator_spec):
            if not isinstance(item, dict):
                reasons.append(f"EVALUATOR_SPEC_{index}_NOT_OBJECT")
                continue
            name = item.get("evaluator")
            if not isinstance(name, str) or not name:
                reasons.append(f"EVALUATOR_SPEC_{index}_MISSING_NAME")
                continue
            resolved_names.append(name)
            if name not in official_evaluator_names:
                reasons.append(f"OFFICIAL_EVALUATOR_NOT_RESOLVED:{name}")
            expected = item.get("expected")
            if not isinstance(expected, dict) or not expected:
                reasons.append(f"EVALUATOR_SPEC_{index}_MISSING_EXPECTED_RULE")
            elif name == "AgentResponseEvaluator":
                if expected.get("status") != "SUCCESS":
                    reasons.append(f"EVALUATOR_SPEC_{index}_MISSING_SUCCESS_RULE")
                if expected.get("task_type") not in ("navigate", "mutate", "retrieve"):
                    reasons.append(f"EVALUATOR_SPEC_{index}_INVALID_TASK_TYPE_RULE")
            elif name == "NetworkEventEvaluator":
                url = expected.get("url")
                valid_url = (
                    isinstance(url, str) and bool(_NONEMPTY_URL.search(url))
                ) or (
                    isinstance(url, list)
                    and bool(url)
                    and all(isinstance(item, str) and item.strip() for item in url)
                )
                if not valid_url:
                    reasons.append(f"EVALUATOR_SPEC_{index}_MISSING_URL_RULE")

        evidence.update(
            {
                "official_source_match": official is not None
                and evaluator_spec == official.get("eval"),
                "evaluator_names": resolved_names,
                "evaluator_spec_sha256": actual_hash,
            }
        )
        decisions.append(_decision("webarena", task_id, reasons, evidence=evidence))
    return decisions


def qualify_androidworld(
    rows: list[dict[str, Any]], registry: dict[str, dict[str, Any]]
) -> list[dict[str, Any]]:
    duplicates = _duplicate_ids(rows, lambda row: str(row.get("task_id", "")))
    decisions = []
    for row in rows:
        task_id = str(row.get("task_id", ""))
        task_type = row.get("task_type")
        reasons: list[str] = []
        evaluator = registry.get(str(task_type)) if task_type is not None else None
        if task_id != f"{task_type}:{row.get('task_idx')}" or not task_id.strip(":"):
            reasons.append("TASK_ID_DOES_NOT_MATCH_TASK_INSTANCE")
        if task_id in duplicates:
            reasons.append("DUPLICATE_TASK_ID")
        if not isinstance(row.get("goal"), str) or not row["goal"].strip():
            reasons.append("MISSING_GOAL")
        elif _DOUBLE_BRACE_TEMPLATE.search(row["goal"]):
            reasons.append("UNRESOLVED_GOAL_PLACEHOLDER")
        if (
            not isinstance(row.get("task_idx"), int)
            or isinstance(row.get("task_idx"), bool)
            or row["task_idx"] < 0
        ):
            reasons.append("INVALID_TASK_INDEX")
        if row.get("task_family") != "android_world":
            reasons.append("UNEXPECTED_TASK_FAMILY")
        if evaluator is None:
            reasons.append("TASK_CLASS_NOT_IN_OFFICIAL_REGISTRY")
        elif evaluator.get("uses_base_default_evaluator") is True:
            reasons.append("TASK_USES_BASE_DEFAULT_EVALUATOR")
        return_evidence = {
            "official_task_class": str(task_type) if evaluator else None,
            "evaluator_owner": evaluator.get("evaluator_owner") if evaluator else None,
            "custom_evaluator": bool(evaluator and not evaluator.get("uses_base_default_evaluator")),
        }
        decisions.append(_decision("androidworld", task_id, reasons, evidence=return_evidence))
    return decisions


def qualify_osworld(
    meta: dict[str, list[str]],
    examples_root: Path,
    official_metric_names: set[str],
) -> list[dict[str, Any]]:
    candidates = [
        (str(domain), str(task_id))
        for domain, task_ids in meta.items()
        for task_id in task_ids
    ]
    duplicates = _duplicate_ids(
        ({"key": f"{domain}/{task_id}"} for domain, task_id in candidates),
        lambda row: row["key"],
    )
    decisions = []
    for domain, task_id in candidates:
        reasons: list[str] = []
        traits: list[str] = []
        config_path = examples_root / domain / f"{task_id}.json"
        if f"{domain}/{task_id}" in duplicates:
            reasons.append("DUPLICATE_TASK_ID")
        if not config_path.is_file():
            reasons.append("OFFICIAL_TASK_CONFIG_MISSING")
            config: dict[str, Any] = {}
        else:
            try:
                config = json.loads(config_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                config = {}
                reasons.append("OFFICIAL_TASK_CONFIG_UNREADABLE")

        if str(config.get("id", "")) != task_id:
            reasons.append("CONFIG_ID_MISMATCH")
        if not isinstance(config.get("instruction"), str) or not config["instruction"].strip():
            reasons.append("MISSING_INSTRUCTION")
        elif _DOUBLE_BRACE_TEMPLATE.search(config["instruction"]):
            reasons.append("UNRESOLVED_INSTRUCTION_PLACEHOLDER")
        if not isinstance(config.get("snapshot"), str) or not config["snapshot"].strip():
            reasons.append("MISSING_INITIAL_SNAPSHOT")

        evaluator = config.get("evaluator")
        if not isinstance(evaluator, dict):
            reasons.append("MISSING_OFFICIAL_EVALUATOR")
            evaluator = {}
        funcs = evaluator.get("func")
        raw_func_names = funcs if isinstance(funcs, list) else [funcs]
        if any(not isinstance(item, str) or not item for item in raw_func_names):
            reasons.append("INVALID_EVALUATOR_FUNCTION_NAME")
        func_names = [item for item in raw_func_names if isinstance(item, str) and item]
        if not func_names:
            reasons.append("MISSING_EVALUATOR_FUNCTION")
        for name in func_names:
            if name not in official_metric_names:
                reasons.append(f"OFFICIAL_EVALUATOR_NOT_RESOLVED:{name}")
        if "infeasible" in func_names:
            # This is an official, deterministic evaluator branch: the task
            # passes only when the agent explicitly returns FAIL.
            traits.append("official_infeasible_task_requires_explicit_fail")
        else:
            if "result" not in evaluator:
                reasons.append("MISSING_EVALUATOR_RULE_INPUT")
            elif evaluator["result"] is None or evaluator["result"] == {}:
                reasons.append("EMPTY_EVALUATOR_RULE_INPUT")
            elif isinstance(funcs, list) and (
                not isinstance(evaluator.get("result"), list)
                or len(evaluator["result"]) != len(funcs)
            ):
                reasons.append("EVALUATOR_AND_RULE_COUNTS_DIFFER")
            if isinstance(funcs, list) and "expected" in evaluator and (
                not isinstance(evaluator["expected"], list)
                or len(evaluator["expected"]) != len(funcs)
            ):
                reasons.append("EVALUATOR_AND_EXPECTED_COUNTS_DIFFER")

        decisions.append(
            _decision(
                "osworld",
                f"{domain}/{task_id}",
                reasons,
                evidence={
                    "official_config": str(config_path),
                    "evaluator_functions": func_names,
                    "evaluator_rule_present": "result" in evaluator or "infeasible" in func_names,
                },
                traits=traits,
            )
        )
    return decisions


def split_qualified_rows(
    rows: list[dict[str, Any]], decisions: list[dict[str, Any]], key_fn
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return accepted original rows and rejected rows with explicit reasons."""
    by_id = {str(item["task_id"]): item for item in decisions}
    accepted = []
    rejected = []
    for row in rows:
        decision = by_id[str(key_fn(row))]
        if decision["eligible"]:
            accepted.append(row)
        else:
            rejected.append({"qualification": decision, "source_task": row})
    return accepted, rejected
