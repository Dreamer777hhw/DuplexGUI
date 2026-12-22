"""Execute task-data CANCEL bindings and observe native cleanup evidence.

Business field selection is stored in each pair's cancel_evaluator.field_hooks;
this module contains no task-name or field-name dispatch tables.
"""
import ast
from collections import Counter
from xml.etree import ElementTree as ET

def binding_for(pair):
    binding = pair.get('cancel_evaluator', {}).get('field_hooks')
    if not isinstance(binding, dict) or binding.get('version') != 'declared_business_fields_v2':
        raise ValueError('task data has no reviewed CANCEL field-hook binding')
    return binding


def supports(pair):
    try:
        binding = binding_for(pair)
        required = ('reader_entrypoint', 'target_projection', 'preserved_projection')
        if binding.get('evaluation_policy') != 'declared_state_only_v1':
            required += ('cleanup',)
        return all(binding.get(key) is not None for key in required)
    except ValueError:
        return False


def project(pair, observation):
    from ..l2_cancel_field_hooks import project as project_declared
    return project_declared(binding_for(pair), observation)


def ui_evidence(env):
    """Observe actual showing menu objects; absence of AX is unknown."""
    try:
        root = ET.fromstring(env.controller.get_accessibility_tree())
        menus = []
        for node in root.iter():
            role = node.tag.rsplit('}', 1)[-1].replace('_', '-').lower()
            if role not in {'menu', 'popup-menu', 'popupmenu'}:
                continue
            showing = any(k.rsplit('}', 1)[-1] == 'showing' and str(v).lower() == 'true'
                          for k, v in node.attrib.items())
            if showing:
                menus.append({'role': role, 'name': node.get('name', '')})
        return {'ok': True, 'showing_menus': menus}
    except Exception as exc:
        return {'ok': False, 'error': type(exc).__name__ + ': ' + str(exc)}


def escape_only(action):
    if not isinstance(action, str):
        return False
    try:
        body = ast.parse(action).body
        call = body[0].value
        return (len(body) == 1 and isinstance(call, ast.Call)
                and isinstance(call.func, ast.Attribute) and isinstance(call.func.value, ast.Name)
                and call.func.value.id == 'pyautogui' and call.func.attr == 'press'
                and len(call.args) == 1 and isinstance(call.args[0], ast.Constant)
                and call.args[0].value in {'esc', 'escape'} and not call.keywords)
    except (SyntaxError, AttributeError, IndexError):
        return False


def cleanup_witness(action, before_ui, after_ui):
    if not (escape_only(action) and before_ui.get('ok') and after_ui.get('ok')):
        return False
    before = Counter((m['role'], m['name']) for m in before_ui.get('showing_menus', []))
    after = Counter((m['role'], m['name']) for m in after_ui.get('showing_menus', []))
    # Global desktop/application menus remain exposed when a popup closes.
    # Require actual removed menu objects and no newly appearing menu identity.
    return bool(before - after) and not bool(after - before)



from ..l2_cancel_field_hooks import evaluate
