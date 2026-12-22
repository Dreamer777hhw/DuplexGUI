"""Opt-in shared L1 policy with an explicit binding to native GUI actions."""
import os

from ..benchmark_prompts import L1_INTERACTION_PROMPT

REVISION = 'qwen_l1_contract_native_reply_v1'


def enabled():
    return (os.environ.get('DUPLEXBENCH_L1_GUI_CONTRACT') == REVISION
            and os.environ.get('DUPLEXBENCH_LEVEL', '').upper() == 'L1')


def prompt(model):
    if model == 'ui_venus_2':
        binding = ("Use the native CallUser(content=...) action for a non-terminal "
                   "user response. Finished remains task termination.")
    elif model in {'owl', 'mai'}:
        binding = ("In this continuing interaction, the existing native answer action "
                   "with its text field sends a non-terminal user response; it does not "
                   "complete the GUI task. Use the explicit terminate action only when "
                   "ending the GUI task. This overrides the native answer action's "
                   "usual task-ending behavior for this interaction session.")
    else:
        raise ValueError('Unsupported L1 GUI model: '+model)
    return L1_INTERACTION_PROMPT + '\n\nNative action binding for this runtime:\n' + binding
