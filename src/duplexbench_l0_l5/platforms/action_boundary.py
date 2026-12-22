"""Fail-closed, task-specific PRE_EFFECT action boundary matching.

This module does not infer which GUI action commits a task. A compiler must
provide an explicit action signature and a runtime must provide an observed
precondition witness. Only then may a caller hold the proposed action and
deliver the user event.
"""

from __future__ import annotations

import ast
import re
import json
from dataclasses import dataclass
from typing import Any, Mapping


def action_signature(action: Any) -> str:
    """Return a stable, exact signature for structured or Python GUI actions.

    Python actions are parsed, never executed. AST normalization ignores only
    whitespace/formatting; it preserves the called function and all arguments.
    """
    if isinstance(action, Mapping):
        return json.dumps(action, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    if isinstance(action, str):
        try:
            tree = ast.parse(action, mode="exec")
        except SyntaxError as exc:
            raise ValueError("GUI action is not valid Python syntax") from exc
        if len(tree.body) != 1 or not isinstance(tree.body[0], ast.Expr):
            raise ValueError("PRE boundary matching requires exactly one Python action expression")
        return ast.dump(tree.body[0].value, annotate_fields=True, include_attributes=False)
    raise TypeError(f"unsupported GUI action type: {type(action).__name__}")


@dataclass
class PreActionBoundaryHook:
    """Match one explicit action at a proven pre-effect state, once only."""

    boundary_id: str
    expected_action_signature: str
    event: dict[str, Any]
    l0_boundary_evidence: dict[str, Any]
    fired: bool = False

    @classmethod
    def from_spec(cls, spec: Mapping[str, Any]) -> "PreActionBoundaryHook":
        if str(spec.get("phase", "")).upper() != "PRE_EFFECT":
            raise ValueError("action boundary hook only accepts PRE_EFFECT specs")
        boundary_id = str(spec.get("boundary_id", "")).strip()
        expected = spec.get("action_signature")
        event = spec.get("event")
        evidence = spec.get("l0_boundary_evidence")
        if not boundary_id or not isinstance(expected, str) or not expected:
            raise ValueError("PRE_EFFECT spec requires boundary_id and exact action_signature")
        if not isinstance(event, dict) or not event.get("event_id"):
            raise ValueError("PRE_EFFECT spec requires a frozen event with event_id")
        if not isinstance(evidence, dict):
            raise ValueError("PRE_EFFECT spec requires replay-verified L0 boundary evidence")
        required = (
            "source_l0_task_id", "source_l0_trace", "source_l0_trace_sha256",
            "official_evaluator_id", "action",
        )
        missing = [key for key in required if not evidence.get(key)]
        if missing:
            raise ValueError("incomplete L0 boundary evidence: " + ", ".join(missing))
        if not re.fullmatch(r"[0-9a-f]{64}", str(evidence["source_l0_trace_sha256"])):
            raise ValueError("L0 boundary evidence requires a SHA-256 trace digest")
        before = evidence.get("score_before_action")
        after = evidence.get("score_after_action")
        if (not isinstance(before, (int, float)) or isinstance(before, bool)
                or not isinstance(after, (int, float)) or isinstance(after, bool)
                or before >= 1.0 or after < 1.0):
            raise ValueError("L0 boundary evidence must show official score transition <1 to >=1")
        if action_signature(evidence["action"]) != expected:
            raise ValueError("action_signature does not match the replay-verified L0 action")
        return cls(boundary_id, expected, event, dict(evidence))

    def matches_action(self, action: Any) -> bool:
        """Check the frozen action signature without probing platform state."""
        return not self.fired and action_signature(action) == self.expected_action_signature

    def before_action(
        self,
        action: Any,
        *,
        pre_effect_witness: bool,
    ) -> dict[str, Any] | None:
        """Return boundary evidence iff exact action and state evidence match.

        The caller must not execute ``action`` when a non-None result is
        returned. Missing/false pre-effect evidence never triggers an event.
        """
        if not self.matches_action(action) or pre_effect_witness is not True:
            return None
        self.fired = True
        return {
            "boundary_id": self.boundary_id,
            "source": "task_action_dispatch",
            "phase": "PRE_EFFECT",
            "action_signature": self.expected_action_signature,
            "pre_effect_witness": True,
            "blocked_before_effect": True,
            "l0_boundary_evidence": dict(self.l0_boundary_evidence),
            "event": dict(self.event),
        }
