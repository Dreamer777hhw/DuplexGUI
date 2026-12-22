"""Classify official evaluator operations, independently of task IDs."""
import re

READ_GETTERS = {'rule','vm_file','cloud_file','vlc_config','vm_window_size',
    'vm_screen_size','accessibility_tree','vlc_playing_info',
    'active_url_from_accessTree','vm_terminal_output','gimp_config_file'}

def validate_boundary_evaluator(evaluator):
    # Sleep only waits for state already produced by the agent. Other
    # postconfigs can save/export files, close apps, or relaunch browsers.
    # Docker has no snapshot API: those operations cannot be silently run
    # against the live task or discarded while claiming native equivalence.
    if any(step.get('type') != 'sleep' for step in evaluator.get('postconfig', [])):
        raise ValueError('official_postconfig_requires_isolated_evaluation: mutates live GUI/application state')
    for field in ('result','expected'):
        value=evaluator.get(field)
        for getter in value if isinstance(value,list) else [value]:
            if not getter:continue
            kind=getter.get('type')
            if kind in READ_GETTERS:continue
            if kind=='vm_command_line':
                command=getter.get('command')
                # Generic gsettings read capability, rather than one task's
                # particular schema/key. Other shell programs need explicit
                # read-only capabilities, never a per-task ID exception.
                if isinstance(command,str) and re.fullmatch(r'gsettings\s+get\s+[\w.-]+\s+[\w.-]+',command.strip()):continue
            raise ValueError('Getter lacks non-intervening evaluation capability: '+str(kind))
