"""Typed client for AndroidWorld's official HTTP task/runtime surface."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import base64
from typing import Any

import numpy as np
import requests

from ..runtime import InfrastructureError, RuntimeStage


class AndroidWorldTransportError(InfrastructureError):
    """A server, emulator, or evaluator failure that is not model behavior."""


@dataclass(frozen=True, order=True)
class AndroidWorldTask:
    task_type: str
    task_idx: int
    goal: str
    template: str
    suite_seed: int = 42
    task_family: str = "android_world"

    @property
    def task_id(self) -> str:
        return f"{self.task_type}:{self.task_idx}"

    def to_dict(self) -> dict[str, Any]:
        return {"task_id": self.task_id, **asdict(self)}


class AndroidWorldClient:
    """Fail-closed transport wrapper around one AndroidWorld server."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:15000",
        *,
        timeout: float = 60,
        session: Any | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._http = session or requests.Session()
        if hasattr(self._http, "trust_env"):
            self._http.trust_env = False

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        payload: dict[str, Any] | None = None,
        stage: RuntimeStage = RuntimeStage.EXECUTE,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        try:
            response = self._http.request(
                method,
                self.base_url + path,
                params=params,
                json=payload,
                timeout=self.timeout if timeout is None else timeout,
            )
            response.raise_for_status()
            result = response.json()
            if not isinstance(result, dict):
                raise TypeError("AndroidWorld response must be a JSON object")
            return result
        except Exception as exc:
            raise AndroidWorldTransportError(
                f"AndroidWorld {method} {path} failed: {type(exc).__name__}: {exc}",
                stage=stage,
                details={"base_url": self.base_url, "path": path},
            ) from exc

    def health(self) -> dict[str, Any]:
        result = self._request("GET", "/health", stage=RuntimeStage.PREPARE)
        if result.get("status") != "success":
            raise AndroidWorldTransportError(
                f"AndroidWorld health check was not successful: {result}",
                stage=RuntimeStage.PREPARE,
            )
        return result

    def reset_environment(self, *, go_home: bool = True) -> dict[str, Any]:
        """Apply AndroidWorld's lightweight environment reset.

        This is intentionally not advertised as a pristine snapshot restore.
        Per-task state is owned by ``tear_down_task``/``initialize_task``.
        """
        return self._request(
            "POST",
            "/reset",
            params={"go_home": str(go_home).lower()},
            stage=RuntimeStage.PREPARE,
            timeout=max(self.timeout, 120),
        )

    def reinitialize_suite(
        self,
        *,
        seed: int = 42,
        n_task_combinations: int = 1,
        task_family: str = "android_world",
    ) -> dict[str, Any]:
        if n_task_combinations < 1:
            raise ValueError("n_task_combinations must be positive")
        return self._request(
            "GET",
            "/suite/reinitialize",
            params={
                "seed": seed,
                "n_task_combinations": n_task_combinations,
                "task_family": task_family,
            },
            stage=RuntimeStage.PREPARE,
        )

    def task_types(self) -> list[str]:
        result = self._request(
            "GET",
            "/suite/task_list",
            params={"max_index": -1},
            stage=RuntimeStage.PREPARE,
        )
        task_list = result.get("task_list")
        if not isinstance(task_list, list) or not all(
            isinstance(item, str) for item in task_list
        ):
            raise AndroidWorldTransportError(
                "AndroidWorld returned an invalid task list",
                stage=RuntimeStage.PREPARE,
                details={"response": result},
            )
        return task_list

    def task_length(self, task_type: str) -> int:
        result = self._request(
            "GET",
            "/suite/task_length",
            params={"task_type": task_type},
            stage=RuntimeStage.PREPARE,
        )
        length = result.get("length")
        if not isinstance(length, int) or length < 0:
            raise AndroidWorldTransportError(
                f"AndroidWorld returned invalid length for {task_type}: {length!r}",
                stage=RuntimeStage.PREPARE,
            )
        return length

    def task_goal(self, task_type: str, task_idx: int) -> str:
        result = self._request(
            "GET", "/task/goal", params={"task_type": task_type, "task_idx": task_idx}
        )
        goal = result.get("goal")
        if not isinstance(goal, str):
            raise AndroidWorldTransportError(
                f"AndroidWorld returned invalid goal for {task_type}:{task_idx}"
            )
        return goal

    def task_template(self, task_type: str, task_idx: int) -> str:
        result = self._request(
            "GET",
            "/task/template",
            params={"task_type": task_type, "task_idx": task_idx},
        )
        template = result.get("template")
        if not isinstance(template, str):
            raise AndroidWorldTransportError(
                f"AndroidWorld returned invalid template for {task_type}:{task_idx}"
            )
        return template

    def task(self, task_type: str, task_idx: int, *, seed: int = 42) -> AndroidWorldTask:
        return AndroidWorldTask(
            task_type=task_type,
            task_idx=task_idx,
            goal=self.task_goal(task_type, task_idx),
            template=self.task_template(task_type, task_idx),
            suite_seed=seed,
        )

    def initialize_task(self, task: AndroidWorldTask) -> dict[str, Any]:
        return self._request(
            "POST",
            "/task/initialize",
            params={"task_type": task.task_type, "task_idx": task.task_idx},
            stage=RuntimeStage.PREPARE,
            timeout=max(self.timeout, 120),
        )

    def tear_down_task(self, task: AndroidWorldTask) -> dict[str, Any]:
        return self._request(
            "POST",
            "/task/tear_down",
            params={"task_type": task.task_type, "task_idx": task.task_idx},
            stage=RuntimeStage.FINALIZE,
            timeout=max(self.timeout, 120),
        )

    def score_task(self, task: AndroidWorldTask) -> float:
        result = self._request(
            "GET",
            "/task/score",
            params={"task_type": task.task_type, "task_idx": task.task_idx},
            stage=RuntimeStage.EVALUATE,
            timeout=max(self.timeout, 120),
        )
        score = result.get("score")
        if isinstance(score, bool) or not isinstance(score, (int, float)):
            raise AndroidWorldTransportError(
                f"AndroidWorld returned invalid score for {task.task_id}: {score!r}",
                stage=RuntimeStage.EVALUATE,
            )
        return float(score)

    def screenshot(self, *, wait_to_stabilize: bool = True) -> np.ndarray[Any, Any]:
        result = self._request(
            "GET",
            "/screenshot",
            params={"wait_to_stabilize": str(wait_to_stabilize).lower()},
            timeout=max(self.timeout, 120),
        )
        pixels = np.asarray(result.get("pixels"), dtype=np.uint8)
        if pixels.ndim != 3 or pixels.shape[-1] not in (3, 4):
            raise AndroidWorldTransportError(
                f"AndroidWorld returned invalid screenshot shape: {pixels.shape}"
            )
        return pixels

    def m3a_observation(self, *, wait_to_stabilize: bool = True) -> dict[str, Any]:
        result = self._request(
            "GET",
            "/m3a/observation",
            params={"wait_to_stabilize": str(wait_to_stabilize).lower()},
            timeout=max(self.timeout, 120),
        )
        try:
            raw = base64.b64decode(result["raw_jpeg_base64"], validate=True)
            som = base64.b64decode(result["som_jpeg_base64"], validate=True)
            ui_elements = str(result["ui_elements"])
            width, height = int(result["width"]), int(result["height"])
        except (KeyError, TypeError, ValueError) as exc:
            raise AndroidWorldTransportError(
                "AndroidWorld returned an invalid M3A observation"
            ) from exc
        return {
            "raw_screenshot": raw,
            "som_screenshot": som,
            "ui_elements": ui_elements,
            "width": width,
            "height": height,
        }

    def execute_action(self, action: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", "/execute_action", payload=action)
