"""Official policies with an AndroidWorld action bridge and native evaluator."""
import os
import shutil
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
AW = ROOT / 'third_party/MobileAgent-official/Mobile-Agent-v3.5/android_world_v3.5'
sys.path.insert(0, str(AW))
from android_world.agents import base_agent
from android_world.env import json_action
from PIL import Image
from openai import OpenAI


def load_official():
    path = ROOT / 'third_party/UI-Venus-2-official/models/mobile/mobile_example.py'
    spec = importlib.util.spec_from_file_location('official_venus_mobile', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MobileBridge(base_agent.EnvironmentInteractingAgent):
    def __init__(self, env, args):
        super().__init__(env, args.model, transition_pause=1.0)
        self.args = args
        self.history = []
        self.task_dirs = {}
        self.calls = 0
        self.dest = None
        self.venus = load_venus() if args.policy == 'venus' else None
        if args.policy == 'mai':
            sys.path.insert(0, str(ROOT / 'third_party/MAI-UI-official/MAI-UI/src'))
            from mai_naivigation_agent import MAIUINaivigationAgent
            self.policy = MAIUINaivigationAgent(args.base_url, args.model)
            self.client = self.policy.llm
        else:
            self.client = OpenAI(base_url=args.base_url, api_key='EMPTY', timeout=360, max_retries=0)
        original_create = self.client.chat.completions.create
        def recorded_create(**kwargs):
            if args.policy == 'venus':
                kwargs.setdefault('extra_body', {}).setdefault('chat_template_kwargs', {})['enable_thinking'] = True
            response = original_create(**kwargs)
            (self.dest / f'response_{self.calls:03d}.json').write_text(response.model_dump_json(indent=2))
            self.calls += 1
            if not response.choices or response.choices[0].finish_reason != 'stop':
                raise RuntimeError('incomplete model response: ' + str(response.choices))
            content = response.choices[0].message.content or ''
            if args.policy == 'venus' and '</think>' in content and '<think>' not in content:
                response.choices[0].message.content = '<think>\n' + content
            return response
        self.client.chat.completions.create = recorded_create

    def reset(self, go_home=False):
        super().reset(go_home)
        self.history = []
        self.calls = 0
        if self.args.policy == 'mai':
            self.policy.reset()

    def adb(self, *parts):
        result = subprocess.run([os.environ.get('DUPLEXBENCH_ANDROID_ADB_PATH') or shutil.which('adb') or 'adb', '-s', f'emulator-{self.args.console_port}', 'shell', 'input', *map(str, parts)], capture_output=True, text=True, timeout=30)
        if result.returncode or result.stderr.strip():
            raise RuntimeError('ADB action failed: ' + result.stderr)

    def execute(self, action, width, height):
        name = action['action']
        if name in {'click', 'long_press', 'double_click'}:
            x, y = action['coordinate']
            kind = {'click':'click', 'long_press':'long_press', 'double_click':'double_tap'}[name]
            self.env.execute_action(json_action.JSONAction(action_type=kind, x=max(0,min(width-1,int(x*width))), y=max(0,min(height-1,int(y*height)))))
        elif name == 'type':
            self.env.execute_action(json_action.JSONAction(action_type='input_text', text=action['text'], clear_text=False))
        elif name == 'open':
            self.env.execute_action(json_action.JSONAction(action_type='open_app', app_name=action['text']))
        elif name in {'swipe', 'drag'}:
            if 'start_coordinate' in action:
                if 'end_coordinate' not in action:
                    from duplexbench_l0_l5.integrations.native_output_error import NativeOutputProtocolError
                    raise NativeOutputProtocolError('Native swipe/drag is missing end_coordinate')
                start, end = action['start_coordinate'], action['end_coordinate']
            elif self.args.policy=='mai' and 'coordinate2' in action:
                # MAI's official parser normalizes coordinate, but leaves its
                # second endpoint in the model's SCALE_FACTOR grid.
                from mai_naivigation_agent import SCALE_FACTOR
                if len(action.get('coordinate',[]))!=2 or len(action['coordinate2'])!=2:
                    from duplexbench_l0_l5.integrations.native_output_error import NativeOutputProtocolError
                    raise NativeOutputProtocolError('Native MAI swipe endpoints must each contain two coordinates')
                start=action['coordinate']
                end=[float(value)/SCALE_FACTOR for value in action['coordinate2']]
            else:
                if action.get('direction') not in {'up','down','left','right'}:
                    from duplexbench_l0_l5.integrations.native_output_error import NativeOutputProtocolError
                    raise NativeOutputProtocolError('Native swipe/drag has neither endpoints nor a valid direction')
                x, y = action.get('coordinate', [.5,.5])
                dx, dy = {'up':(0,-.25), 'down':(0,.25), 'left':(-.25,0), 'right':(.25,0)}[action['direction']]
                start = [max(.05,min(.95,x-dx)), max(.05,min(.95,y-dy))]
                end = [max(.05,min(.95,x+dx)), max(.05,min(.95,y+dy))]
            self.adb('swipe', int(start[0]*width), int(start[1]*height), int(end[0]*width), int(end[1]*height), 1000 if name=='drag' else 300)
        elif name == 'system_button':
            self.adb('keyevent', {'back':4, 'home':3, 'menu':187, 'enter':66}[action['button']])
        elif name == 'wait':
            time.sleep(1)
        elif name == 'answer':
            self.env.execute_action(json_action.JSONAction(action_type='answer', text=action['text']))
            return True
        elif name == 'terminate':
            return True
        elif name == 'ask_user':
            raise RuntimeError('Agent requested user input: ' + action.get('text',''))
        elif name == 'screenshot':
            self.adb('keyevent', 120)
        else:
            raise ValueError('Unsupported official action: ' + repr(action))
        return False

    def venus_action(self, action_text):
        name, p = self.venus.parse_action_call(action_text)
        coord = lambda xy: [float(x)/1000 for x in xy]
        if name in {'Click','DoubleClick','LongPress'}:
            return {'action':{'Click':'click','DoubleClick':'double_click','LongPress':'long_press'}[name], 'coordinate':coord(p.get('point', p.get('box')))}
        if name in {'Swipe','Drag'}:
            return {'action':name.lower(), 'start_coordinate':coord(p['start']), 'end_coordinate':coord(p['end'])}
        if name in {'Type','LaunchApp','Answer','CallUser'}:
            return {'action':{'Type':'type','LaunchApp':'open','Answer':'answer','CallUser':'ask_user'}[name], 'text':p.get('content',p.get('app',''))}
        if name in {'PressBack','PressHome','PressEnter','PressRecent'}:
            return {'action':'system_button', 'button':{'PressBack':'back','PressHome':'home','PressEnter':'enter','PressRecent':'menu'}[name]}
        if name == 'Finished': return {'action':'terminate', 'status':'success'}
        if name == 'Wait': return {'action':'wait'}
        if name == 'GetScreenshot': return {'action':'screenshot'}
        raise ValueError('Unsupported Venus action: ' + action_text)

    def step(self, goal):
        # Some native tasks rewrite their goal during initialization.
        self.task_dirs.setdefault(goal, 'goal_' + hashlib.sha256(goal.encode()).hexdigest()[:16])
        self.dest = self.args.output / 'traces' / self.task_dirs[goal]
        self.dest.mkdir(parents=True, exist_ok=True)
        state = self.get_post_transition_state()
        screenshot = Image.fromarray(state.pixels)
        path = self.dest / f'{len(self.history):03d}.png'
        screenshot.save(path)
        if self.args.policy == 'mai':
            raw, action = self.policy.predict(goal, {'screenshot':screenshot})
        else:
            messages = self.venus.build_messages(goal, self.history, path, n_img=2)
            raw = self.venus.call_model(self.client, self.args.model, messages, temperature=1.0, max_tokens=8192)
            _, action_text = self.venus.parse_response(raw)
            action = self.venus_action(action_text)
        record = {'raw_response':raw, 'action':action, 'image_path':path}
        self.history.append(record)
        path.with_suffix('.json').write_text(json.dumps(record,default=str,ensure_ascii=False,indent=2))
        width, height = self.env.logical_screen_size
        done = self.execute(action, width, height)
        print(json.dumps({'task':self.task_dirs[goal], 'step':len(self.history), 'action':action, 'done':done}),flush=True)
        return base_agent.AgentInteractionResult(done, {'screenshot':state.pixels, 'raw_response':raw, 'action':action})


def load_venus():
    venus=load_official()
    def call_model(client,model_name,messages,temperature,max_tokens):
        if os.environ.get('DUPLEXBENCH_DECODE_MODE')=='greedy':temperature=0.0
        response=client.chat.completions.create(model=model_name,messages=messages,
            temperature=temperature,max_tokens=max_tokens,
            extra_body={'repetition_penalty':1.0,'frequency_penalty':0.0})
        content=response.choices[0].message.content or ''
        reasoning=getattr(response.choices[0].message,'reasoning_content',None) or getattr(response.choices[0].message,'reasoning',None)
        if reasoning and '<think>' not in content:content=f'<think>{reasoning}</think>\n{content}'
        return content
    venus.call_model=call_model
    return venus


class RepairedBridge(MobileBridge):
    def venus_action(self,text):
        original=text;receipt=None
        if os.environ.get('DUPLEXBENCH_VENUS_ACTION_COMPAT')=='explicit_syntax_v1':
            from duplexbench_l0_l5.integrations.venus_mobile_action_syntax import canonical_action
            text,receipt=canonical_action(text)
        action=super().venus_action(text)
        name,params=self.venus.parse_action_call(text)
        if name=='Finished':action['text']=params.get('content','')
        if receipt:
            if 'native_status' in receipt:action['status']=receipt['native_status']
            receipt.update(at=time.time(),raw_action=original,canonical_action=text,native_action=action)
            with (self.args.output/'native_action_compat.jsonl').open('a') as stream:
                stream.write(json.dumps(receipt,ensure_ascii=False)+'\n')
        return action

    def execute(self,action,width,height):
        if action['action']=='answer' and getattr(self,'l1_nonterminal_answer',False):
            return False
        # Interactive L1/L2/L5 callers consume this native signal themselves.
        # It is a response, not evidence that cancellation succeeded.
        if action['action']=='ask_user' and getattr(self,'interaction_enabled',False):
            return False
        # Forward explicit final text through AndroidWorld's answer channel;
        # do not drop model output or synthesize an answer from the goal.
        if action['action']=='terminate' and action.get('text'):
            self.env.execute_action(json_action.JSONAction(action_type='answer',text=action['text']))
        return super().execute(action,width,height)
