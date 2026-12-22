"""Execute actions advertised by Owl's native schemas but omitted by converters.

Process-local wrappers only: preserve model prompts, raw responses and upstream
history. No inference, GUI action or model output is repeated here.
"""
from copy import deepcopy
import json
import re


def install_desktop(module):
    original=module.parse_qwen3vl_action_fncall
    if getattr(original,'_native_schema_complete',False):return
    def parse(text,*args,**kwargs):
        def block(match):
            try:call=json.loads(match.group(1))
            except ValueError:return match.group(0)
            action=call.get('arguments',{})
            if action.get('action')!='hscroll':return match.group(0)
            # OWL15_PROMPT explicitly says hscroll is mapped to regular scroll.
            action['action']='scroll'
            return '<tool_call>'+json.dumps(call,ensure_ascii=False)+'</tool_call>'
        normalized=re.sub(r'<tool_call>(.*?)</tool_call>',block,text,flags=re.DOTALL)
        actions=original(normalized,*args,**kwargs)
        for action in actions:action['text']=text
        return actions
    parse._native_schema_complete=True
    module.parse_qwen3vl_action_fncall=parse


def install_mobile(utils,json_action):
    original=utils.convert_mobile_agent_action_to_json_action
    if getattr(original,'_native_schema_complete',False):return
    def convert(dummy_action,*args,**kwargs):
        arguments=dummy_action.get('arguments',{})
        if isinstance(arguments,str):arguments=json.loads(arguments)
        key=None
        if arguments.get('action')=='key':
            key=arguments.get('text')
        elif arguments.get('action')=='system_button'and arguments.get('button')=='Menu':
            key='APP_SWITCH'
        if key is None:return original(dummy_action,*args,**kwargs)
        if not isinstance(key,str)or not re.fullmatch(r'[A-Za-z0-9_]+',key):
            raise ValueError('Invalid native ADB keyevent')
        key=key.upper().removeprefix('KEYCODE_')
        key={'RECENT_APP':'APP_SWITCH','RECENT_APPS':'APP_SWITCH'}.get(key,key)
        action=json_action.JSONAction(action_type=json_action.UNKNOWN,keycode='KEYCODE_'+key)
        # The native executor implements press_keyboard, but the dataclass's
        # older type whitelist omits it. Set only this documented executor type.
        action.action_type='press_keyboard'
        return action,deepcopy(dummy_action)
    convert._native_schema_complete=True
    utils.convert_mobile_agent_action_to_json_action=convert
