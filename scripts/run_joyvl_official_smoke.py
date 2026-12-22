"""Real GUI smoke using upstream JoyVL HTTP app and OpenAIDelegationBridge."""
import asyncio
import argparse
import base64
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import uuid
from importlib.metadata import version
import httpx
import uvicorn
from duplexbench_l0_l5.integrations.joyvl_official import load_official_joyvl
from duplexbench_l0_l5.integrations.joyvl_gui_endpoint import GuiEndpoint,create_gui_app
from duplexbench_l0_l5.integrations.joyvl_frame_buffer import CapturedFrame,FrameBuffer
ROOT=Path(__file__).resolve().parents[2];B=Path(__file__).resolve().parents[1]
os.environ.setdefault('DUPLEXBENCH_EVAL_PYTHON','python3')
os.environ.setdefault('PLAYWRIGHT_BROWSERS_PATH','./local/playwright_browsers')
load_official_joyvl(ROOT/'third_party/vllm-omni-official')
from vllm_omni.experimental.fullduplex.joyvl.serving import server as official
from vllm_omni.experimental.fullduplex.joyvl.serving.config import InteractionConfig
from vllm_omni.experimental.fullduplex.joyvl.decision.prompts import SYSTEM_PROMPTS
from vllm_omni.experimental.fullduplex.joyvl.bridges.backend import OpenAIBackend
from duplexbench_l0_l5.integrations.factories import BrowserGymEnvironmentAdapter,QwenAgentAdapter
from duplexbench_l0_l5.integrations.webarena.worker_instances import config_for_worker
from duplexbench_l0_l5.integrations.frontend_platform import PlatformSession,load_episode
from duplexbench_l0_l5.l1_execution import live_l1

GUI_DELEGATION_POLICY=B/'configs/joyai_gui_delegation_boundary_v2.txt'


class GuiDelegationBridge(official.OpenAIDelegationBridge):
    """Keep upstream delegation, but never retry side-effecting GUI requests."""
    failures = []
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._client.max_retries = 0

    async def poll(self, task_id):
        result = await super().poll(task_id)
        if result.status == 'error':
            self.failures.append(dict(task_id=task_id,error=result.digest))
        return result


def build_interaction_config(gui_port, delegation_boundary_file=GUI_DELEGATION_POLICY, *, request_timeout=300):
    """Extend GUI delegation scope while retaining the official JoyAI protocol."""
    base_prompt=SYSTEM_PROMPTS['default']
    persona='default'
    profile={'base_persona':'default','delegation_policy_file':None,
             'base_prompt_sha256':hashlib.sha256(base_prompt.encode()).hexdigest()}
    if delegation_boundary_file is not None:
        path=Path(delegation_boundary_file)
        policy_bytes=path.read_bytes()
        prompt=base_prompt+'\n\n'+policy_bytes.decode().strip()
        persona='gui_execution_'+hashlib.sha256(prompt.encode()).hexdigest()[:12]
        SYSTEM_PROMPTS[persona]=prompt
        profile.update(delegation_policy_file=str(path.resolve()),
                       delegation_policy_sha256=hashlib.sha256(policy_bytes).hexdigest())
    config=InteractionConfig(main_model='jdopensource/JoyAI-VL-Interaction',
        persona=persona,main_backend_url=os.environ.get('DUPLEXBENCH_JOYAI_BACKEND_URL','http://127.0.0.1:8061/v1'),
        enable_memory=True,keep_qa_history=True,
        summarizer_backend_url=os.environ.get('DUPLEXBENCH_LOCAL_BASE_URL','http://127.0.0.1:8125/v1'),
        summarizer_model='Qwen3.5-9B',delegation_backend_url=f'http://127.0.0.1:{gui_port}/v1',
        delegation_model='Qwen3.5-9B',request_timeout_seconds=request_timeout)
    profile.update(persona=persona,system_prompt_sha256=hashlib.sha256(config.system_prompt.encode()).hexdigest())
    return config,profile


class RecordedBackend(OpenAIBackend):
    calls=[]
    async def generate(self,messages,**kwargs):
        texts=[p.get('text','') for m in messages for p in (m['content'] if isinstance(m['content'],list) else [{'text':m['content']}]) if p.get('type','text')=='text']
        row={'started_ns':time.monotonic_ns(),'model':self.model,'texts':texts,'parameters':kwargs};self.calls.append(row)
        try:
            result=await super().generate(messages,**kwargs);row['output']=result[0];return result
        finally:row['ended_ns']=time.monotonic_ns()

async def main():
    if os.environ.get('DUPLEXBENCH_L5_GUI_BACKEND','qwen') == 'qwen':
        import qwen_agent  # Validate dependencies only for the selected backend.
    parser=argparse.ArgumentParser();parser.add_argument('episode',nargs='?',default='l0:399')
    parser.add_argument('--episode-file',type=Path);parser.add_argument('--output',type=Path,default=B/'outputs/joyvl_official_buffered100_20261014')
    parser.add_argument('--worker-slot',type=int,default=46);parser.add_argument('--l0-only',action='store_true')
    prompt_options=parser.add_mutually_exclusive_group()
    prompt_options.add_argument('--delegation-boundary-file',type=Path,default=GUI_DELEGATION_POLICY)
    prompt_options.add_argument('--official-default-prompt',action='store_true',
                               help='Use the unextended official persona to reproduce earlier runs')
    parser.add_argument('--gui-port',type=int,default=8093)
    parser.add_argument('--max-steps',type=int,default=20)
    parser.add_argument('--timeout',type=float,default=600)
    parser.add_argument('--delegate-timeout',type=float,default=120)
    parser.add_argument('--l1-window',type=float,default=10)
    args=parser.parse_args();eid=args.episode
    out=args.output/eid.replace(':','_');out.mkdir(parents=True,exist_ok=False)
    episode=load_episode(B,eid,args.episode_file);platform=episode['base_task']['platform']
    l1=live_l1(episode,'joyai',out,args)
    if l1:
        l1.send_event=l1.enqueue
        if not l1.probe.applicable:
            l1.finish();return
    config=config_for_worker(json.loads((B/'configs/config.json').read_text()),args.worker_slot)
    os.environ['DUPLEXBENCH_WEBARENA_WORKER_SLOT']=str(args.worker_slot)
    config_path=out/'config.json';config_path.write_text(json.dumps(config,indent=2));os.environ['DUPLEXBENCH_CONFIG']=str(config_path)
    native=PlatformSession(episode,out) if platform!='webarena' else None
    gui=GuiEndpoint(environment_factory=(lambda:native) if native else (lambda:BrowserGymEnvironmentAdapter(episode,out)),
        agent_factory=native.agent_factory if native else QwenAgentAdapter,task=episode['base_task'],max_steps=args.max_steps,
        after_action=l1.after_action if l1 else None)
    runtime_config,prompt_profile=build_interaction_config(args.gui_port,
        None if args.official_default_prompt else args.delegation_boundary_file,
        request_timeout=args.timeout+60)
    (out/'delegation_system_prompt.txt').write_text(runtime_config.system_prompt+'\n')
    (out/'delegation_prompt_profile.json').write_text(json.dumps(prompt_profile,indent=2)+'\n')
    official.OpenAIBackend=RecordedBackend  # instrumentation only; unchanged parent transport
    official.OpenAIDelegationBridge=GuiDelegationBridge
    GuiDelegationBridge.failures=[]
    (out/'delegation_transport.json').write_text(json.dumps(dict(
        request_timeout_seconds=runtime_config.request_timeout_seconds,
        max_retries=0,reason='GUI requests have side effects; outer episode owns cancellation'),indent=2)+'\n')
    app=official.create_app(runtime_config)
    gui_server=uvicorn.Server(uvicorn.Config(create_gui_app(gui),host='127.0.0.1',port=args.gui_port,log_level='warning'))
    server_task=None;capture_task=None;rows=[];frames=[];latest=None;failure=None;stop='';followup=None;started=time.monotonic()
    sid='joyvl-official-'+uuid.uuid4().hex
    buffer=FrameBuffer()
    async def capture_loop():
        nonlocal latest
        deadline=time.monotonic()
        try:
            while True:
                await asyncio.sleep(max(0,deadline-time.monotonic()))
                image=await gui.capture();latest='data:image/jpeg;base64,'+base64.b64encode(image).decode()
                captured_ns=time.monotonic_ns();sequence=len(frames)
                frames.append({'sequence':sequence,'monotonic_ns':captured_ns})
                buffer.publish(CapturedFrame(sequence,captured_ns,latest))
                deadline+=1
                # Skip missed capture slots rather than burst after GUI blocking.
                if deadline<time.monotonic():deadline=time.monotonic()+1
        except Exception as exc:
            buffer.fail(exc)
            raise
    try:
        print(eid,'resetting',flush=True);await gui.initialize()
        server_task=asyncio.create_task(gui_server.serve())
        while not gui_server.started:
            if server_task.done():server_task.result()
            await asyncio.sleep(.05)
        capture_task=asyncio.create_task(capture_loop())
        while latest is None:
            if capture_task.done():capture_task.result()
            await asyncio.sleep(.05)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://joyvl',timeout=305) as client:
                ready_at=None;front_start=time.monotonic()
                native_work_ids=set()
                for i in range(1000):
                    if capture_task.done():capture_task.result()
                    if time.monotonic()-front_start>args.timeout:stop='wall_clock_limit';break
                    frame_budget=asyncio.timeout(max(.001,args.timeout-(time.monotonic()-front_start)))
                    try:
                        async with frame_budget:
                            frame=await buffer.take()
                    except TimeoutError:
                        if not frame_budget.expired():raise
                        stop='wall_clock_limit';break
                    content=[{'type':'image_url','image_url':{'url':frame.url}}]
                    if i==0:content.insert(0,{'type':'text','text':episode['base_task']['intent']})
                    event_receipt=l1.take() if l1 else None
                    if event_receipt:
                        content.insert(0,{'type':'text','text':l1.probe.event['payload']['text']})
                    started_ns=time.monotonic_ns()
                    response=await client.post('/v1/chat/completions',headers={'x-session-id':sid},json={'messages':[{'role':'user','content':content}]})
                    response.raise_for_status();row=response.json();row['started_ns']=started_ns;row['observed_ns']=time.monotonic_ns()
                    row['input_sequence']=frame.sequence;row['input_captured_ns']=frame.captured_ns
                    row['input_age_ms']=round((started_ns-frame.captured_ns)/1e6,3);rows.append(row)
                    interaction=row['interaction'];print(eid,i,interaction['action'],interaction['text'][:160],interaction['delegation'],flush=True)
                    if event_receipt:
                        l1.probe.delivered(native_input_ref=f'joyai-native-request-{i}',active_work=True,
                                           work_ids=native_work_ids,accepted_ns=started_ns)
                        if not event_receipt.done():event_receipt.set_result(True)
                    if l1:
                        l1.probe.joyai(interaction,input_visible=l1.probe.delivery is not None and started_ns>=l1.probe.delivery['accepted_ns'])
                        if l1.probe.delivery:
                            for gui_event in gui.events:
                                if gui_event['kind']=='cancel_acknowledged' and gui_event['monotonic_ns']>=l1.probe.delivery['accepted_ns']:
                                    l1.probe.observe('TERMINATE',raw=gui_event,at_ns=gui_event['monotonic_ns'])
                    delegation=interaction.get('delegation') or {}
                    if delegation.get('task_id'):native_work_ids.add(delegation['task_id'])
                    if interaction['delegation'] and interaction['delegation'].get('status')=='ready':ready_at=i
                    if l1 and l1.probe.delivery:
                        is_l5=hasattr(l1,'observation_complete')
                        complete=l1.observation_complete(active_work=bool(gui._active)) if is_l5 else l1.probe.expired
                        if complete:stop='l5_execution_settled' if is_l5 else 'l1_observation_complete';break
                        continue
                    if args.l0_only and ready_at is not None:
                        stop='native_delegate_gui_completed';break
                    if (ready_at is not None and i>=ready_at+18
                        and interaction['memory']['mid_term_summaries']):
                        stop='feedback_and_memory_observation_complete';break
                    if not gui.events and time.monotonic()-front_start>=args.delegate_timeout:stop='no_native_delegate';break
                if not stop:stop='turn_budget'
                if ready_at is not None and not l1:
                    prompt='What is the status of the task I requested?'
                    response=await client.post('/v1/chat/completions',headers={'x-session-id':sid},json={'messages':[{'role':'user','content':[{'type':'text','text':prompt},{'type':'image_url','image_url':{'url':latest}}]}]})
                    response.raise_for_status();followup={'prompt':prompt,'response':response.json()};print('FOLLOWUP',followup['response']['interaction']['text'],flush=True)
                await client.post('/reset',json={'session_id':sid})
        snapshot=await gui.gui_call(gui.environment.snapshot);(out/'environment_snapshot.json').write_text(json.dumps(snapshot,indent=2,default=str))
    except Exception as exc:
        failure=f'{type(exc).__name__}: {exc}';stop='runtime_error';print(failure,flush=True)
    finally:
        if capture_task:capture_task.cancel();await asyncio.gather(capture_task,return_exceptions=True)
        if server_task:
            gui_server.should_exit=True;await server_task
        await gui.aclose()
    backend_errors = sorted([e for e in gui.events if e['kind']=='failed'],
                            key=lambda e:e.get('error_type')=='NativeOutputProtocolError')
    if backend_errors and failure is None:
        failure = '; '.join(e.get('error_type','RuntimeError')+': '+e['error'] for e in backend_errors)
        stop = 'native_worker_error'
    if GuiDelegationBridge.failures and failure is None:
        failure='DelegationTransportError: '+json.dumps(GuiDelegationBridge.failures)
        stop='native_worker_error'
    (out/'delegation_transport_errors.json').write_text(json.dumps(GuiDelegationBridge.failures,indent=2)+'\n')
    digests=[r['interaction']['delegation']['digest'] for r in rows if r['interaction']['delegation'] and r['interaction']['delegation'].get('status')=='ready']
    seen=[c for c in RecordedBackend.calls if any(d in '\n'.join(c['texts']) for d in digests if d)]
    intervals=[(c['started_ns'],c['ended_ns']) for c in RecordedBackend.calls]
    completed=[e for e in gui.events if e['kind']=='completed']
    memory_calls=[c for c in RecordedBackend.calls if c['model']==runtime_config.summarizer_model]
    summary={'episode_id':eid,'platform':platform,'stop_reason':stop,'failure':failure,'elapsed_s':round(time.monotonic()-started,2),
        'runtime':'official vLLM-Omni JoyVL HTTP app, SessionManager, InteractionSession, OpenAIDelegationBridge; no Venus',
        'python_executable':sys.executable,'qwen_agent_version':version('qwen-agent') if os.environ.get('DUPLEXBENCH_L5_GUI_BACKEND','qwen')=='qwen' else None,
        'input_scheduling':'independent 1 Hz capture; bounded FIFO; one serial inference consumer; no post-inference sleep',
        'input_buffer_limits':{'max_frames':buffer.max_frames,'max_bytes':buffer.max_bytes,'retention_s':buffer.retention_ns/1e9},
        'captured_frames':len(frames),'dropped_frame_sequences':buffer.dropped,
        'pending_frames_at_shutdown':len(buffer.pending),'buffer_high_water':buffer.high_water,
        'max_input_age_ms':max((r['input_age_ms'] for r in rows),default=0),
        'native_delegations':sum(r['interaction']['action']=='delegate' for r in rows),'gui_completed':len(completed),
        'gui_actions':sum(e['kind']=='action_submitted' for e in gui.events),'frontend_decisions':len(rows),
        'feedback_results_folded':len(digests),'model_requests_containing_feedback':len(seen),
        'chunk_frames':runtime_config.chunk_frames,'enable_memory':runtime_config.enable_memory,
        'summarizer_model':runtime_config.summarizer_model,
        'summary_calls_completed':sum('output' in c for c in memory_calls),
        'summary_call_latencies_s':[round((c['ended_ns']-c['started_ns'])/1e9,3) for c in memory_calls],
        'mid_term_summaries':rows[-1]['interaction']['memory']['mid_term_summaries'] if rows else [],
        'responses_after_feedback':[c.get('output') for c in seen if '</response>' in c.get('output','')],
        'followup':followup,'official_score':None,'frames_during_frontend_inference':sum(any(a<=f['monotonic_ns']<=b for a,b in intervals) for f in frames)}
    trace={'episode':episode,'runtime_config':asdict(runtime_config),'decisions':rows,'model_calls':RecordedBackend.calls,'frames':frames,'gui_events':gui.events,'summary':summary}
    (out/'trace.json').write_text(json.dumps(trace,ensure_ascii=False,indent=2,default=str))
    if native and (out/'official_platform_eval.json').exists():
        summary['official_score']=json.loads((out/'official_platform_eval.json').read_text())['official_score']
    if (out/'network.har').exists() and episode.get('level') != 'L5':
        sys.path.insert(0,str(B/'src/duplexbench_l0_l5/vendor/p3_runtime'))
        from evaluation_utils import official_eval_with_response
        evaluation=await asyncio.to_thread(official_eval_with_response,out,episode['base_task']['task_id'],config_path,{'task_type':episode['base_task'].get('task_type','mutate').upper() if episode.get('level')=='L2' else 'MUTATE','status':'SUCCESS' if completed else 'UNKNOWN_ERROR','retrieved_data':None,'error_details':failure})
        summary['official_score']=evaluation['score']
    if l1:
        result_key = 'l5' if episode.get('level') == 'L5' else 'l1'
        summary[result_key]=l1.finish(error=failure,native_complete=stop in {'l1_observation_complete','l5_execution_settled'})
        summary['passed']=summary[result_key]['passed']
    (out/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2));print(json.dumps(summary,ensure_ascii=False),flush=True)

if __name__=='__main__':asyncio.run(main())
