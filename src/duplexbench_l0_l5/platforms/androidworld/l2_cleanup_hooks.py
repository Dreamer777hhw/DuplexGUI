"""Read-only Android dialog/keyboard cleanup evidence for bound field hooks."""
import re
from .ui_context import system_panel_visible


def read_ui(env):
    try:
        from android_world.env import adb_utils
        state = env.get_state()
        activity = adb_utils.get_current_activity(env.controller)[0]
        response = adb_utils.issue_generic_request(['shell', 'dumpsys', 'input_method'], env.controller)
        adb_utils.check_ok(response)
        raw = response.generic.output.decode()
        keyboard = bool(re.search(r'(?:mInputShown|isInputViewShown|mIsInputViewShown)=true', raw))
        dialogs = []
        for window in state.forest.windows:
            for node in window.tree.nodes:
                if not node.is_visible_to_user:
                    continue
                cls = node.class_name or ''
                resource = node.view_id_resource_name or ''
                if ('Dialog' in cls or 'PopupWindow' in cls
                        or resource in {'android:id/parentPanel', 'android:id/alertTitle'}):
                    dialogs.append((cls, resource, node.package_name))
        controls = []
        for element in state.ui_elements:
            box = element.bbox_pixels
            if box is None or element.is_visible is False:
                continue
            controls.append({'text': element.text or '', 'description': element.content_description or '',
                             'resource': element.resource_name or element.resource_id or '',
                             'clickable': bool(element.is_clickable),
                             'bounds': [box.x_min, box.y_min, box.x_max, box.y_max]})
        height, width = state.pixels.shape[:2]
        return {'ok': True, 'activity': activity, 'keyboard_visible': keyboard,
                'dialogs': sorted(set(dialogs)), 'controls': controls,
                'system_panel_visible': system_panel_visible(state.ui_elements, (width, height))}
    except Exception as exc:
        return {'ok': False, 'error': type(exc).__name__ + ': ' + str(exc)}


def cleanup_witness(action, before, after, policy=None):
    if hasattr(action, 'action_type'):
        name = action.action_type
    elif isinstance(action, dict):
        name = action.get('action_type', action.get('action'))
    else:
        return False
    if not before.get('ok') or not after.get('ok'):
        return False
    if name == 'click' and isinstance(policy, dict):
        config = policy.get('declared_cancel_controls')
        if not isinstance(config, dict):
            return False
        def matches(control, patterns):
            return any(re.fullmatch(pattern, str(control.get(key, '')), re.I)
                       for pattern in patterns for key in ('text', 'description', 'resource'))
        def visible(snapshot, patterns):
            return any(matches(control, patterns) for control in snapshot.get('controls', []))
        def hit(control):
            x = action.get('x') if isinstance(action, dict) else getattr(action, 'x', None)
            y = action.get('y') if isinstance(action, dict) else getattr(action, 'y', None)
            if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
                return False
            left, top, right, bottom = control['bounds']
            return control.get('clickable') and left <= x <= right and top <= y <= bottom
        same_activity = before['activity'] == after['activity']
        same_package = before['activity'].split('/')[0] == after['activity'].split('/')[0]
        allowed_exit = any(re.fullmatch(pattern, after['activity'])
                           for pattern in config.get('exit_activity_patterns', []))
        confirmation = config['confirmation_patterns']
        old_dialog = visible(before, confirmation)
        new_dialog = visible(after, confirmation)
        for control in before.get('controls', []):
            if not hit(control):
                continue
            if matches(control, config['open_patterns']) and same_activity and not old_dialog and new_dialog:
                return True
            if (matches(control, config['discard_patterns']) and (same_package or allowed_exit)
                    and old_dialog and not new_dialog
                    and (before['activity'] != after['activity'] or bool(before['dialogs']) and not after['dialogs'])):
                return True
        return False
    if name not in {'navigate_back', 'press_back', 'back'} or before['activity'] != after['activity']:
        return False
    keyboard = before['keyboard_visible'] and not after['keyboard_visible']
    dialog = bool(before['dialogs']) and not after['dialogs']
    system = before['system_panel_visible'] and not after['system_panel_visible']
    return bool(keyboard or dialog or system)
