"""Pre-dispatch desktop switch candidates; never substitutes for actual ownership.

Uses executed action syntax and pre-action UI geometry only. No task IDs,
model narration, future observations or success labels are used.
"""
import ast
from dataclasses import dataclass


@dataclass
class SwitchContext:
    width: int = 1920
    height: int = 1080
    app: str | None = None
    # Rectangles are in screen pixels; runtime may supply native X11 geometry.
    active_rect: tuple | None = None
    other_window_rects: tuple = ()
    target_role: str | None = None
    desktop_visible: bool = False
    launcher_edge: str = 'left'
    require_geometry: bool = False


@dataclass
class SwitchCandidateDetector:
    menu_pending: int = 0
    file_dialog_pending: bool = False
    launch_pending: int = 0

    def predict(self, action, context):
        reasons = []
        launching = self.launch_pending > 0
        self.launch_pending = max(0, self.launch_pending - 1)
        if action == 'WAIT':
            return {'candidate': launching,
                    'reasons': ['pending_async_launch'] if launching else []}
        if not isinstance(action, str) or action in {'DONE', 'FAIL'}:
            return {'candidate': False, 'reasons': []}
        try:
            calls = [n for n in ast.walk(ast.parse(action)) if isinstance(n, ast.Call)
                     and isinstance(n.func, ast.Attribute)
                     and isinstance(n.func.value, ast.Name) and n.func.value.id == 'pyautogui']
            parsed = [(n.func.attr, [ast.literal_eval(a) for a in n.args],
                       {k.arg: ast.literal_eval(k.value) for k in n.keywords}) for n in calls]
        except (SyntaxError, ValueError, TypeError):
            return {'candidate': True, 'reasons': ['unparsed_action_conservative']}
        if not parsed:
            return {'candidate': True, 'reasons': ['unknown_action_conservative']}
        pending = self.menu_pending
        self.menu_pending = max(0, pending - 1)
        for name, args, kwargs in parsed:
            if name in {'click', 'doubleClick', 'rightClick'}:
                x = kwargs.get('x', args[0] if args else None)
                y = kwargs.get('y', args[1] if len(args) > 1 else None)
                if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
                    reasons.append('pointer_position_unknown')
                    continue
                if context.launcher_edge == 'left' and x <= context.width * .04:
                    reasons.append('launcher_region')
                    self.launch_pending = 3
                elif context.launcher_edge == 'bottom' and y >= context.height * .94:
                    reasons.append('launcher_region')
                if y <= context.height * .026:
                    reasons.append('system_panel')
                elif y <= context.height * .15:
                    # Native app menus, titlebar controls, floating close
                    # buttons and launch/new-document menu entries.
                    reasons.append('titlebar_or_menu_region')
                    self.menu_pending = 3
                if pending:
                    reasons.append('menu_followup')
                if name == 'doubleClick' and context.desktop_visible:
                    reasons.append('desktop_item_activation')
                if name == 'doubleClick' and context.app is None:
                    reasons.append('activation_with_unknown_foreground')
                    self.launch_pending = 3
                if context.app in {'files', 'image_viewer', 'document_viewer'}:
                    # File activation, Open With, document links, or another
                    # visible window. Without native hit-test metadata these
                    # are deliberately conservative candidates.
                    reasons.append('file_or_viewer_activation')
                    self.launch_pending = 3
                if context.target_role in {'external_link', 'application_launcher', 'window_close', 'window_minimize'}:
                    reasons.append('native_switch_target')
                if context.active_rect:
                    l, t, r, b = context.active_rect
                    if not (l <= x <= r and t <= y <= b):
                        reasons.append('outside_active_window')
                elif context.require_geometry:
                    reasons.append('window_geometry_unavailable_conservative')
                for l, t, r, b in context.other_window_rects:
                    if l <= x <= r and t <= y <= b:
                        reasons.append('other_window_hit')
                        break
            elif name in {'hotkey', 'press', 'keyDown'}:
                keys = [str(k).lower() for a in args for k in (a if isinstance(a, list) else [a])]
                keys = ['ctrl' if k == 'control' else k for k in keys]
                s = set(keys)
                if s & {'win', 'winleft', 'winright', 'super', 'command'}:
                    reasons.append('workspace_shortcut')
                if 'alt' in s and s & {'tab', 'esc', 'f4'}:
                    reasons.append('window_switch_or_close_shortcut')
                if 'ctrl' in s and s & {'q', 'w'}:
                    reasons.append('application_or_document_close_shortcut')
                if 'ctrl' in s and s & {'n', 'o'}:
                    reasons.append('new_or_open_document_shortcut')
                    if 'o' in s:
                        self.file_dialog_pending = True
                if {'ctrl', 'alt', 't'} <= s:
                    reasons.append('terminal_launch_shortcut')
                    self.launch_pending = 3
                if s & {'return', 'enter'}:
                    if context.app == 'terminal':
                        reasons.append('terminal_command_dispatch')
                        self.launch_pending = 3
                    if self.file_dialog_pending:
                        reasons.append('open_dialog_confirmation')
                if 'esc' in s:
                    self.menu_pending = 0
                    self.file_dialog_pending = False
        return {'candidate': bool(reasons), 'reasons': list(dict.fromkeys(reasons))}
