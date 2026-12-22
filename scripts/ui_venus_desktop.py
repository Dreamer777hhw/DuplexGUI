"""Translate official UI-Venus desktop actions for the native environment."""
import importlib.util
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'third_party/UI-Venus-2-official/models/computer/computer_example.py'
spec = importlib.util.spec_from_file_location('venus2_official_computer', SOURCE)
official = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = official
spec.loader.exec_module(official)


def execute_code(action):
    """Translate only the official parser's validated actions into VM code."""
    name = action['name']
    args = action.get('arguments', {})
    if name == 'Sequence':
        return [code for child in action['actions'] for code in execute_code(child)]
    if name == 'Finished':
        return ['DONE']
    if name == 'CallUser':
        return ['FAIL']
    code = ['import pyautogui', 'import time']
    if name in {'Click', 'DoubleClick', 'TripleClick', 'RightClick', 'MiddleClick', 'MouseDown', 'MouseUp', 'Hover'}:
        if 'box' in args:
            code.append('pyautogui.moveTo(%r, %r)' % tuple(args['box']))
        calls = {'Click': 'click()', 'DoubleClick': 'click(clicks=2, interval=0.1)',
                 'TripleClick': 'click(clicks=3, interval=0.1)', 'RightClick': "click(button='right')",
                 'MiddleClick': "click(button='middle')", 'MouseDown': 'mouseDown()', 'MouseUp': 'mouseUp()'}
        if name in calls:
            code.append('pyautogui.' + calls[name])
    elif name == 'Drag':
        if 'start' in args:
            code.append('pyautogui.moveTo(%r, %r)' % tuple(args['start']))
        code.append('pyautogui.dragTo(%r, %r, duration=0.5)' % tuple(args['end']))
    elif name == 'Swipe':
        method = 'scroll' if args['axis'] == 'vertical' else 'hscroll'
        code.append('pyautogui.%s(%r)' % (method, args['amount']))
    elif name == 'Type':
        # ASCII uses native keyboard input; Unicode requires a clipboard backend.
        # Newline is Enter per upstream contract.
        code.append('import pyperclip')
        for i, part in enumerate(args.get('content', '').split('\n')):
            if i:
                code.append("pyautogui.press('enter')")
            if part:
                if part.isascii():
                    code.append('pyautogui.write(%r, interval=0.05)' % part)
                else:
                    code += ['pyperclip.copy(%r)' % part, "pyautogui.hotkey('ctrl', 'v')", 'time.sleep(0.1)']
    elif name == 'Hotkey':
        code.append('for _ in range(%r): pyautogui.hotkey(*%r)' % (args.get('repeat', 1), args['keys']))
    elif name in {'KeyDown', 'KeyUp'}:
        method = 'keyDown' if name == 'KeyDown' else 'keyUp'
        code += ['pyautogui.%s(%r)' % (method, key) for key in args['keys']]
    elif name == 'Wait':
        code.append('time.sleep(3)')
    else:
        raise ValueError('Unsupported official action: ' + name)
    return ['\n'.join(code)]
