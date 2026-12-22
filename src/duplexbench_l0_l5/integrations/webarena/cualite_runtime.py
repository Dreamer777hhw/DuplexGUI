"""Connect CUA-Lite's native BrowserGym calls to the existing Verified runtime.

No model protocol or coordinate conversion lives here. CUA-Lite produces the
BrowserGym call; the original runtime owns reset, execution, hooks and capture.
"""
import gymnasium as gym
from browsergym.core.env import BrowserEnv

from .official_browsergym_runtime import OfficialBrowserGymRuntimeAdapter, OfficialStepResult
from .p1_runtime import CacheParityHook


class CuaLiteVerifiedRuntime(gym.Wrapper):
    metadata = BrowserEnv.metadata

    def __init__(self, *, task_entrypoint, task_kwargs, recording, headless=True,
                 slow_mo=None, timeout=None, tags_to_mark=None, action_mapping=None,
                 use_raw_page_output=False, browser_env_class=None):
        self.runtime = OfficialBrowserGymRuntimeAdapter(
            task_entrypoint=task_entrypoint, task_kwargs=task_kwargs,
            recording=recording, headless=headless,
            use_raw_page_output=use_raw_page_output,
            browser_env_class=browser_env_class,
            action_subsets=['coord', 'nav', 'tab', 'chat', 'infeas'],
            hooks=[CacheParityHook()])
        super().__init__(self.runtime.env)
        self.step_index = 0

    def reset(self, *, seed=None, options=None):
        self.step_index = 0
        return self.runtime.reset(seed=seed), {}

    def step(self, action):
        # The code is already lowered by CUA-Lite, then validated/executed by
        # BrowserGym's own action_mapping inside the original runtime.
        result = self.runtime.execute_prepared(OfficialStepResult(
            observation=None, requested_action={'action':'browsergym_native'},
            executed_action={'action':'browsergym_native'}, browsergym_action_code=action,
            adapter_note=None, stopped=False), step_index=self.step_index)
        self.step_index += 1
        # ExternalWebArenaTask has no online reward/termination: Verified's
        # official evaluation runs separately after the HAR is closed.
        return result.observation, 0.0, False, False, {}

    def close(self):
        self.runtime.close()
