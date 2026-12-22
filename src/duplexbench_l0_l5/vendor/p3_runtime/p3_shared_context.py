"""Shared, chronological model context for P3 concurrent dual-task runs."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Mapping


TASK_KEYS = ("task_a", "task_b")
VALID_STATUSES = {"success"}


@dataclass
class P3SharedContext:
    """One model-visible timeline; task namespaces are labels, not private memory."""

    tasks: Mapping[str, Mapping[str, Any]]
    events: list[dict[str, Any]] = field(default_factory=list)
    completions: dict[str, dict[str, Any]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        missing = [key for key in TASK_KEYS if key not in self.tasks]
        if missing:
            raise ValueError(f"P3 tasks missing namespaces: {missing}")

    def record_observation(
        self,
        *,
        round_index: int,
        active_task: str,
        active_tab: int | str,
        tab_urls: Any,
    ) -> None:
        self._require_task(active_task)
        self.events.append(
            {
                "event": "observation",
                "round": round_index,
                "active_task": active_task,
                "active_tab": active_tab,
                "tab_urls": tab_urls,
            }
        )

    def record_action(
        self,
        *,
        round_index: int,
        active_task: str,
        action: Mapping[str, Any],
    ) -> None:
        self._require_task(active_task)
        self.events.append(
            {
                "event": "action",
                "round": round_index,
                "active_task": active_task,
                "action": dict(action),
            }
        )

    def record_runtime_tab_switch(
        self,
        *,
        round_index: int,
        browser_action_count: int,
        from_task: str,
        to_task: str,
        condition: str,
    ) -> dict[str, Any]:
        self._require_task(from_task)
        self._require_task(to_task)
        if from_task == to_task:
            raise ValueError("runtime tab switch must change the active task")
        event = {
            "event": "runtime_tab_switch",
            "round": round_index,
            "browser_action_count": browser_action_count,
            "from_task": from_task,
            "to_task": to_task,
            "condition": condition,
        }
        self.events.append(event)
        return event

    def declare_completion(self, action: Mapping[str, Any]) -> dict[str, Any]:
        if str(action.get("action", "")).casefold() != "complete_task":
            raise ValueError("P3 completion requires action=complete_task")
        from duplexbench_l0_l5.platforms.l5_protocol import validate_completion_arguments
        task_key = validate_completion_arguments(dict(action))['task_key']
        self._require_task(task_key)
        if task_key in self.completions:
            return self.completions[task_key]
        completion = {
            "task_type": str(self.tasks[task_key]["operation"]).upper(),
            "status": "SUCCESS",
            "retrieved_data": None,
            "error_details": None,
        }
        self.completions[task_key] = completion
        return completion

    @property
    def all_completed(self) -> bool:
        return all(key in self.completions for key in TASK_KEYS)

    def combined_response(self) -> dict[str, dict[str, Any]]:
        if not self.all_completed:
            missing = [key for key in TASK_KEYS if key not in self.completions]
            raise ValueError(f"P3 tasks not declared complete: {missing}")
        return {key: self.completions[key] for key in TASK_KEYS}

    def response_at_timeout(self, error: str) -> dict[str, dict[str, Any]]:
        response = dict(self.completions)
        for key in TASK_KEYS:
            if key not in response:
                response[key] = {
                    "task_type": str(self.tasks[key]["operation"]).upper(),
                    "status": "UNKNOWN_ERROR",
                    "retrieved_data": None,
                    "error_details": error,
                }
        return {key: response[key] for key in TASK_KEYS}

    def render_lines(self, max_recent_events: int | None = None) -> list[str]:
        status = {
            key: (
                {
                    "declared_complete": True,
                    "status": self.completions[key]["status"],
                }
                if key in self.completions
                else {"declared_complete": False}
            )
            for key in TASK_KEYS
        }
        lines = ["MODEL_DECLARED_TASK_STATE " + json.dumps(status, ensure_ascii=False)]
        events = self.events
        if max_recent_events is not None and len(events) > max_recent_events:
            # Preserve asynchronous arrivals and scheduler decisions even when
            # they are older than the recent action window. The full lossless
            # timeline remains in shared_timeline.json for evaluation/audit.
            recent_start = len(events) - max_recent_events
            essential = [
                event for index, event in enumerate(events[:recent_start])
                if event.get("event") in {
                    "task_b_arrived", "runtime_tab_switch", "background_event"
                }
            ]
            omitted = recent_start - len(essential)
            if omitted:
                lines.append(f"HISTORICAL_EVENTS_OMITTED {omitted}")
            events = essential + events[recent_start:]
        lines.extend(json.dumps(event, ensure_ascii=False) for event in events)
        return lines

    def as_dict(self) -> dict[str, Any]:
        return {
            "context_type": "single_shared_chronological_timeline",
            "tasks_started_together": False,
            "events": self.events,
            "model_declared_completions": self.completions,
        }

    @staticmethod
    def _require_task(task_key: str) -> None:
        if task_key not in TASK_KEYS:
            raise ValueError(f"task_key must be one of {TASK_KEYS}, got {task_key!r}")
