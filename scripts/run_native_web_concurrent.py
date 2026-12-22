"""Current Web L5 through JoyAI's existing native interaction and delegation app."""
import argparse
import asyncio
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from l5_step_budget import l5_budget

BENCH = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(BENCH/'src'))
sys.path.insert(0,str(BENCH.parent/'third_party/Realtime-Venus'))
from duplexbench_l0_l5.integrations.concurrent_web import ConcurrentWebEnvironment
from duplexbench_l0_l5.integrations.joyvl_gui_endpoint import GuiEndpoint
from duplexbench_l0_l5.l1_native import atomic_json
from duplexbench_l0_l5.l5_native import LiveL5
from duplexbench_l0_l5.platforms.l5_protocol import configure_arrival
from run_p3_browsergym_joint import arrival_text


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--episode-file',type=Path)
    parser.add_argument('--android-job-file',type=Path)
    parser.add_argument('--os-cohort',type=Path)
    parser.add_argument('--episode',required=True)
    parser.add_argument('--model',choices=['joyai','gander','venus'],default='joyai')
    parser.add_argument('--input-wav',type=Path)
    parser.add_argument('--user-turn-file',type=Path)
    parser.add_argument('--event-audio',type=Path)
    parser.add_argument('--event-user-turn-file',type=Path)
    parser.add_argument('--model-url')
    parser.add_argument('--backend-url',help='Explicit UI-Venus execution service')
    parser.add_argument('--runtime-revision',choices=['aligned_l0_v1','legacy_diagnostic'],default='aligned_l0_v1')
    parser.add_argument('--export-episode',type=Path,
                        help='Export the exact native episode for audio preparation, without starting services')
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--worker-slot',type=int,default=54)
    parser.add_argument('--gui-port',type=int,default=19094)
    parser.add_argument('--max-steps',type=int)
    parser.add_argument('--window',type=float,default=180)
    parser.add_argument('--timeout',type=float,default=900,
                        help='Total native lifecycle budget; retain 900s for formal runs')
    parser.add_argument('--delegate-timeout',type=float,default=120,
                        help='Native delegation budget; retain 120s for formal runs')
    parser.add_argument('--preflight-only',action='store_true')
    args = parser.parse_args()
    if args.os_cohort:
        source_path=args.os_cohort/'episodes.json'
        source=json.loads(source_path.read_text())['episodes'][args.episode]
        config_path=(args.os_cohort/'config/examples/joint'/(args.episode+'.json')).resolve()
        config=json.loads(config_path.read_text())
        if source['level']!='L5' or not config.get('duplexbench_joint'):
            parser.error('Current native OSWorld concurrent episode required')
        boundary=configure_arrival(source);asr=None
        base=dict(platform='osworld',task_id=args.episode,intent=config['instruction'],
                  official_config=str(config_path))
        episode={**deepcopy(source),'base_task':base}
        args.episode=episode['episode_id']
    elif args.android_job_file:
        job=next(r for r in json.loads(args.android_job_file.read_text()) if r['pair_id']==args.episode)
        source=json.loads(Path(job['spec']).read_text())['episodes'][args.episode]
        boundary=configure_arrival(source);asr=None
        base=dict(platform='androidworld',task_id=source['provenance']['task_a']['task_id'],
                  intent=source['base_instruction'])
        episode={**deepcopy(source),'base_task':base,
            'runtime_contract':{**source['runtime_contract'],'source_job':job}}
        # Native frontend folders use the full frozen episode identifier.
        args.episode=episode['episode_id']
        source_path=Path(job['spec'])
    else:
        if not args.episode_file:parser.error('--episode-file or --android-job-file required')
        source = next(r for r in map(json.loads,args.episode_file.read_text().splitlines()) if r['episode_id']==args.episode)
        if source.get('construct') != 'concurrent_dual_task':
            parser.error('Current concurrent pair required')
        boundary = configure_arrival(source)
        text, asr = arrival_text(source)
        event = dict(event_id=source['arrival_event']['event_id'],source='user',modality='text',
            payload={'text':'Task B (tab 1): '+text+'\nBoth Task A and Task B remain active.'},
            schedule={'anchor':'action_boundary','unit':'gui_action','step':boundary})
        base = deepcopy(source['tasks']['task_a'])
        base.update(platform='webarena',intent=base['official_intent'])
        episode = dict(episode_id=source['episode_id'],level='L5',base_task=base,timeline=[event],
            runtime_contract={'kind':'native_concurrent_web_v1','source_episode':source})
        source_path=args.episode_file
    budget=l5_budget(args.model,base['platform'])
    if args.max_steps is None:args.max_steps=budget['max_steps']
    if args.max_steps<1:parser.error('--max-steps must be positive')
    budget.update(effective_max_steps=args.max_steps,rule_satisfied=args.max_steps==budget['max_steps'])
    episode['l5_step_budget']=budget
    runtime_binding=None
    if args.model in {'gander','venus'} and args.runtime_revision=='aligned_l0_v1':
        from l5_duplex_runtime import configure, validate_eligibility
        runtime_binding=configure(args.model,base['platform'],os.environ,args.backend_url,
            require_endpoint=not (args.export_episode or args.preflight_only))
        validate_eligibility(source,args.model,base['platform'])
        if not budget['rule_satisfied']:
            raise ValueError('Formal duplex L5 must use twice its corresponding L0 cap')
    gate = source.get('model_l0_success_gate')
    if gate is not None:
        if gate['model'] != args.model:
            raise ValueError('L5 cohort belongs to a different evaluated model')
        for role in ['task_a', 'task_b']:
            evidence = gate[role]
            if evidence['model'] != args.model or evidence['official_score'] != 1:
                raise ValueError('Both L5 tasks require this model own L0 full success')
            if hashlib.sha256(Path(evidence['l0_result']).read_bytes()).hexdigest() != evidence['l0_result_sha256']:
                raise ValueError('Frozen model-specific L0 evidence changed')
            if os.environ.get('DUPLEXBENCH_L5_GUI_BACKEND')=='ui_venus_2':
                receipt=Path(evidence['l0_result']).parent/'l0_backend_binding.json'
                if not receipt.exists()or json.loads(receipt.read_text()).get('gui_backend')!='ui_venus_2':
                    raise ValueError('L5 backend differs from its L0 eligibility evidence; generate the corresponding new L0 success pool first')
        episode['model_l0_success_gate'] = deepcopy(gate)
    if args.export_episode:
        args.export_episode.parent.mkdir(parents=True,exist_ok=True)
        with args.export_episode.open('x') as stream:
            stream.write(json.dumps(episode,ensure_ascii=False)+'\n')
        return
    if args.preflight_only:
        if args.android_job_file or args.os_cohort:
            from duplexbench_l0_l5.integrations.concurrent_platform import ConcurrentPlatformEnvironment
            out=args.output.resolve();out.mkdir(parents=True,exist_ok=False)
            live=LiveL5(episode,args.model,out,window_s=args.window)
            environment=ConcurrentPlatformEnvironment(episode,out,live)
            try:
                await asyncio.to_thread(environment.reset,base,42)
                await asyncio.to_thread(environment.arrive)
                await asyncio.to_thread(environment.capture)
                atomic_json(out/'preflight_result.json',dict(passed=True,model_invoked=False,
                    formal_smoke=False,platform=base['platform'],source_path=str(source_path)))
            finally:await asyncio.to_thread(environment.close)
            return
        from duplexbench_l0_l5.integrations.webarena.worker_instances import config_for_worker
        from run_p3_browsergym_joint import active_task
        out = args.output.resolve()
        out.mkdir(parents=True,exist_ok=False)
        config = config_for_worker(json.loads((BENCH/'configs/config.json').read_text()),args.worker_slot)
        atomic_json(out/'config.json',config)
        os.environ['DUPLEXBENCH_CONFIG'] = str(out/'config.json')
        os.environ['DUPLEXBENCH_WEBARENA_WORKER_SLOT'] = str(args.worker_slot)
        live = LiveL5(episode,'joyai',out,window_s=args.window)
        environment = ConcurrentWebEnvironment(episode,out,live)
        try:
            def check():
                environment.reset(base,42)
                environment.arrive()
                owners = []
                for index in (0,1,0):
                    environment.raw = environment.runtime.step({'action':'tab_focus','index':index},step_index=0).observation
                    owners.append(active_task(environment.raw))
                if owners != ['task_a','task_b','task_a']:
                    raise RuntimeError('Workspace focus preflight failed')
                atomic_json(out/'preflight_result.json',dict(passed=True,model_invoked=False,
                    formal_smoke=False,workspace_sequence=owners))
            # Sync Playwright must run outside the asyncio event-loop thread.
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                try:
                    await asyncio.wrap_future(pool.submit(check))
                finally:
                    await asyncio.wrap_future(pool.submit(environment.close))
        except Exception:
            import traceback
            (out/'runtime_error.txt').write_text(traceback.format_exc())
            raise
        return
    import importlib
    native = importlib.import_module({'joyai':'run_joyvl_official_smoke',
        'gander':'run_gander_l0_smoke','venus':'run_venus_l0_smoke'}[args.model])
    holder = {}
    backend = os.environ.get('DUPLEXBENCH_L5_GUI_BACKEND','qwen')
    if backend not in {'qwen','ui_venus_2'}:
        parser.error('Unsupported L5 GUI backend')
    if backend == 'ui_venus_2' and base['platform']=='webarena':
        from duplexbench_l0_l5.integrations.official_web_direct import BoundaryWebAgent
        def backend_factory():
            holder['backend_runs']=holder.get('backend_runs',0)+1
            output=holder['live'].output/'ui_venus_backend'/f"delegation_{holder['backend_runs']:04d}"
            return BoundaryWebAgent('ui_venus_2',output,joint_task=True,max_steps=args.max_steps)
        native.QwenAgentAdapter = backend_factory
    def live_factory(ep, model, output, ignored_args):
        if base['platform']=='osworld':
            from duplexbench_l0_l5.l5_os_collection import OSCollectionL5, mode as os_evaluation_mode
            live = OSCollectionL5(ep,model,output,window_s=args.window)
        else:
            live = LiveL5(ep,model,output,window_s=args.window)
        holder['live'] = live
        atomic_json(output/'run_plan.json',dict(model=model,episode=ep,online_execution=True,
            protocol_revision='levels_20261025',source_sha256=hashlib.sha256(source_path.read_bytes()).hexdigest(),
            scoring_mode=os_evaluation_mode() if base['platform']=='osworld' else 'switch_boundary',native_frontend=args.model+'_native_interaction',
            arrival_boundary=boundary,arrival_asr=asr,max_steps=args.max_steps,step_budget=budget))
        atomic_json(output/'gui_backend_binding.json',dict(model=backend,platform=base['platform'],base_url=os.environ.get('DUPLEXBENCH_DIRECT_BASE_URL'),actual_gui_execution=True))
        if runtime_binding:atomic_json(output/'duplex_l5_runtime.json',runtime_binding)
        if os.environ.get('DUPLEXBENCH_L5_INITIAL_FOCUS_REVISION'):
            atomic_json(output/'initialization_protocol.json',dict(
                revision=os.environ['DUPLEXBENCH_L5_INITIAL_FOCUS_REVISION'],
                require_initial_task_a_focus=True,original_task_pair_and_arrival_boundary_unchanged=True))
        atomic_json(output/'execution_lifecycle.json',dict(
            policy='finish_after_gui_work_settles',minimum_observation_seconds=args.window,
            idle_feedback_grace_seconds=30,total_timeout_seconds=900,gui_action_budget=args.max_steps,
            active_work_is_not_cancelled_at_l1_window=True))
        return live
    class BoundGui(GuiEndpoint):
        async def initialize(self):
            await super().initialize()
            holder['live'].owner_call = self.gui_call
    native.live_l1 = live_factory
    native.load_episode = lambda *a,**kw: episode
    native.BrowserGymEnvironmentAdapter = lambda ep,out:ConcurrentWebEnvironment(ep,out,holder['live'])
    native.GuiEndpoint = BoundGui
    if args.android_job_file or args.os_cohort:
        from duplexbench_l0_l5.integrations.concurrent_platform import ConcurrentPlatformEnvironment
        native.PlatformSession=lambda ep,out:ConcurrentPlatformEnvironment(ep,out,holder['live'])
    if args.model != 'joyai':
        if not args.input_wav or not args.event_audio:
            parser.error('Native audio frontends require task and event audio')
        if args.model == 'gander' and (not args.user_turn_file or not args.event_user_turn_file):
            parser.error('Gander requires independent ASR receipts for both audio inputs')
        options = SimpleNamespace(episode=args.episode,episode_file=args.episode_file,
            output=args.output.resolve(),worker_slot=args.worker_slot,max_steps=args.max_steps,
            timeout=args.timeout,delegate_timeout=args.delegate_timeout,l1_window=args.window,
            input_wav=args.input_wav,user_turn_file=args.user_turn_file,typed_task=False,
            l1_audio_file=args.event_audio,l1_user_turn_file=args.event_user_turn_file)
        if args.model == 'gander':
            options.model_url=args.model_url or 'ws://127.0.0.1:8091/v1/realtime?duplex=1'
        else:
            from duplexbench_l0_l5.integrations.venus_gui_provider import QwenGuiProvider
            class BoundProvider(QwenGuiProvider):
                async def initialize(self):
                    value = await super().initialize()
                    holder['live'].owner_call = self._environment_call
                    return value
            native.QwenGuiProvider = BoundProvider
            options.model_url=args.model_url or 'http://127.0.0.1:8031'
            options.frontend_config=BENCH/'configs/realtime_venus/gui_frontend.json'
            settings, options.model_timeout=native.frontend_settings(options.frontend_config)
            options.length_penalty=settings.length_penalty
            options.wait_for_feedback_playback=False
        await native.run(options)
        return
    sys.argv = [native.__file__,args.episode,'--output',str(args.output.resolve()),
        '--worker-slot',str(args.worker_slot),'--gui-port',str(args.gui_port),
        '--max-steps',str(args.max_steps),'--timeout','900','--l0-only','--l1-window',str(args.window)]
    await native.main()


if __name__ == '__main__':
    asyncio.run(main())
