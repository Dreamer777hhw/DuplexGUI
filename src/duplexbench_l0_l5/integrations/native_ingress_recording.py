"""Opt-in, lossless outgoing duplex messages for exact diagnostic replay.

Transport return is not model acceptance: correlate these records with native
input consumption receipts. Recording never changes the message or retries it.
"""
import json
from pathlib import Path
import time


class NativeIngressRecording:
    def __init__(self, client, output):
        self.client = client
        self.original = client.send
        self.path = Path(output)/'native_ingress.jsonl'
        self.stream = self.path.open('x')
        self.sequence = 0
        self.closed = False
        self.wrapper = self.send
        client.send = self.wrapper

    def _record(self, kind, sequence, **details):
        self.stream.write(json.dumps(dict(kind=kind, sequence=sequence,
                                         monotonic_ns=time.monotonic_ns(), **details),
                                     ensure_ascii=False)+'\n')
        self.stream.flush()

    async def send(self, message):
        sequence = self.sequence
        self.sequence += 1
        self._record('send_attempt', sequence, message=message)
        try:
            result = await self.original(message)
        except BaseException as exc:
            self._record('send_failed', sequence, error=repr(exc))
            raise
        self._record('send_returned', sequence)
        return result

    def close(self):
        if not self.closed:
            if self.client.send is self.wrapper:
                self.client.send = self.original
            self.stream.close()
            self.closed = True
