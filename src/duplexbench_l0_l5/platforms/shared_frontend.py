"""Model-neutral event boundary; native adapters retain parsing and inference.

This API accepts only operations already emitted by the model. It has no user
text classifier and does not invent unsupported cancellation or feedback input.
"""
from __future__ import annotations

from dataclasses import dataclass
import json

from .shared_harness import SharedGuiHarness


@dataclass(frozen=True)
class NativeTaskEvent:
    operation: str
    query: str = ''
    work_id: str | None = None
    raw_output: str = ''


class ControlledFrontendBridge:
    def __init__(self, harness: SharedGuiHarness, *, inject_feedback=None):
        self.harness = harness
        # Adapter returns True only once its native model interface accepts
        # this structured feedback. False means defer to a legal boundary.
        self.inject_feedback = inject_feedback
        self._pending = []

    def apply(self, event: NativeTaskEvent):
        self.harness._record('native_task_event', operation=event.operation,
            query=event.query, requested_work_id=event.work_id, raw_output=event.raw_output)
        if event.operation == 'start':
            if self.harness.active_lease() is not None:
                raise ValueError('one GUI writer: use update or cancel the current task first')
            return self.harness.start(event.query, native_query=event.query)
        lease = self.harness.active_lease()
        if lease is None or event.work_id != lease.work_id:
            raise ValueError('operation must identify the active task')
        if event.operation == 'update':
            return self.harness.start(event.query, native_query=event.query)
        if event.operation == 'cancel':
            self.harness.cancel(reason='native_model_event')
            return None
        raise ValueError('unsupported native task operation: ' + event.operation)

    def deliver_feedback(self):
        self._pending.extend(self.harness.feedback())
        delivered = []
        if self.inject_feedback is None:
            return delivered
        while self._pending:
            payload = self._pending[0]
            # Stable mechanical serialization; no model-generated polishing.
            text = json.dumps(payload, ensure_ascii=False, sort_keys=True)
            if self.inject_feedback(text) is not True:
                break
            self.harness._record('feedback_accepted_by_frontend', **payload)
            delivered.append(self._pending.pop(0))
        return delivered
