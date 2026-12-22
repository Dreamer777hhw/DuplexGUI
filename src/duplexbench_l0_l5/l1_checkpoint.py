"""Controlled L1 source replay: preparation never counts as a model decision.

This is a separate response-selection protocol, not the original live L0 run.
Native ingress adapters must prove consumed frames before admitting the event.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path

REVISION = 'l1_checkpoint_replay_v1'
MODELS = ('gander', 'venus', 'joyai', 'moss', 'minicpm_o_4_5')


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def build_checkpoint(episode, packet, *, clean_action):
    from .l1_native import event_spec
    event, route = event_spec(episode)
    cut = event['schedule']['step']
    task = episode['base_task']
    def identity(value):
        return str(value).removesuffix(':0')
    if (task['platform'] != packet['platform'] or
            identity(task['task_id']) != identity(packet['task_id']) or
            task['intent'] != packet['base_task']['intent']):
        raise ValueError('Source task identity/goal mismatch')
    trace = packet['trace']; frames = trace['frames']; timing = trace['image_timing']
    if timing not in ('before_action', 'after_action'):
        raise ValueError('Unknown source screenshot timing')
    selected=[]
    for index, frame in enumerate(frames):
        raw=frame['action']
        name=(raw.get('action',raw.get('action_type','')) if isinstance(raw,dict) else raw.strip() if isinstance(raw,str) else '')
        if name in ('WAIT','wait','noop'):
            continue
        if name in ('DONE','FAIL','stop','terminate','answer','respond','status'):
            raise ValueError('Source task ended before original L1 boundary')
        selected.append((index,frame))
        if len(selected)==cut:break
    if len(selected)!=cut:
        raise ValueError('Source prefix does not reach original L1 boundary')
    current_index=selected[-1][0]+(timing=='before_action')
    if current_index>=len(frames):
        raise ValueError('Current checkpoint screenshot missing')
    history = []
    hashes = {}
    for i, (_,f) in enumerate(selected):
        source = str(Path(f['source_file']))
        if sha(source) != trace['source_hashes'].get(source):
            raise ValueError('Source action file changed')
        image = str(Path(f['image']).resolve()); hashes[image] = sha(image)
        # Reuse the L2 public action sanitizer, never import source reasoning.
        action = clean_action(f['action'])
        history.append(dict(step=i+1, image=image, action=action, observation_timing=timing))
    current = str(Path(frames[current_index]['image']).resolve()); hashes[current] = sha(current)
    return dict(revision=REVISION, episode_id=episode['episode_id'],
                platform=task['platform'], task_id=task['task_id'], instruction=task['intent'],
                history=history, current_image=current, completed_gui_actions=cut,
                event=deepcopy(event), image_sha256=hashes,
                preparation_origin='benchmark_supplied_recorded_gui_prefix',
                native_delegate_required_for_preparation=False,
                source_model=trace.get('source_model'),
                # Route is private metadata for the evaluator, never native input.
                expected_route=route)


def public_checkpoint(checkpoint):
    return {k:deepcopy(v) for k,v in checkpoint.items()
            if k not in ('expected_route','source_model','image_sha256')}


class ReplayGate:
    """Receipt-based barrier; adapter outputs before the event cannot be scored."""
    def __init__(self, checkpoint):
        self.checkpoint = checkpoint
        self.history_consumed = 0
        self.current_consumed = False
        self.event_receipt = None
        self.receipts = []

    def verify_assets(self):
        for path, expected in self.checkpoint['image_sha256'].items():
            if sha(path) != expected:
                raise ValueError('Frozen checkpoint image changed')

    def consume_history(self, step, receipt):
        if self.current_consumed or step != self.history_consumed + 1:
            raise ValueError('History must be consumed once in source order')
        if step > len(self.checkpoint['history']):
            raise ValueError('Future source action cannot enter history')
        if receipt.get('consumed') is not True or not receipt.get('native_input_ref'):
            raise ValueError('Native consumption receipt required')
        self.receipts.append(dict(phase='history',step=step,**receipt))
        self.history_consumed = step

    def consume_current(self, receipt):
        if self.history_consumed != len(self.checkpoint['history']) or self.current_consumed:
            raise ValueError('Checkpoint requires the entire source prefix exactly once')
        if receipt.get('consumed') is not True or not receipt.get('native_input_ref'):
            raise ValueError('Native current screenshot consumption required')
        self.receipts.append(dict(phase='checkpoint',**receipt))
        self.current_consumed = True

    def accept_event(self, receipt):
        if not self.current_consumed or self.event_receipt is not None:
            raise ValueError('User event requires consumed checkpoint and must not repeat')
        if receipt.get('event_id') != self.checkpoint['event']['event_id']:
            raise ValueError('Event identity mismatch')
        at = receipt.get('input_completed_ns')
        if receipt.get('consumed') is not True or not receipt.get('native_input_ref') or type(at) is not int:
            raise ValueError('Complete native input receipt required')
        self.event_receipt = deepcopy(receipt)
        self.receipts.append(dict(phase='event',**receipt))

    def scoreable(self, observation, *, window_s=30):
        if self.event_receipt is None:
            return False
        at = observation.get('at_ns')
        start = self.event_receipt['input_completed_ns']
        return (type(at) is int and start <= at <= start+int(window_s*1e9)
                and observation.get('input_causal') is True
                and observation.get('origin') == 'model')
