"""Shared native desktop policies; platform lifecycle remains with the caller."""
import io
import logging
import json
import re
import os
from pathlib import Path
import sys

from ..contracts import AgentTurn
from .native_request_events import NativeRequestEvents
from .native_output_error import NativeOutputProtocolError
from . import l1_gui_contract

ROOT = Path(__file__).resolve().parents[4]
DEFAULTS = {
    'owl': ('GUI-Owl-1.5-8B-Instruct', 'http://127.0.0.1:8140/v1'),
    'ui_venus_2': ('UI-Venus-2-9B', 'http://127.0.0.1:8137/v1'),
    'mai': ('MAI-UI-8B', 'http://127.0.0.1:8138/v1'),
}


def command_turn(commands, raw):
    """Retain mixed command/terminal sequences for boundary-aware execution."""
    if not commands:
        raise NativeOutputProtocolError('Native desktop policy returned no executable action')
    if commands == ['DONE'] or commands == ['FAIL']:
        return AgentTurn({'action':'stop', 'status':'success' if commands == ['DONE'] else 'failure'}, raw)
    if commands == ['WAIT']:
        return AgentTurn({'action':'wait'}, raw)
    for command in commands:
        if isinstance(command,str) and command not in {'DONE','FAIL','WAIT'}:
            try:
                compile(command,'<native desktop action>','exec')
            except SyntaxError as exc:
                raise NativeOutputProtocolError(f'Native desktop action has invalid Python syntax: {exc}') from exc
    return AgentTurn({'action':'native', 'commands':commands}, raw)


class OfficialDesktopPolicy:
    def __init__(self, model, output, *, base_url=None, screen_width=1920, screen_height=1080, joint_task=False, max_steps=None):
        from PIL import Image
        self.Image = Image
        self.model = model
        self.joint_task = joint_task
        self.l1_interaction = l1_gui_contract.enabled()
        name, default_url = DEFAULTS[model]
        base_url = base_url or default_url
        self.output = Path(output)
        self.output.mkdir(parents=True, exist_ok=True)
        sys.path[:0] = [str(ROOT/'vendor/OSWorld'), str(Path(__file__).resolve().parents[3]/'scripts')]
        if model == 'owl':
            from mm_agents import owl15_agent
            from .native_owl_runtime import install_desktop
            install_desktop(owl15_agent)
            owl15_agent.get_image_url = lambda encoded: 'data:image/png;base64,' + encoded
            self.policy = owl15_agent.Owl15Agent(model=name, api_url=base_url, api_key='EMPTY',
                engine='openai', history_n=5, max_trajectory_length=max_steps if max_steps is not None else 50,
                runtime_conf={'infer_mode':'fn_call', 'input_swap':False,
                              'screen_width':screen_width, 'screen_height':screen_height})
            self.policy.reset(logging.getLogger('native_owl'))
            client = self.policy.llm_client
        elif model == 'ui_venus_2':
            from openai import OpenAI
            import smoke_venus2_official_osworld_20261023 as bridge
            self.bridge = bridge
            client = OpenAI(base_url=base_url, api_key='EMPTY', timeout=600, max_retries=0)
            original = client.chat.completions.create
            def complete(**request):
                response = original(**request)
                for choice in response.choices:
                    content = choice.message.content or ''
                    if '</think>' in content and '<think>' not in content:
                        choice.message.content = '<think>\n' + content
                return response
            client.chat.completions.create = complete
            self.policy = bridge.official.VenusComputerAgent(client, name, temperature=0.0 if os.environ.get('DUPLEXBENCH_DECODE_MODE')=='greedy' else 1.0,
                max_tokens=8192, enable_thinking=True)
        else:
            from mai_desktop_adapter_20261024 import Policy
            self.policy = Policy(base_url, name, self.output)
            client = self.policy.agent.llm
        transport_class = NativeRequestEvents
        transport_options = {}
        if self.l1_interaction and os.environ.get('DUPLEXBENCH_L1_LATEST_USER_EVENT') == '1':
            from .l1_latest_user_events import L1LatestUserEvents
            transport_class = L1LatestUserEvents
            transport_options['model'] = model
        self.transport = transport_class(self.output,chronological=True, **transport_options,
            interaction_prompt=l1_gui_contract.prompt(model) if self.l1_interaction else None)
        self.transport.bind(client)

    def act(self, goal, screenshot, events=(), *, completed_actions):
        for event in events:
            self.transport.deliver(event, completed_actions=completed_actions)
        if self.model == 'owl':
            raw, commands = self.policy.predict(goal, {'screenshot':screenshot})
            if raw == 'client error':
                if self.transport.last_response_received:
                    raise NativeOutputProtocolError('Native Owl response received but upstream output processing failed; see saved native response')
                raise RuntimeError(raw)
            if raw.startswith('Parsing action error:'):
                raise NativeOutputProtocolError(raw)
            if commands == ['DONE']:
                # Preserve explicit terminal speech discarded by the upstream
                # PyAutoGUI conversion; never infer speech from reasoning.
                for block in re.findall(r'<tool_call>(.*?)</tool_call>', raw, re.DOTALL):
                    call = json.loads(block)
                    action = call.get('arguments', {})
                    if action.get('action') == 'answer':
                        return AgentTurn({'action':'respond' if (getattr(self,'joint_task',False) or getattr(self,'l1_interaction',False)) else 'stop', 'status':'success',
                                          'message':action.get('text', '')}, raw)
        elif self.model == 'ui_venus_2':
            try:
                result = self.policy.infer(goal, screenshot)
            except ValueError as exc:
                if isinstance(exc,self.bridge.official.ComputerActionError):
                    raise NativeOutputProtocolError(str(exc)) from exc
                raise
            except RuntimeError as exc:
                if str(exc).startswith('model response ended incompletely:'):
                    raise NativeOutputProtocolError(str(exc)) from exc
                raise
            raw = result['raw_response']
            action = result['parsed_action']
            if action['name'] == 'Sequence' and action['actions'][-1]['name'] in {'CallUser', 'Finished'}:
                final = action['actions'][-1]
                text = final.get('arguments', {}).get('content', '')
                trailing = ({'action':'respond', 'message':text} if final['name']=='CallUser'
                            else {'action':'stop', 'status':'success', 'message':text})
                commands = [code for child in action['actions'][:-1]
                            for code in self.bridge.execute_code(child)]
                if not commands:
                    return AgentTurn(trailing, raw)
                return AgentTurn({'action':'native', 'commands':commands, 'trailing_action':trailing}, raw)
            if action['name'] == 'CallUser':
                text = action.get('arguments', {}).get('content', '')
                return AgentTurn({'action':'respond', 'message':text}, raw)
            if action['name'] == 'Finished':
                return AgentTurn({'action':'stop', 'status':'success',
                                  'message':action.get('arguments', {}).get('content', '')}, raw)
            commands = self.bridge.execute_code(action)
        else:
            try:
                result = self.policy.infer(goal, self.Image.open(io.BytesIO(screenshot)))
            except ValueError as exc:
                if str(exc).startswith(('Unsupported desktop extension action:',
                                        'Official MAI parser returned no action;')):
                    raise NativeOutputProtocolError(str(exc)) from exc
                raise
            raw, commands = result['raw_response'], result['executed_code']
            if result['action']['action'] == 'answer':
                return AgentTurn({'action':'respond' if (getattr(self,'joint_task',False) or getattr(self,'l1_interaction',False)) else 'stop', 'status':'success',
                                  'message':result['action'].get('text','')}, raw)
        return command_turn(commands, raw)

    def close(self):
        self.transport.close()
