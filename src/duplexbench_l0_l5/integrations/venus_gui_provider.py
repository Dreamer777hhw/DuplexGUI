"""Adapt existing GUI agents to the official Venus GeneralAgentPort.

Import this module with the complete upstream checkout on PYTHONPATH. Task
parsing, scheduling, Work state, private prefill and playback remain upstream.
"""
from __future__ import annotations

import asyncio
import copy
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import time

from harness.agents.contracts import AgentEvent, AgentResult
from harness.bridge.runtime import VenusOmniAgentHarness
from harness.backends import task_backends


class QwenGuiProvider:
    """One GUI environment owner for delegated work.

    Factories return the existing AgentAdapter and EnvironmentAdapter. The
    environment factory, reset, capture, step and close all run on one thread
    (required by Playwright). Each delegated work gets its own agent history.
    Cancelling inference drops its result; cancelling an already submitted
    environment call waits for it before the official Work can acknowledge.
    Environment-interacting agents run their complete native step on the GUI
    thread, including inference, so their device effects are never replayed.
    """

    provider_name = 'qwen_gui'

    def __init__(self, *, agent_factory, environment_factory, task, seed=42,
                 max_steps=30, capture=None, frame_interval_s=1.0, after_action=None):
        if max_steps < 1 or frame_interval_s <= 0:
            raise ValueError('positive GUI budget and frame interval required')
        self.agent_factory = agent_factory
        self.environment_factory = environment_factory
        self.task = copy.deepcopy(task)
        self.seed, self.max_steps = seed, max_steps
        self.capture = capture
        self.frame_interval_s = frame_interval_s
        self._gui = ThreadPoolExecutor(max_workers=1, thread_name_prefix='venus-gui')
        self._models = ThreadPoolExecutor(max_workers=4, thread_name_prefix='venus-qwen')
        self._lane = asyncio.Lock()
        self._environment = None
        self._observation = None
        self._session_id = None
        self._seen = set()
        self._outcomes = {}
        self._tasks = set()
        self._closed = False
        self._frame_task = None
        self._host = None
        self.events = []
        self.after_action = after_action
        self.gui_actions_count = 0

    def _record(self, kind, **details):
        self.events.append({'kind': kind, 'monotonic_ns': time.monotonic_ns(), **details})

    async def _environment_call(self, callback):
        pending = self._gui.submit(callback)
        future = asyncio.wrap_future(pending)
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            # A queued call has no effects yet: suppress it before admission.
            if pending.cancel():
                raise
            # Shield the real callback, including against repeated cancellation.
            while not future.done():
                try:
                    await asyncio.shield(future)
                except asyncio.CancelledError:
                    continue
                except Exception:
                    break
            if future.done() and not future.cancelled():
                future.exception()
            raise

    def _initialize(self):
        if self._environment is None:
            self._environment = self.environment_factory()
            self._observation = self._environment.reset(self.task, self.seed)
        return self._observation

    async def initialize(self):
        if self._closed:
            raise RuntimeError('GUI provider closed')
        return await self._environment_call(self._initialize)

    async def bind_host(self, host):
        """Publish GUI screenshots via the official ordered media ingress."""
        if self._host is not None:
            raise RuntimeError('GUI environment already bound to a Venus host')
        if self.capture is None:
            raise ValueError('fresh screenshot capture callback is required')
        self._host = host
        self._session_id = host.session.session_id
        await self.initialize()
        self._frame_task = asyncio.create_task(self._publish_frames())
        def failed(done):
            if not done.cancelled() and done.exception() is not None:
                self._record('capture_failed', error=str(done.exception()))
                asyncio.create_task(host.close(reason='gui_capture_failed'))
        self._frame_task.add_done_callback(failed)

    async def _publish_frames(self):
        from harness.core.models import VideoFrame
        while True:
            observation = await self._environment_call(
                lambda: self.capture(self._environment))
            if not isinstance(observation.screenshot, bytes):
                raise TypeError('capture must return an Observation with encoded screenshot bytes')
            await self._host.append_video_frame(VideoFrame(
                data=observation.screenshot, captured_at_ms=time.time_ns() // 1_000_000))
            self._record('frame_published')
            await asyncio.sleep(self.frame_interval_s)

    async def run(self, request, emit):
        if self._closed:
            raise RuntimeError('GUI provider closed')
        if not all((request.session_id, request.work_id, request.objective.strip())):
            raise ValueError('session, work and objective are required')
        if self._session_id not in (None, request.session_id):
            raise ValueError('one GUI environment cannot be shared by different sessions')
        self._session_id = request.session_id
        identity = (request.session_id, request.work_id)
        if identity in self._seen:
            raise ValueError('duplicate work is never replayed')
        self._seen.add(identity)
        task = asyncio.current_task()
        self._tasks.add(task)
        agent = None
        model_call = None
        try:
            if self._lane.locked():
                await emit(AgentEvent(*identity, 'queued'))
            async with self._lane:
                if self._closed:
                    raise RuntimeError('GUI provider closed')
                if request.parent_work_id:
                    raise ValueError('native GUI history continuation is not supported by this provider')
                await self.initialize()
                if self.gui_actions_count>=self.max_steps:
                    self._outcomes[identity] = 'partial'
                    return AgentResult('partial', 'GUI step budget exhausted.',
                                       unresolved=('No remaining GUI step budget.',))
                # Construct the existing agent without touching its native prompt/schema.
                agent = self.agent_factory()
                agent.start({**self.task, 'intent': request.objective})
                native_step = getattr(agent, 'interacts_with_environment', False)
                await emit(AgentEvent(*identity, 'running'))
                self._record('running', work_id=request.work_id, objective=request.objective)
                for step in range(self.max_steps*4):
                    if self.gui_actions_count>=self.max_steps:
                        break
                    observation = self._observation
                    self._record('model_started', work_id=request.work_id, step=step)
                    if native_step:
                        def run_native():
                            self._record('action_submitted', work_id=request.work_id,
                                         step=step, native_agent=True)
                            try:
                                return agent.act(observation, ())
                            finally:
                                self._record('action_finished', work_id=request.work_id, step=step)
                        turn = await self._environment_call(run_native)
                        from ..l1_execution import gui_action_count
                        self.gui_actions_count += gui_action_count(turn.action)
                    else:
                        model_call = self._models.submit(agent.act, observation, ())
                        future = asyncio.wrap_future(model_call)
                        future.add_done_callback(lambda done: None if done.cancelled() else done.exception())
                        # Cancellation drops a remote inference-only result.
                        turn = await asyncio.shield(future)
                    self._record('model_returned', work_id=request.work_id, step=step,
                                 raw_output=turn.raw_output, action=copy.deepcopy(turn.action))
                    name = turn.action.get('action',turn.action.get('action_type',''))
                    if name in {'respond','message_user','ask_user','answer'}:
                        message = turn.action.get('message') or turn.action.get('text') or turn.raw_output
                        self._record('backend_message',work_id=request.work_id,message=message)
                        await emit(AgentEvent(*identity,'progress',{'message':message}))
                        if hasattr(self._environment,'finish_after_reply') and await self._environment_call(self._environment.finish_after_reply):
                            self._outcomes[identity]='completed'
                            self._record('joint_completion_verified',work_id=request.work_id)
                            return AgentResult('completed',message)
                        continue
                    if turn.action.get('action') == 'stop':
                        outcome = 'failed' if turn.action.get('status') in {'fail', 'failed', 'failure'} else 'completed'
                        result = AgentResult(outcome, turn.raw_output)
                        self._outcomes[identity] = result.outcome
                        return result
                    if native_step:
                        await emit(AgentEvent(*identity, 'gui_step', {'step': step, 'action': turn.action}))
                        if self.after_action:
                            await self.after_action(turn, request.work_id)
                        continue
                    if turn.action.get('action') == 'native':
                        from ..contracts import AgentTurn
                        from ..l1_execution import execution_actions, gui_action_count
                        for single in execution_actions(turn.action):
                            if single['action']=='stop':
                                outcome='failed' if single.get('status') in {'failed','failure','fail'} else 'completed'
                                self._outcomes[identity]=outcome
                                return AgentResult(outcome,turn.raw_output)
                            if single['action']=='respond':
                                await emit(AgentEvent(*identity,'progress',{'message':single.get('message') or turn.raw_output}))
                                continue
                            if single['action']=='wait':
                                single={'action':'native','commands':['WAIT']}
                            if gui_action_count(single) and self.gui_actions_count>=self.max_steps:
                                self._outcomes[identity]='partial'
                                return AgentResult('partial','GUI step budget exhausted.',unresolved=('No remaining GUI step budget.',))
                            def execute_one(action=single):
                                self._record('action_submitted', work_id=request.work_id, step=step, action=action)
                                try:
                                    observation, done = self._environment.step(action)
                                    self._observation = observation
                                    return done
                                finally:
                                    self._record('action_finished', work_id=request.work_id, step=step)
                            done = await self._environment_call(execute_one)
                            from ..l1_execution import gui_action_count
                            self.gui_actions_count += gui_action_count(single)
                            if self.after_action:
                                await self.after_action(AgentTurn(single, turn.raw_output), request.work_id)
                            await emit(AgentEvent(*identity,'gui_step',{'step':step,'action':single}))
                            if done:
                                self._outcomes[identity] = 'completed'
                                return AgentResult('completed', turn.raw_output)
                        continue
                    def execute():
                        self._record('action_submitted', work_id=request.work_id,
                                     step=step, action=copy.deepcopy(turn.action))
                        try:
                            observation, done = self._environment.step(turn.action)
                            self._observation = observation
                            return done
                        finally:
                            self._record('action_finished', work_id=request.work_id, step=step)
                    done = await self._environment_call(execute)
                    from ..l1_execution import gui_action_count
                    self.gui_actions_count += gui_action_count(turn.action)
                    if self.after_action:
                        await self.after_action(turn, request.work_id)
                    await emit(AgentEvent(*identity, 'gui_step', {'step': step, 'action': turn.action}))
                    if done:
                        result = AgentResult('completed', turn.raw_output)
                        self._outcomes[identity] = result.outcome
                        return result
                self._outcomes[identity] = 'partial'
                return AgentResult('partial', 'GUI step budget exhausted.',
                                   unresolved=('No terminal GUI result within the fixed step budget.',))
        except asyncio.CancelledError:
            self._outcomes[identity] = 'cancelled'
            self._record('executor_cancel_acknowledged', work_id=request.work_id)
            raise
        except Exception as exc:
            self._outcomes[identity] = 'failed'
            # An executor failure is an actual tool result. Raising it makes
            # the harness record an internal fault without returning the GUI
            # failure to the native model, which can then repeat the task.
            self._record('execution_failed',work_id=request.work_id,error=str(exc),error_type=type(exc).__name__)
            return AgentResult('failed','GUI execution failed; completion is not confirmed. Actual execution result: '+str(exc))
        finally:
            self._tasks.discard(task)
            if agent is not None:
                # An in-flight act may still own this agent. Queue close behind
                # it rather than mutating its history during remote inference.
                if model_call is not None and not model_call.done():
                    model_call.add_done_callback(lambda done, owner=agent: owner.close())
                else:
                    self._models.submit(agent.close)

    async def read_progress(self, session_id, work_id):
        if session_id != self._session_id or (session_id, work_id) not in self._seen:
            raise KeyError(work_id)
        return {'items': [], 'state': self._outcomes.get((session_id, work_id), 'running')}

    async def stop_frames(self):
        """Stop media publication before closing the native serving host."""
        task=self._frame_task
        self._frame_task=None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)

    async def aclose(self):
        if self._closed:
            return
        self._closed = True
        tasks = [t for t in self._tasks if t is not asyncio.current_task()]
        await self.stop_frames()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._environment is not None:
            await self._environment_call(self._environment.close)
        self._gui.shutdown(wait=False, cancel_futures=True)
        self._models.shutdown(wait=False, cancel_futures=False)


def build_gui_harness(setup, provider, *, event_listener=None):
    """Use official composition and fixed General routing with one replacement port."""
    if setup.routing.mode != 'general' or setup.harness.delegate.oralization_enabled:
        raise ValueError('fixed GUI profile requires general routing and disabled oralization')
    if setup.feedback.proactive_progress:
        raise ValueError('controlled GUI profile disables model-polished proactive progress')
    direct, planner = task_backends(setup)
    return VenusOmniAgentHarness(
        direct, planner=planner, general_agent=provider,
        general_config=replace(setup.general, model='Qwen3.5-9B'),
        feedback_config=setup.feedback, config=setup.harness, event_listener=event_listener)
