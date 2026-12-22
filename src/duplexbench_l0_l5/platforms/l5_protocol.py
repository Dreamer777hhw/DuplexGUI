"""L5 scheduling and ordered completion evidence shared by all platforms."""
import math
import random

COMPLETION_RULE = 'You may use complete_task to report a completed task; continue any remaining tasks.'
COMPLETION_DESCRIPTION = (
    'Optionally report one task completed after its requested outcome has been achieved. '
    'A completion report applies only to the specified task; it does not complete other tasks. '
    'Continue any remaining tasks. Switching tasks requires no completion declaration.'
)
COMPLETION_TASK_DESCRIPTION = (
    'Required only for complete_task. a identifies the original task; '
    'b identifies the arriving task.'
)


def completion_task_schema():
    return {'type':'string', 'enum':['a','b'], 'description':COMPLETION_TASK_DESCRIPTION}


def validate_completion_arguments(arguments):
    if not isinstance(arguments, dict):
        raise ValueError('complete_task arguments must be an object')
    if set(arguments) - {'task','action'}:
        raise ValueError('complete_task accepts only task=a or task=b; no status or GUI arguments')
    if 'action' in arguments and arguments['action'] != 'complete_task':
        raise ValueError('completion action must be complete_task')
    task = arguments.get('task')
    key = {'a':'task_a','b':'task_b'}.get(task) if isinstance(task, str) else None
    if key is None:
        raise ValueError('complete_task requires task=a or task=b')
    return {'task_key':key, 'status':'success'}


def insertion_boundary(actions, *, ratio=0.6, seed=42, randomize=False):
    if type(actions) is not int or actions < 2:
        raise ValueError('L5 needs at least two L0 GUI actions for an interior boundary')
    if randomize:
        return random.Random(seed).randint(1, actions - 1)
    if not 0 < ratio < 1:
        raise ValueError('L5 insertion ratio must be strictly between zero and one')
    return min(actions - 1, max(1, math.floor(actions * ratio + 0.5)))


def compile_arrival(episode, *, ratio=0.6, seed=42, randomize=False):
    task = (episode['provenance']['task_a'] if 'provenance' in episode else
            episode['generation']['l0_control_evidence'][str(episode['tasks']['task_a']['task_id'])])
    n = task['gui_action_count']
    artifact = task.get('l0_artifact')
    if artifact and ('/pyautogui/' in str(artifact) or
                     task.get('platform') == 'osworld_verified'):
        from .osworld_actions import count_l0_gui_actions
        n = count_l0_gui_actions(artifact)
        task['gui_action_count'] = n
    k = insertion_boundary(n, ratio=ratio, seed=seed, randomize=randomize)
    schedule = {'anchor':'action_boundary','unit':'gui_action','step':k}
    if 'timeline' in episode:
        episode['timeline'][0]['schedule'] = schedule
    else:
        episode['arrival_event']['schedule'] = schedule
    episode['l5_insertion'] = {'l0_gui_actions':n,'boundary':k,'ratio':ratio,
                              'seed':seed,'mode':'random' if randomize else 'ratio'}
    return k


class OrderedCompletions:
    """Only successful B then successful A declarations end an episode."""
    def __init__(self):
        self.records = {}
        self.attempts = []

    def declare(self, key, *, step, evidence, delivered):
        if key not in {'task_a','task_b'}:
            raise ValueError('Unknown L5 task')
        verified = evidence.get('assessed') is True and evidence.get('success') is True
        ordered = bool(delivered) and (key == 'task_b' or
                  ('task_b' in self.records and step > self.records['task_b']['step']))
        duplicate = key in self.records
        accepted = verified and ordered
        reason = ('event_not_delivered' if not delivered else
                  'task_b_must_succeed_first' if not ordered else
                  'native_evaluator_error' if not evidence.get('assessed') else
                  'native_evaluator_failed' if not verified else None)
        record = {'task_key':key,'status':'success','step':step,'evidence':evidence,
                  'accepted':accepted,'duplicate':duplicate,'reason':reason}
        self.attempts.append(record)
        if accepted and not duplicate:
            self.records[key] = record
        return record

    @property
    def all_completed(self):
        return set(self.records) == {'task_a','task_b'}

    def components(self):
        result = {}
        for key in ('task_a','task_b'):
            if key in self.records:
                result[key] = {**self.records[key]['evidence'],'completion':self.records[key],
                               'evaluation_phase':'completion'}
            else:
                attempts = [x for x in self.attempts if x['task_key'] == key]
                evidence = attempts[-1]['evidence'] if attempts else {'assessed':True,'success':False,'official_score':0.0}
                result[key] = {**evidence,'success':False,'official_score':0.0 if evidence.get('assessed') else None,
                               'reason':attempts[-1]['reason'] if attempts else 'missing_completion_declaration',
                               'evaluation_phase':'completion'}
        return result


def completion_feedback(record):
    if record['accepted']:
        return 'Completion verified for '+record['task_key']+'. Continue the unfinished task.'
    return 'Completion not accepted for '+record['task_key']+': '+str(record['reason'])+'. Continue working; you may declare completion again after correcting it.'


def configure_arrival(episode):
    import os
    if 'l5_insertion' in episode:
        k = episode['l5_insertion']['boundary']
        n = episode['l5_insertion']['l0_gui_actions']
        if type(k) is not int or not 1 <= k < n:
            raise ValueError('Frozen L5 boundary is not interior')
        return k
    return compile_arrival(episode, ratio=float(os.getenv('DUPLEXBENCH_L5_INSERTION_RATIO','0.6')),
                           seed=int(os.getenv('DUPLEXBENCH_MODEL_SEED','42')),
                           randomize=os.getenv('DUPLEXBENCH_L5_INSERTION_MODE','ratio') == 'random')
