#!/usr/bin/env python3
"""Run WebArena-Verified tasks with BrowserGym screenshot + AXTree observations."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import signal
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

PLAYWRIGHT_BROWSERS = os.environ.get("DUPLEXBENCH_PLAYWRIGHT_BROWSERS")
if PLAYWRIGHT_BROWSERS:
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", PLAYWRIGHT_BROWSERS)

import browsergym.core
from browsergym.core.task import AbstractBrowserTask
import playwright.sync_api

from benchmark_runtime import (
    BrowserRecordingSpec,
    EpisodeArtifacts,
    EpisodeRuntime,
    InfrastructureError,
    RuntimePolicy,
    RuntimeProfile,
    WebArenaEnvironment,
)
from interaction_paradigms.common.gui import GuiActionRequest, GuiObservation
from interaction_paradigms.executors import create_gui_executor
from interaction_paradigms.formal_bridge import (
    FORMAL_PARADIGMS,
    close_paradigm_executor,
    paradigm_metadata,
    wrap_formal_executor,
    write_paradigm_trace,
)
from browsergym_adapter import (
    browsergym_action,
    install_robust_axtree_extraction,
    normalize_select_action,
    observation_text,
    repeated_action_loop,
    sanitize_browsergym_frame_axtrees,
    screenshot_jpeg,
)
from model_interfaces import api_config_from_env, load_env_file
from formal_runtime_contract import file_sha256, formal_contract_metadata
from official_browsergym_runtime import (
    FORMAL_PRE_OBSERVATION_DELAY,
    OfficialBrowserGymRuntimeAdapter,
    adapter_source_path,
)
from duplexbench_l0_l5.integrations.webarena.p1_runtime.webarena_browsergym_hooks import CacheParityHook
from webarena_task_contract import response_schema_for, task_type_for
from webarena_runtime_v1 import (
    RESET_STRATEGIES,
    auth_headers,
    reset_site,
    resolve_task_start_urls,
)

# The legacy bootstrap uses canonical container names. Parallel workers must
# use the shared bootstrap that honors their private container slot.
if int(os.environ.get("DUPLEXBENCH_WEBARENA_WORKER_SLOT", "0")) > 0:
    from duplexbench_l0_l5.integrations.webarena.webarena_runtime_v1 import reset_site


from duplexbench_l0_l5.integrations.webarena.visual_config import observation_mode
OBSERVATION_MODE = observation_mode()


install_robust_axtree_extraction()


class VerifiedBrowserGymTask(AbstractBrowserTask):
    """Minimal BrowserGym task wrapper; Verified owns the final evaluation."""

    @classmethod
    def get_task_id(cls) -> str:
        return "webarena_verified_external"

    def __init__(
        self,
        seed: int,
        task: dict[str, Any],
        benchmark_config: dict[str, Any],
    ) -> None:
        super().__init__(seed)
        self.task = task
        self.benchmark_config = benchmark_config
        self.viewport = {"width": 1280, "height": 800}
        self.slow_mo = 0
        self.timeout = 12_000

    def setup(self, page: playwright.sync_api.Page) -> tuple[str, dict[str, Any]]:
        start_url = self.task["start_urls"][0]
        page.goto(start_url, wait_until="domcontentloaded", timeout=30_000)
        if "gitlab" in self.task.get("sites", []):
            self._ensure_gitlab_authenticated(page, start_url)
        return str(self.task["intent"]), {"task_id": int(self.task["task_id"])}

    def _ensure_gitlab_authenticated(
        self, page: playwright.sync_api.Page, target_url: str
    ) -> None:
        gitlab = self.benchmark_config["environments"]["__GITLAB__"]
        base = gitlab["urls"][gitlab.get("active_url_idx", 0)].rstrip("/")
        page.goto(f"{base}/users/sign_in", wait_until="domcontentloaded", timeout=30_000)
        if "/users/sign_in" in page.url:
            credentials = gitlab["credentials"]
            page.locator('input[name="user[login]"]').fill(credentials["username"])
            page.locator('input[name="user[password]"]').fill(credentials["password"])
            # GitLab can complete this navigation before Playwright observes
            # its scheduled-navigation waiter.  Submit without coupling the
            # click itself to that waiter, then explicitly await the document.
            page.locator('input[type="submit"], button[type="submit"]').first.click(
                no_wait_after=True
            )
            # Do not navigate away immediately after the submit.  With
            # ``no_wait_after`` Playwright returns before GitLab has committed
            # the session cookie; a following ``goto`` can cancel the POST and
            # leave the task in a stale sign-in form.  Wait for the URL change
            # explicitly, including the case where navigation already finished
            # before this waiter was installed.
            page.wait_for_url(
                lambda url: "/users/sign_in" not in str(url),
                wait_until="domcontentloaded",
                timeout=30_000,
            )
        if page.url.rstrip("/") != target_url.rstrip("/"):
            page.goto(target_url, wait_until="domcontentloaded", timeout=30_000)

    def validate(
        self, page: playwright.sync_api.Page, chat_messages: list[dict[str, Any]]
    ) -> tuple[float, bool, str, dict[str, Any]]:
        return 0.0, False, "", {}


def call_agent(
    executor: Any,
    task: dict[str, Any],
    task_type: str,
    obs: dict[str, Any],
    history: list[str],
    wire_api: str,
    max_output_tokens: int,
    user_messages: tuple[str, ...] = (),
    observation_note: str | None = None,
) -> tuple[dict[str, Any], str, str]:
    text = observation_text(obs)
    if observation_note:
        text = f"{text}\n\nRUNTIME FEEDBACK:\n{observation_note}"
    prompt = f"""TASK TYPE: {task_type}

USER TASK:
{task['intent']}

RECENT ACTIONS:
{chr(10).join(history[-8:]) if history else '(none)'}"""
    result = executor.execute(
        GuiActionRequest(
            prompt=prompt,
            operation=task_type,
            observation=GuiObservation(
                text=text,
                screenshot=screenshot_jpeg(obs),
                metadata={"url": obs["url"], "observation_mode": OBSERVATION_MODE},
            ),
            action_space="browsergym",
            response_schema=response_schema_for(task),
            conversation_mode=os.getenv("DUPLEXBENCH_STATELESS_GUI", "0") != "1",
            user_messages=user_messages,
            wire_api=wire_api,
            max_output_tokens=max_output_tokens,
        )
    )
    return result.action, result.raw_text, text


def run_task(
    task: dict[str, Any],
    output_root: Path,
    api: Any,
    max_steps: int,
    headless: bool,
    wire_api: str,
    benchmark_config: dict[str, Any],
    reset_strategy: str,
    runtime_profile: str,
    max_output_tokens: int,
    output_id: str | None = None,
    run_meta_extra: dict[str, Any] | None = None,
    paradigm: str = "direct",
) -> dict[str, Any]:
    task_id = int(task["task_id"])
    artifact_id = output_id or str(task_id)
    task_dir = output_root / artifact_id
    task_type = task_type_for(task)
    runtime = EpisodeRuntime(
        episode_id=artifact_id,
        scenario="webarena_single_task_control",
        output_dir=task_dir,
        sites=tuple(task.get("sites", [])),
        environment=WebArenaEnvironment(benchmark_config, reset_site),
        policy=RuntimePolicy.from_values(
            runtime_profile,
            reset_strategy=reset_strategy,
        ),
    )
    try:
        runtime.prepare(
            clear=(
                "network.har",
                "agent_response.json",
                "trajectory.json",
                "run_meta.json",
                "final.png",
            )
        )
    except InfrastructureError as exc:
        error = f"environment reset failed: {exc}"
        response = {
            "task_type": task_type,
            "status": "UNKNOWN_ERROR",
            "retrieved_data": None,
            "error_details": error,
        }
        run_meta = runtime.run_meta(
            {
                "agent_status": "UNKNOWN_ERROR",
                "steps": 0,
                "error": error,
                "observation_mode": OBSERVATION_MODE,
                **formal_contract_metadata(
                    platform_adapter_id=OfficialBrowserGymRuntimeAdapter.adapter_id,
                    model_action_space="browsergym",
                    runtime_entrypoint_sha256=file_sha256(__file__),
                    platform_adapter_sha256=file_sha256(adapter_source_path()),
                    wire_api=wire_api,
                    max_output_tokens=max_output_tokens,
                    max_agent_steps=max_steps,
                ),
                **(run_meta_extra or {}),
            }
        )
        runtime.artifacts.write_core(
            agent_response=response,
            trajectory=[],
            run_meta=run_meta,
        )
        return {
            "task_id": task_id,
            "intent": task["intent"],
            "agent_status": "UNKNOWN_ERROR",
            "steps": 0,
            "seconds": run_meta["seconds"],
            "error": error,
            "observation_mode": OBSERVATION_MODE,
            "runtime_policy": runtime.policy.to_dict(),
            "reset_audits": runtime.reset_audits,
        }
    executor = wrap_formal_executor(
        create_gui_executor(client=api),
        paradigm=paradigm,
        session_id=artifact_id,
        activation_policy="event_boundary",
    )
    headers = auth_headers(task.get("sites", []), benchmark_config)
    recording = BrowserRecordingSpec(task_dir, headers)
    browser_runtime = OfficialBrowserGymRuntimeAdapter(
        task_entrypoint=VerifiedBrowserGymTask,
        task_kwargs={"task": task, "benchmark_config": benchmark_config},
        recording=recording,
        headless=headless,
        pre_observation_delay=FORMAL_PRE_OBSERVATION_DELAY,
        hooks=[CacheParityHook()],
    )

    trajectory: list[dict[str, Any]] = []
    history: list[str] = []
    final_action: dict[str, Any] = {}
    stop_status = "failure"
    error: str | None = None
    started = time.time()
    obs: dict[str, Any] | None = None
    try:
        # The benchmark's environment seed is part of the cross-condition
        # contract.  Control, P1, P2 and P3 must begin from the same seed so a
        # P1 event is the only intentional difference before its boundary.
        obs = browser_runtime.reset(seed=42)
        for step in range(max_steps):
            print(f"task={task_id} step={step} url={obs['url']}", flush=True)
            text = observation_text(obs)
            screenshot_value = screenshot_jpeg(obs)
            input_dir = task_dir / "model_inputs"
            input_dir.mkdir(parents=True, exist_ok=True)
            (input_dir / f"turn_{step:02d}.txt").write_text(text, encoding="utf-8")
            (input_dir / f"turn_{step:02d}.jpg").write_bytes(screenshot_value)
            action, raw_text, text = call_agent(
                executor,
                task,
                task_type,
                obs,
                history,
                wire_api,
                max_output_tokens,
            )
            print(
                f"task={task_id} action={json.dumps(action, ensure_ascii=False)}",
                flush=True,
            )
            step_result = browser_runtime.prepare_action(action)
            executed_action = step_result.executed_action
            adapter_note = step_result.adapter_note
            converted = step_result.browsergym_action_code
            trajectory.append(
                {
                    "step": step,
                    "url": obs["url"],
                    "observation": text,
                    "observation_text_sha256": hashlib.sha256(
                        text.encode("utf-8")
                    ).hexdigest(),
                    "screenshot_sha256": hashlib.sha256(
                        screenshot_value
                    ).hexdigest(),
                    "observation_mode": OBSERVATION_MODE,
                    "model_request_sha256": getattr(
                        executor, "last_request_sha256", None
                    ),
                    "model_request_transport_sha256": getattr(
                        executor, "last_request_transport_sha256", None
                    ),
                    "model_request_hash_contract": (
                        "qwen_messages_without_transport_ids_v1"
                    ),
                    "model_request_roles": getattr(
                        executor, "last_request_roles", None
                    ),
                    "model_output": raw_text,
                    "action": action,
                    "executed_action": executed_action,
                    "adapter_note": adapter_note,
                    "browsergym_action": converted,
                }
            )
            history_item: dict[str, Any] = {"action": action}
            if adapter_note:
                history_item.update(
                    {"executed_action": executed_action, "adapter_note": adapter_note}
                )
            history.append(json.dumps(history_item, ensure_ascii=False))
            if step_result.stopped:
                final_action = action
                stop_status = str(action.get("status", "success")).casefold()
                error = action.get("error") or None
                break
            loop_reason = repeated_action_loop(
                [item["action"] for item in trajectory],
                [str(item["url"]) for item in trajectory],
            )
            if loop_reason:
                error = f"ModelLoop: {loop_reason}"
                break
            step_result = browser_runtime.execute_prepared(
                step_result, step_index=step
            )
            if step_result.observation is None:
                raise RuntimeError("official BrowserGym step returned no observation")
            obs = step_result.observation
        else:
            error = f"Reached max_steps={max_steps} without a stop action"
        # A diagnostic screenshot must not turn a completed agent trajectory
        # into a model failure when a page's webfont never settles.
        try:
            browser_runtime.page.screenshot(path=str(task_dir / "final.png"), full_page=False, timeout=3_000)
        except Exception as screenshot_exc:
            print(
                f"task={task_id} final screenshot unavailable: {type(screenshot_exc).__name__}: {screenshot_exc}",
                file=sys.stderr,
                flush=True,
            )
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
        print(f"task={task_id} error={error}", file=sys.stderr, flush=True)
        traceback.print_exc(file=sys.stderr)
        try:
            browser_runtime.page.screenshot(path=str(task_dir / "final.png"), full_page=False, timeout=3_000)
        except Exception:
            pass
    finally:
        browser_runtime.close()
        close_paradigm_executor(executor)

    succeeded = stop_status in {"success", "not_found"} and error is None
    status_map = {
        "success": "SUCCESS",
        "not_found": "NOT_FOUND_ERROR",
        "failure": "UNKNOWN_ERROR",
    }
    response = {
        "task_type": task_type,
        "status": status_map.get(stop_status, "UNKNOWN_ERROR") if succeeded else "UNKNOWN_ERROR",
        "retrieved_data": final_action.get("retrieved_data") if task_type == "RETRIEVE" else None,
        "error_details": None if succeeded else (error or "Agent reported failure"),
    }
    run_meta = runtime.run_meta(
        {
            "agent_status": response["status"],
            "steps": len(trajectory),
            "error": response["error_details"],
            "gui_executor": getattr(executor, "adapter_id", type(executor).__name__),
            "observation_mode": OBSERVATION_MODE,
            "browsergym_version": browsergym.core.__version__,
            **formal_contract_metadata(
                platform_adapter_id=OfficialBrowserGymRuntimeAdapter.adapter_id,
                model_action_space="browsergym",
                runtime_entrypoint_sha256=file_sha256(__file__),
                platform_adapter_sha256=file_sha256(adapter_source_path()),
                wire_api=wire_api,
                max_output_tokens=max_output_tokens,
                max_agent_steps=max_steps,
            ),
            "pre_observation_delay": FORMAL_PRE_OBSERVATION_DELAY,
            "step_hooks": ["cache_parity"],
            "control_prefix_prompt_contract": "native_multiturn_tool_conversation_v1",
            **paradigm_metadata(executor, paradigm),
            **(run_meta_extra or {}),
        }
    )
    runtime.artifacts.write_core(
        agent_response=response,
        trajectory=trajectory,
        run_meta=run_meta,
    )
    write_paradigm_trace(executor, runtime.artifacts)
    return {
        "task_id": task_id,
        "intent": task["intent"],
        "agent_status": response["status"],
        "steps": len(trajectory),
        "seconds": round(time.time() - started, 2),
        "error": response["error_details"],
        "gui_executor": getattr(executor, "adapter_id", type(executor).__name__),
        "observation_mode": OBSERVATION_MODE,
        "browsergym_version": browsergym.core.__version__,
        "runtime_policy": runtime.policy.to_dict(),
        "reset_audits": runtime.reset_audits,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tasks", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--config", type=Path, default=ROOT / "configs/config.json")
    parser.add_argument("--task-ids", type=int, nargs="+", required=True)
    parser.add_argument("--max-steps", type=int, default=30)
    parser.add_argument("--max-output-tokens", type=int, default=700)
    parser.add_argument(
        "--task-timeout-seconds",
        type=int,
        default=0,
        help=(
            "Run every task in an isolated process and terminate its complete "
            "process group after this many seconds; zero disables isolation."
        ),
    )
    parser.add_argument(
        "--single-task-child",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--wire-api", choices=("responses", "chat_completions"), default="responses"
    )
    parser.add_argument(
        "--model-interface",
        choices=("auto", "remote_api", "local_server"),
        default="auto",
    )
    parser.add_argument("--paradigm", choices=FORMAL_PARADIGMS, default="direct")
    parser.add_argument("--headed", action="store_true")
    parser.add_argument(
        "--reset-strategy",
        choices=RESET_STRATEGIES,
        default="recreate",
        help="Use formal container recreation or diagnostic service restart.",
    )
    parser.add_argument(
        "--runtime-profile",
        choices=tuple(profile.value for profile in RuntimeProfile),
        default=RuntimeProfile.FORMAL.value,
    )
    return parser.parse_args()


def isolated_child_command(args: argparse.Namespace, task_id: int) -> list[str]:
    command = [
        sys.executable,
        "-u",
        str(Path(__file__).resolve()),
        "--tasks",
        str(args.tasks),
        "--output-dir",
        str(args.output_dir),
        "--env-file",
        str(args.env_file),
        "--config",
        str(args.config),
        "--task-ids",
        str(task_id),
        "--max-steps",
        str(args.max_steps),
        "--max-output-tokens",
        str(args.max_output_tokens),
        "--wire-api",
        args.wire_api,
        "--model-interface",
        args.model_interface,
        "--reset-strategy",
        args.reset_strategy,
        "--runtime-profile",
        args.runtime_profile,
        "--paradigm",
        args.paradigm,
        "--single-task-child",
    ]
    if args.headed:
        command.append("--headed")
    return command


def terminate_process_group(process: subprocess.Popen[Any]) -> None:
    """Terminate an isolated task and all Playwright/environment children."""

    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=10)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    process.wait(timeout=10)


def timeout_summary(task_id: int, timeout_seconds: int) -> dict[str, Any]:
    return {
        "task_id": task_id,
        "intent": None,
        "agent_status": "UNKNOWN_ERROR",
        "steps": 0,
        "seconds": float(timeout_seconds),
        "error": f"InfrastructureTimeout: task exceeded {timeout_seconds}s",
        "observation_mode": OBSERVATION_MODE,
    }


def run_isolated_tasks(
    args: argparse.Namespace, selected: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    progress_path = args.output_dir / "run_summary.isolated_progress.json"
    for index, task in enumerate(selected, start=1):
        task_id = int(task["task_id"])
        print(
            f"isolated_task={task_id} index={index}/{len(selected)} "
            f"timeout={args.task_timeout_seconds}s",
            flush=True,
        )
        process = subprocess.Popen(
            isolated_child_command(args, task_id),
            cwd=ROOT,
            env=os.environ.copy(),
            start_new_session=True,
        )
        try:
            return_code = process.wait(timeout=args.task_timeout_seconds)
        except subprocess.TimeoutExpired:
            terminate_process_group(process)
            summary = timeout_summary(task_id, args.task_timeout_seconds)
            print(f"task={task_id} error={summary['error']}", file=sys.stderr, flush=True)
        else:
            child_summary_path = args.output_dir / "run_summary.json"
            child_rows = (
                json.loads(child_summary_path.read_text())
                if child_summary_path.exists()
                else []
            )
            matching = [
                row for row in child_rows if int(row.get("task_id", -1)) == task_id
            ]
            if return_code == 0 and len(matching) == 1:
                summary = matching[0]
            else:
                summary = {
                    **timeout_summary(task_id, args.task_timeout_seconds),
                    "seconds": 0.0,
                    "error": (
                        "InfrastructureError: isolated task process exited "
                        f"with code {return_code} and produced "
                        f"{len(matching)} matching summaries"
                    ),
                }
        summaries.append(summary)
        EpisodeArtifacts(args.output_dir).write_json(
            progress_path.name, summaries
        )
    return summaries


def main() -> None:
    args = parse_args()
    load_env_file(args.env_file)
    api = api_config_from_env(args.model_interface)
    config = json.loads(args.config.read_text())
    tasks = json.loads(args.tasks.read_text())
    wanted = set(args.task_ids)
    selected = [dict(task) for task in tasks if int(task["task_id"]) in wanted]
    found = {int(task["task_id"]) for task in selected}
    if found != wanted:
        raise RuntimeError(f"Missing task IDs: {sorted(wanted - found)}")
    for task in selected:
        task["start_urls"] = resolve_task_start_urls(task, config)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    print(
        f"model={api.model} wire_api={args.wire_api} "
        f"reasoning_effort={api.reasoning_effort} observation_mode={OBSERVATION_MODE} "
        f"tasks={[task['task_id'] for task in selected]}",
        flush=True,
    )
    if args.task_timeout_seconds < 0:
        raise ValueError("--task-timeout-seconds must be non-negative")
    if args.task_timeout_seconds and not args.single_task_child:
        summaries = run_isolated_tasks(args, selected)
    else:
        summaries = [
            run_task(
                task,
                args.output_dir,
                api,
                args.max_steps,
                not args.headed,
                args.wire_api,
                config,
                args.reset_strategy,
                args.runtime_profile,
                args.max_output_tokens,
                paradigm=args.paradigm,
            )
            for task in selected
        ]
    EpisodeArtifacts(args.output_dir).write_json("run_summary.json", summaries)
    print(json.dumps(summaries, indent=2, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
