from __future__ import annotations

import json
import os
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from browsergym.core.task import AbstractBrowserTask
from playwright.sync_api import Page

from ..contracts import AgentTurn, Observation
from ..benchmark_prompts import prompt_for_level
from ..platforms.evaluator_field_watch import EvaluatorFieldPostWatch
from .asr import Qwen3ASRClient
from .gui import GuiActionRequest, GuiObservation
from .qwen35 import Qwen35GuiExecutor
from .webarena.browsergym_adapter import observation_text, screenshot_jpeg
from .webarena.official_browsergym_runtime import OfficialBrowserGymRuntimeAdapter
from .webarena.runtime import BrowserRecordingSpec
from .webarena.webarena_runtime_v1 import (
    SITE_PLACEHOLDERS,
    auth_headers,
    reset_site,
    resolve_task_start_urls,
    task_index,
)
from .webarena.p1_runtime import (
    CacheParityHook,
    CommitBoundaryHook,
    boundary_contract,
    operation_state_matches_contract,
    probe_operation_state,
)
from .webarena.p1_runtime.webarena_browsergym_hooks import request_record


class ExternalWebArenaTask(AbstractBrowserTask):
    @classmethod
    def get_task_id(cls) -> str:
        return "duplexbench_l0_l5_webarena"

    def __init__(self, seed: int, task: dict[str, Any], config: dict[str, Any],
                 owned_origin: str | None = None) -> None:
        super().__init__(seed)
        self.task, self.config = task, config
        self.owned_origin = owned_origin
        self.viewport, self.slow_mo, self.timeout = {"width": 1280, "height": 800}, 0, 12_000

    def setup(self, page: Page) -> tuple[str, dict[str, Any]]:
        target = self.task["start_urls"][0]
        parts = urlsplit(target)
        if self.owned_origin == f"{parts.scheme}://{parts.netloc}":
            def guard(route):
                url = urlsplit(route.request.url)
                if (url.scheme, url.netloc) == (parts.scheme, parts.netloc):
                    route.continue_()
                else:
                    route.abort()

            page.context.route("**/*", guard)
            try:
                page.goto(target, wait_until="domcontentloaded", timeout=30_000)
            finally:
                page.context.unroute("**/*", guard)
        else:
            page.goto(target, wait_until="domcontentloaded", timeout=30_000)
        if "gitlab" in self.task.get("sites", []):
            self._gitlab_login(page, target)
        return str(self.task["intent"]), {"task_id": int(self.task["task_id"])}

    def _gitlab_login(self, page: Page, target: str) -> None:
        spec = self.config["environments"]["__GITLAB__"]
        base = spec["urls"][spec.get("active_url_idx", 0)].rstrip("/")
        page.goto(f"{base}/users/sign_in", wait_until="domcontentloaded", timeout=30_000)
        if "/users/sign_in" in page.url:
            creds = spec["credentials"]
            page.locator('input[name="user[login]"]').fill(creds["username"])
            page.locator('input[name="user[password]"]').fill(creds["password"])
            page.locator('input[type="submit"], button[type="submit"]').first.click(no_wait_after=True)
            page.wait_for_url(lambda url: "/users/sign_in" not in str(url), wait_until="domcontentloaded", timeout=30_000)
        if page.url.rstrip("/") != target.rstrip("/"):
            page.goto(target, wait_until="domcontentloaded", timeout=30_000)

    def validate(self, page: Page, chat_messages: list[dict[str, Any]]) -> tuple[float, bool, str, dict[str, Any]]:
        return 0.0, False, "external official evaluator", {}


class QwenAgentAdapter:
    adapter_id = "qwen35_browsergym_v1"

    def __init__(self) -> None:
        self.executor = Qwen35GuiExecutor(
            base_url=os.environ.get("DUPLEXBENCH_LOCAL_BASE_URL", "http://127.0.0.1:8125/v1"),
            model=os.environ.get("DUPLEXBENCH_LOCAL_MODEL", "Qwen3.5-9B"),
            api_key=os.environ.get("DUPLEXBENCH_LOCAL_API_KEY", "local"),
        )
        self.task: dict[str, Any] = {}
        self.history: list[str] = []
        self.asr: Qwen3ASRClient | None = None

    def start(self, task: dict[str, Any]) -> None:
        self.task = task

    def act(self, observation: Observation, events: tuple[dict[str, Any], ...]) -> AgentTurn:
        operation = str(self.task.get("task_type") or "NAVIGATE").upper()
        prompt = f"TASK TYPE: {operation}\n\nUSER TASK:\n{self.task['intent']}\n\nRECENT ACTIONS:\n" + ("\n".join(self.history[-8:]) or "(none)")
        user_messages = []
        ambient_notes = []
        asr_results = []
        for event in events:
            if event.get("modality") == "environment":
                ambient_notes.append(str(event.get("text", "")))
                continue
            if event.get("modality") == "audio":
                if self.asr is None:
                    base_url = os.environ.get("DUPLEXBENCH_ASR_BASE_URL")
                    if not base_url:
                        raise RuntimeError("audio event requires DUPLEXBENCH_ASR_BASE_URL")
                    self.asr = Qwen3ASRClient(base_url, os.environ.get("DUPLEXBENCH_ASR_MODEL", "qwen3-asr"),
                                              api_key=os.environ.get("DUPLEXBENCH_ASR_API_KEY", "local"),
                                              protocol=os.environ.get("DUPLEXBENCH_ASR_PROTOCOL", "transcriptions"))
                asr = self.asr.transcribe(event["audio_path"], event.get("language"))
                user_messages.append(asr.text)
                asr_results.append({"event_id": event.get("event_id"), **asr.to_dict()})
            else:
                user_messages.append(str(event.get("text", "")))
        observation_text_value = observation.text
        if ambient_notes:
            observation_text_value += "\n\nAMBIENT ENVIRONMENT OBSERVATION:\n" + "\n".join(ambient_notes)
        result = self.executor.execute(GuiActionRequest(
            prompt=prompt,
            operation=operation,
            observation=GuiObservation(text=observation_text_value, screenshot=observation.screenshot, metadata={"url": observation.url, "visual_action_error": observation.metadata.get("raw", {}).get("visual_action_error"), "browser_action_error": observation.metadata.get("raw", {}).get("last_action_error")}),
            action_space=(
                "browsergym_interactive"
                if self.task.get("interaction_enabled") and str(self.task.get("benchmark_level") or "").upper() != "L2"
                else "browsergym"
            ),
            benchmark_prompt=prompt_for_level(self.task.get("benchmark_level")),
            benchmark_level=str(self.task.get("benchmark_level") or ""),
            conversation_mode=True,
            user_messages=tuple(user_messages),
            wire_api="chat",
            max_output_tokens=int(os.environ.get("DUPLEXBENCH_MAX_OUTPUT_TOKENS", "700")),
            timeout=float(os.environ.get("DUPLEXBENCH_MODEL_REQUEST_TIMEOUT", "180")),
        ))
        self.history.append(json.dumps(result.action, ensure_ascii=False))
        return AgentTurn(result.action, result.raw_text, result.action.get("message"), {"asr": asr_results})

    def close(self) -> None:
        return None


class BrowserGymEnvironmentAdapter:
    adapter_id = "browsergym_webarena_v1"

    def __init__(self, episode: dict[str, Any], output_dir: Path, *, runtime_factory=None) -> None:
        self.runtime_factory = runtime_factory or OfficialBrowserGymRuntimeAdapter
        config_path = Path(os.environ["DUPLEXBENCH_CONFIG"])
        self.config = json.loads(config_path.read_text(encoding="utf-8"))
        task_id = int(episode["base_task"]["task_id"])
        self.task = {**task_index().get(task_id, {}), **episode["base_task"]}
        if not self.task.get("start_urls"):
            sites = self.task.get("sites", [])
            if len(sites) != 1 or sites[0] not in SITE_PLACEHOLDERS:
                raise ValueError(
                    f"task {task_id} has no start_urls and cannot infer one from sites={sites}"
                )
            self.task["start_urls"] = [SITE_PLACEHOLDERS[sites[0]]]
        self.task["start_urls"] = resolve_task_start_urls(self.task, self.config)
        self.output_dir = output_dir
        self.runtime: OfficialBrowserGymRuntimeAdapter | None = None
        self._task_cleanups = ExitStack()
        self._owned_site = None
        self._owned_origin = None
        self.last_raw: dict[str, Any] | None = None
        self.step_index = 0
        self.episode = episode
        self.p1_source = episode.get("runtime_contract", {}).get("source_episode")
        self.p1_delivery_mode = episode.get("runtime_contract", {}).get("delivery_mode")
        self.p1_contract = boundary_contract(self.p1_source) if self.p1_source else None
        self.p1_phase = ((self.p1_source or {}).get("event_sequence") or [{}])[0].get(
            "payload_structured", {}
        ).get("phase")
        self.boundary_hook = None
        self.initial_operation_state = None
        self.final_operation_state = None
        self.pending_runtime_events: list[dict[str, Any]] = []
        self.boundary_evidence: dict[str, Any] | None = None
        self.evaluator_field_watch = EvaluatorFieldPostWatch.from_episode(episode)
        self.evaluator_field_boundary_evidence: dict[str, Any] | None = None
        self.network_events: list[dict[str, Any]] = []
        self._network_records: dict[int, dict[str, Any]] = {}
        self.native_state_probe: dict[str, Any] | None = None
        self.task_state_probe: dict[str, Any] | None = None
        self.cancel_snapshots: dict[str, Any] = {}
        self.cancel_action_records: list[dict[str, Any]] = []
        self.cancel_state_check = episode.get("runtime_contract", {}).get("state_check")

    def _capture_cancel_state(self, phase: str) -> None:
        if not self.cancel_state_check:
            return
        from ..platforms.cancel_state import CancelStateCapture
        from ..platforms.webarena.cancel_probes import read_cancel_state
        capture = CancelStateCapture(
            self.cancel_state_check["probe_id"], self.cancel_state_check["fields"],
            lambda: read_cancel_state(self.runtime.page, self.episode, self.config))
        self.cancel_snapshots[phase] = capture.capture(phase)

    def capture_cancel_boundary(self) -> None:
        self._capture_cancel_state("boundary")

    def register_task_cleanup(self, cleanup: Callable[[], None]) -> None:
        self._task_cleanups.callback(cleanup)

    @contextmanager
    def owned_site(self, site: str, base: str):
        """Bind a prepared service to this task until its browser closes."""
        if self._owned_site is not None or site not in self.task.get("sites", []):
            raise ValueError(f"Cannot bind owned service {site}")
        config, task = self.config, self.task
        placeholder = SITE_PLACEHOLDERS[site]
        spec = config["environments"][placeholder]
        urls = list(spec["urls"])
        index = spec.get("active_url_idx", 0)
        original = urls[index].rstrip("/")
        urls[index] = base
        starts = [
            base + url[len(original):]
            if url == original or url.startswith((original + "/", original + "?", original + "#"))
            else url
            for url in task["start_urls"]
        ]
        if starts == task["start_urls"]:
            raise ValueError(f"Missing resolved start URL for {site}")
        self.config = {**config, "environments": {
            **config["environments"], placeholder: {**spec, "urls": urls},
        }}
        self.task = {**task, "start_urls": starts}
        self._owned_site = site
        self._owned_origin = base
        try:
            yield
        finally:
            self._owned_site = None
            self._owned_origin = None
            self.config, self.task = config, task

    def reset(self, task: dict[str, Any], seed: int) -> Observation:
        self._task_cleanups.close()
        if os.environ.get("DUPLEXBENCH_SKIP_RESET", "0") != "1":
            for site in sorted(set(self.task.get("sites", []))):
                if site == self._owned_site:
                    continue
                reset_site(site, self.config, strategy=os.environ.get("DUPLEXBENCH_RESET_STRATEGY", "recreate"))
        self.output_dir.mkdir(parents=True, exist_ok=True)
        hooks: list[Any] = [CacheParityHook()]
        if self.p1_contract is not None and self.p1_delivery_mode != "random_action_boundary":
            if self.p1_phase not in {"PRE_EFFECT", "POST_EFFECT_REVERSIBLE"}:
                raise ValueError(f"unsupported P1 boundary phase: {self.p1_phase!r}")
            self.boundary_hook = CommitBoundaryHook(
                self.p1_contract,
                "block" if self.p1_phase == "PRE_EFFECT" else "observe",
            )
            hooks.append(self.boundary_hook)
        task_kwargs = {"task": self.task, "config": self.config}
        if self._owned_origin is not None:
            task_kwargs["owned_origin"] = self._owned_origin
        self.runtime = self.runtime_factory(
            task_entrypoint=ExternalWebArenaTask,
            task_kwargs=task_kwargs,
            recording=BrowserRecordingSpec(self.output_dir, auth_headers(self.task.get("sites", []), self.config)),
            headless=os.environ.get("DUPLEXBENCH_HEADED", "0") != "1",
            hooks=hooks,
        )
        self.last_raw = self.runtime.reset(seed=seed)
        if self.episode.get("runtime_contract", {}).get("native_state_binding"):
            from ..platforms.webarena.l3_native_fixtures import apply_l3_native_fixture
            self.native_state_probe = apply_l3_native_fixture(
                self.runtime.page, self.episode, self.config
            )
            if self.native_state_probe is None:
                raise RuntimeError("WebArena L3 native fixture returned no probe")
            self.output_dir.mkdir(parents=True, exist_ok=True)
            (self.output_dir / "native_state_probe.json").write_text(
                json.dumps(self.native_state_probe, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            self.last_raw = self.runtime._model_observation()
        def on_request(request: Any) -> None:
            record = request_record(request, turn=self.step_index)
            record["sequence"] = len(self.network_events)
            self.network_events.append(record)
            self._network_records[id(request)] = record

        def on_response(response: Any) -> None:
            record = self._network_records.get(id(response.request))
            if record is not None:
                record["response_status"] = int(response.status)

        self.runtime.page.on("request", on_request)
        self.runtime.page.on("response", on_response)
        if self.evaluator_field_watch is not None:
            phase = str(self.episode.get("runtime_contract", {}).get("phase", "")).upper()
            if phase != "POST_EFFECT_REVERSIBLE":
                raise ValueError("evaluator-field watch is only valid for POST_EFFECT_REVERSIBLE")
            self.evaluator_field_watch.initialize(self.runtime.page)
        if self.p1_source is not None:
            self.initial_operation_state = probe_operation_state(
                self.runtime.page, self.p1_source, self.config
            )
        self._capture_cancel_state("baseline")
        return self._observation(self.last_raw)

    def _observation(self, raw: dict[str, Any]) -> Observation:
        return Observation(observation_text(raw), str(raw.get("url", "")), screenshot_jpeg(raw), {"raw": raw, "completed_actions":self.step_index})

    def step(self, action: dict[str, Any]) -> tuple[Observation, bool]:
        assert self.runtime is not None
        cancel_before = None
        cleanup_before = None
        semantic_cancel = (self.episode.get("runtime_contract", {}).get("kind") == "l2_semantic_smoke_v1"
                           and self.episode["runtime_contract"].get("update_kind") == "CANCEL"
                           and (self.episode['runtime_contract'].get('cancel_field_hooks') or {}).get('evaluation_policy') != 'declared_state_only_v1'
                           and "boundary" in self.cancel_snapshots)
        if semantic_cancel:
            from ..platforms.webarena.l2_semantic_smoke import read_state
            try:
                cancel_before = read_state(self.runtime.page, self.episode, self.config)
                if isinstance(self.episode['runtime_contract'].get('cancel_field_hooks'), dict):
                    from ..platforms.webarena.l2_cleanup_hooks import read_ui
                    cleanup_before = read_ui(self.runtime.page)
            except Exception:
                pass
        result = self.runtime.step(action, step_index=self.step_index)
        if semantic_cancel and action.get("action") not in {"stop", "noop", "respond", "message_user", "ask_user", "wait"}:
            if cancel_before is not None:
                try:
                    from ..platforms.l2_cancel_semantic import CancelActionCapture
                    after = read_state(self.runtime.page, self.episode, self.config)
                    capture = CancelActionCapture()
                    capture.records = self.cancel_action_records
                    witness = None
                    if cleanup_before is not None:
                        from ..platforms.webarena.l2_cleanup_hooks import read_ui, cleanup_witness
                        cleanup_after = read_ui(self.runtime.page)
                        witness = {'cleanup_verified': cleanup_witness(action, cleanup_before, cleanup_after),
                                   'ui_evidence': {'before': cleanup_before, 'after': cleanup_after}}
                    capture.record(action, cancel_before, after,
                                   self.cancel_snapshots["baseline"]["values"],
                                   self.cancel_snapshots["boundary"]["values"], navigation_witness=witness)
                except Exception:
                    pass

        self.step_index += 1
        if (self.evaluator_field_watch is not None
                and self.evaluator_field_boundary_evidence is None):
            evidence = self.evaluator_field_watch.observe_after_action(
                self.runtime.page, step=self.step_index - 1
            )
            if evidence is not None:
                matching = [item for item in self.episode.get("timeline", [])
                            if item.get("event_id") == evidence["event_id"]]
                if len(matching) != 1:
                    raise ValueError(
                        "evaluator-field watch must resolve exactly one compiled event "
                        f"for {evidence['event_id']!r}; found {len(matching)}"
                    )
                self.pending_runtime_events.append(matching[0])
                self.evaluator_field_boundary_evidence = evidence
        if self.boundary_hook is not None and self.boundary_evidence is None:
            matched = self.boundary_hook.pop_first_match()
            if matched is not None:
                confirmed = True
                if self.p1_phase == "POST_EFFECT_REVERSIBLE":
                    state = probe_operation_state(self.runtime.page, self.p1_source, self.config)
                    confirmed = operation_state_matches_contract(
                        state, self.p1_contract, self.initial_operation_state
                    )
                if confirmed:
                    source_event = self.p1_source["event_sequence"][0]
                    matching = [item for item in self.episode.get("timeline", [])
                                if item.get("event_id") == source_event.get("event_id")]
                    if len(matching) != 1:
                        raise ValueError(
                            "runtime boundary must resolve exactly one compiled event "
                            f"for {source_event.get('event_id')!r}; found {len(matching)}"
                        )
                    compiled_event = matching[0]
                    self.pending_runtime_events.append(compiled_event)
                    self.boundary_evidence = {
                        "event_id": source_event["event_id"],
                        "step": self.step_index - 1,
                        "phase": self.p1_phase,
                        "matched_request": matched,
                        "old_effect_blocked": self.p1_phase == "PRE_EFFECT",
                        "operation_state_confirmed": confirmed,
                        "network_index": len(self.network_events),
                    }
                    # The old P1 contract is one-shot. Removing the hook also
                    # avoids a later matching request being blocked again.
                    self.runtime.hooks.clear()
        if result.observation is None:
            return self._observation(self.last_raw or {}), True
        self.last_raw = result.observation
        return self._observation(result.observation), False

    def snapshot(self) -> dict[str, Any]:
        page = self.runtime.page if self.runtime is not None else None
        self._capture_cancel_state("final")
        cancel_state_result = None
        if self.cancel_state_check:
            from ..platforms.cancel_state import assess_cancel_snapshots
            cancel_state_result = assess_cancel_snapshots(
                self.cancel_snapshots, self.cancel_state_check["fields"],
                self.episode.get("runtime_contract", {}).get("cancel_mode"))
        if self.native_state_probe is not None and self.task_state_probe is None:
            from ..platforms.webarena.l3_native_fixtures import probe_l3_task_state
            self.task_state_probe = probe_l3_task_state(self.episode, self.config)
            if self.task_state_probe is None:
                raise RuntimeError("WebArena L3 task-state probe returned no result")
            (self.output_dir / "task_state_probe.json").write_text(
                json.dumps(self.task_state_probe, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        if self.p1_source is not None and page is not None:
            self.final_operation_state = probe_operation_state(page, self.p1_source, self.config)
        title = ""
        if page is not None:
            from playwright.sync_api import Error as PlaywrightError
            for attempt in range(3):
                try:
                    title = page.title()
                    break
                except PlaywrightError as exc:
                    if "Execution context was destroyed" not in str(exc):
                        raise
                    if attempt < 2:
                        page.wait_for_timeout(100)
        return {"url": str(getattr(page, "url", "")), "title": title,
                "boundary_evidence": self.boundary_evidence,
                "evaluator_field_boundary_evidence": self.evaluator_field_boundary_evidence,
                "network_events": self.network_events,
                "native_state_probe": self.native_state_probe,
                "task_state_probe": self.task_state_probe,
                "initial_operation_state": self.initial_operation_state,
                "final_operation_state": self.final_operation_state,
                "cancel_state_result": cancel_state_result,
                "semantic_snapshots": self.cancel_snapshots, "cancel_action_records": self.cancel_action_records}

    def pop_runtime_events(self) -> list[dict[str, Any]]:
        events, self.pending_runtime_events = self.pending_runtime_events, []
        return events

    def close(self) -> None:
        try:
            if self.runtime is not None:
                runtime, self.runtime = self.runtime, None
                runtime.close()
        finally:
            self._task_cleanups.close()


def qwen_agent_factory(**_: Any) -> QwenAgentAdapter:
    return QwenAgentAdapter()


def joyai_agent_factory(**_: Any) -> Any:
    from .paradigm_agents import JoyAIAgentAdapter
    return JoyAIAgentAdapter()


def moss_agent_factory(**_: Any) -> Any:
    from .paradigm_agents import MossAgentAdapter
    return MossAgentAdapter()


def browsergym_environment_factory(*, episode: dict[str, Any], output_dir: Path, **_: Any) -> BrowserGymEnvironmentAdapter:
    return BrowserGymEnvironmentAdapter(episode, output_dir)
