"""One-shot watches for evaluator fields changing in live GUI state.

The watch observes the *application value* addressed by an official evaluator,
not the expected value stored in the evaluator configuration. A POST boundary
fires only on a false-to-true transition of the original L0 target.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit


def _as_watch(row: dict[str, Any]) -> dict[str, Any]:
    """Normalize the review artifact's watch row to the runtime form."""
    observer = row.get("observer")
    return {
        "watch_id": row.get("watch_id"),
        "observer": observer,
        "locator_js": row.get("locator_js"),
        "expected": row.get("old_expected_value"),
        "operator": row.get("value_match"),
    }


def _matches(actual: Any, expected: Any, operator: str) -> bool:
    if operator in {"exact_match", "exact_url"}:
        if operator == "exact_url" and isinstance(actual, str) and isinstance(expected, str):
            actual_url, expected_url = urlsplit(actual), urlsplit(expected)
            return (actual_url.path.rstrip("/") == expected_url.path.rstrip("/")
                    and actual_url.query == expected_url.query)
        return actual == expected
    if operator == "contains":
        if isinstance(actual, str):
            return str(expected).casefold() in actual.casefold()
        if isinstance(actual, (list, tuple)):
            return any(_matches(item, expected, "contains") for item in actual)
    return False


class EvaluatorFieldPostWatch:
    """Fire once when the original evaluator target first appears in the UI."""

    def __init__(self, rows: list[dict[str, Any]], event_id: str) -> None:
        if not rows:
            raise ValueError("evaluator field watch needs at least one field")
        self.rows = [_as_watch(row) for row in rows]
        if any(not row.get("watch_id") or row.get("expected") is None for row in self.rows):
            raise ValueError("each evaluator field watch needs watch_id and old_expected_value")
        self.event_id = event_id
        self._baseline: list[bool] | None = None
        self._fired = False

    @classmethod
    def from_episode(cls, episode: dict[str, Any]) -> "EvaluatorFieldPostWatch | None":
        spec = episode.get("evaluator_field_watch")
        if not isinstance(spec, dict):
            return None
        rows = spec.get("post_effect_probe")
        event_id = spec.get("event_id")
        if not isinstance(rows, list) or not event_id:
            raise ValueError("evaluator_field_watch needs post_effect_probe and event_id")
        return cls(rows, str(event_id))

    def _read(self, page: Any) -> tuple[list[Any], list[bool]]:
        actuals: list[Any] = []
        matches: list[bool] = []
        for row in self.rows:
            if row["observer"] == "browser_page.url":
                actual = str(page.url)
            elif row["observer"] == "browser_page.evaluate(locator)":
                locator_js = row.get("locator_js")
                if not isinstance(locator_js, str) or not locator_js.strip():
                    raise ValueError(f"{row['watch_id']}: missing evaluator locator")
                actual = page.evaluate(f"() => ({locator_js})")
            else:
                raise ValueError(f"{row['watch_id']}: unsupported observer {row['observer']!r}")
            actuals.append(actual)
            matches.append(_matches(actual, row["expected"], str(row["operator"])))
        return actuals, matches

    def initialize(self, page: Any) -> dict[str, Any]:
        actuals, matches = self._read(page)
        if all(matches):
            raise ValueError("original evaluator target is already satisfied at reset")
        self._baseline = matches
        return {row["watch_id"]: actual for row, actual in zip(self.rows, actuals)}

    def observe_after_action(self, page: Any, *, step: int) -> dict[str, Any] | None:
        if self._fired:
            return None
        if self._baseline is None:
            raise RuntimeError("initialize evaluator field watch before observing actions")
        actuals, matches = self._read(page)
        # The original effect is observed only when every changed evaluator
        # field satisfies its old target and at least one field just changed.
        if not all(matches) or not any(now and not before for now, before in zip(matches, self._baseline)):
            self._baseline = matches
            return None
        self._fired = True
        return {
            "event_id": self.event_id,
            "phase": "POST_EFFECT_REVERSIBLE",
            "source": "official_evaluator_field_watch",
            "step": step,
            "fields": [
                {"watch_id": row["watch_id"], "expected_old_value": row["expected"],
                 "observed_value": actual, "matched": matched}
                for row, actual, matched in zip(self.rows, actuals, matches)
            ],
        }
