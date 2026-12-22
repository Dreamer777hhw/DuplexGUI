"""Gander official duplex client -> existing Qwen GUI endpoint -> official score.

Tools are executed only after native function-call events. The native Gander
Gateway binds task_start(name) to the actual user transcript.
"""
import argparse,asyncio,base64,hashlib,io,json,os,sys,time,types,uuid
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2];B=Path(__file__).resolve().parents[1]
os.environ.setdefault('DUPLEXBENCH_EVAL_PYTHON','python3')
os.environ.setdefault('PLAYWRIGHT_BROWSERS_PATH','./local/playwright_browsers')
REPO=ROOT/'third_party/vllm-omni-gander'
# The public HTTP/WS client is independent of the GPU-engine initializer.
package=types.ModuleType('vllm_omni');package.__path__=[str(REPO/'vllm_omni')]
sys.modules['vllm_omni']=package
from vllm_omni.clients.duplex import DuplexClient,reference_audio_data_url
from vllm_omni.clients.minicpmo_4_5 import create_duplex_session_config
from duplexbench_l0_l5.integrations.factories import BrowserGymEnvironmentAdapter,QwenAgentAdapter
from duplexbench_l0_l5.integrations.frontend_platform import PlatformSession,load_episode
from duplexbench_l0_l5.integrations.joyvl_gui_endpoint import GuiEndpoint
from duplexbench_l0_l5.integrations.webarena.worker_instances import config_for_worker
from duplexbench_l0_l5.integrations.gander_native import ContextChannel, NativeGanderTasks
from duplexbench_l0_l5.l1_execution import live_l1,read_audio
from duplexbench_l0_l5.native_chunk_timing import NativeChunkTiming


def save(path,value):
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2,default=str)+'\n')


def video_frame(data):
    # Native screenshots can be multi-megabyte PNGs. The realtime journal
    # retains encoded frames; JPEG preserves resolution without exhausting its
    # byte budget while a delegate executes a long GUI task.
    from PIL import Image
    output=io.BytesIO()
    Image.open(io.BytesIO(data)).convert('RGB').save(output,format='JPEG',quality=80)
    return base64.b64encode(output.getvalue()).decode()


async def run(args):
    from native_session_slots import session_slot
    lock_root=Path('./local/runtime/model_runtime_matrix_20261025/duplex_full_20261029/gander_session_slots')
    async with session_slot(args.model_url,root=lock_root) as slot:
        args.output.mkdir(parents=True,exist_ok=True)
        save(args.output/'native_session_lease.json',dict(pid=os.getpid(),slot=slot,capacity=3,model_url=args.model_url))
        return await _run_with_traces(args)


async def _run_with_traces(args):
    import faulthandler,signal
    args.output.mkdir(parents=True,exist_ok=True)
    with (args.output/'thread_tracebacks.log').open('a') as traces:
        # The asynchronous all-thread watchdog can crash this Python runtime
        # while another thread parses a final state. Retain on-demand tracing.
        faulthandler.register(signal.SIGUSR1,file=traces,all_threads=False)
        try:return await _run(args)
        finally:
            faulthandler.unregister(signal.SIGUSR1)

async def _run(args):
    episode=load_episode(B,args.episode,args.episode_file);platform=episode['base_task']['platform']
    out=args.output/args.episode.replace(':','_');out.mkdir(parents=True,exist_ok=False)
    l1=live_l1(episode,'gander',out,args)
    timing=NativeChunkTiming.enabled(out,'gander')
    l1_pcm,l1_sha=read_audio(args.l1_audio_file) if l1 else (None,None)
    l1_turn=None
    if l1:
        if not args.l1_user_turn_file:raise ValueError('L1 Gander audio requires independent event ASR receipt')
        l1_turn=json.loads(args.l1_user_turn_file.read_text())
        if l1_turn.get('audio_sha256')!=l1_sha or not l1_turn.get('text','').strip():
            raise ValueError('L1 event ASR must be bound to its actual audio')
        save(out/'l1_user_turn_binding.json',l1_turn)
        l1.send_event=l1.enqueue
    if args.typed_task:
        transcript=episode['base_task']['intent']
        turn_receipt={'source':'typed_user_input','text':transcript}
    else:
        if not args.user_turn_file:
            raise ValueError('Audio mode requires --user-turn-file from independent ASR; task labels are not a transcript fallback')
        turn_receipt=json.loads(args.user_turn_file.read_text())
        wav=args.input_wav or args.episode_file.parent/'audio'/(args.episode.replace(':','_')+'.wav')
        if hashlib.sha256(wav.read_bytes()).hexdigest()!=turn_receipt['audio_sha256']:
            raise ValueError('ASR transcript belongs to different audio')
        transcript=turn_receipt['text']
    save(out/'user_turn_binding.json',turn_receipt)
    config=config_for_worker(json.loads((B/'configs/config.json').read_text()),args.worker_slot)
    config_path=out/'config.json';save(config_path,config)
    os.environ['DUPLEXBENCH_CONFIG']=str(config_path.resolve());os.environ['DUPLEXBENCH_WEBARENA_WORKER_SLOT']=str(args.worker_slot)
    native=PlatformSession(episode,out) if platform!='webarena' or episode.get('execution_followup',{}).get('native_web_worker') else None
    gui=GuiEndpoint(environment_factory=(lambda:native) if native else (lambda:BrowserGymEnvironmentAdapter(episode,out)),
                    agent_factory=native.agent_factory if native else QwenAgentAdapter,task=episode['base_task'],max_steps=args.max_steps,
                    after_action=l1.after_action if l1 else None)
    record_gui_event=gui.record
    def record_event(kind,**details):
        record_gui_event(kind,**details)
        with (out/'gui_events_live.jsonl').open('a') as log:
            log.write(json.dumps(gui.events[-1],ensure_ascii=False,default=str)+'\n')
    gui.record=record_event
    native_tasks=NativeGanderTasks(gui,out,transcript)
    await native_tasks.start()
    instructions=native_tasks.instructions
    if (os.environ.get('DUPLEXBENCH_EARLY_SPOKEN_FEEDBACK') == '1'
            and str(episode.get('level')).upper() in {'L2', 'L3', 'L4'}):
        feedback_prompt = Path(os.environ.get('DUPLEXBENCH_EARLY_SPOKEN_FEEDBACK_FILE') or
                               B/'configs/early_spoken_feedback.txt')
        feedback_instruction = feedback_prompt.read_text(encoding='utf-8').strip()
        instructions = instructions.rstrip() + '\n\n' + feedback_instruction
        save(out/'early_spoken_feedback_prompt.json', {
            'instruction': feedback_instruction,
            'system_prompt_sha256': hashlib.sha256(instructions.encode()).hexdigest(),
        })
    (out/'delegation_system_prompt_template.txt').write_text(instructions+'\n')
    tools=native_tasks.tools
    extra={'realtime_tools':tools,'gander_task_slate':native_tasks.slate}
    if args.typed_task:extra['duplex_initial_user_text']=episode['base_task']['intent']
    pcm=b''
    if not args.typed_task:
        import numpy as np,soundfile as sf
        from scipy.signal import resample_poly
        wav=args.input_wav or args.episode_file.parent/'audio'/(args.episode.replace(':','_')+'.wav')
        samples,rate=sf.read(wav,dtype='float32')
        if samples.ndim>1:samples=samples.mean(axis=1)
        if rate!=16000:
            import math
            divisor=math.gcd(rate,16000);samples=resample_poly(samples,16000//divisor,rate//divisor)
        pcm=(np.clip(samples,-1,1)*32767).astype('<i2').tobytes()
        save(out/'task_audio.json',dict(path=str(wav),duration_s=len(pcm)/32000,exact_task_text=episode['base_task']['intent']))
    decode_mode=os.environ.get('DUPLEXBENCH_DECODE_MODE','greedy')
    if decode_mode not in {'greedy','sampling'}:raise ValueError('Invalid DUPLEXBENCH_DECODE_MODE')
    session_config=create_duplex_session_config(instructions=instructions,
        ref_audio=reference_audio_data_url('./local/runtime/gander_vllm/model/assets/ref_audio.wav'),temperature=0.0 if decode_mode=='greedy' else 0.7,
        extra_body=extra)
    save(out/'session_config.json',session_config.to_session_payload(model='./local/runtime/gander_vllm/model'))
    events=[];frames=[];tool_calls=[];tool_results=[];feedback_accepted=[];jobs={};cancelled=set();playback_positions={}
    playback_queue=asyncio.Queue();failure=None;stop='wall_clock_limit';started=time.monotonic();last_result_at=None
    terminal_event=asyncio.Event();tasks=[];client=None;ingress_recording=None
    event_file=(out/'native_events.jsonl').open('a')
    latest_frame=None;slate_version=0;current_epoch=0
    context_channel=ContextChannel(lambda message:client.send(message),lambda:current_epoch,
        lambda receipts:save(out/'context_transport_retries.json',receipts))

    active_response_ids=set();preexisting_response_ids=set()
    response_turns={}
    task_call_ids={}
    timed_event_turn_id=None
    timed_event_ready=asyncio.Event()

    async def execute(call_id,item,response_id=None):
        nonlocal slate_version
        call_started_ns=time.monotonic_ns()
        call=dict(call_id=call_id,name=item['name'],arguments=item.get('arguments'),at=time.monotonic()-started)
        tool_calls.append(call);save(out/'tool_calls.json',tool_calls)
        acknowledged=False
        try:
            arguments=json.loads(item['arguments'])
            if timing:
                timing.record('frontend_tool_request',at_ns=call_started_ns,call_id=call_id,
                              response_id=response_id,name=item['name'],arguments=arguments)
            source_turn=response_turns.get(response_id,native_tasks.turn)
            if (timing and source_turn.turn_id==timed_event_turn_id and
                    item['name'] in {'task_start','task_send'} and not timed_event_ready.is_set()):
                # These tools send the bound ASR text to the GUI worker. The
                # request can arrive mid-speech; the frozen full text cannot.
                timing.record('frontend_tool_waiting_for_transcript',call_id=call_id)
                await timed_event_ready.wait()
            if timing:
                timing.record('frontend_tool_execution_start',call_id=call_id,
                              response_id=response_id,name=item['name'])
            response=await native_tasks.call(item['name'],arguments,turn=source_turn)
            if timing:
                timing.record('frontend_tool_result',started_ns=call_started_ns,call_id=call_id,
                              response_id=response_id,name=item['name'],arguments=arguments,result=response)
            if response.get('status')=='ok':
                for task_id in response.get('task_ids',[]):task_call_ids[task_id]=call_id
            if l1:
                l1.probe.gander_tool(item['name'],arguments,response,
                    input_visible=l1.probe.delivery is not None and source_turn.final_asr==l1_turn['text']
                    and response_id not in preexisting_response_ids,call_id=call_id)
            call['native_control_result']=response
            save(out/'tool_calls.json',tool_calls)
            await client.send({'type':'conversation.item.create','item':{'id':'gui-ack-'+uuid.uuid4().hex,
                'type':'function_call_output','call_id':call_id,'output':json.dumps(response,ensure_ascii=False)}})
            acknowledged=True
            slate_version+=1
            await context_channel.append({'kind':'task_slate',
                'event_id':uuid.uuid4().hex,'version':slate_version,'slate':native_tasks.slate})
            output={'status':'control_acknowledged','native_control_result':response}
        except Exception as exc:
            output={'status':'failed','error':str(exc)}
            if l1 and l1.probe.delivery and response_id not in preexisting_response_ids:
                l1.probe.observe('UNPARSED',raw=dict(call=call,error=str(exc)))
            if not acknowledged:
                await client.send({'type':'conversation.item.create','item':{'id':'gui-error-'+uuid.uuid4().hex,
                    'type':'function_call_output','call_id':call_id,'output':json.dumps(output,ensure_ascii=False)}})
        tool_results.append(dict(call_id=call_id,output=output,at=time.monotonic()-started));save(out/'tool_results.json',tool_results)

    async def deliveries():
        nonlocal last_result_at
        while True:
            for receipt in native_tasks.deliveries(include_receipts=True):
                delivery=receipt['payload']
                call_id=task_call_ids.get(receipt['task_id'])
                if not call_id:raise RuntimeError('native worker delivery has no originating tool call receipt')
                await context_channel.append({'kind':'runtime_event','event_id':uuid.uuid4().hex,
                    'call_id':call_id,'output':delivery})
                tool_results.append({'output':{'status':delivery.get('status','update'),
                    'worker_deliveries':[delivery]},'at':time.monotonic()-started})
                save(out/'tool_results.json',tool_results)
                if delivery.get('topic')=='final':last_result_at=time.monotonic()
            await asyncio.sleep(.05)

    async def consume():
        nonlocal current_epoch
        async for event in client.events():
            received_ns=time.monotonic_ns()
            raw=dict(event.raw);kind=raw.get('type','')
            if 'epoch' in raw:current_epoch=int(raw['epoch'])
            if 'epoch' in raw.get('session',{}):current_epoch=int(raw['session']['epoch'])
            # Gander's context replacement ACK carries the new epoch inside
            # the native duplex event envelope, before any response.listen.
            if kind.startswith('duplex.') and 'epoch' in raw.get('event',{}):
                current_epoch=int(raw['event']['epoch'])
            record=dict(raw);record['received_s']=round(time.monotonic()-started,4)
            audio=event.audio if kind in {'response.output_audio.delta','response.audio.delta'} else None
            if timing and kind in {'duplex.input.native.enqueued','duplex.input.native.consumed'}:
                details=raw.get('event',{})
                timing.record(kind,at_ns=received_ns,sequence=details.get('seq'),epoch=details.get('epoch'),
                              video_frame_sha256=details.get('video_frame_sha256'))
            if audio:
                record.pop('delta',None);record.pop('audio',None);record['audio_bytes']=len(audio)
                if timing:
                    timing.record('audio_received',at_ns=received_ns,response_id=event.response_id,
                                  samples=len(audio)//2,sample_rate_hz=event.sample_rate_hz or 24000,
                                  native_input_seq=raw.get('metadata',{}).get('vllm_omni',{}).get('native_input_seq'))
                with (out/'response_audio.pcm').open('ab') as audiofile:audiofile.write(audio)
                await playback_queue.put((event.response_id,audio,event.sample_rate_hz or 24000))
            events.append(record);event_file.write(json.dumps(record,ensure_ascii=False)+'\n');event_file.flush()
            if kind=='response.created':
                active_response_ids.add(event.response_id)
                response_turns[event.response_id]=native_tasks.turn
            if kind=='response.done':active_response_ids.discard(event.response_id)
            if l1 and l1.probe.delivery:
                l1.probe.gander_output(kind,record,input_visible=event.response_id not in preexisting_response_ids)
            context_recovered=await context_channel.observe(raw)
            if kind=='error':
                if context_recovered:continue
                raise RuntimeError(str(raw.get('error',raw)))
            if kind=='response.done' and raw.get('response',{}).get('status')=='cancelled':cancelled.add(event.response_id)
            item=raw.get('item',{})
            if kind=='response.output_item.done' and item.get('type')=='function_call':
                call_id=item['call_id']
                if call_id not in jobs:jobs[call_id]=asyncio.create_task(execute(call_id,item,event.response_id))
            if kind in {'conversation.item.created','conversation.item.done'} and item.get('type')=='function_call_output':
                feedback_accepted.append(item.get('call_id'))
            if last_result_at is not None:
                payload=raw.get('event',{}) if kind.startswith('duplex.') else raw
                if payload.get('type')=='input.context.applied' or kind=='response.done':terminal_event.set()

    async def capture():
        nonlocal latest_frame
        while True:
            data=await gui.capture();latest_frame=video_frame(data)
            frames.append(dict(sequence=len(frames),captured_s=round(time.monotonic()-started,3)))
            await asyncio.sleep(1)

    async def media():
        nonlocal preexisting_response_ids,timed_event_turn_id
        tick=0;deadline=asyncio.get_running_loop().time()
        event_receipt=None;event_offset=0;prior_work_ids=[]
        event_start_ns=None;event_start_tick=None;initial_offset=0
        period=timing.packet_ms/1000 if timing else .2
        packet_bytes=round(period*32000)
        while True:
            image=latest_frame if tick%round(1/period)==0 else None
            if l1 and event_receipt is None and l1.probe.delivery is None:
                event_receipt=l1.take()
                if event_receipt:
                    if timing:
                        event_start_ns=time.monotonic_ns();event_start_tick=tick
                        timing.record('event_source_start',at_ns=event_start_ns,event_id=l1.probe.event['event_id'],
                                      source_samples=len(l1_pcm)//2,sample_rate_hz=16000,
                                      scheduled_ns=getattr(l1,'event_queued',None),
                                      target_gui_work_id=getattr(l1,'trigger_work_id',None),
                                      preexisting_response_ids=sorted(str(rid) for rid in active_response_ids if rid))
                    prior_work_ids=[wid for call in tool_calls for wid in call.get('native_control_result',{}).get('task_ids',[])]
                    if not timing:
                        preexisting_response_ids=set(active_response_ids)
                        native_tasks.bind_user_turn(l1_turn['text'])
            if event_receipt and (not timing or tick>event_start_tick):
                packet=l1_pcm[event_offset:event_offset+packet_bytes].ljust(packet_bytes,b'\0')
                if timing and event_offset==0:
                    preexisting_response_ids=set(active_response_ids)
                    native_tasks.bind_user_turn(l1_turn['text'])
                    timed_event_turn_id=native_tasks.turn.turn_id
                submitted=time.monotonic_ns()
                if timing:
                    timing.audio_submit(tick,source_offset_bytes=event_offset,source_size_bytes=len(l1_pcm),
                                        event_id=l1.probe.event['event_id'],source_start_ns=event_start_ns)
                await client.append_audio(packet,video_frames=[image] if image else None,is_speech=True)
                if timing:timing.record('audio_returned',sequence=tick)
                if event_offset==0:
                    l1.probe.delivered(native_input_ref=f'gander-audio-tick-{tick}',active_work=True,
                        work_ids=prior_work_ids,modality='audio',audio_sha256=l1_sha,accepted_ns=submitted,
                        preexisting_response_ids=sorted(str(rid) for rid in preexisting_response_ids if rid),
                        input_complete=False)
                event_offset+=packet_bytes
                if event_offset>=len(l1_pcm):
                    l1.probe.complete_input(f'gander-audio-tick-{tick}')
                    if timing:timed_event_ready.set()
                    event_receipt.set_result(True);event_receipt=None
            else:
                offset=initial_offset if timing else tick*packet_bytes
                packet=pcm[offset:offset+packet_bytes].ljust(packet_bytes,b'\0')
                submitted=time.monotonic_ns() if timing else None
                if timing:timing.audio_submit(tick,source_offset_bytes=offset,source_size_bytes=len(pcm))
                await client.append_audio(packet,video_frames=[image] if image else None,is_speech=offset<len(pcm))
                if timing:timing.record('audio_returned',sequence=tick)
                initial_offset+=packet_bytes
            tick+=1;deadline+=period
            if timing:
                capture_ns=max(submitted,event_start_ns) if event_start_tick==tick-1 else submitted
                deadline=max(deadline,capture_ns/1e9+period)
            await asyncio.sleep(max(0,deadline-asyncio.get_running_loop().time()))

    async def playback():
        while True:
            rid,audio,rate=await playback_queue.get()
            if rid in cancelled:continue
            if timing:
                timing.record('audio_playback_start',response_id=rid,samples=len(audio)//2,
                              sample_rate_hz=rate,playback_is_virtual=True)
            await asyncio.sleep(len(audio)/(rate*2))
            if rid in cancelled:continue
            if timing:timing.record('audio_playback_completed',response_id=rid)
            playback_positions[rid]=playback_positions.get(rid,0)+len(audio)/(rate*2)*1000
            await client.ack_playback(round(playback_positions[rid]),response_id=rid)

    try:
        await gui.initialize()
        latest_frame=video_frame(gui.observation.screenshot)
        transport_options={}
        if os.environ.get('DUPLEXBENCH_WS_CLOSE_DIAGNOSTICS')=='1':
            from duplexbench_l0_l5.integrations.observed_duplex_transport import connector
            transport_options['connect']=connector(out)
        async with DuplexClient(args.model_url,model='./local/runtime/gander_vllm/model',config=session_config,
                                reconnect=None,heartbeat_interval_s=None,handshake_timeout_s=120,**transport_options) as opened:
            client=opened;front_started=time.monotonic()
            if os.environ.get('DUPLEXBENCH_RECORD_NATIVE_INGRESS') == '1':
                from duplexbench_l0_l5.integrations.native_ingress_recording import NativeIngressRecording
                ingress_recording=NativeIngressRecording(client,out)
            tasks=[asyncio.create_task(fn()) for fn in [consume,capture,media,playback,deliveries]]
            while time.monotonic()-front_started<args.timeout:
                for task in tasks:
                    if task.done():task.result();raise RuntimeError('Duplex task ended unexpectedly')
                for job in jobs.values():
                    if job.done():job.result()
                if l1 and l1.probe.delivery:
                    is_l5=hasattr(l1,'observation_complete')
                    complete=l1.observation_complete(active_work=bool(gui._active) or any(not job.done() for job in jobs.values())) if is_l5 else l1.probe.expired
                    if timing and l1.probe.delivery.get('input_complete') is False:
                        complete=False
                    if complete:stop='l5_execution_settled' if is_l5 else 'l1_observation_complete';break
                    await asyncio.sleep(.1);continue
                if l1 and (getattr(l1, 'pending_playback', ())
                           or (timing and getattr(l1, 'event_queued', None) is not None)):
                    await asyncio.sleep(.1);continue
                if not jobs and time.monotonic()-front_started>=args.delegate_timeout:stop='no_native_delegate';break
                if last_result_at is not None and (terminal_event.is_set() or time.monotonic()-last_result_at>=30):
                    stop='native_delegate_gui_result_returned';break
                await asyncio.sleep(.2)
            if timing:timing.record('observation_end',reason=stop)
            save(out/'runtime_stage.json',dict(phase='final_snapshot',at=time.time(),stop_reason=stop))
            snapshot=await gui.gui_call(gui.environment.snapshot);save(out/'environment_snapshot.json',snapshot)
    except Exception as exc:
        failure=f'{type(exc).__name__}: {exc}';stop='runtime_error'
        if timing and not any(row['kind']=='observation_end' for row in timing.events):
            timing.record('observation_end',reason=stop)
        # A malformed native tool call is a model outcome. Evaluate the
        # initialized real environment before closing it, without retrying
        # inference or repairing the model's action.
        invalid_call = ('gander_tool_parse_error' in failure or
                        (episode.get('execution_followup') and 'gander_tool_schema_error' in failure))
        if invalid_call and gui.environment is not None:
            stop='invalid_native_tool_call'
            try:
                snapshot=await gui.gui_call(gui.environment.snapshot)
                save(out/'environment_snapshot.json',snapshot)
            except Exception as evaluation_error:
                save(out/'evaluation_error.json',{'error':str(evaluation_error)})
    finally:
        save(out/'runtime_stage.json',dict(phase='cancelling_tasks',at=time.time(),stop_reason=stop,failure=failure))
        for task in tasks+list(jobs.values()):task.cancel()
        await asyncio.gather(*tasks,*jobs.values(),return_exceptions=True)
        if ingress_recording is not None:ingress_recording.close()
        cleanup_errors = {}
        try:
            for phase, close in (('closing_native_tasks', native_tasks.close), ('closing_gui', gui.aclose)):
                save(out/'runtime_stage.json',dict(phase=phase,at=time.time(),failure=failure))
                try:
                    await close()
                except Exception as exc:
                    if episode.get('level') != 'L2' and not episode.get('execution_followup'):
                        raise
                    cleanup_errors[phase] = f'{type(exc).__name__}: {exc}'
            if cleanup_errors:
                save(out/'cleanup_errors.json',cleanup_errors)
                if episode.get('execution_followup') and failure is None:
                    failure = '; '.join(cleanup_errors.values())
                    stop = 'runtime_error'
        finally:
            event_file.close()
            if timing:
                timing.gui(gui.events)
                timing.save()
    worker_error_path = out/'native_worker_errors.jsonl'
    worker_errors = [json.loads(line) for line in worker_error_path.read_text().splitlines()] if worker_error_path.exists() else []
    worker_errors.sort(key=lambda row:row['error_type']=='NativeOutputProtocolError')
    if worker_errors and failure is None:
        failure = '; '.join(row['error_type']+': '+row['error'] for row in worker_errors)
        stop = 'native_worker_error'
    summary=dict(episode_id=args.episode,platform=platform,stop_reason=stop,failure=failure,
        worker_errors=worker_errors,
        elapsed_s=round(time.monotonic()-started,2),native_delegations=sum(c['name']=='task_start' and bool(c.get('native_control_result',{}).get('task_ids')) for c in tool_calls),
        gui_actions=sum(e['kind']=='action_submitted' for e in gui.events),
        gui_completed=sum(e['kind']=='completed' for e in gui.events),
        feedback_results_returned=len(tool_results),feedback_accepted_call_ids=feedback_accepted,
        context_transport_retries=len(context_channel.retries),
        captured_frames=len(frames),official_score=None,frontend='Gander vLLM-Omni native duplex',
        typed_task=args.typed_task,microphone=('task TTS then ' if not args.typed_task else '')+f'continuous PCM16 silence,{timing.packet_ms if timing else 200}ms packets',playback='paced virtual sink with native playback ACKs')
    save(out/'gui_events.json',gui.events);save(out/'frames.json',frames)
    if native and (out/'official_platform_eval.json').exists():summary['official_score']=json.loads((out/'official_platform_eval.json').read_text())['official_score']
    if (out/'network.har').exists() and episode.get('level') != 'L5':
        sys.path.insert(0,str(B/'src/duplexbench_l0_l5/vendor/p3_runtime'))
        from evaluation_utils import official_eval_with_response
        evaluation=await asyncio.to_thread(official_eval_with_response,out,episode['base_task']['task_id'],config_path,
            {'task_type':episode['base_task'].get('task_type','mutate').upper(),
             'status':'SUCCESS' if summary['gui_completed'] else 'UNKNOWN_ERROR','retrieved_data':None,'error_details':failure})
        summary['official_score']=evaluation['score']
    summary['passed']=failure is None and summary['official_score']==1.0
    if l1:
        result_key='l5' if episode.get('level')=='L5' else 'l1'
        summary[result_key]=l1.finish(error=failure,native_complete=stop in {'l1_observation_complete','l5_execution_settled'})
        summary['passed']=summary[result_key]['passed']
    from native_result_reporting import outcome
    summary['outcome']=summary[result_key]['outcome'] if l1 else outcome(summary,'gander','l0')
    save(out/'summary.json',summary);print(json.dumps(summary,ensure_ascii=False),flush=True)


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--episode',required=True);p.add_argument('--episode-file',required=True,type=Path)
    p.add_argument('--output',required=True,type=Path);p.add_argument('--worker-slot',type=int,default=23)
    p.add_argument('--max-steps',type=int,default=20);p.add_argument('--timeout',type=float,default=900)
    p.add_argument('--delegate-timeout',type=float,default=120);p.add_argument('--model-url',default='ws://127.0.0.1:8091/v1/realtime?duplex=1')
    p.add_argument('--user-turn-file',type=Path,help='Independent ASR transcript with audio_sha256 and text')
    p.add_argument('--input-wav',type=Path);p.add_argument('--typed-task',action='store_true')
    p.add_argument('--l1-window',type=float,default=10)
    p.add_argument('--l1-audio-file',type=Path);p.add_argument('--l1-user-turn-file',type=Path)
    asyncio.run(run(p.parse_args()))
