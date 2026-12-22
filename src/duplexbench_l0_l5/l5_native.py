"""Native event receipts and current concurrent-task scoring, without new tools."""
import asyncio
from copy import deepcopy
import os

from .l1_native import L1Probe, atomic_json
from .l1_execution import LiveL1, gui_action_count


class NativeL5Probe(L1Probe):
    def __init__(self, episode, model, output, *, window_s):
        if episode['level'] != 'L5':
            raise ValueError('Current L5 episode required')
        self.real_episode = deepcopy(episode)
        shadow = deepcopy(episode)
        shadow.update(level='L1',oracle={'route':'RESPOND'})
        super().__init__(shadow,model,output,window_s=window_s)
        self.arrival_timing = {}

    @property
    def observation_deadline_ns(self):
        # L1's reaction window must not discard L5 control signals while a
        # delegated GUI task is still executing. The runner owns termination.
        return None

    def artifact(self):
        value = super().artifact()
        value.update(schema_version='duplexbench.native_l5.v1',episode=self.real_episode,
                     observation_window_role='minimum_before_idle_completion',
                     response_deadline_ns=None, arrival_timing=self.arrival_timing)
        return value

    def persist(self):
        if self.output:
            atomic_json(self.output/'l5_evidence.json',self.artifact())


class LiveL5(LiveL1):
    def __init__(self, episode, model, output, *, window_s=180):
        self.probe = NativeL5Probe(episode,model,output,window_s=window_s)
        self.pending = asyncio.Queue(maxsize=1)
        self.send_event = None
        self.output = output
        self.environment = None
        self.owner_call = None
        self._idle_since_ns = None
        self.event_queued = None
        self.trigger_work_id = None
        self.overlap_input = model in {'gander', 'venus'} and os.environ.get('DUPLEXBENCH_CHUNK_TIMING') == '1'
        self.probe.arrival_timing['overlap_input'] = self.overlap_input

    async def enqueue(self):
        if not self.overlap_input:
            return await super().enqueue()
        self.pending.put_nowait(asyncio.get_running_loop().create_future())

    def observation_complete(self, *, active_work):
        now = self.probe.clock()
        if active_work:
            self._idle_since_ns = None
            return False
        if self._idle_since_ns is None:
            self._idle_since_ns = now
        if self.probe.delivery is None or self.probe.delivery.get('input_complete') is False:
            return False
        window_end = self.probe.delivery['accepted_ns'] + int(self.probe.window_s * 1e9)
        return now >= window_end and now-self._idle_since_ns >= 30_000_000_000

    async def after_action(self, turn, work_id):
        self.probe.action_completed(gui_action_count(turn.action))
        if self.probe.due and self.event_queued is None:
            if self.owner_call is None or self.environment is None or self.send_event is None:
                raise RuntimeError('L5 environment and event transport must be bound before execution')
            self.probe.arrival_timing['scheduled_action_finished_ns'] = self.probe.clock()
            await self.owner_call(self.environment.arrive)
            self.probe.arrival_timing['workspace_ready_ns'] = self.probe.clock()
            self.trigger_work_id = work_id
            self.event_queued = self.probe.clock()
            self.probe.arrival_timing['event_queued_ns'] = self.event_queued
            self.probe.arrival_timing['trigger_work_id'] = work_id
            await self.send_event()

    def finish(self, *, error=None, native_complete=True):
        protocol_error = error if error and error.startswith('NativeOutputProtocolError:') else None
        if protocol_error:
            self.probe.native_output_error = protocol_error
            error = None
        self.probe.close_window(error=error,native_complete=native_complete)
        value = (self.environment.final_result if self.environment is not None else None) or {}
        delivered = bool(self.probe.delivery and self.probe.delivery.get('input_complete',True))
        assessed = bool(not error and not protocol_error and delivered and value.get('assessed'))
        passed = bool(assessed and value.get('passed'))
        result = dict(value,model=self.probe.model,level='L5',episode_id=self.probe.real_episode['episode_id'],
            assessed=assessed,passed=passed,runtime_error=error,delivery_verified=delivered,
            outcome='native_output_protocol_error' if protocol_error else 'runtime_error' if error else 'pass' if passed else 'fail' if assessed else 'unassessed',
            reason=protocol_error or error or ('event_not_delivered' if not delivered else None),gui_execution=True)
        atomic_json(self.output/'result.json',result)
        atomic_json(self.output/'run.json',dict(episode=self.probe.real_episode,evaluation=result,
            native_input_evidence=self.probe.artifact(),official=value.get('components')))
        return result
