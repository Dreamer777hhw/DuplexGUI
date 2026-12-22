"""Reuse the existing official Android agents and their actuation exactly once."""
import json
import os
from pathlib import Path
import sys
import traceback
from types import SimpleNamespace

from ..contracts import AgentTurn
from ..l1_execution import gui_action_count
from .native_request_events import NativeRequestEvents
from .official_desktop_policy import DEFAULTS, ROOT
from .native_output_error import NativeOutputProtocolError
from . import l1_gui_contract


class OfficialMobilePolicy:
    def __init__(self, model, env, output, *, base_url=None, console_port=5654, joint_task=False):
        self.model, self.output = model, Path(output)
        self.joint_task = joint_task
        self.l1_interaction = l1_gui_contract.enabled()
        self.output.mkdir(parents=True, exist_ok=True)
        name, default_url = DEFAULTS[model]
        base_url = base_url or default_url
        sys.path.insert(0, str(Path(__file__).resolve().parents[3]/'scripts'))
        if model == 'owl':
            from android_world.agents import gui_owl, infer_ma3
            from .native_owl_runtime import install_mobile
            install_mobile(gui_owl.mobile_agent_utils,gui_owl.json_action)
            original = gui_owl.pil_to_base64
            if not getattr(original, '_data_url_wrapped', False):
                def data_url(image):
                    return 'data:image/png;base64,' + original(image)
                data_url._data_url_wrapped = True
                gui_owl.pil_to_base64 = data_url
            wrapper = infer_ma3.GUIOwlWrapper('EMPTY', base_url, name)
            self.policy = gui_owl.GUIOwl(env, wrapper, 'qwen-vl', api_key=None, url=None,
                                       output_path=str(self.output/'traces'))
            self.policy.reset(go_home=False)
            # A reply completes no other task in a joint session. Preserve the
            # official history/actions; disable only its implicit next-turn stop.
            self.policy.continue_after_answer = joint_task or self.l1_interaction
            client = wrapper.bot
        else:
            # The repaired bridge retains official prompts/parsers and forwards
            # explicit terminal text through AndroidWorld's answer channel.
            import run_venus_repaired_android_20261024 as repaired
            args = SimpleNamespace(model=name, policy='venus' if model == 'ui_venus_2' else 'mai',
                                   base_url=base_url, output=self.output, console_port=console_port)
            self.policy = repaired.RepairedBridge(env, args)
            self.policy.interaction_enabled = True
            self.policy.l1_nonterminal_answer = self.l1_interaction
            self.policy.reset(go_home=False)
            client = self.policy.client
        transport_class = NativeRequestEvents
        transport_options = {}
        if self.l1_interaction and os.environ.get('DUPLEXBENCH_L1_LATEST_USER_EVENT') == '1':
            from .l1_latest_user_events import L1LatestUserEvents
            transport_class = L1LatestUserEvents
            transport_options['model'] = model
        self.transport = transport_class(self.output,chronological=True, **transport_options,
            interaction_prompt=l1_gui_contract.prompt(model) if self.l1_interaction else None)
        self.transport.bind(client)
        self.completed_actions = 0

    def act(self, goal, events=()):
        for event in events:
            self.transport.deliver(event, completed_actions=self.completed_actions)
        try:
            result = self.policy.step(goal)
        except (ValueError, TypeError) as exc:
            frames=traceback.extract_tb(exc.__traceback__)
            if self.transport.last_response_received and any(f.name in {'venus_action','mai_action'} for f in frames):
                raise NativeOutputProtocolError(str(exc)) from exc
            raise
        except KeyError as exc:
            frames = traceback.extract_tb(exc.__traceback__)
            if (self.model == 'owl' and self.transport.last_response_received
                    and any(frame.name == 'convert_mobile_agent_action_to_json_action' for frame in frames)):
                raise NativeOutputProtocolError(f'Native Owl emitted an unsupported or incomplete mobile action: {exc}; see saved response') from exc
            raise
        except RuntimeError as exc:
            # The native client has already saved this response. An explicit
            # length finish is a model output failure, not a broken emulator.
            if str(exc).startswith('incomplete model response:') and "finish_reason='length'" in str(exc):
                raise NativeOutputProtocolError('Native mobile response reached its output limit; see saved response') from exc
            raise
        data = result.data
        if self.model == 'owl':
            action = (data.get('dummy_action') or {}).get('arguments')
            raw = data.get('action_response', '')
            if not action:
                if self.transport.last_response_received:
                    raise NativeOutputProtocolError('Official Owl Android parser returned no action; see saved native response')
                raise RuntimeError('Official Owl Android parser returned no action')
        else:
            action, raw = data['action'], data['raw_response']
        normalized = dict(action)
        task_reply = (getattr(self, 'joint_task', False) or getattr(self, 'l1_interaction', False)) and action.get('action') == 'answer'
        if task_reply:
            normalized = dict(action='respond', message=action.get('text', ''))
        elif result.done:
            failed = str(action.get('status', '')).lower() in {'fail', 'failed', 'failure'}
            normalized = dict(action='stop', status='failure' if failed else 'success',
                              message=action.get('text', ''))
        elif action.get('action') in {'answer', 'ask_user'}:
            normalized = dict(action='respond', message=action.get('text', ''))
        self.completed_actions += gui_action_count(normalized)
        with (self.output/'backend_model_outputs.jsonl').open('a') as log:
            log.write(json.dumps(dict(action=normalized, native_action=action,
                                      raw_output=raw, already_executed=True,
                                      native_done=result.done, task_scoped_reply=task_reply), ensure_ascii=False)+'\n')
        return AgentTurn(normalized, raw)

    def close(self):
        self.transport.close()
