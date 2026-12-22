"""Opt-in live L1 hooks. No model policy or action schema is constructed here."""
from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path

from .l1_native import L1Probe, atomic_json


def gui_action_count(action):
    name = str(action.get('action', action.get('action_type', ''))).lower()
    if name in {'stop', 'terminate', 'status', 'answer', 'respond', 'message_user', 'ask_user', 'wait', 'noop'}:
        return 0
    if name == 'native':
        return sum(command not in {'WAIT', 'DONE', 'FAIL'} for command in action.get('commands', []))
    return int(bool(name))


def native_user_event(event):
    """Preserve the source payload and expose the existing EventTransport text."""
    text = event.get('payload', {}).get('text')
    if not isinstance(text, str) or not text.strip():
        raise ValueError('a frozen user event must contain nonempty payload.text')
    return {**event, 'text':text}


def execution_actions(action):
    """Expose each native command boundary, retaining waits and terminal status."""
    if action.get('action') != 'native':
        return [action]
    result = []
    for command in action.get('commands', []):
        if command in {'DONE', 'FAIL'}:
            result.append({'action':'stop', 'status':'success' if command == 'DONE' else 'failure'})
            break
        result.append({'action':'wait'} if command == 'WAIT' else {'action':'native', 'commands':[command]})
    else:
        trailing = action.get('trailing_action')
        if trailing is not None:
            if trailing.get('action') not in {'respond', 'stop'}:
                raise ValueError('Native trailing action must be speech or termination')
            result.append(dict(trailing))
    return result


class LiveL1:
    def __init__(self, episode, model, output, *, window_s=10):
        self.probe = L1Probe(episode, model, output, window_s=window_s)
        self.pending = asyncio.Queue(maxsize=1)
        self.send_event = None
        self.output = Path(output)

    async def after_action(self, turn, work_id):
        self.probe.action_completed(gui_action_count(turn.action))
        if self.probe.due:
            if self.send_event is None:
                raise RuntimeError('L1 native input transport has not been bound')
            await self.send_event()

    async def enqueue(self):
        receipt = asyncio.get_running_loop().create_future()
        await self.pending.put(receipt)
        await asyncio.wait_for(asyncio.shield(receipt), 180)

    def take(self):
        try:
            return self.pending.get_nowait()
        except asyncio.QueueEmpty:
            return None

    def finish(self, *, error=None, native_complete=True):
        self.probe.close_window(error=error, native_complete=native_complete)
        result = self.probe.evaluate()
        atomic_json(self.output / 'l1_result.json', result)
        return result


def live_l1(episode, model, output, args):
    return LiveL1(episode, model, output, window_s=getattr(args, 'l1_window', 10)) if episode.get('level') == 'L1' else None


def read_audio(path):
    """The same PCM16, 16 kHz input used by the native speech runners."""
    import math
    import numpy as np
    import soundfile as sf
    from scipy.signal import resample_poly
    path = Path(path)
    samples, rate = sf.read(path, dtype='float32')
    if samples.ndim > 1:
        samples = samples.mean(axis=1)
    if rate != 16000:
        divisor = math.gcd(rate, 16000)
        samples = resample_poly(samples, 16000 // divisor, rate // divisor)
    return (np.clip(samples, -1, 1) * 32767).astype('<i2').tobytes(), hashlib.sha256(path.read_bytes()).hexdigest()
