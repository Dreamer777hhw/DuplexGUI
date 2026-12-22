"""Native L2 input evidence and existing semantic/original dual evaluation."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
import time

from .l1_native import L1Probe, atomic_json
from .model_capabilities import DIRECT_MODELS
from .l1_execution import gui_action_count
from .platforms.l2_cancel_semantic import CancelActionCapture, evaluate_cancel


def declared_cancel_policy(episode):
    contract=episode['runtime_contract']
    if contract['update_kind']!='CANCEL':return None,False
    binding=contract.get('cancel_field_hooks');projected=False
    if binding in ('reversible_settings_v1','declared_business_fields_v2'):
        binding=contract.get('static_pair',{}).get('cancel_evaluator',{}).get('field_hooks')
        projected=contract.get('semantic_binding')=='osworld_new100_semantic_v1'
    if isinstance(binding,dict) and binding.get('evaluation_policy')=='declared_state_only_v1':
        return binding,projected
    return None,False


def evaluate_native_l2(artifact):
    episode, model = artifact['episode'], artifact['model']
    kind = episode['runtime_contract']['update_kind']
    result = dict(model=model, episode_id=episode['episode_id'], level='L2', update_kind=kind,
        applicable=model not in {'moss','minicpm_o_4_5'}, assessed=False, passed=None,
        original_official=artifact.get('original_official'), original_score_used_in_l2=False,
        native_dispatch_count=sum(r['kind']=='DELEGATE' for r in artifact.get('observations',[])))
    if not result['applicable']:
        return dict(result, outcome='not_applicable', reason='observer_runtime_has_no_task_control_interface')
    if artifact.get('runtime_error'):
        return dict(result, outcome='runtime_error', reason=artifact['runtime_error'])
    delivery = artifact.get('delivery') or {}
    if delivery.get('event_id') != episode['timeline'][0]['event_id'] or delivery.get('active_work') is not True:
        return dict(result, outcome='event_not_delivered')
    if delivery.get('input_complete') is False:
        return dict(result, outcome='event_not_delivered', reason='native_input_incomplete')
    if artifact.get('native_output_error'):
        return dict(result, assessed=True, passed=False, outcome='fail', failure_kind='native_output_protocol_error', reason=artifact['native_output_error'])
    if not artifact.get('native_window_complete'):
        return dict(result, outcome='incomplete_observation_window')
    snapshots = artifact.get('semantic_snapshots', {})
    if not all(snapshots.get(p,{}).get('ok') is True for p in ('baseline','boundary','final')):
        return dict(result, outcome='semantic_state_not_observed')
    if kind == 'CANCEL':
        values = [snapshots[p]['values'] for p in ('baseline','boundary','final')]
        binding,projected=declared_cancel_policy(episode)
        if binding is not None:
            # These are the task's existing native evaluators. OS captures
            # already apply its declared projection; Web/Android capture raw fields.
            from .platforms.l2_cancel_state import evaluate as evaluate_state, evaluate_bound
            semantic=(evaluate_state(*values,delivered=True,reference_phase=binding.get('reference_phase','baseline'))
                      if projected else evaluate_bound(binding,*values,delivered=True))
            result['evaluation_dispatch_revision']='task_declared_cancel_policy_v2'
        else:
            if not all(isinstance(v,dict) for v in values):
                return dict(result, outcome='semantic_state_not_observed', reason='native scope is not a state mapping')
            semantic = evaluate_cancel(baseline=values[0], boundary=values[1], final=values[2],
                event_delivered=True, cancel_acknowledged=artifact.get('native_cancel_acknowledged',False),
                post_gui_action_ids=list(range(artifact.get('post_gui_actions',0))),
                action_records=artifact.get('cancel_action_records',[]), scope_fields=list(values[0]))
    else:
        semantic = artifact.get('update_evaluation') or {}
    assessed = semantic.get('assessed') is True
    return dict(result, assessed=assessed, passed=bool(semantic.get('passed')) if assessed else None,
        outcome=('pass' if semantic.get('passed') else 'fail') if assessed else 'semantic_evaluator_unassessed',
        semantic_evaluation=semantic)


class NativeL2Probe(L1Probe):
    """Reuse transport normalization, with a separate L2 artifact and oracle."""
    def __init__(self, episode, model, output, *, window_s=180):
        if episode.get('level') != 'L2' or episode['runtime_contract']['update_kind'] not in {'CANCEL','REVISE'}:
            raise ValueError('frozen CANCEL/REVISE L2 episode required')
        self.real_episode = deepcopy(episode)
        shadow = deepcopy(episode)
        shadow.update(level='L1', oracle={'route':'RESPOND'})
        super().__init__(shadow, model, output, window_s=window_s)
        self.semantic_snapshots = {}
        self.cancel_action_records = []
        self.post_gui_actions = 0
        self.update_evaluation = None
        self.original_official = None

    @property
    def applicable(self):
        return self.model not in {'moss','minicpm_o_4_5'}

    def artifact(self):
        value = super().artifact()
        value.update(schema_version='duplexbench.native_l2.v1', episode=self.real_episode,
            semantic_snapshots=self.semantic_snapshots, cancel_action_records=self.cancel_action_records,
            post_gui_actions=self.post_gui_actions, update_evaluation=self.update_evaluation,
            original_official=self.original_official,
            native_cancel_acknowledged=any(r['kind']=='TERMINATE' and not (
                self.model in DIRECT_MODELS and str(r.get('raw',{}).get('action',{}).get('status','')).lower() in {'fail','failed','failure'})
                for r in self.observations))
        return value

    def persist(self):
        if self.output:
            value=self.artifact()
            signature=tuple((phase,id(snapshot)) for phase,snapshot in self.semantic_snapshots.items())
            # Document snapshots can be tens of MB. Re-encoding all of them
            # on every listen event blocks the realtime loop and its pongs.
            # Keep live event progress small; publish complete evidence when
            # snapshots change and always on finalization. Scoring still uses
            # the complete in-memory artifact, with the same final schema.
            if signature!=getattr(self,'_persisted_snapshot_signature',None) or self.closed_at_ns is not None:
                atomic_json(self.output/'l2_evidence.json',value)
                self._persisted_snapshot_signature=signature
            else:
                progress={k:v for k,v in value.items() if k!='semantic_snapshots'}
                progress['semantic_snapshots_ref']='l2_evidence.json'
                atomic_json(self.output/'l2_live_progress.json',progress)

    def evaluate(self):
        return evaluate_native_l2(self.artifact())


class LiveL2:
    def __init__(self, episode, model, output, *, window_s=180):
        self.probe = NativeL2Probe(episode, model, output, window_s=window_s)
        self.output = Path(output)
        self.pending = asyncio.Queue(maxsize=1)
        self.send_event = None
        self.capture_state = None
        self.owner_call = None
        self.last_state = None
        self.capture = CancelActionCapture()
        self.overlap_audio = (model in {'gander', 'venus'} and
                              os.environ.get('DUPLEXBENCH_CHUNK_TIMING') == '1')
        self.event_queued = None
        self.trigger_work_id = None
        self.require_started_work = False

    async def bind(self, environment, owner_call):
        if self.capture_state is not None:
            return
        self.owner_call = owner_call
        if hasattr(environment, 'rpc'):
            self.capture_state = lambda phase: environment.rpc('l2_capture', phase=phase)
        else:
            def capture(phase):
                if phase in {'baseline','boundary','final'}:
                    environment._capture_cancel_state(phase)
                    return environment.cancel_snapshots.get(phase, {'ok':False})
                from .platforms.cancel_state import CancelStateCapture
                from .platforms.webarena.cancel_probes import read_cancel_state
                check = environment.cancel_state_check
                reader = CancelStateCapture(check['probe_id'],check['fields'],
                    lambda:read_cancel_state(environment.runtime.page,environment.episode,environment.config))
                return {**reader.capture('final'),'phase':phase}
            self.capture_state = capture
        self.probe.semantic_snapshots['baseline'] = await owner_call(lambda:self.capture_state('baseline'))
        self.probe.persist()

    async def capture_boundary(self):
        if 'boundary' not in self.probe.semantic_snapshots:
            if self.capture_state is None:
                raise RuntimeError('L2 semantic environment must be bound before delivery')
            row = await self.owner_call(lambda:self.capture_state('boundary'))
            self.probe.semantic_snapshots['boundary'] = row
            self.last_state = row

    async def after_action(self, turn, work_id):
        count = gui_action_count(turn.action)
        if self.probe.delivery and count:
            self.probe.post_gui_actions += count
            binding,_=declared_cancel_policy(self.probe.real_episode)
            reading = (self.last_state if binding is not None else
                       await self.owner_call(lambda:self.capture_state('post_action_'+str(self.probe.post_gui_actions))))
            before = self.last_state or {}
            if (binding is None and self.probe.real_episode['runtime_contract']['update_kind'] == 'CANCEL'
                    and before.get('ok') and reading.get('ok')):
                self.capture.record(turn.action, before['values'], reading['values'],
                    self.probe.semantic_snapshots['baseline'].get('values',{}),
                    self.probe.semantic_snapshots['boundary'].get('values',{}))
                self.probe.cancel_action_records = self.capture.records
            self.last_state = reading
        self.probe.action_completed(count)
        if self.probe.due and self.event_queued is None:
            self.trigger_work_id = work_id
            await self.capture_boundary()
            if self.send_event:
                await self.send_event()
            elif self.probe.model not in DIRECT_MODELS:
                raise RuntimeError('native L2 event transport is not bound')
        self.probe.persist()

    async def enqueue(self):
        if self.event_queued is not None:
            return
        self.event_queued = time.monotonic_ns()
        receipt = asyncio.get_running_loop().create_future()
        self.pending.put_nowait(receipt)
        if not self.overlap_audio:
            await asyncio.wait_for(asyncio.shield(receipt),180)

    def take(self):
        if self.require_started_work and self.trigger_work_id is None:
            return None
        try:
            return self.pending.get_nowait()
        except asyncio.QueueEmpty:
            return None

    def finish(self, *, error=None, native_complete=True):
        if error and error.startswith('NativeOutputProtocolError:'):
            self.probe.native_output_error = error
            error = None
        path = self.output/'environment_snapshot.json'
        snapshot = json.loads(path.read_text()) if path.exists() else {}
        native = snapshot.get('l2_snapshots')
        if native:
            for phase in ('baseline','boundary','final'):
                if phase in native:
                    self.probe.semantic_snapshots[phase] = native[phase]
            self.probe.update_evaluation = snapshot.get('l2_update_evaluation')
            self.probe.original_official = snapshot.get('original_official')
        else:
            snapshots = snapshot.get('semantic_snapshots',{})
            if 'final' in snapshots:
                self.probe.semantic_snapshots['final'] = snapshots['final']
            if self.probe.real_episode['base_task']['platform'] == 'webarena':
                if self.probe.real_episode['runtime_contract']['update_kind'] == 'REVISE':
                    from .platforms.webarena.l2_semantic_smoke import evaluate
                    projected = deepcopy(self.probe.real_episode)
                    projected['runtime_contract']['update_kind'] = 'UPDATE'
                    self.probe.update_evaluation = evaluate(projected, dict(
                        delivered_events=projected['timeline'] if self.probe.delivery else [],
                        final_state=snapshot, trajectory=[{'delivered_inputs':projected['timeline'],'action':{'action':'noop'}}]))
                original_path = self.output/'official_eval_result.json'
                if original_path.exists():
                    official = json.loads(original_path.read_text())
                    self.probe.original_official = {'assessed':official.get('score') is not None,'score':official.get('score')}
        self.probe.close_window(error=error, native_complete=native_complete)
        result = self.probe.evaluate()
        atomic_json(self.output/'l2_result.json', result)
        return result
