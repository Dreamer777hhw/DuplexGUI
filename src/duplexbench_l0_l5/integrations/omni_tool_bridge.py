"""Native function calls dispatched through Venus's frontend-neutral harness.

Only completed native calls are admitted. Speech/text is never interpreted as
a tool call. The original call ID fences each result returned to the model.
"""
from __future__ import annotations

import asyncio
from dataclasses import asdict
import json
import time

GUI_TOOL = {
    'type': 'function',
    'name': 'execute_gui_task',
    'description': 'Execute a task in the connected GUI workspace using the background GUI agent.',
    'parameters': {
        'type': 'object',
        'properties': {'objective': {'type': 'string', 'description': 'The complete GUI task and user constraints.'}},
        'required': ['objective'],
        'additionalProperties': False,
    },
}


class OmniToolBridge:
    def __init__(self, owner, session_id):
        self.owner = owner
        self.harness = owner.delegate_harness
        self.session_id = session_id
        self.calls = {}
        self.events = []
        self._lock = asyncio.Lock()

    async def open(self):
        await self.harness.open_session(self.session_id)

    async def admit(self, *, call_id, name, arguments):
        if not isinstance(call_id, str) or not call_id:
            raise ValueError('native call_id is required')
        if name != GUI_TOOL['name']:
            raise ValueError('unregistered GUI tool')
        payload = json.loads(arguments) if isinstance(arguments, str) else arguments
        if not isinstance(payload, dict) or set(payload) != {'objective'}:
            raise ValueError('tool arguments must contain only objective')
        objective = payload['objective']
        if not isinstance(objective, str) or not objective.strip():
            raise ValueError('tool objective must be nonempty')
        async with self._lock:
            if call_id in self.calls:
                previous = self.calls[call_id]
                if previous['objective'] != objective:
                    raise ValueError('call ID reused with different arguments')
                return previous['work_id']
            work_id = await self.harness.submit_delegate(self.session_id, objective)
            self.calls[call_id] = {'work_id': work_id, 'objective': objective}
            self.events.append({'kind': 'native_call_admitted', 'call_id': call_id, 'work_id': work_id, 'monotonic_ns': time.monotonic_ns()})
            return work_id

    async def admit_voicechat_event(self, event):
        if event.get('type') != 'response.function_call_arguments.done':
            return None
        return await self.admit(call_id=event.get('call_id'), name=event.get('name'), arguments=event.get('arguments'))

    async def next_result(self, timeout_s=180):
        result = await self.harness.next_delegate_result(self.session_id, timeout_s=timeout_s)
        call_id = next((cid for cid, call in self.calls.items() if call['work_id'] == result.work_id), None)
        if call_id is None:
            raise RuntimeError('result has no matching native call')
        self.events.append({'kind': 'backend_result_ready', 'call_id': call_id, 'work_id': result.work_id, 'status': result.status, 'monotonic_ns': time.monotonic_ns()})
        # The returned payload preserves failure/partial status; no success rewrite.
        return call_id, json.dumps(asdict(result), ensure_ascii=False)

    async def return_voicechat_result(self, client, call_id, output):
        event_id = await client.send({'type': 'conversation.item.create', 'item': {'type': 'function_call_output', 'call_id': call_id, 'output': output}})
        self.events.append({'kind': 'feedback_submitted', 'call_id': call_id, 'event_id': event_id, 'monotonic_ns': time.monotonic_ns()})
        return event_id

    @staticmethod
    def qwen_tool_message(call_id, output):
        return {'role': 'tool', 'tool_call_id': call_id, 'content': output}
