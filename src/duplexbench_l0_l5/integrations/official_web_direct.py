"""Native desktop agent + existing WebArena task/state/evaluator hooks."""
import json
import os
import time

from .factories import BrowserGymEnvironmentAdapter
from .official_desktop_policy import OfficialDesktopPolicy, ROOT
from .webarena.official_browsergym_runtime import OfficialStepResult
from .webarena.browsergym_adapter import screenshot_jpeg
from ..contracts import Observation, AgentTurn
from ..l1_execution import execution_actions
from .native_output_error import NativeOutputProtocolError


class DesktopRuntimeFacade:
    def __init__(self, *, hooks=(), headless=False, **kwargs):
        from .webarena.cualite_desktop import CuaLiteDesktopRuntime
        # Use Playwright Chromium unless DUPLEXBENCH_DESKTOP_CHROMIUM is configured.
        self.desktop = CuaLiteDesktopRuntime(**kwargs)
        self.hooks = list(hooks)

    @property
    def page(self):
        return self.desktop.runtime.page

    @property
    def observed_page(self):
        """Page that owns the last coherent model-facing desktop frame."""
        return self.desktop.observed_page

    @property
    def context(self):
        return self.page.context

    @property
    def env(self):
        return self.desktop.runtime.env

    def reset(self, seed):
        self.raw, _ = self.desktop.reset(seed=seed)
        return self.raw

    def _model_observation(self):
        self.raw = self.desktop._desktop_observation(self.raw)
        return self.raw

    def step(self, action, *, step_index):
        name = action.get('action')
        if name in {'stop', 'terminate', 'status'}:
            return OfficialStepResult(None, action, action, None, None, True)
        if name == 'native':
            commands = action.get('commands', [])
            if len(commands) != 1:
                raise ValueError('Execute one native command per event boundary')
            command = commands[0]
            if command in {'DONE', 'FAIL'}:
                return OfficialStepResult(None, action, action, None, None, True)
            code = 'noop(1)' if command == 'WAIT' else f'desktop_input({command!r})'
        elif name in {'wait', 'noop'}:
            code = 'noop(1)'
        elif name == 'tab_focus':
            index = action.get('index')
            if type(index) is not int or index not in {0, 1}:
                raise ValueError('Joint runtime requires fixed tabs 0 and 1')
            code = f'tab_focus({index})'
        elif name in {'respond', 'answer', 'message_user', 'ask_user'}:
            code = f"send_msg_to_user({action.get('message', action.get('text', ''))!r})"
        else:
            raise ValueError(f'Unsupported native desktop action: {name}')
        tokens = [(hook, hook.before_step(self, action, code, step_index)) for hook in self.hooks]
        error = None
        try:
            for attempt in range(3):
                try:
                    self.raw, _, terminated, truncated, _ = self.desktop.step(code)
                    if self.raw.get('last_action_error'):
                        raise RuntimeError(self.raw['last_action_error'])
                    break
                except Exception as exc:
                    # Focusing a fixed tab is idempotent. Never replay model
                    # clicks, typing, or other GUI actions after navigation.
                    if name!='tab_focus' or 'Execution context was destroyed' not in str(exc) or attempt==2:
                        raise
                    time.sleep(0.25*(attempt+1))
            return OfficialStepResult(None if terminated or truncated else self.raw,
                                      action, action, code, None, terminated or truncated)
        except BaseException as exc:
            error = exc
            raise
        finally:
            for hook, token in reversed(tokens):
                hook.after_step(self, token, self.raw, error, step_index)

    def close(self):
        self.desktop.close()


class OfficialWebEnvironment(BrowserGymEnvironmentAdapter):
    adapter_id = 'official_desktop_webarena_hooks_v1'
    def __init__(self, episode, output):
        super().__init__(episode, output, runtime_factory=DesktopRuntimeFacade)

    def _observation(self, raw):
        # Native desktop policies consume the full display, not DOM/AXTree text.
        return Observation('', str(raw.get('url', '')), screenshot_jpeg(raw),
                           {'raw':raw, 'completed_actions':self.step_index})


class OfficialWebAgent:
    adapter_id = 'official_desktop_policy_v1'
    def __init__(self, model, output, *, joint_task=False, max_steps=None):
        from .webarena.cualite_desktop import SCREEN_WIDTH, SCREEN_HEIGHT
        self.policy = OfficialDesktopPolicy(model, output, screen_width=SCREEN_WIDTH, screen_height=SCREEN_HEIGHT,
                                           base_url=os.environ.get('DUPLEXBENCH_DIRECT_BASE_URL'),joint_task=joint_task,max_steps=max_steps)

    def start(self, task):
        self.goal = task['intent']

    def act(self, observation, events):
        return self.policy.act(self.goal, observation.screenshot, events,
                               completed_actions=observation.metadata['completed_actions'])

    def close(self):
        self.policy.close()


class BoundaryWebAgent(OfficialWebAgent):
    """Expose native batches one action at a time to the common L3/L5 scheduler."""
    def __init__(self, model, output, *, joint_task=False, max_steps=None):
        super().__init__(model, output,joint_task=joint_task,max_steps=max_steps)
        self.pending = []
        self.model_turns = 0

    def act(self, observation, events):
        if events:
            self.pending.clear()
        if not self.pending:
            self.model_turns = getattr(self,'model_turns',0)+1
            turn = super().act(observation, events)
            self.pending = [AgentTurn(action, turn.raw_output, turn.response,
                                      {**turn.metadata, 'native_batch_action':index})
                            for index, action in enumerate(execution_actions(turn.action))]
            if not self.pending:
                raise NativeOutputProtocolError('Empty native action sequence')
        return self.pending.pop(0)


def agent_factory(*, output_dir, **kwargs):
    return BoundaryWebAgent(os.environ['DUPLEXBENCH_DIRECT_MODEL'], output_dir)


def environment_factory(*, episode, output_dir, **kwargs):
    return OfficialWebEnvironment(episode, output_dir)
