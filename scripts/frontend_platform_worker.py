"""Native AndroidWorld/OSWorld lifecycle and existing Qwen agents over JSON RPC.

Runs in the platform's own Python environment. Task setup/evaluation always use
the original task; the GUI agent receives only the frontend's delegated goal.
"""
import argparse
import base64
import copy
import contextlib
import io
import json
import os
from pathlib import Path
import random
import sys
import traceback
import faulthandler
import fcntl

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'src'))


@contextlib.contextmanager
def native_task_files(platform):
    if platform != 'androidworld':
        yield
        return
    with open('/tmp/duplexbench_androidworld_setup.lock','a') as setup_lock:
        fcntl.flock(setup_lock,fcntl.LOCK_EX)
        yield


class NativePlatform:
    def __init__(self, platform, output):
        self.platform, self.output = platform, Path(output)
        self.env = self.agent = self.task = None
        self.goal = ''
        self.index = 0
        self.agent_runs = 0
        self.l1_episode = None
        self._query_request = None

    def configure_l1(self, episode):
        from duplexbench_l0_l5.l1_native import event_spec
        event_spec(episode)
        self.l1_episode = episode
        spec_path = self.output / 'native_l1_episode.json'
        spec_path.write_text(json.dumps(episode, ensure_ascii=False, indent=2))
        os.environ['DUPLEXBENCH_EPISODE_SPEC'] = str(spec_path.resolve())
        os.environ['DUPLEXBENCH_LEVEL'] = 'L1'
        return {}

    def reset(self, episode, seed=42):
        random.seed(seed)
        self.episode = episode
        if self.platform == 'osworld':
            sys.path.insert(0, str(ROOT / 'vendor/OSWorld'))
            os.chdir(ROOT / 'vendor/OSWorld')
            from desktop_env.desktop_env import DesktopEnv
            self.task = json.loads(Path(episode['base_task']['official_config']).read_text())
            if self.task['instruction'] != episode['base_task']['intent']:
                raise ValueError('Manifest goal differs from original OSWorld instruction')
            # Reuse only official setup downloads under their URL-derived keys.
            # Never copy evaluated GUI outputs or replace the reset configuration.
            import shutil,hashlib
            from osworld_worker_cache import seed_downloads
            cached=seed_downloads(self.task,self.output/'cache',ROOT/'vendor/OSWorld/cache')
            cache=self.output/'cache'/self.task['id'];cache.mkdir(parents=True,exist_ok=True)
            # Official evaluator reference files are separate from setup
            # downloads. Reuse exactly its declared cloud-file destinations,
            # never prior agent result artifacts.
            expected=self.task.get('evaluator',{}).get('expected',[])
            for fixture in expected if isinstance(expected,list) else [expected]:
                if not isinstance(fixture,dict) or fixture.get('type')!='cloud_file':continue
                urls=fixture['path'] if fixture.get('multi') else [fixture['path']]
                destinations=fixture['dest'] if fixture.get('multi') else [fixture['dest']]
                for url,destination in zip(urls,destinations):
                    source=ROOT/'vendor/OSWorld/cache'/self.task['id']/destination
                    if source.is_file():
                        shutil.copy2(source,cache/destination)
                        cached.append({'role':'evaluator_reference','url':url,'path':str(source),'sha256':hashlib.sha256(source.read_bytes()).hexdigest()})
            (self.output/'setup_cache_reuse.json').write_text(json.dumps(cached,indent=2))
            self.env = DesktopEnv(provider_name='docker',
                path_to_vm=os.environ.get('OSWORLD_VM_PATH', '/var/snap/docker/common/var-lib-docker/task-bindings/osworld_vm_data/Ubuntu.qcow2'),
                action_space='pyautogui', headless=True, require_a11y_tree=False,
                cache_dir=str(self.output / 'cache'), screen_size=(1920,1080),
                client_password=os.environ.get('OSWORLD_CLIENT_PASSWORD', ''))
            self.raw = self.env.reset(task_config=self.task, seed=seed)
        else:
            direct = os.environ.get('DUPLEXBENCH_DIRECT_MODEL', 'qwen') != 'qwen'
            android_root = ('third_party/MobileAgent-official/Mobile-Agent-v3.5/android_world_v3.5'
                            if direct else 'third_party/openmobile_androidworld_runtime')
            sys.path.insert(0, str(ROOT / android_root))
            from absl import flags
            if not flags.FLAGS.is_parsed(): flags.FLAGS(['frontend-platform-worker'])
            from android_world.env import env_launcher
            from android_world import registry
            from shutil import which
            console_port=int(os.environ.get('DUPLEXBENCH_ANDROID_CONSOLE_PORT','5654'))
            adb_path=os.environ.get('DUPLEXBENCH_ANDROID_ADB_PATH',which('adb') or 'adb')
            (self.output/'android_transport.json').write_text(json.dumps(dict(console_port=console_port,
                adb_path=adb_path,revision='owned_console_auth_v1'),indent=2))
            forwarder = contextlib.nullcontext()
            if episode.get('runtime_contract', {}).get('controlled_initialization'):
                from controlled_android_source_initialization import cached_accessibility_forwarder
                forwarder = cached_accessibility_forwarder()
            with forwarder:
                self.env = env_launcher.load_and_setup_env(
                    console_port=console_port,
                    grpc_port=int(os.environ.get('DUPLEXBENCH_ANDROID_GRPC_PORT', '8654')),
                    emulator_setup=False, adb_path=adb_path)
            self.env.reset(go_home=True)
            reg = registry.TaskRegistry()
            cls = reg.get_registry(reg.ANDROID_WORLD_FAMILY)[episode['base_task']['task_type']]
            params=episode['base_task'].get('params')
            from duplexbench_l0_l5.portable import android_params
            params = android_params(params)
            self.task = cls(params if params is not None else cls.generate_random_params())
            if self.task.goal != episode['base_task']['intent']:
                raise ValueError('Manifest goal differs from official initialized task')
            archive_fixture_only = getattr(self, 'archive_fixture_only', False)
            if (not archive_fixture_only
                    and os.environ.get('DUPLEXBENCH_CONTROLLED_CLEAR_CLOCK_NOTIFICATIONS')=='1'
                    and episode.get('runtime_contract',{}).get('controlled_initialization')
                    and 'Clock' not in episode['base_task']['task_type']):
                # A leftover timer/stopwatch notification replaces the launcher's
                # date card, changing the target of a frozen source coordinate.
                # Stop unrelated clock processes before this task's initializer;
                # keep clock task fixtures and all task parameters untouched.
                from android_world.env import adb_utils
                for package in ['com.google.android.deskclock','com.simplemobiletools.clock']:
                    adb_utils.check_ok(adb_utils.issue_generic_request(
                        ['shell','am','force-stop',package],self.env.controller))
                (self.output/'clock_notification_cleanup.json').write_text(json.dumps(dict(
                    packages=['com.google.android.deskclock','com.simplemobiletools.clock'],
                    phase='before_native_initialization',app_data_cleared=False),indent=2))
            # Official AndroidWorld generators create and remove shared /tmp
            # filenames. Serialize setup across devices; inference stays parallel.
            # The directory declaration comes from load_recipe: formal runs
            # accept it only with a receipt bound to the exact recipe hash.
            # Apply this compatibility only to explicitly declared fixtures.
            if (not archive_fixture_only
                    and (getattr(self,'controlled_source_directory_skeleton',[])
                         or os.environ.get('DUPLEXBENCH_CONTROLLED_SOURCE_STORAGE')=='1')):
                from controlled_android_source_initialization import install_source_storage_cleanup,restore_source_directory_skeleton
                install_source_storage_cleanup(self,getattr(self,'controlled_source_model',None))
                restore_source_directory_skeleton(self,getattr(self,'controlled_source_directory_skeleton',[]))
                if getattr(self,'controlled_empty_favorite_groups',False):
                    from controlled_android_source_initialization import install_empty_favorite_groups
                    install_empty_favorite_groups(self)
            if not archive_fixture_only:
                with native_task_files(self.platform):
                    self.task.initialize_task(self.env)
            if not archive_fixture_only and os.environ.get('DUPLEXBENCH_NATIVE_EPISODE_ENTRY')=='qwen_native_episode_v1':
                from duplexbench_l0_l5.platforms.androidworld.native_entry import enter_initialized_task
                receipt=enter_initialized_task(self.env,self.task)
                (self.output/'native_episode_entry.json').write_text(json.dumps(receipt,indent=2))
        return self.observe()

    def observe(self):
        from PIL import Image
        if self.platform == 'osworld':
            for _ in range(2):
                observation = self.env._get_obs()
                image = observation['screenshot']
                if not image:
                    continue
                try:
                    with Image.open(io.BytesIO(image)) as decoded:
                        decoded.verify()
                except (OSError, SyntaxError, ValueError):
                    continue
                self.raw = observation
                break
            else:
                raise RuntimeError('OSWorld did not return a valid screenshot after two observations')
            self.text = ''
        else:
            self.state = self.env.get_state(wait_to_stabilize=True)
            image_io = io.BytesIO(); Image.fromarray(self.state.pixels).save(image_io, format='PNG')
            image = image_io.getvalue()
            self.text = ''
        path = self.output / f'observation_{self.index:04d}.png'
        path.write_bytes(image)
        return {'text': self.text, 'screenshot': base64.b64encode(image).decode(),
                'metadata': {'platform':self.platform}, 'url':self.platform + '://device'}

    def agent_start(self, task):
        self.goal = task['intent']
        direct_model = os.environ.get('DUPLEXBENCH_DIRECT_MODEL', 'qwen')
        if direct_model != 'qwen':
            if self.platform == 'androidworld' and direct_model in {'owl', 'ui_venus_2', 'mai'}:
                from duplexbench_l0_l5.integrations.official_mobile_policy import OfficialMobilePolicy
                self.agent = OfficialMobilePolicy(direct_model, self.env, self.output,
                    base_url=os.environ.get('DUPLEXBENCH_DIRECT_BASE_URL'),
                    console_port=int(os.environ.get('DUPLEXBENCH_ANDROID_CONSOLE_PORT', '5654')),
                    joint_task=self.episode.get('level')=='L5')
                (self.output/'backend_agent_config.json').write_text(json.dumps(dict(
                    model=direct_model,agent='OfficialMobilePolicy',base_url=os.environ.get('DUPLEXBENCH_DIRECT_BASE_URL'),
                    platform=self.platform),indent=2))
                return {}
            if self.platform != 'osworld' or direct_model not in {'owl', 'ui_venus_2'}:
                raise ValueError(f'Native platform direct adapter not implemented: {direct_model}/{self.platform}')
            from duplexbench_l0_l5.integrations.official_desktop_policy import OfficialDesktopPolicy
            self.agent = OfficialDesktopPolicy(direct_model, self.output,
                base_url=os.environ.get('DUPLEXBENCH_DIRECT_BASE_URL'),joint_task=self.episode.get('level')=='L5',
                max_steps=self.episode.get('l5_step_budget',{}).get('effective_max_steps'))
            (self.output/'backend_agent_config.json').write_text(json.dumps(dict(
                model=direct_model,agent='OfficialDesktopPolicy',base_url=os.environ.get('DUPLEXBENCH_DIRECT_BASE_URL'),
                platform=self.platform),indent=2))
            return {}
        if self.platform == 'osworld':
            from mm_agents.qwen3vl_agent import Qwen3VLAgent
            os.environ['OPENAI_BASE_URL'] = os.environ.get('DUPLEXBENCH_LOCAL_BASE_URL', 'http://127.0.0.1:8125/v1')
            os.environ['OPENAI_API_KEY'] = 'local'
            # Use the existing native runner's raw-token transport: the local
            # endpoint can strip textual tool blocks without returning calls.
            os.environ.setdefault('DUPLEXBENCH_OPENAI_RAW_TOKENIZER','./models/Qwen3.5-9B')
            os.environ.setdefault('DUPLEXBENCH_MODEL_SEED','42')
            self.agent = Qwen3VLAgent(model='Qwen3.5-9B', api_backend='openai', max_tokens=2048)
            self.agent.reset()
            import hashlib,inspect
            parser_path=Path(inspect.getfile(Qwen3VLAgent))
            (self.output/'backend_agent_config.json').write_text(json.dumps(dict(
                agent='mm_agents.qwen3vl_agent.Qwen3VLAgent',
                parser_revision='native_ordered_tool_calls_v2',
                parser_path=str(parser_path),parser_sha256=hashlib.sha256(parser_path.read_bytes()).hexdigest(),
                action_budget_policy='executor_per_command',response_transport='generated_token_ids'),indent=2))
        else:
            # Reuse the complete agent from this cohort's historical L0 runner,
            # including its prompt, image/history policy, XML parser and actions.
            from android_world.agents import infer, seeact_v
            incompatible = [key for key in (
                'DUPLEXBENCH_JOYAI_GUI', 'DUPLEXBENCH_TASK_SWITCH',
                'DUPLEXBENCH_EXTERNAL_MODEL_API',
            ) if os.environ.get(key) == '1']
            if os.environ.get('DUPLEXBENCH_EPISODE_SPEC') and self.l1_episode is None:
                incompatible.append('DUPLEXBENCH_EPISODE_SPEC')
            if incompatible:
                raise ValueError('Historical Android XML L0 requires unset: ' + ', '.join(incompatible))
            base_url = os.environ.get('ANDROIDWORLD_L0_MODEL_BASE_URL', 'http://127.0.0.1:8124/v1')
            self.agent = seeact_v.Qwen35VL(
                self.env, infer.Gpt4Wrapper('gpt-4o'), model_base_url=base_url,
                model_api_key='EMPTY', model_name='Qwen3.5-9B',
                qwen35_tool_call_mode=os.environ.get('DUPLEXBENCH_QWEN_ANDROID_TOOL_CALL_MODE','xml'))
            # AndroidWorld's original run.py selects stable-state screenshots.
            self.agent.transition_pause = None
            self.agent.reset(go_home_on_reset=False)
            self.agent_runs += 1
            save_dir = self.output / 'native_qwen_l0' / f'delegation_{self.agent_runs:04d}'
            save_dir.mkdir(parents=True, exist_ok=True)
            self.agent.save_dir = str(save_dir)
            (self.output / 'backend_agent_config.json').write_text(json.dumps({
                'agent': 'android_world.agents.seeact_v.Qwen35VL',
                'reference': 'duplexbench_l0_l5/scripts/run_l2_field_pilot_l0_androidworld.sh',
                'tool_call_mode': 'xml', 'model_base_url': base_url,
                'model_name': 'Qwen3.5-9B', 'transition_pause': None,
                'python_executable': sys.executable,
                'response_transport': 'generated_token_ids',
            }, indent=2))
        self._query_request = None
        if self.platform == 'androidworld':
            # Check the added transport dependency outside the upstream
            # model-retry loop, so installation failures stay runtime errors.
            from tokenizers import Tokenizer
            complete = self.agent._api_complete
            def decode_complete(**kwargs):
                kwargs['extra_body'] = {**kwargs.get('extra_body', {}), 'return_token_ids': True}
                self._query_request = copy.deepcopy(kwargs)
                response = complete(**kwargs)
                choice = response.choices[0]
                token_ids = getattr(choice, 'token_ids', None)
                if token_ids is None:
                    raise ValueError('Android raw-token transport requires returned token_ids')
                if not hasattr(self, '_android_response_tokenizer'):
                    self._android_response_tokenizer = Tokenizer.from_file(str(Path(
                        os.environ.get('DUPLEXBENCH_ANDROID_RAW_TOKENIZER', './models/Qwen3.5-9B'))/'tokenizer.json'))
                raw = self._android_response_tokenizer.decode(token_ids, skip_special_tokens=False)
                for ending in ('<|im_end|>', '<|endoftext|>'):
                    if raw.endswith(ending):
                        raw = raw[:-len(ending)]
                with (self.output/'backend_transport.jsonl').open('a') as log:
                    log.write(json.dumps({'content':choice.message.content,'token_ids':token_ids,
                        'decoded_content':raw},ensure_ascii=False)+'\n')
                choice.message.content = raw
                return response
            def recorded_complete(**kwargs):
                try:
                    response = decode_complete(**kwargs)
                except Exception as exc:
                    self._android_transport_failure = exc
                    raise
                self._android_transport_failure = None
                return response
            self.agent._api_complete = recorded_complete
        else:
            call_llm = self.agent.call_llm
            def recorded_llm(payload, model):
                # Observe actual SDK arguments after the native serializer has
                # applied seed/raw-token transport. The predict() payload also
                # contains settings the original transport deliberately ignores.
                import openai
                factory = openai.OpenAI
                def recorded_client(*args, **kwargs):
                    client = factory(*args, **kwargs)
                    complete = client.chat.completions.create
                    def recorded_create(**request):
                        self._query_request = copy.deepcopy(request)
                        return complete(**request)
                    client.chat.completions.create = recorded_create
                    return client
                openai.OpenAI = recorded_client
                try:
                    return call_llm(payload, model)
                finally:
                    openai.OpenAI = factory
            self.agent.call_llm = recorded_llm
        # New collection jobs opt in; existing L0/L1/L2 runs are unchanged.
        capture_root=os.environ.get('DUPLEXBENCH_NATIVE_HISTORY_CAPTURE')
        if capture_root:
            from native_history_capture_20261103 import Capture
            capture=Capture(Path(capture_root)/'gui_worker')
            if self.platform=='androidworld':
                self.agent._api_complete=capture.complete(self.agent._api_complete,'native_GUI')
            else:
                original=self.agent.call_llm
                def recorded(payload,model):
                    ref=capture.record('native_GUI_request',dict(payload=payload,model=model))
                    result=original(payload,model)
                    capture.record('native_GUI_response',dict(request_ref=ref,response=result))
                    return result
                self.agent.call_llm=recorded
        return {}

    def query_snapshot(self):
        if not self._query_request:
            raise ValueError('query requires an existing native model context')
        request = copy.deepcopy(self._query_request)
        fresh = self.observe()
        images = [part for message in request['messages'] if isinstance(message.get('content'),list)
                  for part in message['content'] if part.get('type')=='image_url']
        if images:
            images[-1]['image_url']={'url':'data:image/png;base64,'+fresh['screenshot']}
        request.setdefault('timeout',180)
        request.setdefault('max_tokens',2048)
        return {'kind':'native_request','request':request,
            'raw_tokenizer_path':os.environ.get('DUPLEXBENCH_OPENAI_RAW_TOKENIZER') if self.platform=='osworld' else None,
            'base_url':os.environ.get('ANDROIDWORLD_L0_MODEL_BASE_URL','http://127.0.0.1:8124/v1')
                if self.platform=='androidworld' else os.environ.get('DUPLEXBENCH_LOCAL_BASE_URL', 'http://127.0.0.1:8125/v1')}

    def act(self, events=()):
        from duplexbench_l0_l5.integrations.official_mobile_policy import OfficialMobilePolicy
        if isinstance(self.agent, OfficialMobilePolicy):
            turn = self.agent.act(self.goal, events)
            self.index = self.agent.completed_actions
            return {'action':turn.action, 'raw_output':turn.raw_output}
        from duplexbench_l0_l5.integrations.official_desktop_policy import OfficialDesktopPolicy
        if isinstance(self.agent, OfficialDesktopPolicy):
            turn = self.agent.act(self.goal, self.raw['screenshot'], events,
                                  completed_actions=self.index)
            with (self.output / 'backend_model_outputs.jsonl').open('a') as log:
                log.write(json.dumps(dict(step=self.index, action=turn.action,
                                          raw_output=turn.raw_output), ensure_ascii=False)+'\n')
            return {'action':turn.action, 'raw_output':turn.raw_output}
        messages = tuple(event['payload']['text'] for event in events)
        if events:
            if self.platform != 'osworld':
                self.agent.set_duplex_user_events(messages)
        if self.platform == 'osworld':
            # Desktop's native entry accepts user_events on predict(); the
            # Android agent owns a separate set_duplex_user_events method.
            text, commands = (self.agent.predict(self.goal, self.raw, user_events=messages)
                              if messages else self.agent.predict(self.goal, self.raw))
            commands = commands if isinstance(commands, list) else [commands]
            with (self.output / 'backend_model_outputs.jsonl').open('a') as log:
                log.write(json.dumps({'step':self.index,'raw_output':text,'commands':commands})+'\n')
            if not commands:
                from duplexbench_l0_l5.platforms.duplex_events import extract_action_name, extract_action_message
                if self.l1_episode and extract_action_name(text) in {'answer','respond','ask_user','message_user'}:
                    return {'action':{'action':'respond','message':extract_action_message(text)},'raw_output':text}
                raise ValueError('Native desktop agent emitted no executable action; see backend_model_outputs.jsonl')
            if commands[0] in ('DONE','FAIL'):
                action = {'action':'stop', 'status':'failure' if commands[0]=='FAIL' else 'success'}
            else: action = {'action':'native', 'commands':commands}
        else:
            # Qwen35VL.step owns inference AND execution. Never execute its
            # parsed action again through the external EnvironmentAdapter.
            self._android_transport_failure = None
            result = self.agent.step(self.goal)
            self.index += 1
            data = result.data
            text = data.get('response', '')
            parsed = data.get('parsed', {})
            executed = getattr(self.agent, '_duplex_last_executed_action', None)
            if result.done:
                success = bool(executed) and not data.get('action_execution_failed') and (
                    parsed.get('action_type') == 'answer' or
                    parsed.get('action_type') == 'status' and parsed.get('goal_status') == 'complete')
                action = {'action': 'stop', 'status': 'success' if success else 'failure'}
                if not success:
                    action['message'] = data.get('summary') or 'Native Qwen L0 stopped without completion'
            else:
                action = dict(parsed)
                if self.l1_episode and parsed.get('action_type') in {'answer','respond','ask_user','message_user'}:
                    action = {'action':'respond','message':parsed.get('text','')}
            with (self.output / 'backend_model_outputs.jsonl').open('a') as log:
                log.write(json.dumps({'step': self.index - 1, 'raw_output': text,
                    'native_result': data, 'executed_action': executed,
                    'done': result.done}, ensure_ascii=False)+'\n')
            # Preserve the native failure and raw output, but do not turn a
            # parse failure into a synthetic GUI stop action/event boundary.
            summary = data.get('summary', '')
            if self._android_transport_failure is not None:
                raise RuntimeError('Android backend transport failed: '+str(self._android_transport_failure)) from self._android_transport_failure
            if result.done and not executed and (
                summary.startswith('No valid <tool_call>') or
                summary.startswith('Failed to transform tool-call into action:')
            ):
                from duplexbench_l0_l5.integrations.native_output_error import NativeOutputProtocolError
                raise NativeOutputProtocolError(summary)
        return {'action':action, 'raw_output':text}

    def step(self, action):
        if self.platform == 'androidworld':
            raise ValueError('Qwen35VL.step already executes Android actions; duplicate dispatch is forbidden')
        self.index += 1
        for command in action['commands']:
            self.raw, _, done, _ = self.env.step(command, 0.5)
        return [self.observe(), False]

    def evaluate(self):
        with native_task_files(self.platform):
            score = self.env.evaluate() if self.platform == 'osworld' else self.task.is_successful(self.env)
        record = {'platform':self.platform, 'task_id':self.episode['base_task']['task_id'],
                  'official_score':float(score), 'steps':self.index}
        (self.output / 'official_platform_eval.json').write_text(json.dumps(record, indent=2))
        return record

    def close(self):
        if self.agent and hasattr(self.agent, 'close'):
            self.agent.close()
        if self.env:
            try:
                if self.platform == 'androidworld' and self.task:
                    with native_task_files(self.platform):
                        self.task.tear_down(self.env)
            finally: self.env.close()
        return {}


def main():
    faulthandler.enable()
    parser=argparse.ArgumentParser();parser.add_argument('--platform',required=True)
    parser.add_argument('--output',required=True);args=parser.parse_args()
    target=NativePlatform(args.platform,args.output)
    for line in sys.stdin:
        request=json.loads(line)
        print(json.dumps({'platform_rpc': 'started', 'id': request['id'],
                          'method': request['method']}), file=sys.stderr, flush=True)
        try:
            with contextlib.redirect_stdout(sys.stderr):
                result=getattr(target,request['method'])(**request.get('arguments',{}))
            response={'id':request['id'],'result':result}
        except Exception as exc:
            traceback.print_exc(file=sys.stderr)
            response={'id':request['id'],'error':f'{type(exc).__name__}: {exc}'}
            from duplexbench_l0_l5.integrations.native_output_error import NativeOutputProtocolError
            if isinstance(exc,NativeOutputProtocolError):response['error_category']='native_output_protocol'
        print('@@RPC@@'+json.dumps(response),flush=True)
        print(json.dumps({'platform_rpc': 'finished', 'id': request['id'],
                          'method': request['method'], 'ok': 'error' not in response}),
              file=sys.stderr, flush=True)
        if request['method']=='close':break


if __name__ == '__main__':main()
