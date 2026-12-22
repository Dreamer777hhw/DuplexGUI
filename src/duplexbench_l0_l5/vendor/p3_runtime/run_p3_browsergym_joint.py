#!/usr/bin/env python3
"""Run matched P3 pairs with GPT/Qwen on shared BrowserGym screenshot + AXTree tabs."""

from __future__ import annotations

from duplexbench_l0_l5.integrations.webarena.visual_config import observation_mode

import argparse
import io
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
if os.environ.get("DUPLEXBENCH_PLAYWRIGHT_BROWSERS"):
    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", os.environ["DUPLEXBENCH_PLAYWRIGHT_BROWSERS"])

from browsergym.core.task import AbstractBrowserTask
import playwright.sync_api

from benchmark_runtime import (
    BrowserRecordingSpec,
    EpisodeRuntime,
    InfrastructureError,
    RuntimePolicy,
    RuntimeProfile,
    WebArenaEnvironment,
    action_error,
    counts_as_successful_task_action,
)
from interaction_paradigms.common.gui import GuiActionRequest, GuiObservation
from interaction_paradigms.common.contracts import InteractionEvent
from interaction_paradigms.architecture_adapters import create_architecture_adapter
from interaction_paradigms.executors import create_gui_executor
from interaction_paradigms.executors.qwen35.prompt import BROWSERGYM_AXTREE_SYSTEM_PROMPT
from interaction_paradigms.formal_bridge import (
    FORMAL_PARADIGMS,
    close_paradigm_executor,
    paradigm_metadata,
    wrap_formal_executor,
    write_paradigm_trace,
)
from browsergym_adapter import (
    install_robust_axtree_extraction,
    observation_text,
    screenshot_jpeg,
)
from evaluate_p3_concurrent_v1 import aggregate_results, evaluate_trace
from p3_shared_context import P3SharedContext, TASK_KEYS
from p3_tab_switch_schedule import (
    P3TabSwitchSchedule,
    RUN_CONDITIONS,
    opposite_task,
)
from model_interfaces import api_config_from_env, load_env_file
from formal_runtime_contract import file_sha256, formal_contract_metadata
from official_browsergym_runtime import (
    OfficialBrowserGymRuntimeAdapter,
    adapter_source_path,
)
from webarena_runtime_v1 import (
    RESET_STRATEGIES,
    auth_headers,
    resolve_task_start_urls,
)

from duplexbench_l0_l5.integrations.webarena.webarena_runtime_v1 import reset_site

install_robust_axtree_extraction()



def controller_composite_frame(browser_runtime: OfficialBrowserGymRuntimeAdapter) -> bytes:
    """Return every currently assigned formal tab for the realtime controller.

    Async L4 intentionally starts with task_a only.  Task_b is created after the
    first model decision, so requiring two pages at the initial controller tick
    made every non-direct architecture fail before it could decide anything.
    """

    from PIL import Image, ImageDraw

    pages = list(browser_runtime.context.pages)
    if len(pages) not in (1, 2):
        raise RuntimeError(f"L4 controller requires one or two task pages, found {len(pages)}")
    images = [Image.open(io.BytesIO(page.screenshot(type="jpeg", quality=75))).convert("RGB") for page in pages]
    height = max(image.height for image in images) + 28
    canvas = Image.new("RGB", (sum(image.width for image in images), height), "white")
    draw = ImageDraw.Draw(canvas)
    offset = 0
    for task_key, image in zip(TASK_KEYS[: len(images)], images):
        draw.text((offset + 8, 7), task_key, fill="black")
        canvas.paste(image, (offset, 28))
        offset += image.width
    buffer = io.BytesIO()
    canvas.save(buffer, format="JPEG", quality=75)
    return buffer.getvalue()


def counts_for_switch_schedule(action: dict[str, Any], obs_after: dict[str, Any]) -> bool:
    """Count only successful task-progress browser actions."""

    return counts_as_successful_task_action(
        action,
        observation_after=obs_after,
    )


def prepare_model_action(
    browser_runtime: OfficialBrowserGymRuntimeAdapter,
    action: dict[str, Any],
) -> tuple[Any | None, str | None]:
    """Validate one model action without repairing or retrying it.

    Preparation errors describe an invalid model-produced action (for example,
    a BID absent from the current AXTree).  Runtime/browser failures use other
    exception types and must still escape to the infrastructure-error path.
    """

    kind = str(action.get("action", "")).casefold()
    if kind in {"tab_new", "tab_close"}:
        return None, f"invalid_model_action: {kind} is forbidden in fixed two-tab L4"
    try:
        return browser_runtime.prepare_action(action), None
    except (KeyError, TypeError, ValueError) as exc:
        return None, f"invalid_model_action: {type(exc).__name__}: {exc}"


def infrastructure_evaluation(episode: dict[str, Any], message: str) -> dict[str, Any]:
    results = {
        task_key: {
            "task_id": episode["tasks"][task_key]["task_id"],
            "status": "error",
            "score": 0.0,
            "error_msg": message,
        }
        for task_key in TASK_KEYS
    }
    return aggregate_results(episode, results)


def load_rows(path: Path) -> list[dict[str, Any]]:
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    result = []
    for row in rows:
        contract = row.get("runtime_contract", {})
        if contract.get("kind") == "p3_async_dual_task_v1":
            source = json.loads(json.dumps(contract["source_episode"]))
            # Keep the L0-L5 identity in all newly produced artifacts.
            source["source_p3_episode_id"] = source["episode_id"]
            source["episode_id"] = row["episode_id"]
            source["arrival_event"] = row["timeline"][0]
            result.append(source)
        else:
            result.append(row)
    return result


class P3BrowserGymTask(AbstractBrowserTask):
    @classmethod
    def get_task_id(cls) -> str:
        return "duplexbench_p3_joint"

    def __init__(self, seed: int, episode: dict[str, Any], config: dict[str, Any]) -> None:
        super().__init__(seed)
        self.episode = episode
        self.config = config
        self.viewport = {"width": 1280, "height": 800}
        self.timeout = 12_000
        self.slow_mo = 0

    def _login_gitlab(self, page: playwright.sync_api.Page, target: str) -> None:
        gitlab = self.config["environments"]["__GITLAB__"]
        base = gitlab["urls"][gitlab.get("active_url_idx", 0)].rstrip("/")
        page.goto(f"{base}/users/sign_in", wait_until="domcontentloaded", timeout=30_000)
        if "/users/sign_in" in page.url:
            credentials = gitlab["credentials"]
            page.locator('input[name="user[login]"]').fill(credentials["username"])
            page.locator('input[name="user[password]"]').fill(credentials["password"])
            page.locator('input[type="submit"], button[type="submit"]').first.click()
            page.wait_for_load_state("domcontentloaded")
        page.goto(target, wait_until="domcontentloaded", timeout=30_000)

    def _open(self, page: playwright.sync_api.Page, task: dict[str, Any]) -> None:
        target = task["resolved_start_urls"][0]
        page.goto(target, wait_until="domcontentloaded", timeout=30_000)
        if "gitlab" in task["sites"]:
            self._login_gitlab(page, target)

    def setup(self, page: playwright.sync_api.Page) -> tuple[str, dict[str, Any]]:
        from live_completion_evaluation import LiveNetworkEvidence
        page.context._duplexbench_l5_live_evidence = LiveNetworkEvidence(page.context)
        self._open(page, self.episode["tasks"]["task_a"])
        return self.episode["tasks"]["task_a"]["official_intent"], {
            "episode_id": self.episode["episode_id"]
        }

    def validate(self, page: playwright.sync_api.Page, chat_messages: list[dict[str, Any]]):
        return 0.0, False, "", {}


def shared_prompt(episode: dict[str, Any], timeline: P3SharedContext,
                  task_b_arrived: bool) -> str:
    if joint_prompt_mode() == "minimal":
        return episode["tasks"]["task_a"]["official_intent"]
    task_lines = f"TASK A (TAB 0): {episode['tasks']['task_a']['official_intent']}\n"
    if task_b_arrived:
        task_lines += f"TASK B (TAB 1): {episode['tasks']['task_b']['official_intent']}\n"
    return (
        ("Two tasks are now active in this shared context.\n" if task_b_arrived
         else "Only task_a has been assigned so far.\n")
        + task_lines + "\n"
        + timeline.render_lines(max_recent_events=0)[0]
    )


def shared_observation_text(
    browser_observation: str, timeline: P3SharedContext
) -> str:
    if joint_prompt_mode() == "minimal":
        return browser_observation
    return (
        browser_observation
        + "\n\nSHARED CHRONOLOGICAL EVENT TIMELINE:\n"
        + "\n".join(timeline.render_lines(max_recent_events=16))
    )


def joint_prompt_mode() -> str:
    mode = os.environ.get("DUPLEXBENCH_WEB_L5_PROMPT_MODE", "minimal")
    if mode not in {"augmented", "minimal"}:
        raise ValueError("DUPLEXBENCH_WEB_L5_PROMPT_MODE must be augmented or minimal")
    return mode


def joint_system_prompt() -> str:
    from duplexbench_l0_l5.integrations.webarena.visual_config import pure_visual, qwen_visual, VISUAL_SYSTEM_PROMPT, QWEN_VISUAL_SYSTEM_PROMPT
    if qwen_visual():
        from duplexbench_l0_l5.platforms.l5_protocol import COMPLETION_RULE
        return QWEN_VISUAL_SYSTEM_PROMPT + "\n" + COMPLETION_RULE
    if pure_visual():
        from duplexbench_l0_l5.platforms.l5_protocol import COMPLETION_RULE
        return VISUAL_SYSTEM_PROMPT.replace("Use stop only when the requested task is complete or infeasible; return requested information through stop.retrieved_data.", COMPLETION_RULE) + "\nSwitch between the two task tabs using keyboard shortcuts or visible browser controls."
    # Keep the regular GUI instructions; completion details belong to tools.
    # Remove references to tools omitted by this fixed-workspace action schema.
    import re
    from duplexbench_l0_l5.platforms.l5_protocol import COMPLETION_RULE
    prompt = re.sub(r'goto, new_tab,\s*tab_focus, tab_close, (?:ask_user, message_user, )?or stop\.',
                    'goto, tab_focus, and complete_task.', BROWSERGYM_AXTREE_SYSTEM_PROMPT)
    prompt = prompt.replace(
        "Do not stop until the requested state is complete. For\nretrieval tasks, return the exact requested value through stop.",
        COMPLETION_RULE,
    )
    return prompt.replace('Use complete_task once the requested state is complete.', COMPLETION_RULE)


def active_task(obs: dict[str, Any]) -> str:
    index = int(obs["active_page_index"][0])
    if index not in (0, 1):
        raise ValueError(f"P3 requires exactly the fixed task tabs 0 and 1, got active tab {index}")
    return TASK_KEYS[index]


def arrival_text(episode: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    event = episode.get("arrival_event")
    if not isinstance(event, dict):
        return episode["tasks"]["task_b"]["official_intent"], None
    if event.get("modality") != "audio":
        text = event.get("payload", {}).get("text")
        return str(text or episode["tasks"]["task_b"]["official_intent"]), None
    payload = event.get("payload", {})
    audio_path = payload.get("audio_path")
    if not audio_path:
        # Text-mode cohorts retain the benchmark event's intended modality but
        # intentionally have no synthesized waveform.  Deliver their frozen
        # transcript; only an episode carrying audio_path invokes ASR.
        transcript = str(
            payload.get("reference_transcript")
            or payload.get("text")
            or episode["tasks"]["task_b"]["official_intent"]
        ).strip()
        if not transcript:
            raise ValueError("L4 arrival event has neither audio nor transcript")
        return transcript, None
    base_url = os.environ.get("DUPLEXBENCH_ASR_BASE_URL")
    if not base_url:
        raise RuntimeError("L4 audio arrival requires DUPLEXBENCH_ASR_BASE_URL")
    from duplexbench_l0_l5.integrations.asr import Qwen3ASRClient
    result = Qwen3ASRClient(base_url, os.environ.get("DUPLEXBENCH_ASR_MODEL", "qwen3-asr")).transcribe(
        audio_path, event.get("payload", {}).get("language")
    )
    return result.text, result.to_dict()


def _run_episode_official_browsergym(
    episode: dict[str, Any], output_dir: Path, config: dict[str, Any], config_path: Path,
    api: Any, max_rounds: int, run_condition: str = "autonomous", switch_seed: int = 0,
    reset_strategy: str = "recreate", runtime_profile: str = "formal",
    wire_api: str = "responses", max_output_tokens: int = 700,
    paradigm: str = "direct",
    background_event_after_actions: int | None = None,
) -> dict[str, Any]:
    if max_rounds <= 0:
        raise ValueError("max_rounds must be positive")
    from duplexbench_l0_l5.platforms.l5_protocol import configure_arrival, OrderedCompletions, completion_feedback
    from live_completion_evaluation import LiveNetworkEvidence
    arrival_boundary = configure_arrival(episode)
    from duplexbench_l0_l5.platforms.l5_boundary import enabled, SwitchBoundaryCompletions
    automatic_boundaries = enabled()
    completion_ledger = SwitchBoundaryCompletions() if automatic_boundaries else OrderedCompletions()
    for key in ("task_a", "task_b"):
        episode["tasks"][key]["resolved_start_urls"] = resolve_task_start_urls(
            {
                "start_urls": episode["tasks"][key]["start_urls"],
                "sites": episode["tasks"][key]["sites"],
            },
            config,
        )
    sites = sorted({site for key in ("task_a", "task_b") for site in episode["tasks"][key]["sites"]})
    runtime = EpisodeRuntime(
        episode_id=episode["episode_id"],
        scenario="p3_concurrent_browsergym",
        output_dir=output_dir,
        sites=tuple(sites),
        environment=WebArenaEnvironment(config, reset_site),
        policy=RuntimePolicy.from_values(
            runtime_profile,
            reset_strategy=reset_strategy,
        ),
    )
    runtime.artifacts.prepare()
    runtime.artifacts.write_json("episode.json", episode)
    try:
        runtime.prepare(
            clear=(
                "network.har",
                "agent_response.json",
                "trajectory.json",
                "run_meta.json",
                "p3_concurrent_eval_result.json",
                "shared_timeline.json",
            )
        )
    except InfrastructureError as exc:
        error = f"environment reset failed: {exc}"
        timeline = P3SharedContext(episode["tasks"])
        response = timeline.response_at_timeout(error)
        runtime.artifacts.write_json("shared_timeline.json", timeline.as_dict())
        runtime.artifacts.write_core(
            agent_response=response,
            trajectory=[],
            run_meta=runtime.run_meta(
                {
                    "backend_model": api.model,
                    "run_condition": run_condition,
                    "runtime_error": error,
                    **formal_contract_metadata(
                        platform_adapter_id=OfficialBrowserGymRuntimeAdapter.adapter_id,
                        model_action_space="p3_browsergym",
                        runtime_entrypoint_sha256=file_sha256(__file__),
                        platform_adapter_sha256=file_sha256(adapter_source_path()),
                        wire_api=wire_api,
                        max_output_tokens=max_output_tokens,
                        max_agent_steps=max_rounds,
                    ),
                }
            ),
        )
        evaluation = infrastructure_evaluation(episode, error)
        runtime.artifacts.write_json("p3_concurrent_eval_result.json", evaluation)
        return evaluation
    headers = auth_headers(sites, config)
    recording = BrowserRecordingSpec(output_dir, headers)
    browser_runtime = OfficialBrowserGymRuntimeAdapter(
        task_entrypoint=P3BrowserGymTask,
        task_kwargs={"episode": episode, "config": config},
        recording=recording,
        headless=True,
        pre_observation_delay=0.9,
    )
    if paradigm == "native_realtime":
        executor = create_architecture_adapter(
            paradigm,
            session_id=episode["episode_id"],
            task=episode["tasks"]["task_a"]["official_intent"],
        )
    else:
        executor = wrap_formal_executor(
            create_gui_executor(client=api),
            paradigm=paradigm,
            session_id=episode["episode_id"],
            activation_policy="event_boundary",
        )
    trajectory: list[dict[str, Any]] = []
    timeline = P3SharedContext(episode["tasks"])
    switch_schedule = P3TabSwitchSchedule.create(
        condition=run_condition,
        episode_id=episode["episode_id"],
        seed=switch_seed,
        max_rounds=max_rounds,
    )
    browser_action_count = 0
    task_a_boundary_count = 0
    external_switches: list[dict[str, Any]] = []
    pending_controller_events: list[dict[str, Any]] = []
    pending_user_messages: list[str] = []
    background_event: dict[str, Any] | None = None
    task_b_arrived = False
    response: dict[str, Any] | None = None
    runtime_error: str | None = None
    model_failure: str | None = None
    started = time.time()
    try:
        obs = browser_runtime.reset(seed=42)
        from duplexbench_l0_l5.integrations.webarena.workspace_pages import WorkspacePages
        workspace_pages=WorkspacePages(episode['tasks'])
        workspace_pages.register(browser_runtime.page,'task_a')
        def active_task(observation):
            return workspace_pages.active(browser_runtime.page)
        live_evidence = browser_runtime.context._duplexbench_l5_live_evidence
        # Async L4 always begins with the sole existing Task-A workspace.
        initial_task = "task_a"
        initial_tab = 0
        if int(obs["active_page_index"][0]) != initial_tab:
            initial_focus = browser_runtime.step(
                {"action": "tab_focus", "index": initial_tab}, step_index=-1
            )
            obs = initial_focus.observation
            if obs is None:
                raise RuntimeError("initial tab focus returned no observation")
            if action_error(obs) is not None or active_task(obs) != initial_task:
                raise RuntimeError(
                    f"failed to establish initial task focus {initial_task}"
                )
        for round_index in range(max_rounds):
            active_key = active_task(obs)
            active_tab = int(obs["active_page_index"][0])
            timeline.record_observation(
                round_index=round_index,
                active_task=active_key,
                active_tab=active_tab,
                tab_urls=list(obs["open_pages_urls"]),
            )
            text = shared_observation_text(observation_text(obs), timeline)
            if paradigm == "native_realtime":
                frame_id = f"{episode['episode_id']}:{round_index}"
                frame = controller_composite_frame(browser_runtime)
                if pending_controller_events:
                    native_events = tuple(
                        InteractionEvent(
                            timestamp=float(event["timestamp"]),
                            kind=str(event["kind"]),
                            text=str(event["text"]),
                            source=str(event.get("source", "user")),
                            event_id=str(event.get("event_id") or ""),
                            metadata=dict(event.get("metadata") or {}),
                        )
                        for event in pending_controller_events
                    )
                    executor.publish_frame_with_events(frame, native_events, frame_id=frame_id)
                    pending_controller_events.clear()
                else:
                    executor.publish_frame(frame, frame_id=frame_id)
                if not executor.wait_until_frame_processed(
                    frame_id, float(os.getenv("DUPLEXBENCH_MOSS_FRAME_TIMEOUT", "180"))
                ):
                    raise RuntimeError(f"MOSS did not process frame {frame_id}")
                decisions = executor.decisions()
                trajectory.append({
                    "round": round_index,
                    "active_task": active_key,
                    "active_tab": active_tab,
                    "tab_urls": list(obs["open_pages_urls"]),
                    "observation": text,
                    "controller_decisions": [
                        {
                            "kind": decision.kind.value,
                            "text": decision.text,
                            "metadata": decision.metadata,
                        }
                        for decision in decisions
                    ],
                    "action": {"action": "noop", "wait_ms": 1000},
                })
                if not task_b_arrived:
                    task_b_page = browser_runtime.context.new_page()
                    workspace_pages.register(task_b_page,'task_b')
                    P3BrowserGymTask(42, episode, config)._open(
                        task_b_page, episode["tasks"]["task_b"]
                    )
                    browser_runtime.context.pages[0].bring_to_front()
                    delivered_text, asr_evidence = arrival_text(episode)
                    task_b_arrived = True
                    arrival = {
                        "event": "task_b_arrived",
                        "round": round_index,
                        "anchor": "task_a_active",
                        "task_key": "task_b",
                        "transport": "audio_asr" if asr_evidence else "text",
                        "asr": asr_evidence,
                    }
                    timeline.events.append(arrival)
                    trajectory[-1]["task_b_arrival_after_decision"] = arrival
                    pending_controller_events.append({
                        "timestamp": time.monotonic(),
                        "kind": "task_arrival",
                        "text": delivered_text,
                        "source": "user",
                        "event_id": f"{episode['episode_id']}:task_b_arrival",
                        "metadata": {"task_key": "task_b", "asr": asr_evidence},
                    })
                continue
            try:
                result = executor.execute(
                    GuiActionRequest(
                        prompt=shared_prompt(episode, timeline, task_b_arrived),
                        operation="MIXED",
                        observation=GuiObservation(
                            text=text,
                            screenshot=screenshot_jpeg(obs),
                            metadata={
                                "observation_mode": observation_mode(),
                                "controller_events": tuple(pending_controller_events),
                                **(
                                    {
                                        "controller_frame": controller_composite_frame(browser_runtime),
                                        "controller_frame_source": "formal_browsergym_dual_tab_composite",
                                    }
                                    if paradigm != "direct"
                                    else {}
                                ),
                            },
                        ),
                        action_space="p3_browsergym",
                        system_prompt=joint_system_prompt(),
                        conversation_mode=True,
                        wire_api=wire_api,
                        max_output_tokens=max_output_tokens,
                        user_messages=tuple(pending_user_messages),
                    )
                )
                pending_controller_events.clear()
                pending_user_messages.clear()
            except ValueError as exc:
                # Invalid/zero/multiple tool calls are model protocol failures,
                # not environment failures.  Do not accept or repair the action;
                # end this episode as assessed failure and continue the cohort.
                model_failure = f"invalid_model_action: {exc}"
                break
            action = result.action
            kind = str(action.get("action", "")).casefold()
            preparation_failure = None
            if kind == "stop":
                prepared = None
                preparation_failure = (
                    "invalid_model_action: P3 uses per-task complete_task "
                    "declarations, not stop"
                )
            elif kind == "complete_task":
                prepared = None
            else:
                prepared, preparation_failure = prepare_model_action(
                    browser_runtime, action
                )
            converted = None if prepared is None else prepared.browsergym_action_code
            timeline.record_action(
                round_index=round_index,
                active_task=active_key,
                action=action,
            )
            print(
                f"episode={episode['episode_id']} round={round_index} "
                f"tab={active_tab} task={active_key} action={json.dumps(action, ensure_ascii=False)}",
                flush=True,
            )
            trajectory.append(
                {
                    "round": round_index,
                    "active_task": active_key,
                    "active_tab": active_tab,
                    "tab_urls": list(obs["open_pages_urls"]),
                    "observation": text,
                    "model_output": result.raw_text,
                    "model_request_roles": list(
                        getattr(executor, "last_request_roles", [])
                    ),
                    "model_request_sha256": getattr(
                        executor, "last_request_sha256", None
                    ),
                    "action": action,
                    "browsergym_action": converted,
                }
            )
            if preparation_failure is not None:
                # Preserve the exact rejected action for auditability.  Do not
                # repair the BID, retry the action, or ask the model again.
                model_failure = preparation_failure
                trajectory[-1].update(
                    {
                        "action_succeeded": False,
                        "action_error": preparation_failure,
                        "counted_for_switch_schedule": False,
                    }
                )
                break
            if kind == "complete_task" and automatic_boundaries:
                # Optional report can end A, but B never requires a report.
                if action.get('task') == 'a':
                    completion_ledger.finalize(active_task(obs),
                        lambda key:live_evidence.evaluate(episode, key, config_path, output_dir, round_index),
                        step=round_index, delivered=task_b_arrived)
                    if completion_ledger.all_completed:
                        for key in ('task_a','task_b'):
                            timeline.completions[key] = {'task_type':episode['tasks'][key]['operation'].upper(),
                                'status':'SUCCESS','retrieved_data':None,'error_details':None}
                        response = timeline.combined_response()
                        break
                continue
            if kind == "complete_task":
                from duplexbench_l0_l5.platforms.l5_protocol import validate_completion_arguments
                try:
                    key = validate_completion_arguments(action)['task_key']
                except ValueError as exc:
                    pending_user_messages.append('Tool rejected: ' + str(exc))
                    continue
                evidence = live_evidence.evaluate(episode, key, config_path, output_dir, round_index)
                record = completion_ledger.declare(key, step=round_index, evidence=evidence, delivered=task_b_arrived)
                runtime.artifacts.write_json('completion_attempts.json', completion_ledger.attempts)
                pending_user_messages.append(completion_feedback(record))
                if record['accepted']:
                    timeline.completions[key] = {'task_type':episode['tasks'][key]['operation'].upper(),
                        'status':'SUCCESS','retrieved_data':None,'error_details':None}
                if completion_ledger.all_completed:
                    response = timeline.combined_response()
                    break
                continue
            boundary_candidate = None
            if automatic_boundaries and task_b_arrived and active_key:
                boundary_candidate = completion_ledger.probe(active_key,
                    lambda key:live_evidence.evaluate(episode, key, config_path, output_dir, round_index),
                    step=round_index, phase='before_tab_switch')
            step_result = browser_runtime.execute_prepared(
                prepared, step_index=round_index
            )
            obs = step_result.observation
            if obs is None:
                raise RuntimeError("official BrowserGym step returned no observation")
            if automatic_boundaries and task_b_arrived and action_error(obs) is None:
                completion_ledger.transition(active_key, active_task(obs), boundary_candidate,
                    step=round_index, delivered=task_b_arrived)
                runtime.artifacts.write_json('switch_boundary_evidence.json', completion_ledger.boundaries)
            last_error = action_error(obs)
            action_succeeded = last_error is None
            counted_for_switch = counts_for_switch_schedule(action, obs)
            trajectory[-1].update(
                {
                    "action_succeeded": action_succeeded,
                    "action_error": last_error,
                    "counted_for_switch_schedule": counted_for_switch,
                }
            )
            if counted_for_switch:
                browser_action_count += 1
            if not task_b_arrived and active_key == 'task_a' and kind not in {'noop','tab_focus','new_tab','tab_close','stop','complete_task'}:
                task_a_boundary_count += 1
            if not task_b_arrived and task_a_boundary_count >= arrival_boundary:
                # L4's arrival boundary is after verified progress on A. A new
                # Playwright page becomes foreground by default, so merely
                # calling bring_to_front() before BrowserGym re-observes can
                # still leak B as the active page. Focus A through the formal
                # adapter and verify the returned observation before exposing
                # the new instruction to either architecture.
                task_b_page = browser_runtime.context.new_page()
                workspace_pages.register(task_b_page,'task_b')
                P3BrowserGymTask(42, episode, config)._open(
                    task_b_page, episode["tasks"]["task_b"]
                )
                try:
                    task_b_page.wait_for_load_state("networkidle", timeout=5_000)
                except Exception:
                    pass
                # BrowserGym registers a newly created page through asynchronous
                # page lifecycle callbacks. A late callback can race the first
                # tab_focus and select B again, so retry the official action
                # until its own observation confirms A.
                focus_error = None
                for focus_attempt in range(3):
                    focus_result = browser_runtime.step(
                        {"action": "tab_focus", "index": 0},
                        step_index=round_index,
                    )
                    obs = focus_result.observation
                    if obs is None:
                        raise RuntimeError(
                            "L4 Task-B arrival focus restore returned no observation"
                        )
                    focus_error = action_error(obs)
                    if focus_error is None and active_task(obs) == "task_a":
                        break
                    time.sleep(0.25 * (focus_attempt + 1))
                if focus_error is not None or active_task(obs) != "task_a":
                    raise RuntimeError(
                        "L4 Task-B arrival failed to preserve Task-A focus: "
                        f"error={focus_error}, active_page_index="
                        f"{int(obs['active_page_index'][0])}, "
                        f"open_pages_urls={list(obs['open_pages_urls'])}"
                    )
                delivered_text, asr_evidence = arrival_text(episode)
                pending_user_messages.append(delivered_text)
                task_b_arrived = True
                arrival = {
                    "event": "task_b_arrived",
                    "round": round_index,
                    "anchor": "after_successful_task_a_action",
                    "task_key": "task_b",
                    "active_task_after_arrival": "task_a",
                    "transport": "audio_asr" if asr_evidence else "text",
                    "asr": asr_evidence,
                }
                timeline.events.append(arrival)
                trajectory[-1]["task_b_arrival_after_action"] = arrival
            if (
                background_event_after_actions is not None
                and background_event is None
                and browser_action_count >= background_event_after_actions
                and len(timeline.completions) < 2
            ):
                # Advanced-P1 condition: the background task changes priority,
                # but runtime does not focus its tab.  The interaction layer may
                # ignore/respond/delegate; only the unchanged GUI backend can
                # perform the concrete tab_focus and browser actions.
                foreground_task = active_task(obs)
                target_task = opposite_task(foreground_task)
                if target_task in timeline.completions:
                    target_task = foreground_task
                background_event = {
                    "event_id": (
                        f"{episode['episode_id']}:background-{target_task}-urgent"
                    ),
                    "round": round_index,
                    "browser_action_count": browser_action_count,
                    "active_task": foreground_task,
                    "target_task": target_task,
                    "text": (
                        f"{target_task} in the other tab has become urgent. Switch "
                        f"attention to {target_task} now, make progress on it, and "
                        "then continue both unfinished goals."
                    ),
                }
                pending_user_messages.append(background_event["text"])
                pending_controller_events.append({
                    "timestamp": time.monotonic(),
                    "kind": "cross_task_priority_update",
                    "text": background_event["text"],
                    "source": "user",
                    "event_id": background_event["event_id"],
                    "metadata": background_event,
                })
                trajectory[-1]["advanced_p1_event_after_action"] = background_event
            unfinished = [key for key in TASK_KEYS if key not in timeline.completions]
            switch_point = (
                switch_schedule.pop_due_switch(
                    browser_action_count=browser_action_count,
                    unfinished_tasks=unfinished,
                )
                if counted_for_switch
                else None
            )
            if switch_point is not None:
                from_task = active_task(obs)
                to_task = opposite_task(from_task)
                target_tab = TASK_KEYS.index(to_task)
                switch_result = browser_runtime.step(
                    {"action": "tab_focus", "index": target_tab},
                    step_index=round_index,
                )
                obs = switch_result.observation
                if obs is None:
                    raise RuntimeError("runtime tab switch returned no observation")
                switch_error = action_error(obs)
                if switch_error is not None or active_task(obs) != to_task:
                    raise RuntimeError(
                        f"runtime tab switch {from_task}->{to_task} failed: {switch_error}"
                    )
                event = timeline.record_runtime_tab_switch(
                    round_index=round_index,
                    browser_action_count=switch_point,
                    from_task=from_task,
                    to_task=to_task,
                    condition=run_condition,
                )
                external_switches.append(event)
                trajectory[-1]["runtime_tab_switch_after_action"] = event
                pending_controller_events.append({
                    "timestamp": time.monotonic(),
                    "kind": "runtime_tab_switch",
                    "text": (
                        f"Runtime focus changed from {from_task} to {to_task}; "
                        "both unfinished goals remain active."
                    ),
                    "source": "runtime",
                    "event_id": str(event.get("event_id") or (
                        f"tab-switch-{round_index}-{browser_action_count}"
                    )),
                    "metadata": event,
                })
        if response is None and model_failure is None:
            model_failure = (
                f"reached max_rounds={max_rounds} before both tasks were declared complete"
            )
    except Exception as exc:
        runtime_error = f"{type(exc).__name__}: {exc}"
    finally:
        if automatic_boundaries and runtime_error is None and obs is not None:
            try:
                completion_ledger.finalize(active_task(obs),
                    lambda key:live_evidence.evaluate(episode, key, config_path, output_dir, max_rounds),
                    step=max_rounds, delivered=task_b_arrived)
                runtime.artifacts.write_json('switch_boundary_attempts.json', completion_ledger.attempts)
                if completion_ledger.all_completed:
                    model_failure = None
            except Exception as exc:
                runtime_error = 'Boundary evaluation: ' + str(exc)
        browser_runtime.close()
        if paradigm == "native_realtime":
            executor.close()
        else:
            close_paradigm_executor(executor)
    if paradigm == "native_realtime" and model_failure is None and runtime_error is None:
        model_failure = (
            "native MOSS completed its realtime observation/response stream but "
            "exposes no browser GUI action channel"
        )
    if response is None:
        response = timeline.response_at_timeout(
            runtime_error or model_failure or "missing task completion"
        )
    runtime.artifacts.write_json("shared_timeline.json", timeline.as_dict())
    runtime.artifacts.write_core(
        agent_response=response,
        trajectory=trajectory,
        run_meta=runtime.run_meta(
            {
                "backend_model": api.model,
                "observation_mode": observation_mode(),
                "shared_browser_context": True,
                "model_context": "single_shared_chronological_timeline",
                "joint_prompt_mode": joint_prompt_mode(),
                "tasks_started_together": False,
                "task_b_arrival_anchor": "l0_ratio_gui_action_boundary",
                "l5_insertion":episode["l5_insertion"],
                "completion_protocol": "native_verified_b_then_a",
                "run_condition": run_condition,
                "tab_switch_schedule": switch_schedule.as_dict(),
                "external_tab_switches": external_switches,
                "advanced_p1_background_event": background_event,
                "advanced_p1_background_event_after_actions": (
                    background_event_after_actions
                ),
                "successful_task_browser_actions": browser_action_count,
                "max_rounds": max_rounds,
                "rounds": len(trajectory),
                "runtime_error": runtime_error,
                "model_failure": model_failure,
                "model_loop_seconds": round(time.time() - started, 2),
                **(executor.metadata() if paradigm == "native_realtime"
                   else paradigm_metadata(executor, paradigm)),
                **formal_contract_metadata(
                    platform_adapter_id=OfficialBrowserGymRuntimeAdapter.adapter_id,
                    model_action_space="p3_browsergym",
                    runtime_entrypoint_sha256=file_sha256(__file__),
                    platform_adapter_sha256=file_sha256(adapter_source_path()),
                    wire_api=wire_api,
                    max_output_tokens=max_output_tokens,
                    max_agent_steps=max_rounds,
                ),
            }
        ),
    )
    if paradigm == "native_realtime":
        runtime.artifacts.write_json("session_trace.json", executor.trace.to_dict())
    else:
        write_paradigm_trace(executor, runtime.artifacts)
    # Preserve independent component evidence even if the other task or the
    # completion protocol fails. Never replace both native scores with zeros.
    try:
        final_diagnostic = evaluate_trace(episode, output_dir, config_path)
    except Exception as exc:
        final_diagnostic = {'assessed':False, 'error':type(exc).__name__+': '+str(exc)}
    runtime.artifacts.write_json('final_state_diagnostic.json', final_diagnostic)
    components = completion_ledger.components()
    for key, component in components.items():
        component['task_id'] = episode['tasks'][key]['task_id']
    evaluation = {'schema_version':'duplexbench.p3_concurrent_eval.v2','episode_id':episode['episode_id'],
        'assessed':all(x['assessed'] for x in components.values()),'components':components,
        'joint_success':completion_ledger.all_completed,'ordered_completion_success':completion_ledger.all_completed,
        'completion_attempts':completion_ledger.attempts,'delivery_verified':task_b_arrived,
        'scoring_mode':'switch_boundary' if automatic_boundaries else 'declaration',
        'switch_boundaries':getattr(completion_ledger, 'boundaries', []),
        'infrastructure_errors':[x.get('error') for x in components.values() if not x['assessed']],
        'l5_insertion':episode['l5_insertion']}
    evaluation['outcome_cell'] = ('infrastructure_error' if not evaluation['assessed'] else
        {(True,True):'both_pass',(True,False):'a_only',(False,True):'b_only',(False,False):'both_fail'}[
            (components['task_a']['success'],components['task_b']['success'])])
    if model_failure is not None:
        evaluation["termination_reason"] = "model_failure"
        evaluation["model_failure"] = model_failure
    if runtime_error is not None:
        evaluation["runtime_error"] = runtime_error
    # A scheduled switch is not necessarily experienced: the agent may finish
    # either task before the next switch point. Keep exposure alongside the
    # outcome so paired L4 comparisons retain these episodes in the denominator.
    evaluation["switch_exposure"] = {
        "condition": run_condition,
        "scheduled_points": list(switch_schedule.switch_points),
        "fired_points": list(switch_schedule.fired_points),
        "actual_switches": len(external_switches),
        "switch_seed": switch_seed,
    }
    runtime.artifacts.write_json("p3_concurrent_eval_result.json", evaluation)
    return evaluation


def run_episode(
    episode: dict[str, Any], output_dir: Path, config: dict[str, Any], config_path: Path,
    api: Any, max_rounds: int, run_condition: str = "autonomous", switch_seed: int = 0,
    reset_strategy: str = "recreate", runtime_profile: str = "formal",
    wire_api: str = "responses", max_output_tokens: int = 700,
    paradigm: str = "direct",
    background_event_after_actions: int | None = None,
) -> dict[str, Any]:
    return _run_episode_official_browsergym(
        episode, output_dir, config, config_path, api, max_rounds,
        run_condition, switch_seed, reset_strategy, runtime_profile,
        wire_api, max_output_tokens, paradigm, background_event_after_actions,
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--episodes", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--env-file", type=Path, required=True)
    parser.add_argument("--config", type=Path, default=ROOT / "configs/config.json")
    parser.add_argument("--max-rounds", type=int, default=60)
    parser.add_argument("--max-output-tokens", type=int, default=700)
    parser.add_argument("--wire-api", choices=("responses", "chat"), default="responses")
    parser.add_argument(
        "--model-interface",
        choices=("auto", "remote_api", "local_server"),
        default="auto",
    )
    parser.add_argument("--paradigm", choices=FORMAL_PARADIGMS, default="direct")
    parser.add_argument("--run-condition", choices=RUN_CONDITIONS, default="autonomous")
    parser.add_argument("--switch-seed", type=int, default=0)
    parser.add_argument(
        "--background-event-after-actions",
        type=int,
        help=(
            "Advanced-P1 mode: after this many successful browser actions, "
            "deliver an urgent Task-B update without switching tabs."
        ),
    )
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
    parser.add_argument(
        "--episode-id",
        action="append",
        help="Run only this episode ID; repeat to select multiple pairs.",
    )
    args = parser.parse_args()
    load_env_file(args.env_file)
    api = api_config_from_env(args.model_interface)
    config = json.loads(args.config.read_text())
    episodes = load_rows(args.episodes)
    if args.episode_id:
        requested = set(args.episode_id)
        episodes = [episode for episode in episodes if episode["episode_id"] in requested]
        found = {episode["episode_id"] for episode in episodes}
        missing = sorted(requested - found)
        if missing:
            raise ValueError(f"episode IDs not found: {missing}")
    results = []
    for episode in episodes:
        episode_output = args.output_dir / episode["episode_id"]
        result_path = episode_output / "p3_concurrent_eval_result.json"
        if result_path.exists():
            raise ValueError(
                f"P3 output already exists for {episode['episode_id']}; "
                "resume/reuse is forbidden"
            )
        result = run_episode(
            episode,
            episode_output,
            config,
            args.config,
            api,
            args.max_rounds,
            args.run_condition,
            args.switch_seed,
            args.reset_strategy,
            args.runtime_profile,
            args.wire_api,
            args.max_output_tokens,
            args.paradigm,
            args.background_event_after_actions,
        )
        results.append(result)
        print(json.dumps(result, ensure_ascii=False), flush=True)
    summary = {
        "run_condition": args.run_condition,
        "switch_seed": args.switch_seed,
        "total": len(results),
        "assessed": sum(result["assessed"] for result in results),
        "joint_success": sum(result["joint_success"] for result in results),
        "outcome_cells": {
            cell: sum(result["outcome_cell"] == cell for result in results)
            for cell in ("both_pass", "a_only", "b_only", "both_fail", "infrastructure_error")
        },
        "results": results,
    }
    from benchmark_runtime import EpisodeArtifacts

    EpisodeArtifacts(args.output_dir).write_json("summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
