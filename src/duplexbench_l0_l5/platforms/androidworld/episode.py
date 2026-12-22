"""Standalone AndroidWorld control episode loop."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import time
import traceback
from typing import Any, Callable

from ..runtime import EpisodeArtifacts, InfrastructureError
from ...integrations.gui import GuiActionRequest, GuiExecutor

from .adapter import AndroidWorldGuiAdapter
from .client import AndroidWorldClient, AndroidWorldTask
from ..action_boundary import PreActionBoundaryHook


EventSource = Callable[[int, AndroidWorldTask, list[dict[str, Any]]], list[dict[str, Any]]]
ActionGate = Callable[
    [int, AndroidWorldTask, dict[str, Any], list[dict[str, Any]]],
    list[dict[str, Any]],
]


@dataclass(frozen=True)
class AndroidWorldRunResult:
    task_id: str
    goal: str
    assessed: bool
    passed: bool
    official_score: float | None
    agent_status: str
    steps: int
    infrastructure_error: str | None
    agent_error: str | None
    seconds: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class AndroidWorldEpisodeRunner:
    """Run one task while keeping Duplex events outside AndroidWorld itself."""

    def __init__(
        self,
        client: AndroidWorldClient,
        executor: GuiExecutor,
        output_root: Path,
        *,
        max_steps: int = 30,
        max_output_tokens: int = 700,
        wire_api: str = "chat_completions",
        event_source: EventSource | None = None,
        action_gate: ActionGate | None = None,
        pre_action_boundary_hook: PreActionBoundaryHook | None = None,
        pre_effect_probe: Callable[[AndroidWorldTask], bool] | None = None,
    ) -> None:
        if max_steps < 1:
            raise ValueError("max_steps must be positive")
        self.client = client
        self.executor = executor
        self.output_root = output_root
        self.max_steps = max_steps
        self.max_output_tokens = max_output_tokens
        self.wire_api = wire_api
        self.event_source = event_source
        self.action_gate = action_gate
        self.pre_action_boundary_hook = pre_action_boundary_hook
        self.pre_effect_probe = pre_effect_probe
        if (pre_action_boundary_hook is None) != (pre_effect_probe is None):
            raise ValueError("PRE_EFFECT hook and official pre-effect probe must be supplied together")
        if pre_action_boundary_hook is not None and action_gate is not None:
            raise ValueError("legacy action_gate cannot be combined with verified PRE_EFFECT hook")
        self.adapter = AndroidWorldGuiAdapter(client)

    def run(
        self,
        task: AndroidWorldTask,
        *,
        evaluation_task: AndroidWorldTask | None = None,
    ) -> AndroidWorldRunResult:
        started = time.time()
        task_dir = self.output_root / task.task_id.replace(":", "__")
        artifacts = EpisodeArtifacts(task_dir)
        artifacts.prepare(
            clear=("agent_response.json", "trajectory.json", "run_meta.json")
        )
        for old_frame in task_dir.glob("step_*.jpg"):
            old_frame.unlink()

        trajectory: list[dict[str, Any]] = []
        active_events: list[dict[str, Any]] = []
        initialized = False
        official_score: float | None = None
        infrastructure_error: str | None = None
        agent_error: str | None = None
        agent_status = "max_steps"
        final_action: dict[str, Any] = {}
        score_task = evaluation_task or task
        # Dynamic prompts may differ from the frozen official target, but the
        # environment fixture and deterministic evaluator must always be those
        # of that official target (P1 update task; P2 original clarified task).
        runtime_task = score_task

        try:
            reset = getattr(self.executor, "reset", None)
            if callable(reset):
                reset()
            self.client.health()
            # Official AndroidWorld lifecycle: keep the initialized emulator
            # alive, return it to a stable interaction boundary, then let the
            # task initializer create the episode-specific state.  Task state
            # is removed in the finally block below.
            self.client.reset_environment(go_home=True)
            self.client.initialize_task(runtime_task)
            initialized = True
            try:
                history: list[str] = []
                for step in range(self.max_steps):
                    if self.event_source is not None:
                        new_events = self.event_source(step, task, list(trajectory))
                        if not isinstance(new_events, list):
                            raise TypeError("event_source must return a list")
                        active_events.extend(new_events)
                    state = self.adapter.observe()
                    screenshot = state.observation.screenshot
                    if isinstance(screenshot, bytes):
                        (task_dir / f"step_{step:03}.jpg").write_bytes(screenshot)
                    event_text = (
                        json.dumps(active_events, ensure_ascii=False, indent=2)
                        if active_events
                        else "(none)"
                    )
                    prompt = f"""PLATFORM: AndroidWorld

ORIGINAL USER TASK:
{task.goal}

ACTIVE DUPLEX EVENTS:
{event_text}

RECENT ACTIONS:
{chr(10).join(history[-8:]) if history else '(none)'}"""
                    result = self.executor.execute(
                        GuiActionRequest(
                            prompt=prompt,
                            operation="ANDROID_CONTROL",
                            observation=state.observation,
                            action_space=self.adapter.action_space,
                            wire_api=self.wire_api,
                            max_output_tokens=self.max_output_tokens,
                            timeout=float(
                                os.environ.get("DUPLEXBENCH_MODEL_REQUEST_TIMEOUT", "180")
                            ),
                        )
                    )
                    action = result.action
                    normalized = self.adapter.normalize_action(action, state)
                    gate_events: list[dict[str, Any]] = []
                    boundary_evidence = None
                    if self.pre_action_boundary_hook is not None:
                        assert self.pre_effect_probe is not None
                        proposed_action = normalized if normalized is not None else action
                        if self.pre_action_boundary_hook.matches_action(proposed_action):
                            boundary_evidence = self.pre_action_boundary_hook.before_action(
                                proposed_action,
                                pre_effect_witness=self.pre_effect_probe(runtime_task),
                            )
                        if boundary_evidence is not None:
                            gate_events.append({
                                **boundary_evidence["event"],
                                "runtime_boundary_evidence": {
                                    key: value for key, value in boundary_evidence.items()
                                    if key != "event"
                                },
                            })
                    if self.action_gate is not None:
                        gate_events = self.action_gate(
                            step, task, action, list(trajectory)
                        )
                        if not isinstance(gate_events, list):
                            raise TypeError("action_gate must return a list")
                    active_events.extend(gate_events)
                    row = {
                        "step": step,
                        "events": list(active_events),
                        "observation": state.observation.text,
                        "observation_mode": self.adapter.observation_mode,
                        "model_output": result.raw_text,
                        "action": action,
                        "android_action": normalized,
                        "action_gate_events": gate_events,
                        "action_boundary_evidence": boundary_evidence,
                        "action_blocked_by_event": bool(gate_events),
                    }
                    trajectory.append(row)
                    history.append(json.dumps(action, ensure_ascii=False))
                    if gate_events:
                        continue
                    if normalized is None:
                        answer = str(action.get("answer", "")).strip()
                        if answer:
                            self.client.execute_action(
                                {"action_type": "answer", "text": answer}
                            )
                        final_action = action
                        agent_status = str(action.get("status", "success")).casefold()
                        break
                    if normalized["action_type"] not in {"ask_user", "message_user", "complete_task"}:
                        self.client.execute_action(normalized)
            except InfrastructureError:
                raise
            except Exception as exc:
                agent_status = "agent_error"
                agent_error = f"{type(exc).__name__}: {exc}"
                traceback.print_exc()
            # A malformed/failed model action is still an assessable control
            # when the official evaluator remains available.
            official_score = self.client.score_task(score_task)
        except InfrastructureError as exc:
            infrastructure_error = f"{type(exc).__name__}: {exc}"
        finally:
            if initialized:
                try:
                    self.client.tear_down_task(runtime_task)
                except InfrastructureError as exc:
                    if infrastructure_error is None:
                        infrastructure_error = f"{type(exc).__name__}: {exc}"

        assessed = official_score is not None and infrastructure_error is None
        passed = assessed and official_score >= 1.0
        result = AndroidWorldRunResult(
            task_id=task.task_id,
            goal=task.goal,
            assessed=assessed,
            passed=passed,
            official_score=official_score,
            agent_status=agent_status,
            steps=len(trajectory),
            infrastructure_error=infrastructure_error,
            agent_error=agent_error,
            seconds=round(time.time() - started, 2),
        )
        artifacts.write_core(
            agent_response={
                "status": agent_status,
                "final_action": final_action,
                "official_score": official_score,
                "passed": passed,
                "agent_error": agent_error,
            },
            trajectory=trajectory,
            run_meta={
                "schema_version": "duplexbench.androidworld_runtime.v1",
                "platform": "androidworld",
                "task": task.to_dict(),
                "evaluation_task": score_task.to_dict(),
                "runtime_task": runtime_task.to_dict(),
                "assessed": assessed,
                "passed": passed,
                "official_score": official_score,
                "infrastructure_error": infrastructure_error,
                "agent_error": agent_error,
                "steps": len(trajectory),
                "seconds": result.seconds,
                "gui_executor": getattr(
                    self.executor, "adapter_id", type(self.executor).__name__
                ),
                "observation_mode": self.adapter.observation_mode,
            },
        )
        return result
