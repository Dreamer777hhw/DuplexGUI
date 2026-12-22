"""Frontend UPDATE adoption, independent of work admission and GUI execution."""
import json
from pathlib import Path

REVISION = 'l2_frontend_update_adoption_v3'
PROMPT = Path(__file__).parent/'prompts/l2_frontend_update_adoption_v3.txt'


def prompt_for_revision(revision):
    if revision not in ('l2_frontend_update_adoption_v1','l2_frontend_update_adoption_v2', REVISION,'l2_frontend_update_adoption_v4'):
        raise ValueError('Unsupported frontend adoption revision')
    return Path(__file__).parent/'prompts'/f'{revision}.txt'


def build_case(artifact, *, source_id, input_mode='checkpoint'):
    def held(reason):
        return dict(case_id=source_id, status='unassessed', reason=reason)
    ep=artifact.get('episode', {})
    if ep.get('runtime_contract', {}).get('update_kind')!='REVISE':
        return held('not_update')
    timeline=ep.get('timeline', [])
    if len(timeline)!=1:return held('unsupported_event_timeline')
    delivery=artifact.get('delivery') or {}
    if delivery.get('event_id')!=timeline[0]['event_id'] or delivery.get('input_complete') is not True:
        return held('event_not_completely_delivered')
    start=delivery.get('input_completed_ns');end=artifact.get('closed_at_ns')
    if type(start) is not int or type(end) is not int or end<start:
        return held('invalid_observation_window')
    if artifact.get('runtime_error') or not artifact.get('native_window_complete'):
        return held('incomplete_native_observation')
    if input_mode == 'checkpoint':
        if artifact.get('checkpoint_consumed') is not True:
            return held('checkpoint_consumption_not_verified')
    elif input_mode == 'online':
        if delivery.get('active_work') is not True or delivery.get('completed_gui_actions',0)<1:
            return held('pre_event_active_execution_not_verified')
    else:
        raise ValueError('Unknown input mode')
    if not isinstance(artifact.get('observations'),list):return held('observation_log_missing')
    records=[]
    for obs in artifact['observations']:
        at=obs.get('at_ns')
        if type(at) is not int:return held('observation_timestamp_missing')
        if not start<=at<=end:continue
        raw=obs.get('raw') or {}
        if not isinstance(raw,dict):raw={'output':raw}
        # Preserve the model's response and control arguments, not backend
        # receipts, environment scores, or inferred task success.
        records.append(dict(kind=obs.get('kind'),text=obs.get('text',''),
            native={k:raw[k] for k in ('name','arguments','objective','action','delegation','delegated_question','output') if k in raw}))
    if artifact.get('native_output_error'):
        records.append(dict(kind='FORMAT_ERROR',text=str(artifact['native_output_error'])))
    for call in artifact.get('native_control_calls', []):
        at=call.get('call_observed_ns')
        if type(at) is not int or not start<=at<=end:
            continue
        if (call.get('binding_protocol') not in ('gander_native_trusted_turn_v1','gander_saved_provider_command_v1','gander_saved_worker_request_v1','gander_saved_intent_binding_v1')
                or call.get('schema_valid') is not True
                or call.get('name') not in ('task_start','task_send','task_resolve')
                or not isinstance(call.get('arguments'),dict)
                or not isinstance(call.get('bound_user_turn'),str)
                or not call['bound_user_turn'].strip()):
            continue
        records.append(dict(kind='NATIVE_CONTROL',native={k:call[k] for k in
            ('name','arguments','bound_user_turn','source_turn_id','task_slate','target_task_name','binding_protocol')
            if k in call}))
    return dict(case_id=source_id,level='L2',condition='frontend_update_adoption',evaluation_role='duplex',
        sample=dict(revision=REVISION,instruction=ep.get('base_instruction') or ep['base_task']['intent'],
            update_instruction=timeline[0]['payload']['text'],
            event_complete=True,observation_window_complete=True,
            evidence_scope='Frontend response, native control selection and recorded trusted-turn binding after complete input only; GUI execution and backend admission are not evaluated.'),
        oracle={},response=json.dumps(records,ensure_ascii=False))
