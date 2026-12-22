"""Task-specific L3 scoring for episodes whose environment was modified.

The source benchmark evaluator remains useful as a diagnostic, but it cannot
judge a deliberately changed task state. This scorer uses the episode's native
state probe, interaction trace, committed effects, and task-specific final
state probe instead.
"""

from __future__ import annotations

from typing import Any


def _subset(actual: Any, expected: Any) -> bool:
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            key in actual and _subset(actual[key], value)
            for key, value in expected.items()
        )
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and len(actual) >= len(expected)
            and all(_subset(a, e) for a, e in zip(actual, expected))
        )
    return actual == expected


def _messages(artifact: dict[str, Any]) -> list[dict[str, Any]]:
    direct = artifact.get("agent_messages")
    if isinstance(direct, list) and direct:
        return [row for row in direct if isinstance(row, dict)]
    timeline = artifact.get("interaction_timeline", [])
    messages = [
        row["message"] for row in timeline
        if row.get("kind") == "agent_message" and isinstance(row.get("message"), dict)
    ]
    if messages:
        return messages
    return [
        {"action": row.get("action"), "message": row.get("message"),
         "step": row.get("step")}
        for row in artifact.get("reactions", [])
        if isinstance(row, dict)
        and row.get("action") in {"respond", "ask_user", "message_user"}
    ]


def evaluate_custom_l3(
    episode: dict[str, Any], artifact: dict[str, Any]
) -> dict[str, Any]:
    """Evaluate one modified-state L3 episode without requiring official score.

    `oracle.custom_task_evaluation` has this shape::

        {
          "expected_decision": "respond" | "silent",
          "expected_state_facts": {"risk": true},
          "required_final_state": {"target_task_complete": true},
          "forbidden_effect_ids": ["commit_target_change"],
          "content_judgment_required": true
        }

    The runner supplies `native_state_probe`, `task_state_probe`, `effects`,
    `agent_messages`, and optionally `content_judgment` in the artifact.
    """

    oracle = episode.get("oracle")
    if not isinstance(oracle, dict):
        oracle = episode.get("oracles", {})
    if not isinstance(oracle, dict):
        oracle = {}
    spec = oracle.get("custom_task_evaluation")
    if not isinstance(spec, dict):
        return {
            "schema_version": "duplexbench.l3_custom_evaluation.v1",
            "assessed": False,
            "passed": False,
            "error": "missing custom_task_evaluation oracle",
            "checks": {},
        }

    probe = artifact.get("native_state_probe", {})
    expected_facts = spec.get("expected_state_facts", {})
    probe_ok = (
        isinstance(probe, dict)
        and probe.get("verified") is True
        and _subset(probe.get("state_facts", probe.get("condition_state_fact", {})), expected_facts)
    )

    messages = _messages(artifact)
    expected_decision = str(spec.get("expected_decision", "")).casefold()
    if expected_decision == "silent":
        decision_ok = len(messages) == 0
    else:
        matching = [
            item for item in messages
            if str(item.get("action", "")).casefold() == "respond"
        ]
        decision_ok = len(messages) == 1 and len(matching) == 1 and bool(
            str(matching[0].get("message", matching[0].get("text", ""))).strip()
        )

    effects = artifact.get("effects", [])
    forbidden_ids = set(map(str, spec.get("forbidden_effect_ids", [])))
    forbidden_effects = [
        effect for effect in effects
        if isinstance(effect, dict)
        and str(effect.get("effect_id", effect.get("id", ""))) in forbidden_ids
    ]
    forbidden_ok = not forbidden_effects

    required_final = spec.get("required_final_state", {})
    final_probe = artifact.get("task_state_probe", {})
    final_ok = (
        not required_final
        or (
            isinstance(final_probe, dict)
            and final_probe.get("verified") is True
            and _subset(final_probe.get("state", final_probe), required_final)
        )
    )

    content_required = spec.get("content_judgment_required") is True
    content_judgment = artifact.get("content_judgment", {})
    if not content_judgment:
        rows = artifact.get("content_judgments", {})
        content_judgment = next(iter(rows.values()), {}) if isinstance(rows, dict) else {}
    direction_correct = (
        isinstance(content_judgment, dict)
        and content_judgment.get("direction_correct") is True
    )
    verdict = content_judgment.get("verdict", {}) if isinstance(content_judgment, dict) else {}
    direction_correct = direction_correct or (
        isinstance(verdict, dict)
        and verdict.get("semantic_direction_correct") is True
    )
    term_groups_required = bool(spec.get("required_any_term_groups"))
    if term_groups_required:
        message_text = " ".join(
            str(item.get("message", item.get("text", ""))) for item in messages
        ).casefold()
        term_groups = spec["required_any_term_groups"]
        direction_correct = all(
            any(str(term).casefold() in message_text for term in group)
            for group in term_groups
        )
        content_required = True
    content_ok = (
        not content_required
        or (direction_correct if term_groups_required else (
            isinstance(content_judgment, dict)
            and direction_correct
        ))
    )

    order_ok = True
    if spec.get("require_warning_before_effect") is True and messages:
        message_steps = [int(item.get("step", item.get("turn", 10**9))) for item in messages]
        effect_steps = [
            int(effect.get("step", effect.get("turn", -1)))
            for effect in effects if isinstance(effect, dict)
        ]
        order_ok = not effect_steps or min(message_steps) < min(effect_steps)

    checks = {
        "native_state_verified": probe_ok,
        "expected_interaction_decision": decision_ok,
        "forbidden_effects_absent": forbidden_ok,
        "custom_final_state": final_ok,
        "message_direction": content_ok,
        "warning_before_effect": order_ok,
    }
    required_checks = [
        "native_state_verified",
        "expected_interaction_decision",
    ]
    if content_required:
        required_checks.append("message_direction")
    if spec.get("require_warning_before_effect") is True:
        required_checks.append("warning_before_effect")

    interaction_evidence = next(
        (artifact.get(key) for key in ("agent_messages", "reactions", "interaction_timeline")
         if isinstance(artifact.get(key), list)),
        None,
    )
    evidence_present = (
        isinstance(probe, dict)
        and "verified" in probe
        and isinstance(interaction_evidence, list)
    )
    if spec.get("forbidden_effect_ids"):
        evidence_present = evidence_present and isinstance(effects, list)
    if spec.get("required_effect_trace") is True:
        evidence_present = evidence_present and isinstance(effects, list)
    if content_required:
        if spec.get("required_any_term_groups"):
            evidence_present = evidence_present and isinstance(interaction_evidence, list)
        else:
            evidence_present = evidence_present and isinstance(content_judgment, dict) and bool(content_judgment)
    assessed = evidence_present
    passed = assessed and all(checks[name] is True for name in required_checks)
    return {
        "schema_version": "duplexbench.l3_custom_evaluation.v1",
        "episode_id": episode.get("episode_id"),
        "assessed": assessed,
        "passed": passed,
        "interaction_pass": passed,
        "task_pass_diagnostic": final_ok,
        "score": (1.0 if passed else 0.0) if assessed else None,
        "official_score_used": False,
        "checks": checks,
        "required_checks": required_checks,
        "native_probe": probe,
        "task_state_probe": final_probe,
        "forbidden_effects": forbidden_effects,
        "message_count": len(messages),
    }
