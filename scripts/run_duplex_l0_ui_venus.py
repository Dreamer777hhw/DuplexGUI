"""Native Gander/Venus L0 with explicitly bound UI-Venus GUI execution."""
import argparse
import asyncio
import importlib
import json
import os
import hashlib
from pathlib import Path

BENCH=Path(__file__).resolve().parents[1]


def bind_web_backend(module, output):
    from duplexbench_l0_l5.integrations.official_web_direct import OfficialWebEnvironment, BoundaryWebAgent
    module.BrowserGymEnvironmentAdapter=OfficialWebEnvironment
    counter=[0]
    def factory():
        counter[0]+=1
        folder=output/'backend_delegations'/f'{counter[0]:04d}'
        folder.mkdir(parents=True,exist_ok=False)
        (folder/'binding.json').write_text(json.dumps(dict(
            backend='ui_venus_2',environment='OfficialWebEnvironment',policy='BoundaryWebAgent',
            base_url=os.environ['DUPLEXBENCH_DIRECT_BASE_URL'],frontend_prompt_changed=False),indent=2))
        return BoundaryWebAgent('ui_venus_2',folder)
    module.QwenAgentAdapter=factory


def main():
    p=argparse.ArgumentParser(__doc__)
    p.add_argument('--model',choices=['gander','venus'],required=True)
    p.add_argument('--episode',required=True);p.add_argument('--episode-file',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True);p.add_argument('--model-url',required=True)
    p.add_argument('--backend-url',required=True);p.add_argument('--worker-slot',type=int,required=True)
    p.add_argument('--input-wav',type=Path,required=True);p.add_argument('--user-turn-file',type=Path)
    p.add_argument('--max-steps',type=int,default=50);p.add_argument('--timeout',type=float,default=900)
    p.add_argument('--delegate-timeout',type=float,default=120)
    args=p.parse_args()
    ep=next(json.loads(l)for l in args.episode_file.read_text().splitlines()if json.loads(l)['episode_id']==args.episode)
    if ep['level']!='L0':raise ValueError('Only full L0 migration is admitted by this entry point')
    os.environ.update(DUPLEXBENCH_DIRECT_MODEL='ui_venus_2',DUPLEXBENCH_DIRECT_BASE_URL=args.backend_url,
                      DUPLEXBENCH_NATIVE_EPISODE_ENTRY='qwen_native_episode_v1')
    module=importlib.import_module(f'run_{args.model}_l0_smoke')
    platform=ep['base_task']['platform']
    if platform=='webarena':bind_web_backend(module,args.output/args.episode.replace(':','_'))
    else:os.environ['DUPLEXBENCH_PLATFORM_PYTHON']='./local/envs/gui_agent_'+('android'if platform=='androidworld'else'osworld')+'/bin/python'
    args.typed_task=False;args.l1_window=30.;args.l1_audio_file=None;args.l1_user_turn_file=None
    if args.model=='venus':
        args.frontend_config=BENCH/'configs/realtime_venus/gui_frontend.json'
        duplex,args.model_timeout=module.frontend_settings(args.frontend_config)
        args.length_penalty=duplex.length_penalty;args.wait_for_feedback_playback=False
    asyncio.run(module.run(args))
    directory=args.output/args.episode.replace(':','_')
    if directory.exists():
        (directory/'l0_backend_binding.json').write_text(json.dumps(dict(
            model=args.model,platform=platform,gui_backend='ui_venus_2',
            l0_max_steps=args.max_steps,backend_url=args.backend_url,
            wrapper_source_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()),indent=2)+'\n')


if __name__=='__main__':main()
