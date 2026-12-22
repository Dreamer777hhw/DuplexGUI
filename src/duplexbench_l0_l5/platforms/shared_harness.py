"""Controlled GUI task lanes on the upstream Venus frontend-neutral runtime.

The existing agents own their model prompts and environment loops. This layer
owns task admission, revisions, execution fences and deterministic feedback.
It never interprets user text, routes with an LLM, or polishes model output.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
import threading
import time
import uuid
from weakref import WeakValueDictionary

from ..vendor.realtime_venus.harness.core.config import HarnessConfig
from ..vendor.realtime_venus.harness.core.harness import DelegateHarness
from ..vendor.realtime_venus.harness.core.models import (
    BackendResponse, ContextSnapshot, DelegateRequest, ResponseMode,
)

_SESSIONS = WeakValueDictionary()


def dispatch_registered(action, callback):
    """Final environment boundary for BrowserGym's prepared actions."""
    session_id = action.get('_shared_harness_session')
    if not session_id:
        return callback()
    owner = _SESSIONS.get(session_id)
    if owner is None:
        raise StaleAction('action session has closed')
    return owner.dispatch(ActionLease(**action['_shared_harness_lease']), callback)


class StaleAction(RuntimeError):
    """An action belongs to a stopped, revised, or paused execution."""


@dataclass(frozen=True)
class ActionLease:
    work_id: str
    generation: int


class _GuiBackend:
    def __init__(self):
        self.results = {}

    async def execute(self, request, context):
        future = self.results.setdefault(request.work_id, asyncio.get_running_loop().create_future())
        try:
            return await future
        finally:
            self.results.pop(request.work_id, None)

    async def plan(self, *args):
        raise AssertionError('controlled GUI profile must never call an LLM planner')

    async def oralize(self, *args):
        raise AssertionError('controlled GUI profile must never polish results')

    async def aclose(self):
        for future in self.results.values():
            if not future.done():
                future.cancel()


class SharedGuiHarness:
    """One GUI writer per environment, with an independent async lifecycle.

    ``dispatch`` holds the same lock as cancel/update until the environment
    callback returns. Cancellation invalidates queued leases immediately, then
    waits for any already submitted action. In-flight HTTP calls may continue;
    their results cannot acquire a valid dispatch lease afterwards.
    """

    def __init__(self, *, session_id=None, backend_model='existing-qwen-gui', timeout_s=1800):
        self.session_id = session_id or 'gui-' + uuid.uuid4().hex
        self.backend_model = backend_model
        self.events = []
        self._lock = threading.RLock()
        self._state_lock = threading.RLock()
        self._generation = 0
        self._work_id = None
        self._paused = False
        self._closed = False
        self._states = {}
        self._feedback = []
        self._workers = ThreadPoolExecutor(max_workers=4, thread_name_prefix='gui-model')
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True, name='gui-harness')
        self._thread.start()
        config = HarnessConfig()
        self.config = replace(config,
            default_backend='fixed-qwen-gui',
            default_identity='benchmark',
            delegate=replace(config.delegate, default_routing_locked=True,
                default_response_mode=ResponseMode.SINGLE_STAGE, oralization_enabled=False,
                request_timeout_s=timeout_s, slow_api_notice_after_s=timeout_s,
                result_ttl_ms=3_600_000, max_query_chars=32000, max_result_chars=32000),
            result_management=replace(config.result_management, enabled=False))
        self._backend = _GuiBackend()
        self._harness = DelegateHarness(config=self.config, backend=self._backend,
            event_listener=lambda event: self._record('venus', **asdict(event)))
        self._call(self._harness.open_session(self.session_id))
        _SESSIONS[self.session_id] = self

    def _call(self, coroutine):
        return asyncio.run_coroutine_threadsafe(coroutine, self._loop).result(timeout=60)

    def _record(self, event, **data):
        with self._state_lock:
            self.events.append({'event': event, 'monotonic_ns': time.monotonic_ns(), **data})

    def start(self, query, *, native_query='', user_messages=()):
        if not query.strip():
            raise ValueError('task must not be empty')
        with self._lock:
            if self._closed:
                raise RuntimeError('harness closed')
            if self._work_id is not None:
                self._invalidate('superseded')
            self._generation += 1
            work_id = uuid.uuid4().hex
            self._work_id = work_id
            self._paused = False
            self._states[work_id] = 'running'
            now = time.time_ns() // 1_000_000
            snapshot = ContextSnapshot(self.session_id, uuid.uuid4().hex, now, self._generation,
                (), (), (), '', now)
            request = DelegateRequest(work_id, self.session_id, query, snapshot, now,
                now + 3_600_000, 'fixed-qwen-gui', model_name=self.backend_model,
                routing_locked=True, response_mode=ResponseMode.SINGLE_STAGE)
            self._call(self._harness.submit_request(request))
            self._record('task_started', work_id=work_id, generation=self._generation,
                query=query, native_query=native_query, user_messages=list(user_messages))
            return ActionLease(work_id, self._generation)

    def pause(self):
        with self._state_lock:
            self._paused = True
            self._record('execution_paused', work_id=self._work_id)

    def lease(self):
        with self._state_lock:
            if self._work_id is None or self._paused or self._closed:
                return None
            return ActionLease(self._work_id, self._generation)

    def active_lease(self):
        """Task identity remains addressable while execution is paused."""
        with self._state_lock:
            if self._work_id is None or self._closed:
                return None
            return ActionLease(self._work_id, self._generation)

    def _current(self, lease):
        return lease is not None and lease == self.lease()

    def run_model(self, lease, callback):
        if not self._current(lease):
            raise StaleAction('model request has no current task')
        future = self._workers.submit(callback)
        self._record('model_started', work_id=lease.work_id)
        # Do not hold the action lock: cancellation can invalidate this result.
        while True:
            try:
                value = future.result(timeout=0.1)
                break
            except FutureTimeout:
                if not self._current(lease):
                    future.cancel()
                    self._record('model_result_discarded', work_id=lease.work_id,
                        request_may_still_be_running=True)
                    raise StaleAction('task changed during model inference')
        if not self._current(lease):
            self._record('model_result_discarded', work_id=lease.work_id)
            raise StaleAction('task changed during model inference')
        self._record('model_returned', work_id=lease.work_id)
        return value

    @contextmanager
    def action_scope(self, lease):
        with self._lock:
            if not self._current(lease):
                self._record('action_rejected', work_id=getattr(lease, 'work_id', None))
                raise StaleAction('action belongs to an inactive task')
            self._record('action_submitted', work_id=lease.work_id, generation=lease.generation)
            try:
                yield
            except BaseException as exc:
                self._record('action_failed', work_id=lease.work_id, error=str(exc))
                raise
            else:
                self._record('action_finished', work_id=lease.work_id)

    def dispatch(self, lease, callback):
        try:
            with self.action_scope(lease):
                return callback()
        except StaleAction:
            raise
        except Exception as exc:
            self.complete(lease, str(exc), status='failed')
            raise

    def _invalidate(self, status):
        work_id = self._work_id
        if work_id is None:
            return
        self._work_id = None
        self._generation += 1
        self._states[work_id] = status
        self._call(self._harness.cancel_request(self.session_id, work_id))
        self._record('task_' + status, work_id=work_id)

    def cancel(self, *, reason='native_cancel'):
        # Invalidate before waiting for dispatch lock, preventing new actions
        # from entering behind an already running environment operation.
        with self._state_lock:
            self._paused = True
            self._record('cancel_requested', work_id=self._work_id, reason=reason)
        with self._lock:
            self._invalidate('cancelled')
            self._record('cancel_acknowledged', reason=reason)

    def complete(self, lease, raw_output, *, status='completed'):
        with self._lock:
            if not self._current(lease):
                self._record('completion_discarded', work_id=lease.work_id)
                return False
            async def finish():
                future = self._backend.results.setdefault(lease.work_id, self._loop.create_future())
                future.set_result(BackendResponse(str(raw_output), 'fixed-qwen-gui', self.backend_model, 0))
                return await self._harness.next_delegate_result(self.session_id, timeout_s=10)
            result = self._call(finish())
            if result.work_id != lease.work_id:
                raise RuntimeError('feedback work ID mismatch')
            if result.status != 'completed' or result.raw_text != str(raw_output):
                raise RuntimeError('upstream pipeline failed: ' + repr(result))
            feedback = {'work_id': lease.work_id, 'generation': lease.generation,
                'status': status, 'raw_output': str(raw_output), 'harness_status': result.status}
            self._feedback.append(feedback)
            self._states[lease.work_id] = status
            self._work_id = None
            self._record('execution_completed', **feedback)
            return True

    def feedback(self):
        with self._state_lock:
            result, self._feedback = self._feedback, []
            return result

    def snapshot(self):
        with self._state_lock:
            return {'profile': 'fixed-gui-no-planner-no-polish',
                'upstream_commit': 'e53ae8d5bde92b30364b26f2e4c13c9db7a8ffea',
                'states': dict(self._states), 'events': list(self.events),
                'pending_feedback': list(self._feedback)}

    def close(self):
        if self._closed:
            return
        self.cancel(reason='session_close')
        self._call(self._harness.aclose())
        self._closed = True
        self._workers.shutdown(wait=False, cancel_futures=True)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)
        self._loop.close()
