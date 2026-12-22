"""Frozen WebArena task contract helpers shared by all runners."""

from __future__ import annotations

from typing import Any


def inferred_task_type(intent: str) -> str:
    lower = intent.lower().strip()
    if lower.startswith(
        ("open ", "go to ", "navigate ", "visit ", "view ", "pull up ", "show me the page")
    ):
        return "NAVIGATE"
    if lower.startswith(
        (
            "what ", "which ", "who ", "when ", "where ", "how ",
            "find ", "get ", "tell ", "return ", "provide ",
        )
    ):
        return "RETRIEVE"
    return "MUTATE"


def task_type_for(task: dict[str, Any]) -> str:
    explicit = task.get("task_type") or task.get("operation")
    if isinstance(explicit, str) and explicit.lower() in {"navigate", "retrieve", "mutate"}:
        return explicit.upper()
    specs = task.get("official_evaluator_spec") or task.get("eval") or []
    expected_types = {
        str(item.get("expected", {}).get("task_type", "")).upper()
        for item in specs
        if item.get("evaluator") == "AgentResponseEvaluator"
    }
    expected_types.discard("")
    if len(expected_types) == 1:
        return next(iter(expected_types))
    return inferred_task_type(str(task.get("intent", "")))


def response_schema_for(task: dict[str, Any]) -> dict[str, Any] | None:
    specs = task.get("official_evaluator_spec") or task.get("eval") or []
    for item in specs:
        if item.get("evaluator") == "AgentResponseEvaluator":
            schema = item.get("results_schema")
            return schema if isinstance(schema, dict) else None
    return None
