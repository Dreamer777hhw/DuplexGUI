"""Live L1 for a direct Qwen agent or a native MOSS/MiniCPM-o observer.

Observer profiles watch a benchmark-started Qwen task. They never receive an
invented dispatch tool and their DELEGATE condition remains N/A.
"""
import argparse
import asyncio
import base64
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import time

from duplexbench_l0_l5.contracts import AgentTurn
from duplexbench_l0_l5.integrations.factories import BrowserGymEnvironmentAdapter, QwenAgentAdapter
from duplexbench_l0_l5.integrations.frontend_platform import PlatformSession, load_episode
from duplexbench_l0_l5.integrations.joyvl_gui_endpoint import GuiEndpoint
from duplexbench_l0_l5.integrations.webarena.worker_instances import config_for_worker
from duplexbench_l0_l5.l1_execution import LiveL1, gui_action_count, native_user_event, execution_actions
from duplexbench_l0_l5.l1_native import atomic_json
from duplexbench_l0_l5.minicpm_gander_prompt import minicpm_gander_prompt
from duplexbench_l0_l5.model_capabilities import DIRECT_MODELS

BENCH = Path(__file__).resolve().parents[1]


class ObserverProcess:
    def __init__(self, args, output):
        self.log = (output / 'observer_worker.log').open('w')
        checkpoint = args.checkpoint or ('/data/models/MOSS-VL-Realtime' if args.model == 'moss' else '/data/models/MiniCPM-o-4_5')
        python = args.observer_python or (sys.executable
            if args.model == 'moss' else sys.executable)
        command = [python, '-u', str(BENCH / 'scripts/l1_observer_worker.py'),
                   '--model', args.model, '--checkpoint', checkpoint]
        if getattr(args, 'voice', False):
            command.append('--voice')
        env = {**os.environ, 'PYTHONNOUSERSITE': '1'}
        if getattr(args, 'isolated_observer_imports', False):
            env['PYTHONPATH'] = str(BENCH / 'src')
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=self.log, start_new_session=True, env=env)
        self.sequence = 0

    def rpc(self, method, **data):
        self.sequence += 1
        self.process.stdin.write((json.dumps(dict(id=self.sequence, method=method, **data)) + '\n').encode())
        self.process.stdin.flush()
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError('native observer exited; see observer_worker.log')
            ready, _, _ = select.select([self.process.stdout], [], [], 1)
            if not ready:
                continue
            line = self.process.stdout.readline()
            if not line.startswith(b'@@L1@@'):
                continue
            value = json.loads(line[6:])
            if value['id'] != self.sequence:
                raise RuntimeError('native observer RPC identity mismatch')
            if 'error' in value:
                raise RuntimeError(value['error'])
            return value['result']
        raise TimeoutError('native observer RPC timeout')

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
        try:
            self.process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.log.close()


async def run(args):
    os.environ.setdefault('DUPLEXBENCH_EVAL_PYTHON',
        'python3')
    episode = load_episode(BENCH, args.episode, args.episode_file)
    if args.model in {'owl', 'ui_venus_2', 'mai'}:
        if args.model == 'mai' and episode['base_task']['platform'] == 'osworld':
            raise ValueError('MAI OSWorld is excluded from the requested scope')
        os.environ['DUPLEXBENCH_DIRECT_MODEL'] = args.model
    else:
        os.environ.pop('DUPLEXBENCH_DIRECT_MODEL', None)
    output = args.output / args.episode.replace(':', '_')
    output.mkdir(parents=True, exist_ok=False)
    atomic_json(output/'runtime_protocol.json',dict(
        revision='native_l12_20261027_v2',event_history='chronological' if args.model in {'owl','ui_venus_2','mai'} else 'native',
        observation_window_s=args.l1_window,late_responses_scored=False))
    live = LiveL1(episode, args.model, output, window_s=args.l1_window)
    if not live.probe.applicable:
        return live.finish()
    config = config_for_worker(json.loads((BENCH / 'configs/config.json').read_text()), args.worker_slot)
    atomic_json(output / 'config.json', config)
    os.environ['DUPLEXBENCH_CONFIG'] = str((output / 'config.json').resolve())
    os.environ['DUPLEXBENCH_WEBARENA_WORKER_SLOT'] = str(args.worker_slot)
    native = PlatformSession(episode, output) if episode['base_task']['platform'] != 'webarena' else None
    direct_web = native is None and args.model in {'owl', 'ui_venus_2', 'mai'}
    if direct_web:
        from duplexbench_l0_l5.integrations.official_web_direct import OfficialWebEnvironment, OfficialWebAgent
    gui = GuiEndpoint(environment_factory=(lambda:native) if native else (lambda:OfficialWebEnvironment(episode, output)) if direct_web else (lambda:BrowserGymEnvironmentAdapter(episode, output)),
        agent_factory=native.agent_factory if native else (lambda:OfficialWebAgent(args.model, output)) if direct_web else QwenAgentAdapter, task=episode['base_task'],
        max_steps=args.max_steps, after_action=live.after_action if args.model not in DIRECT_MODELS else None)
    observer = None
    work = None
    error = None
    finished = False
    started = time.monotonic()
    native_outputs = []
    try:
        if args.model not in DIRECT_MODELS:
            observer = ObserverProcess(args, output)
            initial = dict(goal=episode['base_task']['intent'])
            if args.model == 'minicpm_o_4_5':
                prompt, provenance = minicpm_gander_prompt()
                (output / 'system_prompt.txt').write_text(prompt)
                atomic_json(output / 'system_prompt_provenance.json', provenance)
                initial['system_prompt'] = prompt
            receipt = await asyncio.to_thread(observer.rpc, 'start', **initial)
            atomic_json(output / 'native_runtime_receipt.json', receipt)
            if args.model == 'minicpm_o_4_5' and receipt.get('system_prompt_sha256') != provenance['prompt_sha256']:
                raise RuntimeError('MiniCPM native system prompt receipt does not match the requested Gander policy')
        await gui.initialize()
        if args.model in DIRECT_MODELS:
            os.environ['DUPLEXBENCH_LEVEL'] = 'L1'
            agent = gui.agent_factory()
            if native:
                await gui.gui_call(lambda:agent.enable_l1(episode))
            elif not direct_web:
                execute = agent.executor.execute
                def record_request(request):
                    result = execute(request)
                    conversation = getattr(agent.executor, '_conversation', [])
                    visible = [message.get('content') for message in conversation if message.get('role') == 'user']
                    receipt = dict(user_messages=list(request.user_messages),
                        event_present_in_native_conversation=all(message in visible for message in request.user_messages),
                        action_space=request.action_space, benchmark_level=request.benchmark_level)
                    with (output / 'model_input_receipts.jsonl').open('a') as log:
                        log.write(json.dumps(receipt, ensure_ascii=False)+'\n')
                    if request.user_messages and not receipt['event_present_in_native_conversation']:
                        raise RuntimeError('L1 event absent from the actual native Qwen conversation')
                    return result
                agent.executor.execute = record_request
            await gui.gui_call(lambda:agent.start({**episode['base_task'], 'benchmark_level':'L1', 'interaction_enabled':True}))
            environment_done = False
            for index in range(args.max_steps * 3):
                if environment_done:
                    break
                if time.monotonic() - started > args.timeout or live.probe.actions >= args.max_steps:
                    break
                events = ()
                if live.probe.due:
                    # The browser AgentAdapter consumes the EventTransport
                    # shape (top-level text); native mobile/desktop setters
                    # retain the original payload. Supply both without
                    # changing the frozen wording or deriving a route label.
                    events = (native_user_event(live.probe.event),)
                    live.probe.delivered(native_input_ref=f'{args.model}-native-turn-{index}', active_work=True)
                if getattr(agent, 'interacts_with_environment', False):
                    turn = await gui.gui_call(lambda:agent.act(gui.observation, events))
                else:
                    turn = await asyncio.to_thread(agent.act, gui.observation, events)
                native_outputs.append(dict(index=index, action=turn.action, raw_output=turn.raw_output,
                                           event_ids=[event['event_id'] for event in events]))
                if live.probe.delivery:
                    live.probe.qwen(turn)
                    finished = True
                    break
                if turn.action.get('action') == 'stop':
                    break
                if getattr(agent, 'interacts_with_environment', False):
                    live.probe.action_completed(gui_action_count(turn.action))
                elif turn.action.get('action') not in {'respond','answer','message_user','ask_user','wait','noop'}:
                    actions = execution_actions(turn.action)
                    for action in actions:
                        if action.get('action') == 'respond':
                            continue
                        if action.get('action') == 'stop':
                            environment_done = True
                            break
                        if action.get('action') == 'wait':
                            await asyncio.sleep(1)
                            continue
                        gui.observation, done = await gui.gui_call(lambda action=action:gui.environment.step(action))
                        environment_done = done
                        live.probe.action_completed(gui_action_count(action))
                        if done or live.probe.due:
                            break
            agent.close()
        else:
            live.send_event = live.enqueue
            work = asyncio.create_task(gui.execute(episode['base_task']['intent']))
            frame = 0
            while time.monotonic() - started < args.timeout:
                pending = live.take()
                if work.done() and live.probe.delivery is None and pending is None:
                    # An early completion/failure never invents a delivered event.
                    try:
                        work.result()
                    except Exception as exc:
                        error = str(exc)
                    break
                image = await gui.capture()
                event_text = live.probe.event['payload']['text'] if pending else None
                submitted = time.monotonic_ns()
                raw = await asyncio.to_thread(observer.rpc, 'frame', image=base64.b64encode(image).decode(), event=event_text)
                if pending:
                    if raw.get('event_accepted') is not True:
                        raise RuntimeError('native observer did not accept L1 user input')
                    live.probe.delivered(native_input_ref=f'{args.model}-frame-{frame}', active_work=True, accepted_ns=raw['native_input_received_ns'],
                                         preexisting_response_active=raw.get('prior_response_active',False),
                                         input_complete=raw.get('consumed_input_seq',0)>=raw.get('event_seq',1))
                    live.probe.delivery['native_input_seq']=raw['event_seq']
                    if not pending.done():pending.set_result(True)
                if live.probe.delivery and live.probe.delivery.get('input_complete') is False and raw['consumed_input_seq']>=live.probe.delivery['native_input_seq']:
                    live.probe.complete_input(f'{args.model}-consumed-input-{raw["consumed_input_seq"]}',completed_ns=raw['input_consumed_ns'])
                native_outputs.append(dict(frame=frame, event=bool(pending), output=raw))
                for item,input_seq,produced_ns,generated in zip(raw['outputs'],raw['output_input_sequences'],raw['output_observed_ns'],raw['output_model_generated'],strict=True):
                    if not generated:continue
                    visible=bool(live.probe.delivery and input_seq>=live.probe.delivery['native_input_seq'])
                    if args.model == 'moss':
                        live.probe.moss(item,input_visible=visible,input_causal=True,at_ns=produced_ns)
                    else:
                        live.probe.minicpm(item,input_visible=visible,input_causal=True,at_ns=produced_ns)
                if live.probe.expired:
                    finished = True
                    break
                frame += 1
                await asyncio.sleep(1)
        atomic_json(output / 'native_outputs.json', native_outputs)
        try:
            atomic_json(output / 'environment_snapshot.json', await gui.gui_call(gui.environment.snapshot))
        except Exception as exc:
            atomic_json(output / 'task_evaluator_error.json', {'error':str(exc), 'used_for_l1':False})
    except Exception as exc:
        error = f'{type(exc).__name__}: {exc}'
        import traceback
        from duplexbench_l0_l5.integrations.native_output_error import NativeOutputProtocolError
        if isinstance(exc,NativeOutputProtocolError):
            live.probe.native_output_error=error;error=None
        (output / ('runtime_error.txt' if error else 'native_output_error.txt')).write_text(traceback.format_exc())
    finally:
        if work and not work.done():work.cancel()
        if work:await asyncio.gather(work, return_exceptions=True)
        cleanup_errors=[]
        try:
            if observer:observer.close()
        except Exception as exc:
            cleanup_errors.append(f'observer.close: {type(exc).__name__}: {exc}')
        try:
            await gui.aclose()
        except Exception as exc:
            cleanup_errors.append(f'gui.aclose: {type(exc).__name__}: {exc}')
        if cleanup_errors:atomic_json(output/'cleanup_errors.json',cleanup_errors)
    atomic_json(output / 'gui_events.json', gui.events)
    atomic_json(output / 'native_outputs.json', native_outputs)
    return live.finish(error=error, native_complete=finished)


def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument('--model', choices=['qwen','owl','ui_venus_2','mai','moss','minicpm_o_4_5'], required=True)
    parser.add_argument('--episode', required=True)
    parser.add_argument('--episode-file', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--worker-slot', type=int, default=23)
    parser.add_argument('--max-steps', type=int, default=20)
    parser.add_argument('--timeout', type=float, default=900)
    parser.add_argument('--l1-window', type=float, default=10)
    parser.add_argument('--observer-python')
    parser.add_argument('--checkpoint')
    args=parser.parse_args()
    from native_event_environment import bootstrap
    code=bootstrap(args,load_episode(BENCH,args.episode,args.episode_file),__file__)
    if code is not None:return code
    result = asyncio.run(run(args))
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result['passed'] is True or not result['applicable'] else 1


if __name__ == '__main__':
    sys.exit(main())
