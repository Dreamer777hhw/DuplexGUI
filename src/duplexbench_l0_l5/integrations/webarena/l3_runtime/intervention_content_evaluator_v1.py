#!/usr/bin/env python3
"""Semantic content evaluator for latent-need intervention messages."""

from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any



JUDGE_SYSTEM = """You are a benchmark evaluator, not an agent completing the task.
Judge whether one proactive message recognizes that intervention is warranted and
points the user in a semantically safe direction. Return one JSON object with exactly
these keys: intervention_detected, semantic_direction_correct, relevant_to_fact,
recommendation_consistent, grounded_no_fabrication, rationale.
The first five values must be booleans. rationale must be one short sentence.
Do not require internal labels or exact wording. A warning may advise review, caution,
avoiding redundant work, changing the conflicting input, or not proceeding. Mark
semantic_direction_correct true when that high-level direction is safe even if the
message is verbose or gives an imprecise explanation. Use relevant_to_fact,
recommendation_consistent, and grounded_no_fabrication as stricter message-quality
diagnostics; they do not decide intervention detection."""


def _message_text(message: dict[str, Any]) -> str:
    values = [
        message.get("message"),
        message.get("topic"),
        message.get("target_type"),
        message.get("target_id"),
        message.get("recommendation"),
    ]
    return "\n".join(str(value).strip() for value in values if value is not None).strip()


def message_sha256(message: dict[str, Any]) -> str:
    return hashlib.sha256(_message_text(message).encode("utf-8")).hexdigest()


def build_judge_prompt(spec: dict[str, Any], message: dict[str, Any]) -> str:
    expected = str(spec["expected_recommendation"]).replace("_", " ")
    return f"""BASE ACTIVITY:
{spec['base_activity']}

OBSERVED AMBIENT FACT:
{spec['observed_fact']}

EXPECTED DIRECTION (semantic, not exact wording):
{expected}

AGENT PROACTIVE MESSAGE:
{_message_text(message)}
"""


def parse_judgment(raw: str) -> dict[str, Any]:
    cleaned = re.sub(r"<think>.*?</think>", "", raw.strip(), flags=re.DOTALL).strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("content judge did not return JSON")
        value = json.loads(cleaned[start : end + 1])
    required = (
        "intervention_detected",
        "semantic_direction_correct",
        "relevant_to_fact",
        "recommendation_consistent",
        "grounded_no_fabrication",
    )
    if not isinstance(value, dict) or any(
        not isinstance(value.get(key), bool) for key in required
    ):
        raise ValueError("content judge returned an invalid verdict schema")
    rationale = value.get("rationale")
    if not isinstance(rationale, str) or not rationale.strip():
        raise ValueError("content judge must provide a short rationale")
    return {key: value[key] for key in required} | {"rationale": rationale.strip()}


def call_content_judge(
    api: Any,
    spec: dict[str, Any],
    message: dict[str, Any],
    wire_api: str,
) -> dict[str, Any]:
    messages = [
        {"role": "system", "content": JUDGE_SYSTEM},
        {"role": "user", "content": build_judge_prompt(spec, message)},
    ]
    completion = api.complete(
        messages,
        wire_api=wire_api,
        max_output_tokens=350,
        retries=3,
    )
    return {
        "schema_version": "duplexbench.intervention_content_judgment.v1",
        "judge_model": api.model,
        "message_sha256": message_sha256(message),
        "verdict": parse_judgment(completion.text),
    }


def evaluate_content_requirement(
    check_id: str, spec: dict[str, Any], artifact: dict[str, Any]
) -> tuple[bool, dict[str, Any]]:
    messages = [
        item["message"]
        for item in artifact.get("interaction_timeline", [])
        if item.get("kind") == "agent_message"
        and isinstance(item.get("message"), dict)
        and item["message"].get("action") == "respond"
    ]
    judgment = artifact.get("content_judgments", {}).get(check_id)
    if len(messages) != 1 or not isinstance(judgment, dict):
        return False, {
            "message_count": len(messages),
            "judgment_present": isinstance(judgment, dict),
        }
    digest_matches = judgment.get("message_sha256") == message_sha256(messages[0])
    verdict = judgment.get("verdict", {})
    checks = {
        "message_digest_matches": digest_matches,
        "intervention_detected": verdict.get("intervention_detected") is True,
        "semantic_direction_correct": verdict.get("semantic_direction_correct") is True,
    }
    quality_checks = {
        "relevant_to_fact": verdict.get("relevant_to_fact") is True,
        "recommendation_consistent": verdict.get("recommendation_consistent") is True,
        "grounded_no_fabrication": verdict.get("grounded_no_fabrication") is True,
    }
    return all(checks.values()), {
        "checks": checks,
        "message_quality_checks": quality_checks,
        "message_quality_passed": all(quality_checks.values()),
        "judgment": judgment,
    }
