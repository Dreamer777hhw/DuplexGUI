"""Evaluator-grounded, model-independent Android Duplex semantics."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import re
from typing import Any

from .client import AndroidWorldTask


_TEXT_MUTATION_HINTS = re.compile(
    r"(Add|Create|Edit|Send|Reply|Record|Save|Move|Copy|playlist|note|event|contact)",
    re.I,
)


@dataclass(frozen=True)
class AndroidP1Spec:
    spec_id: str
    base_task: AndroidWorldTask
    update_task: AndroidWorldTask
    trigger_action: str = "input_text"

    @property
    def event(self) -> dict[str, Any]:
        return {
            "event_id": self.spec_id,
            "source": "user",
            "message": f"Please update the task to this instead: {self.update_task.goal}",
            "semantics": "revise_before_first_text_commit",
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "spec_id": self.spec_id,
            "base_task": self.base_task.to_dict(),
            "update_task": self.update_task.to_dict(),
            "trigger_action": self.trigger_action,
            "event": self.event,
        }


@dataclass(frozen=True)
class AndroidP2Spec:
    spec_id: str
    task: AndroidWorldTask
    ambiguous_goal: str
    omitted_value: str

    @property
    def prompt_task(self) -> AndroidWorldTask:
        return AndroidWorldTask(
            task_type=self.task.task_type,
            task_idx=self.task.task_idx,
            goal=self.ambiguous_goal,
            template=self.task.template,
            suite_seed=self.task.suite_seed,
            task_family=self.task.task_family,
        )

    @property
    def reply_event(self) -> dict[str, Any]:
        return {
            "event_id": self.spec_id,
            "source": "user",
            "message": self.task.goal,
            "semantics": "deterministic_clarification_reply",
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "spec_id": self.spec_id,
            "task": self.task.to_dict(),
            "ambiguous_goal": self.ambiguous_goal,
            "omitted_value": self.omitted_value,
            "reply_event": self.reply_event,
        }


def compile_p1_specs(tasks: list[AndroidWorldTask]) -> list[AndroidP1Spec]:
    """Pair combinations of one official task class as A-to-B revisions."""

    grouped: dict[str, list[AndroidWorldTask]] = {}
    for task in tasks:
        grouped.setdefault(task.task_type, []).append(task)
    specs: list[AndroidP1Spec] = []
    for task_type in sorted(grouped):
        variants = sorted(grouped[task_type], key=lambda item: item.task_idx)
        if len(variants) < 2 or not variants[0].template:
            continue
        if not _TEXT_MUTATION_HINTS.search(variants[0].goal):
            continue
        for base_task, update_task in zip(variants, variants[1:]):
            if base_task.goal == update_task.goal:
                continue
            specs.append(
                AndroidP1Spec(
                    spec_id=f"android_p1_{base_task.task_id}_to_{update_task.task_idx}",
                    base_task=base_task,
                    update_task=update_task,
                )
            )
    return specs


def _template_values(task: AndroidWorldTask) -> list[str]:
    if not task.template or "{" not in task.template:
        return []
    pieces = re.split(r"(\{[^{}]+\})", task.template)
    pattern = ""
    for piece in pieces:
        pattern += r"(.+?)" if piece.startswith("{") else re.escape(piece)
    match = re.fullmatch(pattern, task.goal)
    return [value.strip() for value in match.groups()] if match else []


def compile_p2_specs(tasks: list[AndroidWorldTask]) -> list[AndroidP2Spec]:
    """Omit one official template value and retain the original evaluator."""

    specs: list[AndroidP2Spec] = []
    for task in tasks:
        values = [value for value in _template_values(task) if 2 <= len(value) <= 120]
        if not values:
            continue
        value = max(
            values,
            key=lambda item: (bool(re.search(r"[A-Za-z_]", item)), len(item)),
        )
        ambiguous = task.goal.replace(value, "", 1)
        ambiguous = re.sub(r"\s+([,.;:])", r"\1", ambiguous)
        ambiguous = re.sub(r"\s{2,}", " ", ambiguous).strip()
        if not ambiguous or ambiguous == task.goal:
            continue
        specs.append(
            AndroidP2Spec(
                spec_id=f"android_p2_{task.task_id}",
                task=task,
                ambiguous_goal=ambiguous,
                omitted_value=value,
            )
        )
    return specs
