"""Expose the existing Qwen GUI executor to upstream OpenAIDelegationBridge.

This is an HTTP interface adapter, not a task scheduler or frontend runtime.
One process owns one GUI environment; Playwright calls stay on its owner thread.
"""
from __future__ import annotations
import asyncio
from concurrent.futures import ThreadPoolExecutor
import copy
from collections import deque
from contextlib import asynccontextmanager
import time
import uuid
from fastapi import FastAPI, HTTPException, Request


class GuiEndpoint:
    def __init__(self, *, environment_factory, agent_factory, task, max_steps=20, after_action=None):
        if max_steps < 1:
            raise ValueError('positive GUI step budget required')
        self.environment_factory, self.agent_factory = environment_factory, agent_factory
        self.task = copy.deepcopy(task)
        self.max_steps = max_steps
        self.environment = None
        self.observation = None
        self._gui = ThreadPoolExecutor(max_workers=1, thread_name_prefix='joyvl-gui')
        self._models = ThreadPoolExecutor(max_workers=1, thread_name_prefix='joyvl-qwen')
        self._lane = asyncio.Lock()
        self._active = set()
        self.closed = False
        self.events = []
        self.after_action = after_action
        self._messages = {}
        self._agents = {}
        self._query_snapshots = {}
        self._query_observations = {}
        self.gui_actions_count = 0

    async def send_user_message(self, text, *, execution_id):
        if not isinstance(text,str) or not text.strip() or execution_id not in self._messages:
            return False
        self._messages[execution_id].append({'event_id':uuid.uuid4().hex,'text':text,'payload':{'text':text},'modality':'text'})
        self.record('user_message_accepted',request_id=execution_id,text=text)
        return True

    async def query(self, instruction, *, execution_id):
        from .gui_query import run_query, snapshot_agent
        agent = self._agents.get(execution_id)
        if agent is not None and hasattr(agent,'query_snapshot'):
            snapshot = await self.gui_call(agent.query_snapshot)
            if self._agents.get(execution_id) is not agent:
                snapshot=self._query_snapshots.get(execution_id)
                agent=None
                if snapshot is None:raise RuntimeError('original GUI query context is unavailable')
        else:
            snapshot = self._query_snapshots.get(execution_id)
            if snapshot is None:
                raise RuntimeError('no completed native model turn available for query')
            snapshot = copy.deepcopy(snapshot) if snapshot.get('kind')!='web_agent' else snapshot_agent(snapshot['agent'])
        observation = copy.deepcopy(self.observation if agent is not None else self._query_observations[execution_id])
        self.record('query_started',request_id=execution_id,instruction=instruction,read_only=True)
        result = await asyncio.to_thread(run_query,snapshot,observation,instruction)
        self.record('query_completed',request_id=execution_id,result=result,read_only=True)
        return result

    @asynccontextmanager
    async def _lease(self,request_id):
        async with self._lane:
            try:
                yield
            finally:
                agent=self._agents.get(request_id)
                if agent:
                    try:
                        if hasattr(agent,'query_snapshot'):
                            self._query_snapshots[request_id]=await self.gui_call(agent.query_snapshot)
                        if request_id in self._query_snapshots:
                            self._query_observations[request_id]=copy.deepcopy(self.observation)
                    except Exception:
                        pass

    def record(self, kind, **details):
        self.events.append({'kind':kind,'monotonic_ns':time.monotonic_ns(),**details})

    def budget_result(self, request_id):
        result='GUI execution stopped at the configured action budget. Task completion is not confirmed.'
        self.record('budget_exhausted',request_id=request_id,result=result,
                    gui_actions=self.gui_actions_count,max_steps=self.max_steps)
        return result

    async def gui_call(self, callback):
        pending = self._gui.submit(callback)
        future = asyncio.wrap_future(pending)
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            if not pending.cancel():
                while not future.done():
                    try: await asyncio.shield(future)
                    except asyncio.CancelledError: continue
                    except Exception: break
                if not future.cancelled(): future.exception()
            raise

    async def initialize(self):
        def init():
            if self.environment is None:
                self.environment = self.environment_factory()
                self.observation = self.environment.reset(self.task,42)
        await self.gui_call(init)

    async def capture(self):
        if hasattr(self.environment, 'capture'):
            return (await self.gui_call(self.environment.capture)).screenshot
        return await self.gui_call(lambda:self.environment.runtime.page.screenshot(type='jpeg',timeout=60000))

    async def execute(self, objective, *, execution_id=None, on_message=None):
        if self.closed: raise RuntimeError('GUI endpoint closed')
        task = asyncio.current_task();self._active.add(task)
        agent = None;inference = None
        request_id = execution_id or uuid.uuid4().hex
        self._messages[request_id] = deque()
        try:
            async with self._lease(request_id):
                if self.closed: raise RuntimeError('GUI endpoint closed')
                await self.initialize()
                if self.gui_actions_count>=self.max_steps:
                    return self.budget_result(request_id)
                agent=self.agent_factory();agent.start({**self.task,'intent':objective})
                self._agents[request_id] = agent
                native_step = getattr(agent, 'interacts_with_environment', False)
                self.record('started',request_id=request_id,objective=objective)
                for step in range(self.max_steps*4):
                    if self.gui_actions_count>=self.max_steps:
                        break
                    self.record('model_started',request_id=request_id,step=step)
                    pending_events = tuple(self._messages[request_id])
                    self._messages[request_id].clear()
                    if native_step:
                        # Android's original Qwen L0 agent owns the whole step,
                        # including device effects. Keep it on the GUI lane and
                        # wait for an admitted step before acknowledging cancel.
                        def run_native():
                            self.record('action_submitted',request_id=request_id,step=step,
                                        native_agent=True)
                            try:
                                return agent.act(self.observation,pending_events)
                            finally:
                                self.record('action_finished',request_id=request_id,step=step)
                        turn=await self.gui_call(run_native)
                        from ..l1_execution import gui_action_count
                        self.gui_actions_count += gui_action_count(turn.action)
                    else:
                        inference=self._models.submit(agent.act,self.observation,pending_events)
                        turn=await asyncio.shield(asyncio.wrap_future(inference))
                        if hasattr(agent,'executor'):
                            from .gui_query import snapshot_agent
                            self._query_snapshots[request_id]=snapshot_agent(agent)
                    if pending_events:
                        self.record('user_message_delivered',request_id=request_id,events=pending_events)
                    self.record('model_returned',request_id=request_id,step=step,action=turn.action,raw_output=turn.raw_output)
                    name = turn.action.get('action',turn.action.get('action_type',''))
                    if name in {'respond','message_user','ask_user','answer'}:
                        message = turn.action.get('message') or turn.action.get('text') or turn.raw_output
                        self.record('backend_message',request_id=request_id,message=message)
                        if on_message:await on_message(message)
                        if hasattr(self.environment,'finish_after_reply') and await self.gui_call(self.environment.finish_after_reply):
                            self.record('completed',request_id=request_id,result=message,joint_completion_verified=True)
                            return message
                        continue
                    if turn.action.get('action')=='stop':
                        if turn.action.get('status') in {'failed','failure','fail'}:
                            result=turn.raw_output or turn.action.get('message') or 'The GUI agent reported task failure.'
                            self.record('model_failed',request_id=request_id,result=result)
                            return result
                        result=turn.raw_output or turn.action.get('message') or 'GUI task completed'
                        self.record('completed',request_id=request_id,result=result)
                        return result
                    if native_step:
                        if self.after_action:
                            await self.after_action(turn, request_id)
                        continue
                    if turn.action.get('action') == 'native':
                        # Expose real desktop dispatch boundaries within a native
                        # multi-action model response, without replaying actions.
                        from ..contracts import AgentTurn
                        from ..l1_execution import execution_actions, gui_action_count
                        for single in execution_actions(turn.action):
                            if single['action']=='stop':
                                failed=single.get('status') in {'failed','failure','fail'}
                                self.record('model_failed' if failed else 'completed',request_id=request_id,result=turn.raw_output)
                                return turn.raw_output
                            if single['action']=='respond':
                                message=single.get('message') or turn.raw_output
                                self.record('backend_message',request_id=request_id,message=message)
                                if on_message:await on_message(message)
                                continue
                            if single['action']=='wait':
                                single={'action':'native','commands':['WAIT']}
                            if gui_action_count(single) and self.gui_actions_count>=self.max_steps:
                                return self.budget_result(request_id)
                            def apply_one(action=single):
                                self.record('action_submitted', request_id=request_id, step=step, action=action)
                                try:
                                    return self.environment.step(action)
                                finally:
                                    self.record('action_finished', request_id=request_id, step=step)
                            self.observation, done = await self.gui_call(apply_one)
                            from ..l1_execution import gui_action_count
                            self.gui_actions_count += gui_action_count(single)
                            if self.after_action:
                                await self.after_action(AgentTurn(single, turn.raw_output), request_id)
                            if done:
                                raise RuntimeError('environment stopped without agent success')
                        continue
                    def apply():
                        self.record('action_submitted',request_id=request_id,step=step,action=turn.action)
                        try:
                            return self.environment.step(turn.action)
                        finally:
                            self.record('action_finished',request_id=request_id,step=step)
                    self.observation,done=await self.gui_call(apply)
                    from ..l1_execution import gui_action_count
                    self.gui_actions_count += gui_action_count(turn.action)
                    if self.after_action:
                        await self.after_action(turn, request_id)
                    if done:raise RuntimeError('environment stopped without agent success')
                return self.budget_result(request_id)
        except asyncio.CancelledError:
            self.record('cancel_acknowledged',request_id=request_id)
            raise
        except Exception as exc:
            self.record('failed',request_id=request_id,error=str(exc),error_type=type(exc).__name__);raise
        finally:
            self._active.discard(task)
            self._messages.pop(request_id,None)
            self._agents.pop(request_id,None)
            while len(self._query_snapshots)>32:
                oldest=next(key for key in self._query_snapshots if key not in self._agents)
                self._query_snapshots.pop(oldest,None);self._query_observations.pop(oldest,None)
            if agent:
                if inference and not inference.done():
                    inference.add_done_callback(lambda _:agent.close())
                else: agent.close()

    async def aclose(self):
        self.closed=True
        for task in tuple(self._active): task.cancel()
        if self._active:await asyncio.gather(*self._active,return_exceptions=True)
        try:
            if self.environment:await self.gui_call(self.environment.close)
        finally:
            self._gui.shutdown(wait=True)
            self._models.shutdown(wait=False,cancel_futures=True)


def create_gui_app(endpoint):
    app=FastAPI(title='Existing Qwen GUI executor endpoint')

    @app.post('/v1/chat/completions')
    async def complete(request:Request):
        payload=await request.json()
        messages=[m for m in payload.get('messages',[]) if m.get('role')=='user']
        if not messages:raise HTTPException(400,'delegated objective required')
        content=messages[-1].get('content','')
        text=content if isinstance(content,str) else '\n'.join(p.get('text','') for p in content if p.get('type')=='text')
        # The official bridge places its delegated question in the last text part.
        if isinstance(content,list):
            texts=[p['text'] for p in content if p.get('type')=='text' and p.get('text')]
            text=texts[-1] if texts else ''
        if not text.strip():raise HTTPException(400,'empty delegated objective')
        work=asyncio.create_task(endpoint.execute(text))
        async def disconnected():
            while not work.done():
                if await request.is_disconnected():
                    work.cancel();return
                await asyncio.sleep(.1)
        watcher=asyncio.create_task(disconnected())
        try:
            result=await work
            return {'id':'gui-'+uuid.uuid4().hex,'object':'chat.completion','created':int(time.time()),
                'model':payload.get('model','Qwen3.5-9B'),
                'choices':[{'index':0,'message':{'role':'assistant','content':result},'finish_reason':'stop'}]}
        except Exception as exc:
            # GUI execution failure is a tool result, not a transport error.
            # HTTP 500 makes the bridge SDK repeat an already-executed task.
            return {'id':'gui-'+uuid.uuid4().hex,'object':'chat.completion','created':int(time.time()),
                'model':payload.get('model','Qwen3.5-9B'),
                'choices':[{'index':0,'message':{'role':'assistant','content':
                    'GUI execution failed; completion is not confirmed. Actual execution result: '+str(exc)},'finish_reason':'stop'}]}
        finally:
            watcher.cancel();await asyncio.gather(watcher,return_exceptions=True)
            if not work.done():work.cancel();await asyncio.gather(work,return_exceptions=True)
    return app


def create_app():
    """uvicorn factory for a single existing WebArena GUI environment."""
    from contextlib import asynccontextmanager
    import json
    import os
    from pathlib import Path
    from .factories import BrowserGymEnvironmentAdapter, QwenAgentAdapter
    episode=json.loads(Path(os.environ['JOYVL_GUI_EPISODE']).read_text())
    output=Path(os.environ['JOYVL_GUI_OUTPUT'])
    endpoint=GuiEndpoint(environment_factory=lambda:BrowserGymEnvironmentAdapter(episode,output),
        agent_factory=QwenAgentAdapter,task=episode['base_task'],
        max_steps=int(os.environ.get('JOYVL_GUI_MAX_STEPS','20')))
    app=create_gui_app(endpoint)
    @asynccontextmanager
    async def lifespan(_app):
        try:
            await endpoint.initialize()
            yield
        finally:
            await endpoint.aclose()
            output.mkdir(parents=True,exist_ok=True)
            (output/'gui_endpoint_trace.json').write_text(json.dumps(endpoint.events,ensure_ascii=False,indent=2))
    app.router.lifespan_context=lifespan
    return app
