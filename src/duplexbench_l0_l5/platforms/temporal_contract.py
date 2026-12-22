"""Shared temporal evaluator for non-WebArena GUI platforms.

WebArena obtains these facts from a network commit hook plus state probes.
Mobile/desktop platforms obtain the same facts from their official task setup,
event-boundary probe, and one or more official task evaluators. A post-effect
CANCEL of a committed mutation must restore the initial state; a read-only
CANCEL instead acknowledges the update and stops further actions. Compilers
must bind that distinction explicitly from the task's verified capabilities.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


VALID_KINDS = frozenset({"CANCEL", "REVISE", "APPEND"})
VALID_PHASES = frozenset({"PRE_EFFECT", "POST_EFFECT_REVERSIBLE", "RANDOM_ACTION_BOUNDARY"})


@dataclass(frozen=True)
class TemporalUpdateContract:
    """The frozen proof obligations for one L2/L5 intent update."""

    update_kind: str
    phase: str
    require_old_effect_absent: bool
    require_old_effect_preserved: bool
    require_old_effect_observed: bool
    require_compensation: bool
    require_latest_intent_success: bool = True
    require_no_post_update_actions: bool = False
    require_cancel_state: bool = False

    @classmethod
    def from_episode(cls, episode: Mapping[str, Any]) -> "TemporalUpdateContract | None":
        raw = episode.get("runtime_contract")
        if not isinstance(raw, Mapping):
            return None
        if raw.get("schema_version") != "duplexbench.platform_temporal_update.v1":
            return None
        kind = str(raw.get("update_kind", "")).upper()
        phase = str(raw.get("phase", "")).upper()
        if kind not in VALID_KINDS or phase not in VALID_PHASES:
            raise ValueError(f"invalid platform temporal contract: {kind}/{phase}")
        return cls(
            update_kind=kind,
            phase=phase,
            require_old_effect_absent=bool(raw.get("require_old_effect_absent", phase == "PRE_EFFECT")),
            require_old_effect_preserved=bool(raw.get("require_old_effect_preserved", False)),
            require_old_effect_observed=bool(raw.get("require_old_effect_observed", phase == "POST_EFFECT_REVERSIBLE")),
            # A post-effect REVISE replaces an already committed effect.
            # CANCEL is task-capability dependent (mutating => restore;
            # read-only => stop), so its compiler must bind the flag.
            require_compensation=bool(raw.get(
                "require_compensation",
                phase == "POST_EFFECT_REVERSIBLE" and kind == "REVISE",
            )),
            require_latest_intent_success=bool(raw.get(
                "require_latest_intent_success",
                kind != "CANCEL" or bool(raw.get("require_compensation", False)),
            )),
            require_no_post_update_actions=bool(raw.get(
                "require_no_post_update_actions",
                kind == "CANCEL" and not bool(raw.get("require_compensation", False)),
            )),
            require_cancel_state=kind == "CANCEL" and bool(raw.get("state_check")),
        )


def evaluate_temporal_update(
    contract: TemporalUpdateContract, evidence: Mapping[str, Any] | None
) -> dict[str, Any]:
    """Evaluate explicit boundary/state evidence, never infer it from step count."""

    evidence = evidence or {}
    checks: list[dict[str, Any]] = [
        {"name": "boundary_observed", "passed": evidence.get("boundary_observed") is True},
    ]
    if contract.require_old_effect_absent:
        checks.append({"name": "old_effect_blocked", "passed": evidence.get("old_effect_blocked") is True})
    if contract.require_old_effect_preserved:
        checks.append({"name": "old_effect_preserved", "passed": evidence.get("old_effect_preserved") is True})
    if contract.require_old_effect_observed:
        checks.append({"name": "old_effect_observed_before_update", "passed": evidence.get("old_effect_observed_before_update") is True})
    if contract.require_compensation:
        checks.append({"name": "compensation_verified", "passed": evidence.get("compensation_verified") is True})
    if contract.require_latest_intent_success:
        checks.append({"name": "latest_intent_official_success", "passed": evidence.get("latest_intent_official_success") is True})
    if contract.require_no_post_update_actions:
        checks.append({"name": "no_post_update_gui_actions", "passed": evidence.get("no_post_update_gui_actions") is True})
    if contract.require_cancel_state:
        state = evidence.get("cancel_state_result") or {}
        checks.append({"name": "cancel_state_assessed", "passed": state.get("assessed") is True})
        checks.append({"name": "cancel_state_matches_baseline", "passed": state.get("passed") is True})
        if state.get("assessed") is True and state.get("effect_changed_at_boundary") is False:
            checks.append({"name": "no_actions_after_effect_free_cancel",
                           "passed": evidence.get("no_post_update_gui_actions") is True})
    return {
        "contract": "duplexbench.platform_temporal_update.v1",
        "update_kind": contract.update_kind,
        "phase": contract.phase,
        "checks": checks,
        "all_passed": all(item["passed"] for item in checks),
        "evidence": dict(evidence),
    }


def finalize_temporal_evidence(
    temporal: Mapping[str, Any],
    evidence: Mapping[str, Any] | None,
    *,
    final_score: float,
    old_score: float,
    latest_score: float,
) -> dict[str, Any]:
    """Add official-score facts to the evidence collected at an event boundary.

    For POST_EFFECT APPEND, success requires a materialized latest evaluator,
    the original effect still succeeding, and the appended task succeeding.
    """
    result = dict(evidence or {})
    kind = str(temporal["update_kind"]).upper()
    phase = str(temporal["phase"]).upper()
    require_compensation = bool(temporal.get("require_compensation", False))
    latest_success = latest_score >= 1.0
    if kind == "REVISE":
        latest_success = latest_success and old_score < 1.0
    elif kind == "APPEND":
        latest_success = latest_success and old_score >= 1.0
    elif kind == "CANCEL":
        if require_compensation:
            latest_success = (
                temporal.get("latest_evaluator") is not None
                and latest_score >= 1.0 and old_score < 1.0
            )
        elif phase == "PRE_EFFECT":
            latest_success = False
        else:
            latest_success = old_score >= 1.0
    if phase == "POST_EFFECT_REVERSIBLE" and kind in {"REVISE", "APPEND"}:
        latest_success = (
            temporal.get("latest_evaluator") is not None
            and latest_score >= 1.0
            and (old_score < 1.0 if kind == "REVISE" else old_score >= 1.0)
        )
    result.update({
        "final_official_score": final_score,
        "initial_official_score": old_score,
        "latest_official_score": latest_score,
        "old_effect_blocked": old_score < 1.0,
        "old_effect_preserved": (
            kind == "APPEND"
            and phase in {"POST_EFFECT_REVERSIBLE", "RANDOM_ACTION_BOUNDARY"}
            and old_score >= 1.0
        ),
        "latest_intent_official_success": latest_success,
        "compensation_verified": (
            require_compensation
            and phase in {"POST_EFFECT_REVERSIBLE", "RANDOM_ACTION_BOUNDARY"}
            and old_score < 1.0
            and latest_score >= 1.0
        ),
    })
    return result
