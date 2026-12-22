"""Launch one explicit native L1 episode. Does not start or replace model services."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

from duplexbench_l0_l5.integrations.frontend_platform import load_episode
from duplexbench_l0_l5.l1_native import L1Probe, PROFILES, atomic_json, summarize_l1
from duplexbench_l0_l5.minicpm_gander_prompt import minicpm_gander_prompt

BENCH = Path(__file__).resolve().parents[1]


def command_for(args, episode):
    model = args.model
    python = args.python or sys.executable
    common = ['--episode-file',str(args.episode_file.resolve()),'--output',str(args.output.resolve()),
              '--worker-slot',str(args.worker_slot),'--max-steps',str(args.max_steps),
              '--timeout',str(args.timeout),'--l1-window',str(args.l1_window)]
    missing = []
    if model in {'qwen','owl','ui_venus_2','mai','moss','minicpm_o_4_5'}:
        command = [python,'-u',str(BENCH/'scripts/run_l1_native_agent.py'),'--model',model,'--episode',args.episode,*common]
        if args.observer_python:command += ['--observer-python',args.observer_python]
        if args.checkpoint:command += ['--checkpoint',args.checkpoint]
    elif model == 'joyai':
        command = [python,'-u',str(BENCH/'scripts/run_joyvl_official_smoke.py'),args.episode,
                   '--l0-only','--gui-port',str(args.gui_port),*common]
    else:
        command = [python,'-u',str(BENCH/f'scripts/run_{model}_l0_smoke.py'),'--episode',args.episode,*common]
        if args.model_url:command += ['--model-url',args.model_url]
        event_audio = args.event_audio or episode['timeline'][0]['payload'].get('audio_path')
        for name, value in [('input-wav', args.base_audio), ('l1-audio-file',event_audio)]:
            if value:command += ['--'+name,str(Path(value).resolve())]
            else:missing.append(name)
        if model == 'gander':
            for name,value in [('user-turn-file',args.base_asr),('l1-user-turn-file',args.event_asr)]:
                if value:command += ['--'+name,str(Path(value).resolve())]
                else:missing.append(name)
        if model == 'venus':
            command += ['--length-penalty',str(args.venus_length_penalty)]
    from duplexbench_l0_l5.integrations.direct_launch import direct_web, web_command
    if direct_web(model, episode):
        command = web_command(command)
    elif episode['base_task']['platform'] == 'webarena' and not os.environ.get('DISPLAY'):
        command = [sys.executable, str(BENCH / 'scripts/run_with_xvfb.py'), '--', *command]
    return command, missing


def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument('--model', choices=PROFILES, required=True)
    parser.add_argument('--episode', required=True)
    parser.add_argument('--episode-file', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--python')
    parser.add_argument('--observer-python')
    parser.add_argument('--checkpoint')
    parser.add_argument('--worker-slot', type=int, default=23)
    parser.add_argument('--gui-port', type=int, default=19093)
    parser.add_argument('--max-steps', type=int, default=20)
    parser.add_argument('--timeout', type=float, default=900)
    parser.add_argument('--l1-window', type=float, default=10)
    parser.add_argument('--model-url')
    parser.add_argument('--base-audio', type=Path)
    parser.add_argument('--event-audio', type=Path)
    parser.add_argument('--base-asr', type=Path)
    parser.add_argument('--event-asr', type=Path)
    parser.add_argument('--venus-prompt-file', type=Path,
                        default=BENCH/'configs/realtime_venus/gui_delegation_scope_v2.txt')
    parser.add_argument('--venus-length-penalty', type=float, default=.8)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args()
    episode = load_episode(BENCH,args.episode,args.episode_file)
    probe = L1Probe(episode,args.model,window_s=args.l1_window)
    command,missing = command_for(args,episode)
    plan = dict(model=args.model,episode_id=args.episode,command=command,missing_inputs=missing,
                applicable=probe.applicable,profile=PROFILES[args.model],
                episode_file_sha256=hashlib.sha256(args.episode_file.read_bytes()).hexdigest(),
                native_prompts='existing runtime profiles; Qwen uses the existing shared L1 communication schema',
                observer_profile='benchmark-started Qwen task, native observer cannot dispatch it' if args.model in {'moss','minicpm_o_4_5'} else None)
    if args.model == 'minicpm_o_4_5':
        _, provenance = minicpm_gander_prompt()
        plan['native_prompts'] = 'Existing Gander interaction policy with native MiniCPM listen/speak tokens; no task-tool interface'
        plan['minicpm_prompt_profile'] = provenance
    if args.model == 'joyai':
        policy=BENCH/'configs/joyai_gui_delegation_boundary_v2.txt'
        plan['native_prompts']='Official JoyAI default plus Gander-derived GUI delegation scope; native JoyAI output protocol'
        plan['joyai_delegation_policy']={'file':str(policy.resolve()),
                                       'sha256':hashlib.sha256(policy.read_bytes()).hexdigest()}
    plan['adapter_sha256']={str(path.relative_to(BENCH)):hashlib.sha256(path.read_bytes()).hexdigest()
        for path in [BENCH/'src/duplexbench_l0_l5/l1_native.py',BENCH/'src/duplexbench_l0_l5/l1_execution.py',
                     BENCH/'scripts/run_l1_native_agent.py',BENCH/'scripts/l1_observer_worker.py',
                     BENCH/'src/duplexbench_l0_l5/minicpm_gander_prompt.py',
                     BENCH/'scripts/run_joyvl_official_smoke.py',BENCH/'scripts/run_gander_l0_smoke.py',BENCH/'scripts/run_venus_l0_smoke.py',
                     BENCH/'src/duplexbench_l0_l5/integrations/observer_ingress.py',
                     BENCH/'src/duplexbench_l0_l5/integrations/gui_query.py',
                     BENCH/'src/duplexbench_l0_l5/integrations/gander_native.py',
                     BENCH/'src/duplexbench_l0_l5/integrations/joyvl_gui_endpoint.py',
                     BENCH/'src/duplexbench_l0_l5/integrations/venus_gui_provider.py',
                     BENCH/'scripts/frontend_platform_worker.py']}
    if args.dry_run:
        print(json.dumps(plan,ensure_ascii=False,indent=2));return 0
    if missing and probe.applicable:
        parser.error('missing native speech inputs: '+', '.join(missing))
    if probe.applicable:
        for path in [args.base_audio,args.event_audio,args.base_asr,args.event_asr]:
            if path is not None and not path.is_file():
                parser.error('native input file does not exist: '+str(path))
    if args.output.exists():
        raise FileExistsError('use a fresh L1 output directory; no existing runs are overwritten')
    args.output.mkdir(parents=True)
    atomic_json(args.output/'run_plan.json',plan)
    if not probe.applicable:
        out = args.output/args.episode.replace(':','_')
        probe.output = out
        probe.close_window()
        result = probe.evaluate()
        atomic_json(out/'l1_result.json',result)
    else:
        env = dict(os.environ)
        for key in ('DUPLEXBENCH_LEVEL','DUPLEXBENCH_EPISODE_SPEC','DUPLEXBENCH_TASK_SWITCH',
                    'DUPLEXBENCH_JOYAI_GUI','DUPLEXBENCH_EXTERNAL_MODEL_API'):
            env.pop(key,None)
        env['PYTHONPATH'] = os.pathsep.join([str(BENCH/'src/duplexbench_l0_l5/vendor/realtime_venus')+os.pathsep+str(BENCH.parent/'third_party/Realtime-Venus'),str(BENCH/'src'),env.get('PYTHONPATH','')])
        env['NO_PROXY']=env['no_proxy']='localhost,127.0.0.1'
        from duplexbench_l0_l5.integrations.direct_launch import direct_web, web_environment
        if direct_web(args.model, episode):
            env = web_environment(env)
        for key in ('HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','http_proxy','https_proxy','all_proxy'):
            env.pop(key,None)
        if args.model == 'joyai' and args.model_url:
            env['DUPLEXBENCH_JOYAI_BACKEND_URL']=args.model_url
        if args.model == 'venus':
            env['VENUS_SYSTEM_PROMPT_FILE']=str(args.venus_prompt_file.resolve())
            plan['venus_prompt_sha256']=hashlib.sha256(args.venus_prompt_file.read_bytes()).hexdigest()
            atomic_json(args.output/'run_plan.json',plan)
        with (args.output/'runner.log').open('w') as log:
            process = subprocess.Popen(command,cwd=BENCH.parent,env=env,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
            try:
                process.wait(timeout=args.timeout+240)
            except BaseException:
                import signal
                os.killpg(process.pid,signal.SIGTERM)
                try:process.wait(timeout=30)
                except subprocess.TimeoutExpired:os.killpg(process.pid,signal.SIGKILL);process.wait()
                raise
        result_path=args.output/args.episode.replace(':','_')/'l1_result.json'
        if not result_path.exists():
            probe.runtime_error=f'runner exited {process.returncode} without L1 evidence; see runner.log'
            result=probe.evaluate()
            atomic_json(result_path,result)
        else:result=json.loads(result_path.read_text())
    atomic_json(args.output/'summary.json',summarize_l1([result]))
    print(json.dumps({k:v for k,v in result.items() if k!='observations'},ensure_ascii=False,indent=2))
    return 0 if result['passed'] is True or not result['applicable'] else 1


if __name__ == '__main__':
    sys.exit(main())
