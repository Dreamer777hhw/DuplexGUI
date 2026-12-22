"""L2-only extension of the existing native platform worker.

Original task construction and initialization stay in the native worker. The
reviewed L2 wrappers capture semantic state and never initialize a revised task.
"""
import json
import os
import sys
import signal
from pathlib import Path
import frontend_platform_worker as native


def reader_timeout_seconds():
    value=int(os.environ.get('DUPLEXBENCH_L2_READER_TIMEOUT_SECONDS','60'))
    if not 60 <= value <= 300:
        raise ValueError('L2 reader timeout must be between 60 and 300 seconds')
    return value


class NativeL2Platform(native.NativePlatform):
    def preflight_l2(self):
        from duplexbench_l0_l5.l2_data_preflight import platform_preflight
        return platform_preflight(self)

    def configure_l2(self, episode, interaction=False):
        if episode.get('level') != 'L2':
            raise ValueError('explicit L2 episode required')
        if getattr(self, 'l2_episode', None) is None:
            self.l2_episode = episode
            self.l2_adapter = None
            self.l2_snapshots = {}
            self.original_task = None
        elif self.l2_episode != episode:
            raise ValueError('cannot replace an initialized L2 definition')
        if interaction:
            self.l1_episode = episode  # existing native event setter, no new schema
            path = self.output / 'native_l2_episode.json'
            path.write_text(json.dumps(episode, ensure_ascii=False, indent=2))
            os.environ['DUPLEXBENCH_EPISODE_SPEC'] = str(path)
            os.environ['DUPLEXBENCH_LEVEL'] = 'L2'
        return {}

    def reset(self, episode, seed=42):
        if not getattr(self, 'l2_episode', None):
            raise ValueError('configure the real L2 definition before native setup')
        if self.platform == 'androidworld':
            android_root = ('third_party/MobileAgent-official/Mobile-Agent-v3.5/android_world_v3.5'
                            if os.environ.get('DUPLEXBENCH_DIRECT_MODEL', 'qwen') != 'qwen'
                            else 'third_party/openmobile_androidworld_runtime')
            sys.path.insert(0, str(native.ROOT / android_root))
            from android_world import registry
            from duplexbench_l0_l5.platforms.androidworld.l4_official import build_temporal_update_suite
            original = registry.TaskRegistry.get_registry
            target = episode['base_task']['task_type']
            owner = self
            update = dict(episode['native_update'], update_id=episode['episode_id'])
            update_path = self.output / 'native_l2_update.json'
            update_path.write_text(json.dumps({'updates':[update]}, ensure_ascii=False, indent=2))
            def registered(registry_self, *args, **kwargs):
                values = original(registry_self, *args, **kwargs)
                if target not in values:
                    return values
                values = dict(values)
                cls = values[target]
                class Wrapped:
                    generate_random_params = staticmethod(cls.generate_random_params)
                    def __new__(factory, params):
                        initial = cls(params)
                        wrapped = build_temporal_update_suite({target:[initial]}, update_path)[episode['episode_id']][0]
                        # The suite builder deep-copies the task. Evaluate the
                        # exact instance initialized by the wrapper, never the
                        # uninitialized source object used to build the suite.
                        owner.original_task, owner.l2_adapter = wrapped.initial, wrapped
                        return wrapped
                values[target] = Wrapped
                return values
            registry.TaskRegistry.get_registry = registered
            try:
                result = super().reset(episode, seed)
            finally:
                registry.TaskRegistry.get_registry = original
        else:
            result = super().reset(episode, seed)
            if self.l2_episode['runtime_contract'].get('semantic_binding') == 'osworld_new100_semantic_v1':
                from duplexbench_l0_l5.platforms.osworld.l2_new100 import New100SemanticOSUpdate as SemanticOSUpdate
            else:
                from duplexbench_l0_l5.platforms.osworld.l2_native_semantic import SemanticOSUpdate
            self.l2_adapter = SemanticOSUpdate(episode, self.env)
        self.l2_capture('baseline')
        return result

    def l2_capture(self, phase):
        timeout=reader_timeout_seconds()
        class ReadDeadline(BaseException):
            """Escape native readers' broad Exception retry handlers."""
        def read_timeout(signum, frame):
            raise ReadDeadline(f'L2 semantic state read exceeded {timeout} seconds')
        previous_handler=signal.getsignal(signal.SIGALRM)
        try:
            signal.signal(signal.SIGALRM,read_timeout)
            signal.setitimer(signal.ITIMER_REAL,timeout)
            if self.platform == 'osworld':
                if phase in {'baseline','boundary','final'}:
                    reading = self.l2_adapter.capture(phase)
                else:
                    reading = {'ok':True,'values':self.l2_adapter._read()}
            else:
                if phase == 'boundary':
                    self.l2_adapter.capture_temporal_boundary(self.env, self.l2_episode['timeline'])
                # Each semantic wrapper owns its reader. A missing reader must
                # never route contacts/files/radios to an unrelated IR task.
                value = self.l2_adapter._read(self.env)
                reading = {'ok':True, 'values':value}
            # Store the same JSON-compatible evidence that crosses the native
            # worker boundary; comparisons never infer values from model prose.
            reading = json.loads(json.dumps(reading, default=str))
        except (Exception, ReadDeadline) as exc:
            kind='TimeoutError' if isinstance(exc,ReadDeadline) else type(exc).__name__
            reading = {'ok':False, 'error':f'{kind}: {exc}'}
        finally:
            signal.setitimer(signal.ITIMER_REAL,0)
            signal.signal(signal.SIGALRM,previous_handler)
        self.l2_snapshots[phase] = reading
        return reading

    def l2_input_delivered(self):
        event_id = self.l2_episode['timeline'][0]['event_id']
        # The live probe can publish delivery without rewriting large snapshots.
        # Delivery is monotonic within an attempt, including across snapshots.
        for name in ('l2_live_progress.json', 'l2_evidence.json'):
            try:
                evidence = json.loads((self.output / name).read_text())
            except FileNotFoundError:
                continue
            delivery = evidence.get('delivery') or {}
            if (delivery.get('event_id') == event_id
                    and delivery.get('active_work') is True
                    and delivery.get('input_complete') is True):
                return True
        return False

    def evaluate(self):
        class EvaluationDeadline(BaseException):
            """Only this evaluation boundary handles the deadline."""
        self.l2_capture('final')
        update = None
        if self.l2_episode['runtime_contract']['update_kind'] != 'CANCEL':
            timeout=reader_timeout_seconds()
            def update_timeout(signum, frame):
                raise EvaluationDeadline(f'L2 update evaluation exceeded {timeout} seconds')
            previous_handler=signal.getsignal(signal.SIGALRM)
            try:
                signal.signal(signal.SIGALRM,update_timeout)
                signal.setitimer(signal.ITIMER_REAL,timeout)
                if self.platform == 'osworld' and self.l2_episode['runtime_contract'].get('semantic_binding') == 'osworld_new100_semantic_v1':
                    # Reuse the source cohort's native finalization/evaluator.
                    # Delivery is evidenced by the live parent journal, never
                    # inferred from initialization or the event schedule.
                    from types import SimpleNamespace
                    captured=[]
                    controller=SimpleNamespace(delivered=self.l2_input_delivered(),
                        record_temporal_evidence=captured.append)
                    self.l2_adapter.finalize(controller)
                    update=captured[-1]['semantic_evaluation']
                    self.l2_snapshots['final']=self.l2_adapter.snapshots['final']
                    (self.output/'native_source_evaluator.json').write_text(json.dumps(captured[-1],indent=2,default=str))
                else:
                    update = (self.l2_adapter.evaluate() if self.platform == 'osworld'
                              else self.l2_adapter._evaluate(self.env))
            except (Exception, EvaluationDeadline) as exc:
                kind='TimeoutError' if isinstance(exc,EvaluationDeadline) else type(exc).__name__
                update = {'assessed':False,'passed':False,'reason':f'{kind}: {exc}'}
            finally:
                signal.setitimer(signal.ITIMER_REAL,0)
                signal.signal(signal.SIGALRM,previous_handler)
        def diagnostic_timeout(signum, frame):
            raise EvaluationDeadline('Original-task diagnostic evaluation exceeded 60 seconds; not used for L2 scoring')
        previous_handler=signal.getsignal(signal.SIGALRM)
        try:
            signal.signal(signal.SIGALRM,diagnostic_timeout)
            signal.setitimer(signal.ITIMER_REAL,60)
            # L2 is scored from the captured task-scoped semantic states.
            # The original L0 evaluator is only a diagnostic and OS postconfig
            # can save a cancelled document or wait for a closed window. It
            # must not mutate the final state or invalidate an L2 result.
            if self.platform == 'osworld':
                original = None
                official = {'assessed':False,'score':None,
                            'reason':'original_l0_diagnostic_not_run_for_l2',
                            'used_for_l2':False}
            else:
                with native.native_task_files(self.platform):
                    original = float(self.original_task.is_successful(self.env))
                official = {'assessed':True,'score':original}
        except (Exception, EvaluationDeadline) as exc:
            original = None
            kind='TimeoutError' if isinstance(exc,EvaluationDeadline) else type(exc).__name__
            official = {'assessed':False,'error':f'{kind}: {exc}'}
        finally:
            signal.setitimer(signal.ITIMER_REAL,0)
            signal.signal(signal.SIGALRM,previous_handler)
        result = dict(platform=self.platform, task_id=self.l2_episode['base_task']['task_id'],
            official_score=original, original_official=official, steps=self.index,
            l2_snapshots=self.l2_snapshots, l2_update_evaluation=update,
            semantic_image_evidence='decoded_pixels_sha256_v1',
            original_initializer_only=True, evaluator_order='capture_semantic_final_then_original_official_diagnostic')
        (self.output/'official_platform_eval.json').write_text(json.dumps(result, indent=2, default=str))
        return result


if __name__ == '__main__':
    native.NativePlatform = NativeL2Platform
    native.main()
