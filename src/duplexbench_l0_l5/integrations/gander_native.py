"""Reuse Gander's task protocol and Gateway with the existing GUI executor."""
from __future__ import annotations

import asyncio
import json
import os
import hashlib
from dataclasses import replace
from pathlib import Path
import sys
import uuid

ROOT = Path(__file__).resolve().parents[4]
NATIVE = ROOT / 'third_party/Omni-Interaction-Agent'
for directory in (NATIVE / 'minicpm_ft', NATIVE / 'gander_runtime'):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

from mcpmft.prompts import GANDER_DUPLEX_SYSTEM_PROMPT
from mcpmft.tool_protocol import ensure_lean_task_tools
from gander_runtime.coordination import BackendCapabilities, DonePayload, TurnEnvelope, WorkerEvent, UpdatePayload
from gander_runtime.gateway import GanderGateway, ProviderRegistry
from gander_runtime.lean_realtime import TaskToolHandler, worker_delivery_response
from gander_runtime.supervision import TaskLedger

from .backend_feedback import explicit_backend_feedback


class ContextChannel:
    """Recover context messages that the server explicitly rejected before appending."""

    def __init__(self, send, epoch, record):
        self.send = send
        self.epoch = epoch
        self.record = record
        self.pending = {}
        self.retries = []

    async def append(self, context):
        context = {**context, 'epoch': self.epoch()}
        self.pending[context['event_id']] = dict(context=context, retries=0, awaiting_epoch=False)
        await self.send({'type': 'input.context.append', 'context': context})

    async def observe(self, raw):
        payload = raw.get('event', {}) if raw.get('type', '').startswith('duplex.') else raw
        if payload.get('type') in {'input.context.appended', 'input.context.replaced', 'input.context.applied'}:
            self.pending.pop(payload.get('event_id'), None)
        if payload.get('type') in {'input.context.snapshot', 'input.context.replaced'}:
            for pending in list(self.pending.values()):
                if pending['awaiting_epoch'] and self.epoch() > pending['context']['epoch']:
                    await self._retry_epoch(pending)
        if raw.get('type') != 'error':
            return False

        error = raw.get('error', {})
        pending = self.pending.get(error.get('event_id'))
        if pending is None:
            return False
        if error.get('code') == 'gander_context_limit' and str(error.get('message', '')).startswith('Context input exceeds '):
            return await self._retry_public_feedback(pending)
        if error.get('code') != 'stale_context_epoch' or pending['retries'] >= 3:
            return False
        if self.epoch() > pending['context']['epoch']:
            await self._retry_epoch(pending)
        else:
            # Ask for the authoritative epoch if the rejection preceded the rollover ACK.
            pending['awaiting_epoch'] = True
            await self.send({'type': 'input.context.get', 'context': {}})
        return True

    async def _retry_epoch(self, pending):
        context, epoch = pending['context'], self.epoch()
        if epoch <= context['epoch'] or pending['retries'] >= 3:
            return
        pending['retries'] += 1
        await self._resend(pending, {**context, 'epoch': epoch},
                           reason='server explicitly rejected stale context before acceptance')

    async def _retry_public_feedback(self, pending):
        context = pending['context']
        output = context.get('output')
        if (pending.get('feedback_projected') or context.get('kind') != 'runtime_event'
                or not isinstance(output, dict) or output.get('type') != 'worker_delivery'):
            return False
        original = output.get('content')
        if not isinstance(original, str) or not original.lstrip().startswith(('<think>', '<action>')):
            return False
        public = explicit_backend_feedback(original)
        if not public or len(public) >= len(original):
            return False

        # The rejected append has no server receipt. Preserve the event and
        # call identifiers, and send only the backend's explicit reply.
        projected = {**context, 'epoch': self.epoch(), 'output': {**output, 'content': public}}
        pending['feedback_projected'] = True
        await self._resend(pending, projected, reason='oversized worker feedback projected to explicit reply',
                           original_sha256=hashlib.sha256(original.encode()).hexdigest(),
                           original_chars=len(original), projected_chars=len(public))
        return True

    async def _resend(self, pending, context, **details):
        self.retries.append(dict(event_id=context['event_id'], old_epoch=pending['context']['epoch'],
                                 new_epoch=context['epoch'], **details))
        pending.update(context=context, awaiting_epoch=False)
        self.record(self.retries)
        await self.send({'type': 'input.context.append', 'context': context})


class _GuiRun:
    def __init__(self, gui, request, output):
        self.gui, self.request = gui, request
        self.output = output
        self.session_id = request.run_id
        self.pending = None
        self._events = asyncio.Queue()
        self._queries = set()
        self._sequence = 0

    def event(self, kind, payload):
        request = self.request
        if os.environ.get('DUPLEXBENCH_BACKEND_FEEDBACK_REVISION') == 'explicit_reply_v1':
            field = 'result' if kind == 'done' else 'summary'
            original = getattr(payload, field, None)
            if isinstance(original, str):
                projected = explicit_backend_feedback(original)
                if kind != 'done' and not projected:
                    projected = '[Empty backend reply]'
                payload = replace(payload, **{field: projected})
                with (self.output/'backend_feedback_projection.jsonl').open('a') as stream:
                    stream.write(json.dumps(dict(revision='explicit_reply_v1',
                        task_id=request.task_id,kind=kind,field=field,
                        original_sha256=hashlib.sha256(original.encode()).hexdigest(),
                        original_chars=len(original),projected_chars=len(projected),
                        projected=projected),ensure_ascii=False)+'\n')
        self._sequence += 1
        return WorkerEvent(event_id=uuid.uuid4().hex,owner_id=request.owner_id,
            task_id=request.task_id,project_id=request.project_id,run_id=request.run_id,
            generation=request.generation,seq=self._sequence,type=kind,payload=payload)

    async def events(self):
        request = self.request
        async def on_message(text):
            await self._events.put(UpdatePayload(kind='activity',summary=text))
        options = {'execution_id':request.run_id,'on_message':on_message} if hasattr(self.gui,'send_user_message') else {}
        operation=(self.gui.query(request.instruction,execution_id=request.parent_run_id)
                   if request.kind=='side_query' else self.gui.execute(request.instruction,**options))
        self.pending = asyncio.create_task(operation)
        try:
            while not self.pending.done() or self._queries or not self._events.empty():
                try:
                    payload = await asyncio.wait_for(self._events.get(),.05)
                    yield self.event('update',payload)
                except asyncio.TimeoutError:
                    pass
            result = await self.pending
            status = 'completed'
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            status, result = 'failed', str(exc)
            # Native task delivery must still reach the frontend. Also retain
            # the exception separately so scoring cannot mistake backend
            # infrastructure failure for a valid, unsuccessful model run.
            with (self.output / 'native_worker_errors.jsonl').open('a') as log:
                log.write(json.dumps({'task_id': request.task_id,
                    'error_type': type(exc).__name__, 'error': str(exc)}, ensure_ascii=False)+'\n')
        yield self.event('done',DonePayload(status=status,result=result))

    async def send(self, message):
        if message.mode == 'update':
            return await self.gui.send_user_message(message.instruction,execution_id=self.request.run_id)
        if message.mode == 'query':
            async def answer():
                try:
                    result = await self.gui.query(message.instruction,execution_id=self.request.run_id)
                except Exception as exc:
                    result = 'Read-only backend query failed: '+str(exc)
                await self._events.put(UpdatePayload(kind='activity',summary=result))
            job = asyncio.create_task(answer())
            self._queries.add(job)
            job.add_done_callback(self._queries.discard)
            return True
        return False

    async def cancel(self, request_id):
        for job in tuple(self._queries):job.cancel()
        await asyncio.gather(*self._queries,return_exceptions=True)
        if self.pending is None or self.pending.done():
            return True
        self.pending.cancel()
        await asyncio.gather(self.pending, return_exceptions=True)
        return True

    async def close(self):
        await self.cancel('close')
        for job in tuple(self._queries):job.cancel()
        await asyncio.gather(*self._queries,return_exceptions=True)


class _GuiProject:
    def __init__(self, gui, output):
        self.gui, self.output = gui, output

    async def start(self, request, control):
        with (self.output / 'native_worker_requests.jsonl').open('a') as log:
            log.write(json.dumps({'task_id': request.task_id, 'run_id': request.run_id,
                'instruction': request.instruction,
                'original_turn': request.original_turn,
                'source_asr': request.source_turn.final_asr if request.source_turn else None,
                'kind':request.kind,'parent_run_id':request.parent_run_id}, ensure_ascii=False)+'\n')
        return _GuiRun(self.gui, request, self.output)

    async def close(self):
        pass


class _GuiProvider:
    name = 'qwen_gui'
    capabilities = BackendCapabilities(structured_events='native',session='stateless',
        steering='next_turn',side_queries='independent_session',terminal_side_queries='independent_session')

    def __init__(self, gui, output):
        self.gui, self.output = gui, output

    async def open_project(self, project):
        return _GuiProject(self.gui, self.output)

    async def close(self):
        pass


class NativeGanderTasks:
    """Native naming, trusted-turn binding, scheduling, cancellation and delivery."""

    def __init__(self, gui, output, transcript):
        if not isinstance(transcript, str) or not transcript.strip():
            raise ValueError('Gander requires an actual user transcript')
        self.owner_id = 'frontend-l0-' + uuid.uuid4().hex
        self.turn = TurnEnvelope(
            owner_id=self.owner_id, voice_session_id=self.owner_id,
            turn_id=uuid.uuid4().hex, final_asr=transcript)
        self.gateway = GanderGateway(
            None, ProviderRegistry((_GuiProvider(gui, Path(output)),)),
            ledger=TaskLedger(Path(output) / 'native_gander.sqlite'), mode='lean')
        self.handler = TaskToolHandler(self.gateway, self.owner_id, provider_name='qwen_gui')

    async def start(self):
        await self.gateway.start()

    def bind_user_turn(self, transcript):
        """Bind a newly delivered, independently transcribed real user turn."""
        if not isinstance(transcript, str) or not transcript.strip():
            raise ValueError('an actual new user transcript is required')
        self.turn = TurnEnvelope(owner_id=self.owner_id, voice_session_id=self.owner_id,
                                 turn_id=uuid.uuid4().hex, final_asr=transcript)

    @property
    def tools(self):
        return ensure_lean_task_tools(None)

    @property
    def instructions(self):
        return GANDER_DUPLEX_SYSTEM_PROMPT

    @property
    def slate(self):
        return self.handler.system_prompt_slate()

    async def call(self, name, arguments, *, turn=None):
        validated = self.handler.validate_native_tool_call({'name': name, 'arguments': arguments})
        return await self.handler.handle_native_tool_call(validated['name'], validated['arguments'], turn or self.turn)

    async def wait(self, task_ids):
        return await asyncio.gather(*(self.gateway.wait_task(task_id) for task_id in task_ids))

    def deliveries(self, *, include_receipts=False):
        result = []
        while (delivery := self.gateway.delivery.claim(self.owner_id)) is not None:
            payload=worker_delivery_response(self.gateway, delivery)
            result.append({'payload':payload,'task_id':delivery.task_id,'event_id':delivery.event_id}
                          if include_receipts else payload)
            self.gateway.delivery.acknowledge(delivery.delivery_id, delivery.claim_token)
        return result

    async def close(self):
        await self.gateway.close()
        self.gateway.ledger.close()
