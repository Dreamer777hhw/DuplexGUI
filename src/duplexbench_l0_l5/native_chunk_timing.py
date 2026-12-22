"""Monotonic transport and execution evidence for native duplex runs."""
from __future__ import annotations

import os
from pathlib import Path
import time

from .l1_native import atomic_json


class NativeChunkTiming:
    def __init__(self, output, model, *, packet_ms):
        self.output = Path(output)
        self.model = model
        self.packet_ms = packet_ms
        self.events = []

    @classmethod
    def enabled(cls, output, model, *, packet_ms=1000):
        if os.environ.get('DUPLEXBENCH_CHUNK_TIMING') == '1':
            return cls(output, model, packet_ms=packet_ms)
        return None

    def record(self, kind, *, at_ns=None, **details):
        self.events.append(dict(kind=kind, at_ns=time.monotonic_ns() if at_ns is None else at_ns,
                                **details))

    def audio_submit(self, sequence, *, source_offset_bytes, source_size_bytes,
                     event_id=None, source_start_ns=None):
        packet_bytes = self.packet_ms * 32
        self.record('audio_submit', sequence=sequence, event_id=event_id,
                    source_start_ns=source_start_ns, sample_rate_hz=16000,
                    source_start_sample=source_offset_bytes // 2,
                    source_samples=max(0, min(packet_bytes, source_size_bytes - source_offset_bytes)) // 2,
                    wire_samples=packet_bytes // 2)

    def gui(self, events):
        for row in events:
            kind = row['kind']
            if kind not in {'started', 'running', 'action_submitted', 'action_finished', 'completed',
                            'model_failed', 'budget_exhausted', 'failed', 'execution_failed',
                            'cancel_acknowledged', 'executor_cancel_acknowledged'}:
                continue
            self.record('gui_' + kind, at_ns=row['monotonic_ns'],
                        **{k: v for k, v in row.items() if k not in {'kind', 'monotonic_ns'}})

    def save(self):
        atomic_json(self.output / 'native_chunk_timing.json', dict(
            schema_version='duplexbench.native_chunk_timing.v1', model=self.model,
            packet_ms=self.packet_ms, clock='time.monotonic_ns',
            events=sorted(self.events, key=lambda row: row['at_ns'])))
