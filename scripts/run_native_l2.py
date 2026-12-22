"""Launch one real native L2 case; no L0-success gate and no service startup."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys

from duplexbench_l0_l5.integrations.frontend_platform import load_episode
from duplexbench_l0_l5.l1_native import atomic_json, PROFILES

BENCH=Path(__file__).resolve().parents[1]


def main():
    p=argparse.ArgumentParser(__doc__)
    p.add_argument('--model',choices=PROFILES,required=True);p.add_argument('--episode',required=True)
    p.add_argument('--episode-file',type=Path,required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--worker-slot',type=int,default=23);p.add_argument('--gui-port',type=int,default=19093)
    p.add_argument('--max-steps',type=int,default=20);p.add_argument('--timeout',type=float,default=900)
    p.add_argument('--l1-window',type=float,help='Accepted shared-queue option; L2 records its own observation window')
    p.add_argument('--observation-window',type=float,default=180)
    p.add_argument('--model-url');p.add_argument('--base-audio',type=Path);p.add_argument('--event-audio',type=Path)
    p.add_argument('--base-asr',type=Path);p.add_argument('--event-asr',type=Path);p.add_argument('--dry-run',action='store_true')
    args=p.parse_args();episode=load_episode(BENCH,args.episode,args.episode_file)
    if episode.get('level')!='L2':raise ValueError('real L2 definition required')
    applicable=args.model not in {'moss','minicpm_o_4_5'}
    missing=[]
    if applicable and args.model in {'gander','venus'}:
        required=['base_audio','event_audio']+(['base_asr','event_asr'] if args.model=='gander' else [])
        missing=[key for key in required if getattr(args,key) is None or not getattr(args,key).is_file()]
    python=sys.executable
    command=[str(python),'-u',str(BENCH/'scripts/run_l2_native_agent.py')]
    for key in ('model','episode','episode_file','output','worker_slot','gui_port','max_steps','timeout',
                'observation_window','model_url','base_audio','event_audio','base_asr','event_asr'):
        value=getattr(args,key)
        if value is not None:command += ['--'+key.replace('_','-'),str(value)]
    from duplexbench_l0_l5.integrations.direct_launch import direct_web, web_command, web_environment
    if direct_web(args.model, episode):
        command = web_command(command)
    elif episode['base_task']['platform'] == 'webarena' and not os.environ.get('DISPLAY'):
        command = [sys.executable, str(BENCH / 'scripts/run_with_xvfb.py'), '--', *command]
    plan=dict(model=args.model,episode_id=args.episode,level='L2',applicable=applicable,command=command,
        missing_inputs=missing,conditioned_on_l0_success=False,observation_window_s=args.observation_window,
        evaluators=['existing task-scoped semantic evaluator','original native evaluator as separate diagnostic'],
        original_initializer_only=True,source_sha256=hashlib.sha256(args.episode_file.read_bytes()).hexdigest())
    files=[BENCH/'src/duplexbench_l0_l5'/n for n in ('l2_native.py','l2_execution.py','evaluator.py')]
    files += [BENCH/'scripts'/n for n in ('run_native_l2.py','run_l2_native_agent.py','frontend_l2_platform_worker.py',
        'frontend_platform_worker.py','run_joyvl_official_smoke.py','run_gander_l0_smoke.py','run_venus_l0_smoke.py')]
    plan['adapter_sha256']={str(f.relative_to(BENCH)):hashlib.sha256(f.read_bytes()).hexdigest() for f in files}
    if args.dry_run:print(json.dumps(plan,ensure_ascii=False,indent=2));return 0
    if missing:p.error('missing frozen native inputs: '+', '.join(missing))
    args.output.mkdir(parents=True,exist_ok=False);atomic_json(args.output/'run_plan.json',plan)
    env=dict(os.environ)
    for key in ('DUPLEXBENCH_LEVEL','DUPLEXBENCH_EPISODE_SPEC','DUPLEXBENCH_TASK_SWITCH','DUPLEXBENCH_JOYAI_GUI',
                'DUPLEXBENCH_EXTERNAL_MODEL_API','HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','http_proxy','https_proxy','all_proxy'):
        env.pop(key,None)
    env['NO_PROXY']=env['no_proxy']='localhost,127.0.0.1'
    env['PYTHONPATH']=str(BENCH/'src/duplexbench_l0_l5/vendor/realtime_venus')+os.pathsep+str(BENCH.parent/'third_party/Realtime-Venus')+os.pathsep+str(BENCH/'src')+os.pathsep+env.get('PYTHONPATH','')
    if direct_web(args.model, episode):
        env = web_environment(env)
    with (args.output/'runner.log').open('w') as log:
        process=subprocess.Popen(command,cwd=BENCH.parent,env=env,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        try:process.wait(timeout=args.timeout+240)
        except BaseException:
            os.killpg(process.pid,signal.SIGTERM)
            try:process.wait(timeout=25)
            except subprocess.TimeoutExpired:os.killpg(process.pid,signal.SIGKILL);process.wait()
            raise
    result=args.output/args.episode.replace(':','_')/'l2_result.json'
    if not result.exists():
        atomic_json(result,dict(model=args.model,episode_id=args.episode,applicable=applicable,assessed=False,
            passed=None,outcome='runtime_error',reason=f'runner exited {process.returncode} without L2 evidence; inspect runner.log'))
    row=json.loads(result.read_text());atomic_json(args.output/'summary.json',row)
    print(json.dumps(row,ensure_ascii=False,indent=2))
    return 0 if row.get('passed') or not row.get('applicable',True) else 1


if __name__=='__main__':sys.exit(main())
