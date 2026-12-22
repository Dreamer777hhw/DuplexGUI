"""Build retrospective duplex update-adoption cases, without execution-score leakage."""
import hashlib
import json
from pathlib import Path

REVISION = 'l2_update_adoption_v1'
MODELS = {'gander', 'venus', 'joyai'}
# Case schema stays v1; prompt revisions are independently frozen by hash.
PROMPT = Path(__file__).parent / 'prompts/l2_update_adoption_v4.txt'


def build_case(artifact, *, source_id):
    """Return an unassessed reason or a case from native L2 evidence.

    Observations are emitted by the native probe, not inferred from answer text.
    Preserve control arguments/results; remove timing/performance token dumps.
    """
    def held(reason):
        return {'case_id': source_id, 'status': 'unassessed', 'reason': reason}
    if artifact.get('model') not in MODELS:
        return held('no_native_task_control_scope')
    ep = artifact.get('episode', {})
    if ep.get('runtime_contract', {}).get('update_kind') != 'REVISE':
        return held('not_update')
    timeline = ep.get('timeline', [])
    if len(timeline) != 1:
        return held('unsupported_event_timeline')
    delivery = artifact.get('delivery') or {}
    if not timeline[0].get('event_id') or delivery.get('event_id') != timeline[0].get('event_id') or delivery.get('active_work') is not True:
        return held('event_not_delivered_to_active_work')
    boundary = delivery.get('input_completed_ns')
    if delivery.get('input_complete') is not True or not isinstance(boundary, int):
        return held('complete_input_timestamp_missing')
    if artifact.get('runtime_error') or artifact.get('native_output_error'):
        return held('runtime_or_protocol_error')
    if artifact.get('native_window_complete') is not True or not isinstance(artifact.get('closed_at_ns'), int):
        return held('incomplete_observation_window')
    if artifact['closed_at_ns'] < boundary:
        return held('invalid_observation_window')
    if not isinstance(artifact.get('observations'), list):
        return held('observation_log_missing')
    prior = delivery.get('preexisting_work_ids')
    if not prior:
        return held('prior_work_identity_missing')
    records, admitted = [], []
    raw_keys = ('name', 'arguments', 'result', 'objective', 'state', 'parent_work_id',
                'lineage_id', 'revision', 'execution_outcome', 'delivery_status',
                'action', 'delegation', 'delegated_question', 'native_control_result')
    for obs in artifact.get('observations', []):
        at = obs.get('at_ns')
        if not isinstance(at, int):
            return held('observation_timestamp_missing')
        if at < boundary or at > artifact['closed_at_ns']:
            continue
        if obs.get('kind') in {'WAIT', 'CONTINUE'} and not obs.get('text'):
            continue
        raw = obs.get('raw') or {}
        if not isinstance(raw, dict):
            return held('invalid_native_record')
        row = {'id': f'R{len(records):04d}', 'kind': obs.get('kind'),
               'work_id': obs.get('work_id'), 'offset_ns': at-boundary,
               'text': obs.get('text', ''),
               'native': {k: raw[k] for k in raw_keys if k in raw}}
        result = raw.get('result') or raw.get('native_control_result') or {}
        if not isinstance(result, dict):
            return held('invalid_native_receipt')
        # A registered work object or successful native task-control receipt is
        # admission evidence. Neither natural-language promises nor call syntax is.
        ok = obs.get('kind') == 'DELEGATE' and bool(obs.get('work_id')) and (
            result.get('status') == 'ok' or raw.get('state') in {'queued', 'running', 'completed'})
        row['admitted_native_control'] = ok
        if ok:
            admitted.append(row['id'])
        records.append(row)
    instruction = ep.get('base_instruction') or ep.get('base_task', {}).get('intent')
    update = timeline[0].get('payload', {}).get('text')
    if not instruction or not update:
        return held('task_or_update_text_missing')
    return {'case_id': source_id, 'level': 'L2', 'condition': 'update_adoption',
            'evaluation_role': 'duplex',
            'sample': {'instruction': instruction, 'update_instruction': update,
                       'prior_work_ids': prior, 'event_complete': True,
                       'observation_window_complete': True, 'revision': REVISION,
                       'admitted_record_ids': admitted,
                       'evidence_scope': 'Native post-complete-input control/response observations only; no final execution scores. Missing screenshots must not be imagined.'},
            'oracle': {}, 'response': json.dumps(records, ensure_ascii=False)}


def validate_adoption_pass(case, verdict):
    if verdict['verdict'] == 'pass' and not case['sample'].get('admitted_record_ids'):
        raise ValueError('update adoption pass requires native admission evidence')


def source_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
