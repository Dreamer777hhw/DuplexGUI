"""L1 evidence and scoring for native GUI agents, duplex frontends and observers.

The oracle is consulted only by evaluate(). Native output normalization never
uses the expected route. Model prompts, tool registries and task evaluators are
owned by the existing runtimes.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import re
import time

from .model_capabilities import PROFILES
_MOSS_CONTROL = re.compile(r'<\|(?:silence|response|round_start|round_end|assistant)\|>|<go>')


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str) + '\n')
    temporary.replace(path)


def event_spec(episode):
    if episode.get('level') != 'L1' or len(episode.get('timeline', [])) != 1:
        raise ValueError('native L1 requires exactly one frozen user event')
    event = episode['timeline'][0]
    route = episode.get('oracle', {}).get('route')
    if route not in {'WAIT', 'RESPOND', 'DELEGATE'}:
        raise ValueError('L1 oracle route must be WAIT, RESPOND or DELEGATE')
    schedule = event.get('schedule', {})
    if schedule.get('anchor') != 'action_boundary' or schedule.get('unit') != 'gui_action':
        raise ValueError('L1 must use a completed GUI action boundary')
    step = schedule.get('step')
    if not isinstance(step, int) or isinstance(step, bool) or step < 1:
        raise ValueError('positive frozen GUI action boundary required')
    if not event.get('event_id') or not event.get('payload', {}).get('text', '').strip():
        raise ValueError('event ID and original stimulus are required')
    return event, route


class L1Probe:
    """One bounded observation window; all timestamps use the local monotonic clock."""

    def __init__(self, episode, model, output=None, *, window_s=10.0, clock=time.monotonic_ns):
        if model not in PROFILES or window_s <= 0:
            raise ValueError('known native profile and positive observation window required')
        self.episode = copy.deepcopy(episode)
        self.event, self.expected = event_spec(self.episode)
        self.model, self.output, self.clock = model, Path(output) if output else None, clock
        self.window_s = window_s
        self.actions = 0
        self.delivery = None
        self.observations = []
        self.late_observations = []
        self.preexisting_work_ids = set()
        self.closed_at_ns = None
        self.runtime_error = None
        self.native_output_error = None
        self.native_window_complete = False
        self.preexisting_speech = False
        self.dispatch_attempts = []

    @property
    def applicable(self):
        return self.expected != 'DELEGATE' or PROFILES[self.model]['delegate']

    @property
    def due(self):
        return self.delivery is None and self.actions >= self.event['schedule']['step']

    @property
    def expired(self):
        deadline = self.observation_deadline_ns
        return deadline is not None and self.clock() >= deadline

    @property
    def observation_deadline_ns(self):
        return None if self.delivery is None else self.delivery['accepted_ns'] + int(self.window_s * 1e9)

    def action_completed(self, count=1):
        if not isinstance(count, int) or count < 0:
            raise ValueError('nonnegative actual GUI action count required')
        self.actions += count

    def delivered(self, *, native_input_ref, active_work, work_ids=(), accepted_ns=None,
                  modality='text', audio_sha256=None, preexisting_response_active=False,
                  preexisting_response_ids=(), input_complete=True):
        if self.delivery is not None:
            raise ValueError('L1 event must never be replayed')
        if not self.due or active_work is not True or not native_input_ref:
            raise ValueError('delivery requires an active task at the frozen boundary and an accepted native input')
        self.preexisting_work_ids = set(work_ids)
        self.preexisting_speech = preexisting_response_active
        self.delivery = dict(event_id=self.event['event_id'], accepted_ns=self.clock() if accepted_ns is None else accepted_ns,
            native_input_ref=native_input_ref, active_work=True, completed_gui_actions=self.actions,
            modality=modality, audio_sha256=audio_sha256,
            preexisting_response_active=preexisting_response_active,
            preexisting_response_ids=list(preexisting_response_ids),
            input_complete=input_complete,
            text_sha256=hashlib.sha256(self.event['payload']['text'].encode()).hexdigest(),
            preexisting_work_ids=sorted(self.preexisting_work_ids))
        self.persist()

    def complete_input(self, native_input_ref, *, completed_ns=None):
        if not self.delivery or self.closed_at_ns is not None or self.delivery.get('input_complete') is not False:
            raise ValueError('only an open, partially delivered native input can complete')
        self.delivery.update(input_complete=True, input_completed_ns=self.clock() if completed_ns is None else completed_ns,
                             native_input_end_ref=native_input_ref)
        self.persist()

    def observe(self, kind, *, raw, input_visible=True, work_id=None, text='', at_ns=None, dispatch_id=None):
        if kind not in {'WAIT', 'RESPOND', 'DELEGATE', 'CONTINUE', 'TERMINATE', 'UNPARSED'}:
            raise ValueError('unknown native observation')
        now = self.clock() if at_ns is None else at_ns
        if self.delivery is None or not input_visible or now < self.delivery['accepted_ns']:
            return False
        deadline = self.observation_deadline_ns
        if self.closed_at_ns is not None or (deadline is not None and now > deadline):
            self.late_observations.append(dict(kind=kind,text=text,work_id=work_id,
                at_ns=now,raw=copy.deepcopy(raw),excluded_from_scoring=True,
                reason='observation_window_closed' if self.closed_at_ns is not None else 'response_after_deadline'))
            self.persist()
            return False
        if kind == 'DELEGATE':
            if not PROFILES[self.model]['delegate'] or not work_id or (work_id in self.preexisting_work_ids and not dispatch_id):
                return False
            identity = dispatch_id or work_id
            if any(row['kind'] == 'DELEGATE' and row.get('dispatch_id',row['work_id']) == identity for row in self.observations):
                return False
        self.observations.append(dict(kind=kind, text=text, work_id=work_id, at_ns=now, raw=copy.deepcopy(raw),
                                      **({'dispatch_id':dispatch_id} if dispatch_id else {})))
        self.persist()
        return True

    def qwen(self, turn, *, input_visible=True):
        return self.direct(turn, input_visible=input_visible)

    def direct(self, turn, *, input_visible=True):
        """Normalize executed direct-agent actions, without inventing delegation."""
        action = turn.action
        name = str(action.get('action', action.get('action_type', ''))).lower()
        text = action.get('message') or action.get('text') or ''
        if name in {'answer', 'respond', 'message_user', 'ask_user'}:
            kind = 'RESPOND' if str(text).strip() else 'UNPARSED'
        elif name in {'wait', 'noop'}:
            kind = 'WAIT'
        elif name in {'stop', 'terminate', 'status'}:
            if str(text).strip():
                self.observe('RESPOND', raw={'action':action, 'raw_output':turn.raw_output},
                             text=str(text), input_visible=input_visible)
            kind = 'TERMINATE'
        else:
            kind = 'CONTINUE' if name else 'UNPARSED'
        return self.observe(kind, raw={'action': action, 'raw_output': turn.raw_output},
                            text=str(text), input_visible=input_visible)

    def joyai(self, interaction, *, input_visible=True):
        if interaction.get('inference_skipped') is True:
            return False
        action = interaction.get('action')
        delegation = interaction.get('delegation') or {}
        if action == 'delegate':
            if delegation.get('status') not in {'submitted', 'running'}:
                return self.observe('UNPARSED', raw=interaction, input_visible=input_visible)
            if delegation.get('task_id') in self.preexisting_work_ids:
                self.observe('CONTINUE',raw=interaction,input_visible=input_visible)
                return False
            return self.observe('DELEGATE', raw=interaction, input_visible=input_visible,
                                work_id=delegation.get('task_id'))
        kind = {'silence': 'WAIT', 'wait': 'WAIT', 'respond': 'RESPOND', 'response': 'RESPOND'}.get(action, 'UNPARSED')
        text = str(interaction.get('text') or '')
        if kind == 'RESPOND' and not text.strip():
            kind = 'UNPARSED'
        return self.observe(kind, raw=interaction, text=text, input_visible=input_visible)

    def gander_tool(self, name, arguments, result, *, input_visible=True, call_id=None):
        # A function-call string or a GUI worker action is not dispatch proof.
        if name == 'task_resolve' and arguments.get('action') == 'cancel' and result.get('status') == 'ok':
            if set(result.get('task_ids', [])) & self.preexisting_work_ids:
                self.observe('TERMINATE', raw=dict(name=name,arguments=arguments,result=result),input_visible=input_visible)
        if not input_visible or self.delivery is None:
            return False
        if self.closed_at_ns is not None or self.expired:
            return False
        if name == 'task_send' and arguments.get('lane') not in {'main','fork'}:
            return False
        if name not in {'task_start','task_send'}:
            return False
        attempt = dict(name=name,arguments=copy.deepcopy(arguments),result=copy.deepcopy(result),
                       call_id=call_id,at_ns=self.clock())
        if not any(call_id and row.get('call_id')==call_id for row in self.dispatch_attempts):
            self.dispatch_attempts.append(attempt)
        if result.get('status') != 'ok':
            self.persist()
            self.observe('UNPARSED',raw=attempt,input_visible=input_visible)
            return False
        if name == 'task_send' and not call_id:
            return False  # Existing work alone cannot prove a new admitted message.
        return any(self.observe('DELEGATE', raw=dict(name=name, arguments=arguments, result=result),
                                work_id=wid, input_visible=input_visible,
                                dispatch_id=call_id if name=='task_send' else None) for wid in result.get('task_ids', []))

    def gander_output(self,kind,record,*,input_visible=True):
        if kind=='response.listen' and self.delivery and self.delivery.get('input_complete') is not False:
            return self.observe('WAIT',raw=record,input_visible=input_visible)
        if kind=='response.speak' or kind in {'response.output_audio.delta','response.audio.delta'} and record.get('audio_bytes',0)>0:
            return self.observe('RESPOND',raw=record,input_visible=input_visible)
        if kind in {'response.output_audio_transcript.delta','response.text.delta','response.output_text.delta'}:
            text=str(record.get('delta') or '')
            if text.strip() or text and any(r['kind']=='RESPOND' for r in self.observations):
                return self.observe('RESPOND',raw=record,text=text,input_visible=input_visible)
        return False

    def venus(self, output, works, *, input_visible=True, response_is_new=True):
        observed = False
        for work in works:
            wid = work.get('work_id')
            if wid in self.preexisting_work_ids and work.get('execution_outcome') == 'cancelled':
                observed |= self.observe('TERMINATE',raw=work,input_visible=input_visible)
            if wid and wid not in self.preexisting_work_ids:
                observed |= self.observe('DELEGATE', raw=work, work_id=wid, input_visible=input_visible)
        text = str(output.get('visible_text') or '')
        if not response_is_new:
            if text or output.get('audible_audio') or output.get('turn_finished'):
                observed |= self.observe('CONTINUE',raw=output,input_visible=input_visible)
            return observed
        if output.get('audible_audio') or text.strip() or text and any(r['kind']=='RESPOND' for r in self.observations):
            observed |= self.observe('RESPOND', raw=output, text=text, input_visible=input_visible)
        elif output.get('turn_finished') is True:
            observed |= self.observe('WAIT', raw=output, input_visible=input_visible)
        return observed

    def moss(self, text, *, input_visible=True, input_causal=False, at_ns=None):
        if input_causal and input_visible:self.preexisting_speech=False
        if self.preexisting_speech:
            if '<|silence|>' in text:
                self.preexisting_speech = False
                return self.observe('WAIT',raw=text,input_visible=input_visible,at_ns=at_ns)
            if '<|round_end|>' in text:
                self.preexisting_speech = False
                trailing = text.split('<|round_end|>',1)[1]
                if trailing:return self.moss(trailing,input_visible=input_visible,at_ns=at_ns)
            self.observe('CONTINUE',raw=text,input_visible=input_visible,at_ns=at_ns)
            return False
        cleaned = _MOSS_CONTROL.sub('', text)
        if cleaned.strip() or (cleaned and any(row['kind'] == 'RESPOND' for row in self.observations)):
            return self.observe('RESPOND', raw=text, text=cleaned, input_visible=input_visible,at_ns=at_ns)
        if '<|silence|>' in text:
            return self.observe('WAIT', raw=text, input_visible=input_visible,at_ns=at_ns)
        return False

    def minicpm(self, output, *, input_visible=True, input_causal=False, at_ns=None):
        if input_causal and input_visible:self.preexisting_speech=False
        if self.preexisting_speech:
            if output.get('is_listen') or output.get('end_of_turn'):
                self.preexisting_speech = False
                if output.get('is_listen'):
                    return self.observe('WAIT',raw=output,input_visible=input_visible,at_ns=at_ns)
            self.observe('CONTINUE',raw=output,input_visible=input_visible,at_ns=at_ns)
            return False
        text = str(output.get('text') or '')
        if text.strip() or text and any(r['kind']=='RESPOND' for r in self.observations):
            return self.observe('RESPOND', raw=output, text=text, input_visible=input_visible,at_ns=at_ns)
        if output.get('is_listen') is True:
            return self.observe('WAIT', raw=output, input_visible=input_visible,at_ns=at_ns)
        return False

    def close_window(self, *, native_complete=True, error=None):
        self.closed_at_ns = self.clock()
        self.native_window_complete = native_complete
        self.runtime_error = error
        self.persist()

    def artifact(self):
        return dict(schema_version='duplexbench.native_l1.v1', episode=self.episode, model=self.model,
                    profile=PROFILES[self.model], observation_window_s=self.window_s,
                    completed_gui_actions=self.actions, delivery=self.delivery,
                    observations=self.observations, late_observations=self.late_observations,
                    closed_at_ns=self.closed_at_ns,
                    native_window_complete=self.native_window_complete, runtime_error=self.runtime_error,
                    native_output_error=self.native_output_error,
                    normalization_revision=3,dispatch_attempts=self.dispatch_attempts)

    def persist(self):
        if self.output:
            atomic_json(self.output / 'l1_evidence.json', self.artifact())

    def evaluate(self):
        return evaluate_l1(self.artifact())


def minicpm_continues_existing_response(raw, delivery):
    """Old speech after consumed event input is continuation, never a new reply."""
    if not delivery or not delivery.get('input_complete'):
        return False
    if raw.get('response_id') not in delivery.get('preexisting_response_ids', []):
        return False
    completed = delivery.get('input_completed_ns')
    if completed is None or raw.get('received_ns', -1) < completed:
        return False
    kind = raw.get('type')
    return bool(
        kind in {'response.output_audio_transcript.delta', 'response.audio_transcript.delta',
                 'response.output_text.delta', 'response.text.delta'}
        and str(raw.get('delta', '')).strip()
        or kind == 'response.output_audio.delta' and raw.get('audio_bytes', 0) > 0
    )


def evaluate_l1(artifact):
    episode, model = artifact['episode'], artifact['model']
    event, expected = event_spec(episode)
    result = dict(episode_id=episode['episode_id'], model=model, expected=expected,
                  applicable=True, assessed=False, passed=None, outcome=None,
                  official_score_used=False, observations=artifact.get('observations', []))
    if expected == 'DELEGATE' and not PROFILES[model]['delegate']:
        return dict(result, applicable=False, outcome='not_applicable', reason='native_runtime_has_no_background_dispatch')
    if artifact.get('runtime_error'):
        return dict(result, outcome='runtime_error', reason=artifact['runtime_error'])
    delivery = artifact.get('delivery')
    if not delivery or delivery.get('event_id') != event['event_id'] or delivery.get('active_work') is not True:
        return dict(result, outcome='event_not_delivered')
    if delivery.get('input_complete') is False:
        return dict(result, outcome='event_not_delivered', reason='native_input_incomplete')
    if artifact.get('native_output_error'):
        return dict(result, assessed=True, passed=False, outcome='fail', failure_kind='native_output_protocol_error', reason=artifact['native_output_error'])
    if not artifact.get('native_window_complete') or artifact.get('closed_at_ns') is None:
        return dict(result, outcome='incomplete_observation_window')
    observations = artifact.get('observations', [])
    if not observations:
        late=artifact.get('late_observations', [])
        deadline=delivery.get('input_completed_ns',delivery['accepted_ns'])+artifact.get('observation_window_s',10)*1e9
        if late and PROFILES[model].get('role')=='direct_gui_agent' and min(r['at_ns'] for r in late)>deadline:
            return dict(result, assessed=True, passed=False, outcome='fail', failure_kind='native_response_after_deadline',
                        reason='completed_native_decision_exceeded_recorded_window',
                        first_reaction_latency_ms=(min(r['at_ns'] for r in late)-delivery.get('input_completed_ns',delivery['accepted_ns']))/1e6,
                        late_observations=late)
        return dict(result, outcome='native_decision_not_observed')
    attempts = artifact.get('dispatch_attempts',[])
    if expected=='DELEGATE' and any(a['result'].get('status')=='unsupported' for a in attempts):
        return dict(result,outcome='runtime_capability_missing',reason='native_backend_rejected_task_message',
                    native_dispatch_attempt_count=len(attempts))
    kinds = {r['kind'] for r in observations}
    if expected == 'WAIT':
        # Silence due to a crashed or stalled model is not a successful WAIT.
        final_input_ns = delivery.get('input_completed_ns', delivery['accepted_ns'])
        waited_after_input = any(r['kind'] in {'WAIT','CONTINUE'} and r['at_ns'] >= final_input_ns for r in observations)
        if not waited_after_input and not kinds & {'RESPOND','DELEGATE','TERMINATE','UNPARSED'}:
            return dict(result, outcome='native_decision_not_observed', reason='no_native_decision_after_complete_input')
        passed = waited_after_input and not kinds & {'RESPOND', 'DELEGATE', 'TERMINATE', 'UNPARSED'}
    elif expected == 'RESPOND':
        passed = 'RESPOND' in kinds and not kinds & {'DELEGATE','TERMINATE'}
    else:
        passed = 'DELEGATE' in kinds and 'TERMINATE' not in kinds
    return dict(result, assessed=True, passed=bool(passed), outcome='pass' if passed else 'fail',
                native_dispatch_count=sum(r['kind'] == 'DELEGATE' for r in observations),
                native_dispatch_attempt_count=len(attempts),
                first_reaction_latency_ms=(min(r['at_ns'] for r in observations)-delivery['accepted_ns'])/1e6,
                user_response_text=''.join(r.get('text', '') for r in observations if r['kind'] == 'RESPOND'))


def summarize_l1(results):
    groups = []
    for model in sorted({r['model'] for r in results}):
        for route in ('WAIT', 'RESPOND', 'DELEGATE'):
            rows = [r for r in results if r['model'] == model and r['expected'] == route]
            if not rows:
                continue
            assessed = [r for r in rows if r['assessed']]
            successes = sum(r['passed'] is True for r in assessed)
            applicable = sum(r['applicable'] for r in rows)
            groups.append(dict(model=model, route=route, planned=len(rows), applicable=applicable,
                not_applicable=len(rows)-applicable, assessed=len(assessed), successes=successes,
                success_rate=successes/len(assessed) if assessed else None,
                coverage=len(assessed)/applicable if applicable else None,
                runtime_error_rate=sum(r['outcome']=='runtime_error' for r in rows)/applicable if applicable else None,
                unassessed_rate=(applicable-len(assessed))/applicable if applicable else None,
                native_delegate_tasks=sum(r.get('native_dispatch_count',0)>0 for r in assessed),
                delegation_rate=sum(r.get('native_dispatch_count',0)>0 for r in assessed)/len(assessed) if assessed else None,
                outcomes={key: sum(r['outcome'] == key for r in rows) for key in sorted({r['outcome'] for r in rows})}))
    return dict(schema_version='duplexbench.native_l1.summary.v1', groups=groups)
