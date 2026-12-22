"""Thin DuplexBench facade over BrowserGym's official BrowserEnv runtime.

This module deliberately delegates page lifecycle, action execution, DOM/AXTree
observation, tab activation, and transient observation synchronization to
BrowserGym.  Duplex dimensions may attach step hooks, but must not reimplement
those browser mechanics.
"""

from __future__ import annotations

from duplexbench_l0_l5.integrations.webarena.visual_config import pure_visual, observation_mode, coordinate_action

from dataclasses import dataclass
import io
import os
from pathlib import Path
import re
import time
from typing import Any, Protocol

from browsergym.core.action.highlevel import HighLevelActionSet
from browsergym.core.action.utils import get_elem_by_bid
from browsergym.core.env import BrowserEnv
import browsergym.core.env as browsergym_env_module
from browsergym.core.task import AbstractBrowserTask
import numpy as np
from PIL import Image

from .runtime import BrowserRecordingSpec
from .browsergym_adapter import browsergym_action, normalize_select_action


FORMAL_PRE_OBSERVATION_DELAY = 0.9
DEFAULT_BROWSER_TIMEOUT_MS = 5_000
DEFAULT_OBSERVATION_MAX_TRIES = 3
DEFAULT_SCREENSHOT_TIMEOUT_MS = 5_000


def canonical_browsergym_bid(value: Any) -> str:
    """Accept the AXTree display spelling ``[42]`` at the model boundary.

    BrowserGym prints bids in brackets but its action functions receive the
    identifier itself. This is a lossless presentation normalization; all
    validation and execution remain BrowserGym's own.
    """

    bid = str(value).strip()
    match = re.fullmatch(r"\[([^\[\]\s]+)\]", bid)
    return match.group(1) if match else bid


class BrowserGymStepHook(Protocol):
    """Duplex-only behavior around one official BrowserGym step."""

    def before_step(
        self,
        runtime: "OfficialBrowserGymRuntimeAdapter",
        structured_action: dict[str, Any],
        browsergym_action_code: str,
        step_index: int,
    ) -> Any: ...

    def after_step(
        self,
        runtime: "OfficialBrowserGymRuntimeAdapter",
        token: Any,
        observation: dict[str, Any] | None,
        error: BaseException | None,
        step_index: int,
    ) -> None: ...


@dataclass(frozen=True)
class OfficialStepResult:
    observation: dict[str, Any] | None
    requested_action: dict[str, Any]
    executed_action: dict[str, Any]
    browsergym_action_code: str | None
    adapter_note: str | None
    stopped: bool


class OfficialBrowserGymRuntimeAdapter:
    """Own exactly one official BrowserEnv and expose structured Duplex actions."""

    adapter_id = "browsergym.core.env.BrowserEnv.duplex_hooks_v1"
    observation_mode = observation_mode()
    model_action_space = "browsergym"

    def __init__(
        self,
        *,
        task_entrypoint: type[AbstractBrowserTask],
        task_kwargs: dict[str, Any],
        recording: BrowserRecordingSpec,
        headless: bool,
        action_subsets: list[str] | None = None,
        pre_observation_delay: float = FORMAL_PRE_OBSERVATION_DELAY,
        hooks: list[BrowserGymStepHook] | None = None,
        use_raw_page_output: bool = False,
        browser_env_class: type[BrowserEnv] | None = None,
    ) -> None:
        self.observation_mode = observation_mode()
        self.hooks = list(hooks or [])
        browser_timeout_ms = int(os.getenv(
            "DUPLEXBENCH_BROWSER_TIMEOUT_MS", str(DEFAULT_BROWSER_TIMEOUT_MS)
        ))
        observation_max_tries = int(os.getenv(
            "DUPLEXBENCH_OBSERVATION_MAX_TRIES",
            str(DEFAULT_OBSERVATION_MAX_TRIES),
        ))
        if browser_timeout_ms <= 0:
            raise ValueError("DUPLEXBENCH_BROWSER_TIMEOUT_MS must be positive")
        if observation_max_tries <= 0:
            raise ValueError("DUPLEXBENCH_OBSERVATION_MAX_TRIES must be positive")
        # BrowserGym imports this retry count as a module-level value. Each
        # benchmark episode runs in its own isolated process, so configuring it
        # here cannot leak across episodes. Together with the Playwright timeout
        # below, this bounds a failed DOM/AXTree extraction to roughly 16 s
        # instead of the previous 60 s (5 tries * 12 s).
        browsergym_env_module.EXTRACT_OBS_MAX_TRIES = observation_max_tries
        self.action_set = HighLevelActionSet(
            subsets=["coord"] if pure_visual() else (action_subsets or ["webarena"]),
            multiaction=False,
            strict=True,
            retry_with_force=False,
            demo_mode="off",
        )
        from .visual_config import baseline_visual, baseline_action_set
        if baseline_visual():
            self.action_set = baseline_action_set()
        self.env = (browser_env_class or BrowserEnv)(
            task_entrypoint=task_entrypoint,
            task_kwargs=task_kwargs,
            headless=headless,
            tags_to_mark="standard_html",
            action_mapping=self.action_set.to_python_code,
            pw_chromium_kwargs={"chromium_sandbox": False},
            pw_context_kwargs=recording.browsergym_context_kwargs(),
            pre_observation_delay=pre_observation_delay,
            timeout=browser_timeout_ms,
            use_raw_page_output=use_raw_page_output,
        )
        self._deterministic_init_installed = False

    @property
    def page(self) -> Any:
        return self.env.page

    @property
    def context(self) -> Any:
        return self.env.context

    def reset(self, *, seed: int) -> dict[str, Any]:
        observation, _ = self.env.reset(seed=seed)
        # BrowserGym reset extracts immediately after DOMContentLoaded, while
        # Magento dashboard widgets continue to populate asynchronously. Give
        # those widgets the same settling window used after every action, then
        # take the model-facing observation once the page is stable.
        self._install_deterministic_rendering()
        time.sleep(self.env.pre_observation_delay)
        self.env.context.cookies()
        self.env._wait_dom_loaded()
        self._reset_browsergym_marks()
        self._wait_for_network_idle()
        return self._model_observation()

    def _wait_for_network_idle(self) -> None:
        """Let post-navigation AJAX widgets finish before observing the page."""

        wait_for_load_state = getattr(self.page, "wait_for_load_state", None)
        if wait_for_load_state is None:
            return
        try:
            # BrowserGym's DOMContentLoaded wait does not include Magento UI's
            # later listing/render XHRs. Keep this bounded for apps with
            # polling or long-lived connections.
            wait_for_load_state("networkidle", timeout=5_000)
        except Exception:
            pass

    def _install_deterministic_rendering(self) -> None:
        """Suppress visual-only animation state in model-facing screenshots."""

        from duplexbench_l0_l5.integrations.webarena.visual_config import qwen_visual
        if qwen_visual():
            return  # Standard BrowserGym screenshot: preserve the visible caret.
        script = """
        () => {
            const install = () => {
                if (!document.documentElement || document.getElementById('duplex-stable-render')) return;
                const style = document.createElement('style');
                style.id = 'duplex-stable-render';
                style.textContent = `
                    *, *::before, *::after {
                        animation: none !important;
                        transition: none !important;
                        caret-color: transparent !important;
                    }
                `;
                document.documentElement.appendChild(style);
            };
            if (document.readyState === 'loading') {
                document.addEventListener('DOMContentLoaded', install, {once: true});
            } else {
                install();
            }
        }
        """
        if not self._deterministic_init_installed:
            self.context.add_init_script(script)
            self._deterministic_init_installed = True
        for frame in self.page.frames:
            if not frame.is_detached():
                try:
                    frame.evaluate(script)
                except Exception as exc:
                    # A navigation can replace a frame between the detached
                    # check and evaluate. The context init script installs the
                    # same CSS in the new document; do not abort a GUI episode.
                    message = str(exc)
                    if "Execution context was destroyed" not in message and "Frame was detached" not in message:
                        raise

    def _model_observation(self) -> dict[str, Any]:
        """Return BrowserGym state with a deterministic, caret-free viewport."""

        if self.env.use_raw_page_output:
            # The desktop owner captures the visible display. A redundant CDP
            # page screenshot can dismiss Chromium's native dropdown popup.
            return self.env._get_obs()

        from duplexbench_l0_l5.integrations.webarena.visual_config import qwen_visual
        if qwen_visual():
            return self.env._get_obs()

        # BrowserGym's BID counter otherwise survives navigation and includes
        # elements from transient intermediate DOMs. Rebuild marks from the
        # settled current document so identical pages expose identical BIDs.
        self._reset_browsergym_marks()
        observation = self.env._get_obs()
        screenshot = getattr(self.page, "screenshot", None)
        if screenshot is None:
            return observation
        screenshot_timeout_ms = int(os.getenv(
            "DUPLEXBENCH_SCREENSHOT_TIMEOUT_MS",
            str(DEFAULT_SCREENSHOT_TIMEOUT_MS),
        ))
        if screenshot_timeout_ms <= 0:
            raise ValueError("DUPLEXBENCH_SCREENSHOT_TIMEOUT_MS must be positive")
        try:
            png = screenshot(
                type="png",
                full_page=False,
                animations="disabled",
                caret="hide",
                timeout=screenshot_timeout_ms,
            )
        except Exception:
            # BrowserGym's own observation already contains a screenshot. A
            # late webfont or transient navigation must not turn the optional
            # deterministic recapture into a minute-long stall or episode
            # failure.
            return observation
        with Image.open(io.BytesIO(png)) as image:
            observation["screenshot"] = np.asarray(image.convert("RGB"))
        return observation

    def _reset_browsergym_marks(self) -> None:
        """Discard BIDs assigned by BrowserGym's premature reset snapshot."""

        script = """
        () => {
            let elements = Array.from(document.querySelectorAll('*'));
            for (let i = 0; i < elements.length; i++) {
                const element = elements[i];
                if (element.shadowRoot) {
                    elements.splice(i + 1, 0, ...element.shadowRoot.querySelectorAll('*'));
                }
                element.removeAttribute('bid');
                element.removeAttribute('browsergym_set_of_marks');
                element.removeAttribute('browsergym_visibility_ratio');
            }
            delete window.browsergym_elem_counter;
            delete window.browsergym_frame_id_generator;
        }
        """
        for frame in self.page.frames:
            if not frame.is_detached():
                frame.evaluate(script)

    def prepare_action(self, action: dict[str, Any]) -> OfficialStepResult:
        from .visual_config import baseline_visual
        if baseline_visual():
            name = action.get("action")
            executed = dict(action)
            if name == "stop":
                code = None
            else:
                if name not in self.action_set.action_set:
                    raise ValueError(f"Unsupported native coordinate action: {name!r}")
                # BrowserGym's code parser checks action syntax, but not JSON
                # argument types. Validate against the very schema sent to the
                # model; never coerce or repair malformed model coordinates.
                from jsonschema import Draft202012Validator
                schema = next(tool["parameters"] for tool in
                              self.action_set.to_tool_description(api="openai")
                              if tool["name"] == name)
                arguments_dict = {key: value for key, value in action.items() if key != "action"}
                errors = list(Draft202012Validator(schema).iter_errors(arguments_dict))
                unknown = set(arguments_dict) - set(schema["properties"])
                if errors or unknown:
                    detail = errors[0].message if errors else f"Unexpected parameters: {sorted(unknown)}"
                    raise ValueError(f"Invalid {name} arguments: {detail}")
                from .visual_config import baseline_pixel_arguments
                arguments_dict = baseline_pixel_arguments(arguments_dict, self.page.viewport_size)
                executed = {"action": name, **arguments_dict}
                arguments = ', '.join(f'{key}={value!r}' for key, value in arguments_dict.items())
                code = f'{name}({arguments})'
                self.action_set.to_python_code(code)  # Native BrowserGym validation.
            return OfficialStepResult(None, dict(action), executed, code,
                                      'Qwen norm1000 points to BrowserGym pixels' if executed != action else None,
                                      code is None)
        from duplexbench_l0_l5.integrations.webarena.visual_config import qwen_visual
        if qwen_visual() and action.get("action") == "computer_use":
            from duplexbench_l0_l5.integrations.qwen35.computer_use import BrowserGymComputerUse
            if not hasattr(self, "_qwen_computer_use"):
                self._qwen_computer_use = BrowserGymComputerUse(self.page.viewport_size)
            code = self._qwen_computer_use.call(action["parameters"])
            if not isinstance(code, str):
                raise ValueError("Terminal ComputerUse calls must be handled by the agent adapter")
            return OfficialStepResult(observation=None, requested_action=dict(action),
                executed_action=dict(action), browsergym_action_code=code,
                adapter_note="Qwen official ComputerUse through BrowserGym coord primitives", stopped=False)
        if qwen_visual() and action.get("action") != "stop":
            raise ValueError("Expected the official computer_use tool")
        if pure_visual() and action.get("action") != "stop":
            coordinate_action(action)  # Reject bid/selector tools before any DOM lookup.
        requested = dict(action)
        executed = dict(action)
        adapter_note = None
        if "bid" in executed:
            normalized_bid = canonical_browsergym_bid(executed["bid"])
            if normalized_bid != executed["bid"]:
                executed["bid"] = normalized_bid
                adapter_note = "Normalized AXTree display bid to BrowserGym bid."
        if str(action.get("action", "")).casefold() == "select_option":
            target = get_elem_by_bid(self.page, str(executed["bid"]))
            tag_name = target.evaluate("element => element.tagName")
            executed, select_note = normalize_select_action(executed, tag_name)
            adapter_note = "; ".join(
                note for note in (adapter_note, select_note) if note
            ) or None
        action_code = browsergym_action(executed, viewport=self.page.viewport_size) if pure_visual() else browsergym_action(executed)
        return OfficialStepResult(
            observation=None,
            requested_action=requested,
            executed_action=executed,
            browsergym_action_code=action_code,
            adapter_note=adapter_note,
            stopped=action_code is None,
        )

    def execute_prepared(
        self, prepared: OfficialStepResult, *, step_index: int
    ) -> OfficialStepResult:
        action_code = prepared.browsergym_action_code
        if action_code is None:
            return prepared

        hook_tokens: list[tuple[BrowserGymStepHook, Any]] = []
        observation: dict[str, Any] | None = None
        error: BaseException | None = None
        url_before = str(getattr(self.page, "url", ""))
        try:
            for hook in self.hooks:
                token = hook.before_step(
                    self, prepared.executed_action, action_code, step_index
                )
                hook_tokens.append((hook, token))
            from ...platforms.shared_harness import dispatch_registered
            observation, _, _, _, _ = dispatch_registered(prepared.requested_action,
                lambda: self.env.step(action_code))
        except BaseException as exc:
            error = exc
            raise
        finally:
            cleanup_errors: list[BaseException] = []
            for hook, token in reversed(hook_tokens):
                try:
                    hook.after_step(self, token, observation, error, step_index)
                except BaseException as cleanup_exc:
                    cleanup_errors.append(cleanup_exc)
            if error is None and cleanup_errors:
                raise cleanup_errors[0]
        action_error = str(getattr(self.env, "last_action_error", ""))
        if (
            prepared.executed_action.get("action") == "click"
            and action_error.startswith(
                "TimeoutError: Locator.click: Timeout 500ms exceeded."
            )
            and str(getattr(self.page, "url", "")) != url_before
        ):
            # BrowserGym uses a hard-coded 500 ms locator timeout. A navigation
            # can commit successfully just after that deadline, leaving a false
            # action error in the next model observation even though the URL
            # already changed. Preserve real timeouts whose URL did not change.
            self.env.last_action_error = ""
        # BrowserEnv.step extracts an observation while the step hooks are
        # still installed.  Re-extract once after hook cleanup so the model
        # receives one coherent AXTree+screenshot pair from the final page
        # state, rather than an old AXTree paired with a later screenshot.
        if observation is not None:
            self._wait_for_network_idle()
            self._install_deterministic_rendering()
            observation = self._model_observation()
        return OfficialStepResult(
            observation=observation,
            requested_action=prepared.requested_action,
            executed_action=prepared.executed_action,
            browsergym_action_code=action_code,
            adapter_note=prepared.adapter_note,
            stopped=False,
        )

    def step(self, action: dict[str, Any], *, step_index: int) -> OfficialStepResult:
        try:
            prepared = self.prepare_action(action)
        except ValueError as exc:
            if not pure_visual():
                raise
            # Invalid model arguments consume a turn but never execute a GUI action.
            observation = self._model_observation()
            observation["visual_action_error"] = str(exc)
            return OfficialStepResult(observation=observation, requested_action=dict(action),
                executed_action=dict(action), browsergym_action_code=None,
                adapter_note="Rejected invalid visual action; no GUI action executed.", stopped=False)
        return self.execute_prepared(prepared, step_index=step_index)

    def close(self) -> None:
        self.env.close()


def adapter_source_path() -> Path:
    return Path(__file__).resolve()
