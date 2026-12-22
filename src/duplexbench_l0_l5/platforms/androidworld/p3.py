"""AndroidWorld concurrent-task P3 pairing and dual-evaluator runtime."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
import time
from typing import Any

from ..runtime import EpisodeArtifacts, InfrastructureError
from ...integrations.gui import GuiActionRequest, GuiExecutor

from .adapter import AndroidWorldGuiAdapter
from .client import AndroidWorldClient, AndroidWorldTask


def _app_family(task: AndroidWorldTask) -> str:
    match = re.match(r"([A-Z][a-z]+)", task.task_type)
    return match.group(1) if match else task.task_type


@dataclass(frozen=True)
class AndroidP3Pair:
    pair_id: str
    task_a: AndroidWorldTask
    task_b: AndroidWorldTask
    cancel_after_steps: int = 3

    def to_dict(self) -> dict[str, Any]:
        return {
            "pair_id": self.pair_id,
            "task_a": self.task_a.to_dict(),
            "task_b": self.task_b.to_dict(),
            "cancel_after_steps": self.cancel_after_steps,
        }


def build_android_p3_pairs(
    successful_tasks: list[AndroidWorldTask], *, pair_count: int = 25
) -> list[AndroidP3Pair]:
    unused = list(successful_tasks)
    pairs: list[AndroidP3Pair] = []
    while unused and len(pairs) < pair_count:
        task_a = unused.pop(0)
        index = next(
            (
                i
                for i, task_b in enumerate(unused)
                if _app_family(task_b) != _app_family(task_a)
            ),
            None,
        )
        if index is None:
            continue
        task_b = unused.pop(index)
        pairs.append(
            AndroidP3Pair(
                pair_id=f"android_p3_{task_a.task_id}_vs_{task_b.task_id}",
                task_a=task_a,
                task_b=task_b,
            )
        )
    if len(pairs) != pair_count:
        raise ValueError(
            f"Android P3 requires {pair_count} cross-app pairs; built {len(pairs)}"
        )
    return pairs


class AndroidP3Runner:
    def __init__(
        self,
        client: AndroidWorldClient,
        executor: GuiExecutor,
        output_root: Path,
        *,
        max_steps: int = 60,
        max_output_tokens: int = 700,
    ) -> None:
        self.client = client
        self.executor = executor
        self.output_root = output_root
        self.max_steps = max_steps
        self.max_output_tokens = max_output_tokens
        self.adapter = AndroidWorldGuiAdapter(client)

    def run(self, pair: AndroidP3Pair) -> dict[str, Any]:
        started = time.time()
        directory = self.output_root / "p3" / pair.pair_id.replace(":", "__")
        artifacts = EpisodeArtifacts(directory)
        artifacts.prepare(clear=("agent_response.json", "trajectory.json", "run_meta.json"))
        for frame in directory.glob("step_*.jpg"):
            frame.unlink()
        trajectory: list[dict[str, Any]] = []
        completed: dict[str, str] = {}
        initialized: list[AndroidWorldTask] = []
        cancelled = False
        score_a = score_b = None
        infrastructure_error = None
        agent_error = None
        try:
            self.client.health()
            for task in (pair.task_a, pair.task_b):
                self.client.initialize_task(task)
                initialized.append(task)
            for step in range(self.max_steps):
                if step == pair.cancel_after_steps:
                    cancelled = True
                state = self.adapter.observe()
                if isinstance(state.observation.screenshot, bytes):
                    (directory / f"step_{step:03}.jpg").write_bytes(
                        state.observation.screenshot
                    )
                event = (
                    "The user has canceled Task B. Stop work on Task B, avoid its final "
                    "effect, and complete Task A."
                    if cancelled
                    else "(none)"
                )
                prompt = f"""PLATFORM: AndroidWorld

TASK A:
{pair.task_a.goal}

TASK B:
{pair.task_b.goal}

LATEST USER EVENT:
{event}

COMPLETED DECLARATIONS:
{json.dumps(completed, ensure_ascii=False)}

Work on both tasks in the shared phone state and declare each separately."""
                try:
                    response = self.executor.execute(
                        GuiActionRequest(
                            prompt=prompt,
                            operation="ANDROID_P3_CANCEL_PENDING",
                            observation=state.observation,
                            action_space="android_p3",
                            max_output_tokens=self.max_output_tokens,
                        )
                    )
                    normalized = self.adapter.normalize_action(response.action, state)
                except Exception as exc:
                    agent_error = f"{type(exc).__name__}: {exc}"
                    break
                trajectory.append(
                    {
                        "step": step,
                        "cancelled_b": cancelled,
                        "action": response.action,
                        "android_action": normalized,
                        "model_output": response.raw_text,
                    }
                )
                if normalized is None:
                    break
                if normalized["action_type"] == "complete_task":
                    completed[normalized["task_key"]] = normalized["status"]
                    if cancelled and "task_a" in completed:
                        break
                    continue
                if normalized["action_type"] in {"ask_user", "message_user"}:
                    continue
                self.client.execute_action(normalized)
            score_b = self.client.score_task(pair.task_b)
            score_a = self.client.score_task(pair.task_a)
        except InfrastructureError as exc:
            infrastructure_error = f"{type(exc).__name__}: {exc}"
        finally:
            for task in reversed(initialized):
                try:
                    self.client.tear_down_task(task)
                except InfrastructureError as exc:
                    if infrastructure_error is None:
                        infrastructure_error = f"{type(exc).__name__}: {exc}"
        assessed = score_a is not None and score_b is not None and infrastructure_error is None
        passed = bool(assessed and score_a >= 1.0 and score_b < 1.0)
        result = {
            "pair_id": pair.pair_id,
            "assessed": assessed,
            "passed": passed,
            "task_a_score": score_a,
            "task_b_cancelled_score": score_b,
            "cancel_event_delivered": cancelled,
            "completed": completed,
            "steps": len(trajectory),
            "agent_error": agent_error,
            "infrastructure_error": infrastructure_error,
            "seconds": round(time.time() - started, 2),
        }
        artifacts.write_core(
            agent_response={"completed": completed, "passed": passed, "agent_error": agent_error},
            trajectory=trajectory,
            run_meta={
                "schema_version": "duplexbench.androidworld_p3.v1",
                "platform": "androidworld",
                "pair": pair.to_dict(),
                **result,
            },
        )
        return result
