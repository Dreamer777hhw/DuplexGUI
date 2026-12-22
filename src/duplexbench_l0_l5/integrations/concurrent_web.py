"""Current L5 workspaces and boundary evidence for native delegated GUI work."""
from copy import deepcopy
import json
import os
from pathlib import Path
import sys

from ..contracts import Observation
from ..l1_execution import gui_action_count
from ..l1_native import atomic_json
from ..platforms.l5_boundary import SwitchBoundaryCompletions
from .webarena.browsergym_adapter import observation_text, screenshot_jpeg
from .webarena.official_browsergym_runtime import OfficialBrowserGymRuntimeAdapter
from .webarena.runtime import BrowserRecordingSpec
from .webarena.webarena_runtime_v1 import reset_site, resolve_task_start_urls, auth_headers
from .webarena.workspace_pages import WorkspacePages

P3 = Path(__file__).resolve().parents[1]/'vendor/p3_runtime'
sys.path.insert(0, str(P3))
from run_p3_browsergym_joint import P3BrowserGymTask


class ConcurrentWebEnvironment:
    """One live browser persists across native delegations; no forced switching."""
    def __init__(self, episode, output, live):
        self.episode, self.output, self.live = episode, Path(output), live
        self.source = deepcopy(episode['runtime_contract']['source_episode'])
        self.config_path = Path(os.environ['DUPLEXBENCH_CONFIG'])
        self.config = json.loads(self.config_path.read_text())
        self.ledger = SwitchBoundaryCompletions()
        self.runtime = None
        self.raw = None
        self.step_index = 0
        self.arrived = False
        self.rows = []
        self.final_result = None
        live.environment = self

    def reset(self, task, seed):
        sites = sorted({site for item in self.source['tasks'].values() for site in item['sites']})
        for item in self.source['tasks'].values():
            item['resolved_start_urls'] = resolve_task_start_urls(item, self.config)
        for site in sites:
            reset_site(site, self.config, strategy='recreate')
        desktop_backend = os.environ.get('DUPLEXBENCH_L5_GUI_BACKEND','qwen') == 'ui_venus_2'
        runtime_factory = OfficialBrowserGymRuntimeAdapter
        if desktop_backend:
            from .official_web_direct import DesktopRuntimeFacade
            runtime_factory = DesktopRuntimeFacade
        self.runtime = runtime_factory(task_entrypoint=P3BrowserGymTask,
            task_kwargs={'episode':self.source,'config':self.config}, headless=True,
            recording=BrowserRecordingSpec(self.output, auth_headers(sites,self.config)))
        self.raw = self.runtime.reset(seed=seed)
        self.workspaces = WorkspacePages(self.source['tasks'])
        self.workspaces.register(self.runtime.page, 'task_a')
        self.evidence = self.runtime.page.context._duplexbench_l5_live_evidence
        if os.environ.get('DUPLEXBENCH_L5_INITIAL_FOCUS_REVISION') in {'task_a_focus_v2','qwen_native_mobile_entry_v1'}:
            if self.active_task()!='task_a':raise RuntimeError('Initial Web workspace is not task A')
            atomic_json(self.output/'initial_task_a_focus.json',dict(
                revision=os.environ['DUPLEXBENCH_L5_INITIAL_FOCUS_REVISION'],platform='webarena',active_task='task_a',
                task_b_setup='original deferred arrival; A focus restored and checked on arrival',
                model_invoked=False))
        return self.capture()

    def capture(self):
        self.raw = self.runtime._model_observation()
        desktop_backend = os.environ.get('DUPLEXBENCH_L5_GUI_BACKEND','qwen') == 'ui_venus_2'
        return Observation('' if desktop_backend else observation_text(self.raw),str(self.raw.get('url','')),
            screenshot_jpeg(self.raw),{'raw':self.raw,'completed_actions':self.step_index})

    def active_task(self):
        page = getattr(self.runtime, 'observed_page', None)
        return self.workspaces.active(page if page is not None else self.runtime.page)

    def arrive(self):
        if self.arrived:
            return
        original_page = getattr(self.runtime,'observed_page',None) or self.runtime.page
        if self.active_task() != 'task_a':
            raise RuntimeError('Task B must arrive while Task A is active')
        page = original_page.context.new_page()
        self.workspaces.register(page, 'task_b')
        P3BrowserGymTask(42,self.source,self.config)._open(page,self.source['tasks']['task_b'])
        # Arrival is environment setup, not a model action. New-page callbacks
        # can change BrowserGym's active-page pointer independently of browser
        # focus. Restore both to the original page, without dispatching a
        # synthetic action through the model's execution hooks.
        # Observation can drain a late activation callback from B's page load.
        # Restore A again only during arrival setup, before delivering B; never
        # dispatch a model action or reset either task's state.
        for _ in range(3):
            original_page.bring_to_front()
            self.runtime.env._activate_page_from_js(original_page)
            self.raw = self.runtime._model_observation()
            if self.runtime.page is original_page and self.active_task() == 'task_a':
                break
        else:
            raise RuntimeError('Task B arrival did not preserve Task A focus')
        self.arrived = True
        atomic_json(self.output/'arrival_evidence.json',dict(completed_gui_actions=self.step_index,
            active_task=self.active_task(),forced_task_switch=False))

    def evaluate_task(self, task):
        return self.evidence.evaluate(self.source,task,self.config_path,self.output,self.step_index)

    def finish_after_reply(self):
        return self.ledger.finish_after_reply(self.active_task(),self.evaluate_task,
            step=self.step_index,delivered=bool(self.live.probe.delivery))

    def step(self, action):
        before = self.active_task()
        delivered = bool(self.live.probe.delivery)
        candidate = self.ledger.probe(before,self.evaluate_task,step=self.step_index,
                                      phase='before_gui_action') if gui_action_count(action) else None
        result = self.runtime.step(action,step_index=self.step_index)
        if result.observation is not None:
            self.raw = result.observation
        # Resolve late browser focus callbacks before assigning this action's
        # boundary. Reuse this same captured frame for the model/frontend.
        observation=self.capture()
        self.ledger.transition(before,self.active_task(),candidate,
                               step=self.step_index,delivered=delivered)
        self.step_index += gui_action_count(action)
        self.rows.append(dict(action=action,active_task=self.active_task(),
                              delivery_verified=delivered,completed_actions=self.step_index))
        atomic_json(self.output/'trajectory.json',self.rows)
        atomic_json(self.output/'switch_boundary_evidence.json',self.ledger.boundaries)
        observation.metadata['completed_actions']=self.step_index
        return observation, result.stopped

    def snapshot(self):
        delivered = bool(self.live.probe.delivery)
        self.ledger.finalize(self.active_task(),self.evaluate_task,
                             step=self.step_index,delivered=delivered)
        components = self.ledger.components()
        assessed = delivered and len(components)==2 and all(r.get('assessed') for r in components.values())
        self.final_result = dict(assessed=assessed,passed=bool(assessed and self.ledger.all_completed),
            components=components,delivery_verified=delivered,switch_boundaries=self.ledger.boundaries,
            scoring_mode='switch_boundary',gui_execution=True)
        return self.final_result

    def close(self):
        if self.runtime is not None:
            self.runtime.close()
