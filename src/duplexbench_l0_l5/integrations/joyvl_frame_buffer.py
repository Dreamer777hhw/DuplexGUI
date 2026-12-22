"""Bounded GUI input lane, following Venus's timestamped media buffers.

Capture owns publication; one inference consumer owns ordered delivery.
This is client input scheduling, not a replacement for upstream session logic.
"""
import asyncio
from collections import deque
from dataclasses import dataclass
import time


@dataclass(frozen=True)
class CapturedFrame:
    sequence: int
    captured_ns: int
    url: str


class FrameBuffer:
    def __init__(self, max_frames=8, max_bytes=16 * 1024 * 1024, retention_s=8):
        self.max_frames = max_frames
        self.max_bytes = max_bytes
        self.retention_ns = int(retention_s * 1e9)
        self.pending = deque()
        self.bytes = 0
        self.dropped = []
        self.high_water = 0
        self.changed = asyncio.Event()
        self.error = None

    def _prune(self, now_ns):
        while self.pending and (
            len(self.pending) > self.max_frames or self.bytes > self.max_bytes
            or now_ns - self.pending[0].captured_ns > self.retention_ns
        ):
            frame = self.pending.popleft()
            self.bytes -= len(frame.url)
            self.dropped.append(frame.sequence)

    def publish(self, frame):
        self.pending.append(frame)
        self.bytes += len(frame.url)
        self._prune(frame.captured_ns)
        self.high_water = max(self.high_water, len(self.pending))
        self.changed.set()

    def fail(self, error):
        self.error = error
        self.changed.set()

    async def take(self):
        while True:
            if self.error is not None:
                raise self.error
            self._prune(time.monotonic_ns())
            if self.pending:
                frame = self.pending.popleft()
                self.bytes -= len(frame.url)
                return frame
            self.changed.clear()
            await self.changed.wait()
