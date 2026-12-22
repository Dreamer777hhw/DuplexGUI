"""Real L2 event delivery with native frontends and a separate semantic oracle."""
import argparse
import asyncio
import importlib
import json
import os
from pathlib import Path
import sys
import time

from duplexbench_l0_l5.integrations.frontend_platform import load_episode
from duplexbench_l0_l5.integrations.factories import BrowserGymEnvironmentAdapter, QwenAgentAdapter
from duplexbench_l0_l5.integrations.webarena.worker_instances import config_for_worker
from duplexbench_l0_l5.l1_execution import gui_action_count, native_user_event, execution_actions
from duplexbench_l0_l5.l1_native import atomic_json
from duplexbench_l0_l5.l2_native import LiveL2
from duplexbench_l0_l5.l2_execution import NativeL2Session, NativeL2Gui, venus_provider_class
from duplexbench_l0_l5.contracts import AgentTurn
from duplexbench_l0_l5.model_capabilities import DIRECT_MODELS

BENCH = Path(__file__).resolve().parents[1]


async def direct(args, episode):
    from duplexbench_l0_l5.native_chunk_timing import NativeChunkTiming
    os.environ.setdefault('DUPLEXBENCH_EVAL_PYTHON',
        'python3')
    if args.model in {'owl', 'ui_venus_2', 'mai'}:
        if args.model == 'mai' and episode['base_task']['platform'] == 'osworld':
            raise ValueError('MAI OSWorld is excluded from the requested scope')
        os.environ['DUPLEXBENCH_DIRECT_MODEL'] = args.model
    else:
        os.environ.pop('DUPLEXBENCH_DIRECT_MODEL', None)
    output = args.output / args.episode.replace(':','_')
    output.mkdir(parents=True, exist_ok=False)
    timing = NativeChunkTiming.enabled(output, args.model, packet_ms=None)
    atomic_json(output/'runtime_protocol.json',dict(
        revision='native_l12_20261027_v2',event_history='chronological' if args.model in {'owl','ui_venus_2','mai'} else 'native',
        window_policy='finish_admitted_turn_then_stop_before_next_request',
        observation_window_s=args.observation_window,late_responses_scored=False))
    live = LiveL2(episode, args.model, output, window_s=args.observation_window)
    config = config_for_worker(json.loads((BENCH/'configs/config.json').read_text()), args.worker_slot)
    atomic_json(output/'config.json',config)
    os.environ['DUPLEXBENCH_CONFIG'] = str((output/'config.json').resolve())
    os.environ['DUPLEXBENCH_WEBARENA_WORKER_SLOT'] = str(args.worker_slot)
    os.environ['DUPLEXBENCH_LEVEL'] = 'L2'
    native = NativeL2Session(episode, output) if episode['base_task']['platform'] != 'webarena' else None
    direct_web = native is None and args.model in {'owl', 'ui_venus_2', 'mai'}
    if direct_web:
        from duplexbench_l0_l5.integrations.official_web_direct import OfficialWebEnvironment, OfficialWebAgent
    gui = NativeL2Gui(environment_factory=(lambda:native) if native else (lambda:OfficialWebEnvironment(episode, output)) if direct_web else (lambda:BrowserGymEnvironmentAdapter(episode,output)),
        agent_factory=native.agent_factory if native else (lambda:OfficialWebAgent(args.model, output)) if direct_web else QwenAgentAdapter, task=episode['base_task'],
        max_steps=args.max_steps, after_action=live.after_action)
    agent = None
    rows = []
    error = None
    complete = False
    started = time.monotonic()
    try:
        await gui.initialize()
        agent = gui.agent_factory()
        if native:
            await gui.gui_call(lambda:agent.enable_l2(episode))
        elif not direct_web:
            execute = agent.executor.execute
            def recorded(request):
                result = execute(request)
                conversation = getattr(agent.executor,'_conversation',[])
                visible = [m.get('content') for m in conversation if m.get('role')=='user']
                receipt = dict(user_messages=list(request.user_messages),
                    event_present_in_native_conversation=all(m in visible for m in request.user_messages),
                    benchmark_level=request.benchmark_level)
                with (output/'model_input_receipts.jsonl').open('a') as log:
                    log.write(json.dumps(receipt,ensure_ascii=False)+'\n')
                if request.user_messages and not receipt['event_present_in_native_conversation']:
                    raise RuntimeError('L2 event absent from actual native conversation')
                return result
            agent.executor.execute = recorded
        await gui.gui_call(lambda:agent.start({**episode['base_task'],'benchmark_level':'L2','interaction_enabled':True}))
        for step in range(args.max_steps*4):
            if complete:
                break
            if live.probe.expired:
                complete = True
                break
            if time.monotonic()-started > args.timeout:
                break
            if live.probe.actions >= args.max_steps:
                complete = True
                break
            events = ()
            if live.probe.due:
                await live.capture_boundary()
                events = (native_user_event(live.probe.event),)
                live.probe.delivered(native_input_ref=f'{args.model}-native-l2-turn-{step}',active_work=True)
                if timing:
                    timing.record('text_event_queued', at_ns=live.probe.delivery['accepted_ns'],
                                  decision_step=step, event_id=live.probe.event['event_id'])
            if timing:
                timing.record('direct_decision_started', decision_step=step, carries_event=bool(events),
                              executes_inside_decision=bool(getattr(agent,'interacts_with_environment',False)))
            if getattr(agent,'interacts_with_environment',False):
                turn = await gui.gui_call(lambda:agent.act(gui.observation,events))
            else:
                turn = await asyncio.to_thread(agent.act,gui.observation,events)
            if timing:timing.record('direct_decision_returned', decision_step=step, action=turn.action)
            rows.append(dict(step=step,action=turn.action,raw_output=turn.raw_output,
                             delivered_inputs=list(events)))
            if live.probe.delivery:
                live.probe.qwen(turn)
            # Every platform finishes an already admitted native turn. Android
            # executes inside act(); desktop/web execute below. The next loop
            # checks the same deadline before admitting another model request.
            name = turn.action.get('action',turn.action.get('action_type',''))
            if name in {'stop','terminate','status'}:
                complete = True
                break
            if getattr(agent,'interacts_with_environment',False):
                await live.after_action(turn,'qwen')
            elif gui_action_count(turn.action):
                actions = execution_actions(turn.action)
                for action in actions:
                    if action.get('action') == 'respond':
                        if live.probe.delivery:
                            live.probe.direct(AgentTurn(action, turn.raw_output))
                        continue
                    if action.get('action') == 'stop':
                        if live.probe.delivery:
                            live.probe.direct(AgentTurn(action, turn.raw_output))
                        complete = True
                        break
                    if action.get('action') == 'wait':
                        await asyncio.sleep(1)
                        continue
                    def apply(action=action):
                        if timing:timing.record('direct_gui_action_started', decision_step=step, action=action)
                        try:
                            return gui.environment.step(action)
                        finally:
                            if timing:timing.record('direct_gui_action_finished', decision_step=step)
                    gui.observation, done = await gui.gui_call(apply)
                    await live.after_action(AgentTurn(action,turn.raw_output),'qwen')
                    if done:
                        complete = True
                    if done or live.probe.due:
                        break
        if timing:timing.record('observation_end', complete=complete)
        snapshot = await gui.gui_call(gui.environment.snapshot)
        atomic_json(output/'environment_snapshot.json',snapshot)
    except Exception as exc:
        error = f'{type(exc).__name__}: {exc}'
        import traceback
        from duplexbench_l0_l5.integrations.native_output_error import NativeOutputProtocolError
        if isinstance(exc,NativeOutputProtocolError):
            live.probe.native_output_error=error;error=None
        (output/('runtime_error.txt' if error else 'native_output_error.txt')).write_text(traceback.format_exc())
    finally:
        cleanup_errors=[]
        try:
            if agent:agent.close()
        except Exception as exc:
            cleanup_errors.append(f'agent.close: {type(exc).__name__}: {exc}')
        try:
            await gui.aclose()
        except Exception as exc:
            cleanup_errors.append(f'gui.aclose: {type(exc).__name__}: {exc}')
        if cleanup_errors:atomic_json(output/'cleanup_errors.json',cleanup_errors)
        if timing:timing.save()
    atomic_json(output/'native_outputs.json',rows)
    atomic_json(output/'gui_events.json',gui.events)
    if episode['base_task']['platform']=='webarena' and (output/'network.har').exists():
        sys.path.insert(0,str(BENCH/'src/duplexbench_l0_l5/vendor/p3_runtime'))
        from evaluation_utils import official_eval_with_response
        last = rows[-1]['action'] if rows else {}
        try:
            await asyncio.to_thread(official_eval_with_response,output,episode['base_task']['task_id'],output/'config.json',
                {'task_type':episode['base_task'].get('task_type','mutate').upper(),
                 'status':last.get('status','UNKNOWN_ERROR').upper(),'retrieved_data':last.get('retrieved_data'),
                 'error_details':error})
        except Exception as exc:
            atomic_json(output/'original_evaluator_error.json',{'error':str(exc),'used_for_l2':False})
    return live.finish(error=error,native_complete=complete)


async def frontend(args, episode):
    module = importlib.import_module('run_'+('joyvl_official' if args.model=='joyai' else args.model+'_l0')+'_smoke')
    if getattr(args, 'web_gui_backend_url', None):
        from run_duplex_l0_ui_venus import bind_web_backend
        os.environ.update(DUPLEXBENCH_DIRECT_MODEL='ui_venus_2',
                          DUPLEXBENCH_DIRECT_BASE_URL=args.web_gui_backend_url,
                          DUPLEXBENCH_L5_GUI_BACKEND='ui_venus_2',
                          DUPLEXBENCH_NATIVE_EPISODE_ENTRY='qwen_native_episode_v1')
        bind_web_backend(module, args.output / args.episode.replace(':', '_'))
    def live_factory(ep, model, output, ignored_args):
        return LiveL2(ep, model, output, window_s=args.observation_window)
    module.live_l1 = live_factory
    module.PlatformSession = NativeL2Session
    if args.model == 'venus':
        module.QwenGuiProvider = venus_provider_class()
    else:
        module.GuiEndpoint = NativeL2Gui
    if args.model == 'joyai':
        sys.argv = [module.__file__, args.episode, '--episode-file',str(args.episode_file),
            '--output',str(args.output),'--worker-slot',str(args.worker_slot),'--max-steps',str(args.max_steps),
            '--timeout',str(args.timeout),'--l0-only','--gui-port',str(args.gui_port),
            '--l1-window',str(args.observation_window)]
        if args.model_url:
            os.environ['DUPLEXBENCH_JOYAI_BACKEND_URL'] = args.model_url
        await module.main()
    else:
        args.input_wav = args.base_audio
        args.l1_audio_file = args.event_audio
        args.l1_user_turn_file = args.event_asr
        args.user_turn_file = args.base_asr
        args.typed_task = False
        args.l1_window = args.observation_window
        args.delegate_timeout = 120
        if args.model == 'venus':
            args.frontend_config = BENCH/'configs/realtime_venus/gui_frontend.json'
            _, args.model_timeout = module.frontend_settings(args.frontend_config)
            args.length_penalty = .8
            args.wait_for_feedback_playback = False
        await module.run(args)
    folder = args.output/args.episode.replace(':','_')
    result = json.loads((folder/'l2_result.json').read_text())
    summary_path = folder/'summary.json'
    if summary_path.exists():
        summary = json.loads(summary_path.read_text())
        summary.pop('l1',None)
        summary['l2'] = result
        atomic_json(summary_path, summary)
    return result


def main():
    p=argparse.ArgumentParser(__doc__)
    p.add_argument('--model',choices=['qwen','owl','ui_venus_2','mai','joyai','gander','venus','moss','minicpm_o_4_5'],required=True)
    p.add_argument('--episode',required=True);p.add_argument('--episode-file',required=True,type=Path)
    p.add_argument('--output',required=True,type=Path);p.add_argument('--worker-slot',type=int,default=23)
    p.add_argument('--max-steps',type=int,default=20);p.add_argument('--timeout',type=float,default=900)
    p.add_argument('--observation-window',type=float,default=180);p.add_argument('--gui-port',type=int,default=19093)
    p.add_argument('--model-url');p.add_argument('--base-audio',type=Path);p.add_argument('--event-audio',type=Path)
    p.add_argument('--base-asr',type=Path);p.add_argument('--event-asr',type=Path)
    p.add_argument('--web-gui-backend-url', help='Use the established UI-Venus-2 executor for native WebArena L2')
    args=p.parse_args();episode=load_episode(BENCH,args.episode,args.episode_file)
    if args.web_gui_backend_url and (args.model not in {'gander','venus'} or
                                    episode['base_task']['platform'] != 'webarena'):
        p.error('--web-gui-backend-url requires Gander or Realtime-Venus on WebArena')
    from native_event_environment import bootstrap
    code=bootstrap(args,episode,__file__)
    if code is not None:return code
    if args.model in {'moss','minicpm_o_4_5'}:
        folder=args.output/args.episode.replace(':','_');folder.mkdir(parents=True,exist_ok=False)
        result=LiveL2(episode,args.model,folder).finish(native_complete=True)
    else:
        result=asyncio.run(direct(args,episode) if args.model in DIRECT_MODELS else frontend(args,episode))
    print(json.dumps(result,ensure_ascii=False),flush=True)
    return 0 if result.get('passed') or not result.get('applicable',True) else 1


if __name__=='__main__':
    sys.exit(main())
