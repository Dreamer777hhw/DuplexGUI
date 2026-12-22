"""Native Android L5 workspaces around the existing delegated GUI agent."""
import json
import os
import random
import sys
from pathlib import Path
import frontend_platform_worker as native
from duplexbench_l0_l5.l5_os_collection import enabled as collection_only, collection_result


class NativeL5Platform(native.NativePlatform):
    def agent_start(self,task):
        result=super().agent_start(task)
        if self.platform=='androidworld':
            from duplexbench_l0_l5.integrations.official_mobile_policy import OfficialMobilePolicy
            if isinstance(self.agent,OfficialMobilePolicy):
                # A new delegation resets native history, never global L5 time.
                self.agent.completed_actions=self.index
        return result

    def observe(self):
        if self.platform!='androidworld' or not hasattr(self,'task'):
            return super().observe()
        from android_world.env import adb_utils
        for _ in range(3):
            before,_=adb_utils.get_current_activity(self.env.controller)
            observation=super().observe()
            after,_=adb_utils.get_current_activity(self.env.controller)
            if before==after:
                shape=self.state.pixels.shape
                owner=self.task.boundary_owner(after,self.state.ui_elements,(shape[1],shape[0]))
                observation['metadata'].update(foreground_activity=after,active_task=owner,
                    native_context_revision='native_activity_ui_snapshot_v2')
                return observation
        raise RuntimeError('Android foreground changed during duplex L5 frame capture')

    def configure_l5(self, episode):
        if episode['level']!='L5' or self.platform not in {'androidworld','osworld'}:
            raise ValueError('Current native concurrent episode required')
        self.episode=episode
        self.delivered=False
        if self.platform=='osworld':os.environ['DUPLEXBENCH_OS_ISOLATED_EVAL']='0' if collection_only() else '1'
        return {}

    def reset(self, episode, seed=42):
        random.seed(seed)
        self.episode=episode
        if self.platform=='osworld':
            result=super().reset(episode,seed)
            import time
            # Preserve the historical default. The explicit override is for
            # matched initialization diagnostics, recorded with their cohort.
            settle=float(os.environ.get('DUPLEXBENCH_OS_L5_SETTLE_SECONDS','60'))
            import math
            if not math.isfinite(settle) or settle < 0:
                raise ValueError('Nonnegative finite L5 settling period required')
            focus_revision=os.environ.get('DUPLEXBENCH_L5_INITIAL_FOCUS_REVISION')
            if focus_revision == 'task_b_on_arrival_v4':
                joint=self.task['duplexbench_joint']
                sources=joint['source_configs']
                a=json.loads(native.Path(sources['task_a']).read_text())
                b=json.loads(native.Path(sources['task_b']).read_text())
                if (settle != 0 or joint.get('initialization_revision') != focus_revision
                        or self.task['config'] != a['config']):
                    raise ValueError('Deferred B requires exact native A-only setup and zero extra wait')
                from duplexbench_l0_l5.integrations.concurrent_os import ConcurrentOSState
                self.concurrent_os=ConcurrentOSState(self.env,self.task)
                self._deferred_b_setup=b['config']
                self._deferred_b_initialized=False
                self._deferred_b_attempted=False
                (self.output/'initial_task_a_focus.json').write_text(json.dumps(dict(
                    revision=focus_revision,initialization_order='native_A_then_B_at_arrival',
                    native_a_reset_observation=True,post_reset_forced_focus=False,
                    extra_post_reset_wait=0,b_initialized=False,model_invoked=False),indent=2))
                return result
            if focus_revision == 'task_a_native_entry_v3':
                joint=self.task['duplexbench_joint']
                sources=joint['source_configs']
                a=json.loads(native.Path(sources['task_a']).read_text())
                b=json.loads(native.Path(sources['task_b']).read_text())
                desktop={'type':'execute','parameters':{'command':'wmctrl -k on','shell':True}}
                if (settle != 0 or joint.get('initialization_revision') != focus_revision
                        or self.task['config'] != b['config']+[desktop]+a['config']):
                    raise ValueError('Native A entry requires frozen B -> desktop -> A setup and zero extra wait')
                from duplexbench_l0_l5.integrations.concurrent_os import ConcurrentOSState
                self.concurrent_os=ConcurrentOSState(self.env,self.task)
                (self.output/'initial_task_a_focus.json').write_text(json.dumps(dict(
                    revision=focus_revision,initialization_order='B_then_desktop_then_native_A',
                    native_a_reset_observation=True,post_reset_forced_focus=False,
                    extra_post_reset_wait=0,b_state_retained=True,model_invoked=False),indent=2))
                (self.output/'initial_settle.json').write_text(json.dumps(dict(
                    seconds=0,default_seconds=60,diagnostic_override=True,revision=focus_revision),indent=2))
                # Use the same native reset observation as L0, including valid
                # desktop/app-launch transitions. Never synthesize an old frame.
                return result
            time.sleep(settle)
            (self.output/'initial_settle.json').write_text(json.dumps(dict(
                seconds=settle,default_seconds=60,diagnostic_override='DUPLEXBENCH_OS_L5_SETTLE_SECONDS' in os.environ),indent=2))
            if focus_revision in {'task_a_focus_v1','task_a_focus_v2','qwen_native_mobile_entry_v1'}:
                from duplexbench_l0_l5.platforms.osworld.joint_context import prepare_task_a_context, InitialTaskContextError
                try:
                    classes,evidence=prepare_task_a_context(self.env,self.task['duplexbench_joint'])
                except InitialTaskContextError as exc:
                    (self.output/'initial_task_a_focus_error.json').write_text(json.dumps(exc.evidence,indent=2))
                    raise
                (self.output/'initial_task_a_focus.json').write_text(json.dumps(dict(
                    revision=focus_revision,initialization_order='B_then_A',
                    classes=sorted(classes),evidence=evidence,model_invoked=False),indent=2))
            from duplexbench_l0_l5.integrations.concurrent_os import ConcurrentOSState
            self.concurrent_os=ConcurrentOSState(self.env,self.task)
            return self.observe()
        job=episode['runtime_contract']['source_job']
        os.environ.setdefault('DUPLEXBENCH_FROZEN_PARAMS_ROOT',str(Path(job['pairs']).resolve().parents[1]))
        android_root=('third_party/MobileAgent-official/Mobile-Agent-v3.5/android_world_v3.5'
                      if os.environ.get('DUPLEXBENCH_DIRECT_MODEL','qwen')!='qwen'
                      else 'third_party/openmobile_androidworld_runtime')
        sys.path.insert(0,str(native.ROOT/android_root))
        from absl import flags
        if not flags.FLAGS.is_parsed():flags.FLAGS(['native-l5-worker'])
        from android_world import registry,suite_utils
        from android_world.env import env_launcher
        from duplexbench_l0_l5.platforms.androidworld.l4_official import build_joint_suite
        from shutil import which
        console_port=int(os.environ['DUPLEXBENCH_ANDROID_CONSOLE_PORT'])
        adb_path=os.environ.get('DUPLEXBENCH_ANDROID_ADB_PATH',which('adb') or 'adb')
        (self.output/'android_transport.json').write_text(json.dumps(dict(
            console_port=console_port,adb_path=adb_path,revision='owned_console_auth_v1'),indent=2))
        self.env=env_launcher.load_and_setup_env(
            console_port=console_port,
            grpc_port=int(os.environ['DUPLEXBENCH_ANDROID_GRPC_PORT']),emulator_setup=False,
            adb_path=adb_path)
        tasks=registry.TaskRegistry().get_registry(family=registry.TaskRegistry.ANDROID_WORLD_FAMILY)
        suite=suite_utils.create_suite(tasks,n_task_combinations=1,seed=seed,tasks=job['tasks'].split(','))
        suite.suite_family=registry.TaskRegistry.ANDROID_WORLD_FAMILY
        self.task=build_joint_suite(suite,job['pairs'])[job['pair_id']][0]
        self.task.max_n_steps=episode.get('l5_step_budget',{}).get('effective_max_steps',100)
        with native.native_task_files(self.platform):self.task.initialize_task(self.env)
        if self.task.goal!=episode['base_task']['intent']:
            raise ValueError('Frozen Task A goal differs from native initialization')
        if os.environ.get('DUPLEXBENCH_L5_INITIAL_FOCUS_REVISION')=='qwen_native_mobile_entry_v1':
            from duplexbench_l0_l5.platforms.androidworld.native_entry import enter_initialized_task
            from android_world.env import adb_utils
            before,_=adb_utils.get_current_activity(self.env.controller)
            receipt=enter_initialized_task(self.env,self.task)
            observation=self.observe()
            activity,_=adb_utils.get_current_activity(self.env.controller)
            owner=self.task._boundary_owner_in_env(activity,self.env)
            if owner=='task_b':
                raise ValueError('Native episode entry left Task B foreground')
            import base64
            (self.output/'initial_model_frame.png').write_bytes(base64.b64decode(observation['screenshot']))
            (self.output/'initial_task_a_focus.json').write_text(json.dumps(dict(
                receipt,revision='qwen_native_mobile_entry_v1',
                initialization_order='B_then_A_then_native_episode_reset',
                before_entry_activity=before,foreground_activity=activity,
                foreground_owner=owner,b_initialized=True,model_invoked=False),indent=2))
            return observation
        if os.environ.get('DUPLEXBENCH_L5_INITIAL_FOCUS_REVISION')=='task_a_focus_v2':
            from android_world.env import adb_utils
            activity,_=adb_utils.get_current_activity(self.env.controller)
            if not activity:raise ValueError('Missing native initial Android activity')
            owner=self.task._boundary_owner_in_env(activity,self.env)
            if owner=='task_b':raise ValueError('Task B remained foreground after native task A initialization')
            (self.output/'initial_task_a_focus.json').write_text(json.dumps(dict(
                revision='task_a_focus_v2',initialization_order='B_then_home_then_A',
                foreground_activity=activity,foreground_owner=owner,
                task_a_goal=self.task.task_a.goal,b_initialized=True,model_invoked=False),indent=2))
        observation=self.observe()
        import base64
        (self.output/'initial_model_frame.png').write_bytes(base64.b64decode(observation['screenshot']))
        return observation

    def mark_delivery(self, delivered):
        self.delivered=self.delivered or bool(delivered)
        return {}

    def arrive(self):
        if self.platform=='osworld' and hasattr(self,'_deferred_b_setup'):
            if self._deferred_b_initialized:
                return {'initialized':True,'forced_task_switch':False,'already_initialized':True}
            if self._deferred_b_attempted:
                raise RuntimeError('Partial B initialization must be reviewed before retry')
            self._deferred_b_attempted=True
            from duplexbench_l0_l5.platforms.osworld.joint_context import desktop_context
            before=desktop_context(self.env)
            receipt=dict(revision='task_b_on_arrival_v4',trigger='arrival_boundary',before=before,
                         setup=self._deferred_b_setup,model_gui_action=False)
            try:
                hidden=self.env.controller.execute_python_command(
                    "import subprocess;subprocess.run(['wmctrl','-k','on'],check=True)")
                if not isinstance(hidden,dict) or hidden.get('returncode') != 0:
                    raise ValueError('Cannot isolate B setup on the native desktop')
                if not self.env.setup_controller.setup(self._deferred_b_setup,False):
                    raise ValueError('Native task B setup failed')
                target=before.get('foreground')
                command=(['wmctrl','-ia',target['id']] if target and target.get('wm_class')
                         else ['wmctrl','-k','on'])
                restored=self.env.controller.execute_python_command(
                    'import subprocess;subprocess.run('+json.dumps(command)+',check=True)')
                if not isinstance(restored,dict) or restored.get('returncode') != 0:
                    raise ValueError('Cannot restore A after native B setup')
                after=desktop_context(self.env)
                a_classes=self.concurrent_os.owners['task_a']
                a_ids={w['id'] for w in before['windows'] if w.get('wm_class') in a_classes}
                if not a_ids.issubset({w['id'] for w in after['windows']}):
                    raise ValueError('Task B setup destroyed a native task A window')
                if target and target.get('wm_class') in a_classes:
                    if (after.get('foreground') or {}).get('id') != target['id']:
                        raise ValueError('Task A foreground restoration was not confirmed')
                receipt.update(after=after,initialized=True,a_windows_retained=True)
                self._deferred_b_initialized=True
            except Exception as exc:
                receipt.update(initialized=False,error=repr(exc))
                raise
            finally:
                (self.output/'deferred_b_initialization.json').write_text(json.dumps(receipt,indent=2))
            return {'initialized':True,'forced_task_switch':False,'a_windows_retained':True}
        # Both apps were initialized using the same joint suite as the direct
        # model runner. Arrival reveals B; it never switches the foreground.
        return {'initialized':True,'forced_task_switch':False}

    def act(self, events=()):
        if self.platform=='osworld':return super().act(events)
        step=self.index
        before=self.task.before_joint_action(self.env,step)
        result=super().act(events)
        # The upstream single-task Qwen agent returns done=True for an answer.
        # Keep the executed reply, but let the existing joint ledger own L5
        # completion. Explicit status/terminate and failures remain terminal.
        executed=getattr(self.agent,'_duplex_last_executed_action',None) or {}
        if (executed.get('action_type')=='answer'
                and result['action'].get('action')=='stop'
                and result['action'].get('status')=='success'):
            result={**result,'action':{'action':'respond','message':executed.get('text','')}}
        self.task.after_joint_action(self.env,before,step,self.delivered)
        answer=self.env.interaction_cache
        if isinstance(answer,str) and answer.strip():self.task.record_answer(self.env,answer)
        (self.output/'switch_boundary_evidence.json').write_text(json.dumps(self.task.completions.boundaries,indent=2))
        return result

    def finish_after_reply(self):
        if self.platform=='osworld':return self.concurrent_os.finish_after_reply(self.index,self.delivered)
        return self.task.finish_after_reply(self.env,self.index,self.delivered)

    def evaluate(self):
        if self.platform=='osworld' and collection_only():
            from duplexbench_l0_l5.l5_os_collection import export_final_files
            from duplexbench_l0_l5.l1_native import atomic_json
            atomic_json(self.output/'collection_timing.json', self.concurrent_os.action_timing)
            # Retain final screenshot without running task evaluators.
            self.observe()
            export_final_files(self.env,self.task,self.output)
            return collection_result(dict(delivery_verified=self.delivered,steps=self.index,gui_execution=True))
        if self.platform=='osworld':return self.concurrent_os.finish(self.index,self.delivered)
        self.task.finalize_boundaries(self.env,self.index,self.delivered)
        components=self.task.completions.components()
        assessed=self.delivered and len(components)==2 and all(v.get('assessed') for v in components.values())
        return dict(assessed=assessed,passed=bool(assessed and self.task.completions.all_completed),
            components=components,switch_boundaries=self.task.completions.boundaries,
            scoring_mode='switch_boundary',gui_execution=True,delivery_verified=self.delivered)

    def step(self, action):
        if self.platform!='osworld':return super().step(action)
        for command in action['commands']:
            self.raw,_,_,_=self.concurrent_os.step(command,self.index,self.delivered)
            self.index+=1
        return [self.observe(),False]


if __name__=='__main__':
    native.NativePlatform=NativeL5Platform
    native.main()
