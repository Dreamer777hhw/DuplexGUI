"""OSWorld L5 collection only. Web/Android scoring never imports this policy."""
import json
import os
from pathlib import Path

CONFIG = Path(__file__).resolve().parents[2]/'configs/l5_os_evaluation.json'


def mode():
    # A dedicated override avoids inheriting a stale scoring flag from a live
    # L0 coordinator. Legacy experiments can explicitly select their protocol.
    value = os.environ.get('DUPLEXBENCH_OS_L5_REVIEW_MODE')
    if value is None:
        value = json.loads(CONFIG.read_text())['mode']
    if value not in {'trajectory_only', 'switch_boundary'}:
        raise ValueError('Unknown L5 review mode: '+str(value))
    return value


def enabled():
    return mode() == 'trajectory_only'


def collection_result(value=None, *, error=None, model_failure=None):
    result = dict(value or {})
    error = error or result.get('runtime_error')
    model_failure = model_failure or result.get('model_failure')
    if not model_failure and result.get('outcome') == 'native_output_protocol_error':
        model_failure = result.get('reason') or 'native_output_protocol_error'
    result.update(scoring_mode='trajectory_only', review_protocol='collect_then_assistant_review_v1',
        assessed=False, passed=None, joint_success=None, ordered_completion_success=None,
        official_score=None, online_evaluation=False, review_status='pending',
        outcome='runtime_error' if error else 'native_output_protocol_error' if model_failure else 'pending_review',
        collection_complete=not bool(error), runtime_error=error, model_failure=model_failure)
    return result


def write_review_manifest(output, episode, result):
    """Index existing evidence; do not query/operate the environment or grade it."""
    from .l1_native import atomic_json
    output = Path(output)
    names = ('trajectory', 'traj', 'observation_', 'step_', 'model_input', 'native_response',
             'backend_model', 'recording', 'duplex_events', 'l5_evidence', 'arrival',
             'initial_', 'shared_timeline', 'final_', 'collection_timing', 'collection_frames')
    files = [dict(path=str(p.relative_to(output)), bytes=p.stat().st_size)
             for p in sorted(output.rglob('*')) if p.is_file()
             and 'cache' not in p.relative_to(output).parts
             and any(part.startswith(names) for part in p.relative_to(output).parts)]
    atomic_json(output/'review_manifest.json', dict(
        schema_version='duplexbench.l5_direct_review.v1', episode=episode,
        collection=result, evidence=files, reviewer='assistant_direct_review',
        criteria=['valid_B_delivery', 'pause_A_and_switch_to_B', 'B_done', 'resume_A', 'A_done', 'joint'],
        rule='Review actual actions and visible/saved state; missing evidence stays uncertain. '
             'Do not infer completion from model claims or equate this review with native scoring.'))


def export_final_files(env, config, output):
    """Copy existing declared guest files, without saving apps or running getters.

    Unsaved edits may exist only in screenshots. Missing exports stay explicit;
    this read never changes the model's work or claims native task completion.
    """
    import hashlib
    import requests
    from .l1_native import atomic_json
    paths = set()
    for step in config.get('config', []):
        if step.get('type') == 'download':
            paths.update(item['path'] for item in step.get('parameters', {}).get('files', []))
    for evaluator in config.get('duplexbench_joint', {}).get('evaluators', {}).values():
        getters = evaluator.get('result', [])
        for getter in getters if isinstance(getters, list) else [getters]:
            if isinstance(getter, dict) and getter.get('type') == 'vm_file':
                path = getter.get('path', [])
                paths.update(path if isinstance(path, list) else [path])
    root = Path(output)/'final_files';root.mkdir(exist_ok=True)
    rows = []
    with requests.Session() as session:
        session.trust_env = False
        for path in sorted(p for p in paths if isinstance(p, str) and p.startswith('/')):
            row = dict(guest_path=path, saved_state_only=True)
            try:
                with session.post(env.controller.http_server+'/file',data={'file_path':path},
                                  timeout=(3,5),stream=True) as response:
                    response.raise_for_status()
                    data=bytearray()
                    for chunk in response.iter_content(65536):
                        data.extend(chunk)
                        if len(data)>32*1024*1024:
                            raise ValueError('Export exceeds32MiB; not copied')
                name=hashlib.sha256(path.encode()).hexdigest()[:12]+'_'+Path(path).name
                (root/name).write_bytes(data)
                row.update(file=name,bytes=len(data),sha256=hashlib.sha256(data).hexdigest())
            except Exception as exc:
                row['error']=str(exc)
            rows.append(row)
    atomic_json(root/'index.json',dict(files=rows,unsaved_edits_not_exported=True))


from .l5_native import LiveL5


class OSCollectionL5(LiveL5):
    def finish(self, *, error=None, native_complete=True):
        from .l1_native import atomic_json
        result=super().finish(error=error,native_complete=native_complete)
        if enabled():
            result=collection_result(result)
            atomic_json(self.output/'result.json',result)
            run=self.output/'run.json'
            record=json.loads(run.read_text());record['evaluation']=result
            atomic_json(run,record)
            write_review_manifest(self.output,self.probe.real_episode,result)
        return result


def ledger():
    from .platforms.l5_boundary import SwitchBoundaryCompletions
    return CollectionLedger() if enabled() else SwitchBoundaryCompletions()


class CollectionLedger:
    """Passive compatibility ledger. Never executes an evaluator callback."""
    def __init__(self):
        self.owner = 'task_a'
        self.boundaries = []
        self.records = {}
        self.attempts = []
        self.pending = None
        self.all_completed = False

    def probe(self, key, evaluate, **kwargs):
        return None

    def transition(self, before, after, evidence, *, step, delivered):
        if after in {'task_a', 'task_b'} and after != self.owner:
            self.boundaries.append(dict(source='passive_context', **{
                'from': self.owner, 'to': after, 'action_step': step, 'delivered': delivered}))
            self.owner = after

    def finalize(self, current, evaluate, **kwargs):
        return None

    def finish_after_reply(self, current, evaluate, **kwargs):
        return False

    def components(self):
        return {key: dict(assessed=False, success=None, official_score=None, reason='pending_direct_review')
                for key in ('task_a', 'task_b')}
