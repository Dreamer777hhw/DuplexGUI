"""Receipts from native observer input consumption, independent of task labels."""
import base64
import queue
import threading
import time
import inspect
import sys


class MossIngress:
    """Observe the original prompt/output queues without changing their values."""
    def __init__(self,session):
        self.session=session
        self.accepted_seq=0
        self.consumed_seq=0
        self.received_ns=None
        self.consumed_ns=None
        self.accepted_frame_seq=0
        self.consumed_frame_seq=0
        self.last_output_frame_seq=0
        self._lock=threading.Lock()
        self._tags=queue.Queue()
        sampler=inspect.unwrap(session.model._real_time_sample)
        sample_code=getattr(sampler,'__func__',sampler).__code__
        prompt_get=session._prompt_queue.get_nowait
        frame_get=session._frame_queue.get_nowait
        output_put=session._output_queue.put
        def consumed():
            value=prompt_get()
            with self._lock:
                self.consumed_seq+=1
                self.consumed_ns=time.monotonic_ns()
            return value
        def produced(value,*args,**kwargs):
            with self._lock:sequence=self.consumed_seq;frame_sequence=self.consumed_frame_seq
            # The native runtime also inserts <silence> at a new prompt's
            # boundary. Only tokens emitted by the sampler are model choices.
            generated=sys._getframe(1).f_code is sample_code
            self._tags.put((sequence,time.monotonic_ns(),generated,frame_sequence))
            return output_put(value,*args,**kwargs)
        def consumed_frame():
            value=frame_get()
            with self._lock:self.consumed_frame_seq+=1
            return value
        session._prompt_queue.get_nowait=consumed
        session._frame_queue.get_nowait=consumed_frame
        session._output_queue.put=produced

    def push(self,image,timestamp,event=None):
        if event:
            self.received_ns=time.monotonic_ns()
            self.session.push_prompt_frame(event,image,timestamp=timestamp,drop_oldest=False)
            self.accepted_seq+=1
        else:
            self.session.push_frame(image,timestamp=timestamp,drop_oldest=False)
        self.accepted_frame_seq+=1

    def poll(self):
        text=self.session.poll_output(timeout=.05)
        if text is None:return None
        try:sequence,produced_ns,generated,frame_sequence=self._tags.get_nowait()
        except queue.Empty:raise RuntimeError('native MOSS output has no input consumption receipt')
        self.last_output_frame_seq=frame_sequence
        return text,sequence,produced_ns,generated


def prefill_minicpm(session,image,texts):
    """Native TEXT ingress yields logits after the user turn, not before it.

In the model's mixed VISION+text path, pending_logits are captured from the image
before text embeddings are appended. Separate native prefill units preserve
ordering and make the following decode depend on the complete new user input.
"""
    receipts=[session.streaming_prefill(frame_list=[image])]
    if texts:receipts.append(session.streaming_prefill(text_list=texts))
    if any(not isinstance(r,dict) or r.get('success') is not True for r in receipts):
        raise RuntimeError('native MiniCPM prefill rejected an input unit')
    return receipts


class MiniCPMVoice:
    """Match PCM packets to the native audio frontend after vision-only history."""

    INPUT_RATE = 16000
    OUTPUT_RATE = 24000

    def __init__(self, session):
        self.session = session
        self.audio_units = 0

    def prefill(self, image, texts, pcm16_b64):
        if pcm16_b64 is None:
            return prefill_minicpm(self.session, image, texts)

        import numpy as np

        session = self.session
        audio = base64.b64decode(pcm16_b64, validate=True)
        stride = session.CHUNK_MS * self.INPUT_RATE // 1000
        if not audio or len(audio) % 2 or len(audio) > stride * 2:
            raise ValueError('Expected 16 kHz mono PCM16 of at most one native audio chunk')
        if session.SAMPLE_RATE != self.INPUT_RATE or len(session.audio_buffer):
            raise RuntimeError('MiniCPM audio format or packet boundary changed')
        samples = np.frombuffer(audio, dtype='<i2').astype(np.float32) / 32768
        chunk_size = session.processor.get_streaming_chunk_size()
        minimum = int(session.FIRST_CHUNK_MS * self.INPUT_RATE / 1000) if not self.audio_units else stride
        left_pad = max(0, chunk_size - stride)
        right_pad = chunk_size - left_pad - len(samples) + max(0, minimum - chunk_size)
        if right_pad < 0:
            raise RuntimeError('MiniCPM audio processor would truncate the packet')
        native_waveform = np.pad(samples, (left_pad, right_pad))

        receipts = []
        if texts:
            receipts.append(session.streaming_prefill(text_list=texts))
            self._check(receipts[-1])

        # Vision-only units advance the native timeline but do not initialize
        # the audio processor. Use its own chunk index inside audio prefill and
        # keep the visible unit clock consistent for native generation.
        timeline = session.audio_chunk_idx
        session.audio_chunk_idx = self.audio_units
        try:
            receipt = session.streaming_prefill(frame_list=[image], audio_waveform=native_waveform)
            self._check(receipt)
            expected_tail = max(0, minimum - chunk_size)
            if len(session.audio_buffer) != expected_tail or np.any(session.audio_buffer):
                raise RuntimeError('MiniCPM did not consume the complete audio packet')
            # The checkpoint's minimum first chunk is slightly larger than its
            # aligned analysis window. Only discard our trailing padding.
            session.audio_buffer = session.audio_buffer[:0]
            self.audio_units += 1
        finally:
            session.audio_chunk_idx = timeline + 1
        return [*receipts, receipt]

    @staticmethod
    def _check(receipt):
        if not isinstance(receipt, dict) or receipt.get('success') is not True:
            raise RuntimeError(f'native MiniCPM prefill rejected an input unit: {receipt}')

    @classmethod
    def audio_chunks(cls, result):
        if result.get('is_listen') or result.get('audio_waveform') is None:
            return []
        import numpy as np

        waveform = np.asarray(result['audio_waveform'])
        if waveform.ndim != 1 or not np.all(np.isfinite(waveform)):
            raise RuntimeError('MiniCPM returned invalid mono playback PCM')
        if not waveform.size:
            return []
        pcm = np.clip(np.rint(waveform * 32768), -32768, 32767).astype('<i2')
        return [dict(pcm16_b64=base64.b64encode(pcm.tobytes()).decode('ascii'),
                     sample_rate_hz=cls.OUTPUT_RATE, output_index=0)]
