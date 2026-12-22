"""Model-facing WebArena protocol; environment/evaluator internals are unchanged."""
import math
import os


def pure_visual():
    mode = os.environ.get('DUPLEXBENCH_WEB_MODE', 'axtree_bid')
    if mode not in {'screenshot_qwen_agent', 'screenshot_coord', 'screenshot_baseline150', 'axtree_bid'}:
        raise ValueError('Unknown DUPLEXBENCH_WEB_MODE')
    return mode != 'axtree_bid'


def qwen_visual():
    return os.environ.get('DUPLEXBENCH_WEB_MODE', 'axtree_bid') == 'screenshot_qwen_agent'


def baseline_visual():
    return os.environ.get('DUPLEXBENCH_WEB_MODE') == 'screenshot_baseline150'


def baseline_action_set():
    """Use BrowserGym's own pixel-coordinate actions for execution."""
    from browsergym.core.action.highlevel import HighLevelActionSet
    return HighLevelActionSet(subsets=['coord', 'nav', 'tab'], multiaction=False,
                              strict=True, retry_with_force=False, demo_mode='off')


COORDINATE_AXES = {'x': 'width', 'y': 'height', 'from_x': 'width',
                   'from_y': 'height', 'to_x': 'width', 'to_y': 'height'}


def baseline_model_tools():
    """Keep native action signatures, declaring Qwen's normalized point units."""
    tools = baseline_action_set().to_tool_description(api='openai')
    for tool in tools:
        tool.pop('type', None)  # Qwen-Agent adds the API envelope.
        points = set(tool['parameters']['properties']) & set(COORDINATE_AXES)
        if points:
            tool['description'] = tool['description'].replace(
                'Uses absolute client coordinates in pixels.',
                'Uses normalized screenshot coordinates from 0 to 1000.')
            tool['description'] += '\nPoint coordinates are normalized 0-1000; the adapter converts them to BrowserGym pixels. Scroll dx/dy stay in pixels.'
            for key in points:
                tool['parameters']['properties'][key]['description'] = (
                    'One normalized screenshot coordinate from 0 to 1000.')
    return tools


def baseline_pixel_arguments(arguments, viewport):
    """Qwen's documented norm1000 points -> BrowserGym client pixels."""
    result = dict(arguments)
    for key, axis in COORDINATE_AXES.items():
        if key in result:
            value = result[key]
            if not math.isfinite(value) or not 0 <= value <= 1000:
                raise ValueError(f'Invalid normalized {key}: expected 0..1000')
            result[key] = min(viewport[axis] - 1, int(value / 1000 * viewport[axis]))
    return result


BASELINE_VISUAL_SYSTEM_PROMPT = '''You are a multimodal WebArena browser agent using
BrowserGym's official coordinate action space. Complete the user's task using the
screenshot in the latest observation. Point coordinates are normalized from 0 to
1000 on each axis, with origin at the top-left corner. The adapter converts them
to BrowserGym pixels. Scroll dx/dy are pixel distances. Each coordinate is one
number: x is horizontal and y is vertical. Supply both named parameters
separately, for example {{"x": 100, "y": 200}}; never put a coordinate pair in x.
Take exactly one action per turn.
Use the official action names {action_names}, or stop.
Do not stop until the requested state is complete. For
retrieval tasks, return the exact requested value through stop. Do not reveal hidden
chain-of-thought.'''


def observation_mode():
    if baseline_visual():
        return 'screenshot_only_baseline150_qwen_norm1000'
    if qwen_visual():
        return 'screenshot_only_qwen_computer_use_browsergym'
    return 'screenshot_only_browsergym_coord' if pure_visual() else 'screenshot+axtree_browsergym'


VISUAL_SYSTEM_PROMPT = '''You are a visual browser GUI agent. Complete the user's task using only the provided unannotated screenshots, user instructions and recorded actions. Take exactly one tool action per turn.
Use BrowserGym's official coordinate mouse and keyboard actions. Coordinates are normalized integers from 0 through 999 in the supplied screenshot, with origin at its top-left corner. The runtime converts them to BrowserGym screenshot pixels. Each x and y argument must be one scalar number, never an array or bounding box. For example mouse_click(x=250, y=180) clicks normalized point (250,180). Inspect the screenshot to locate controls. Click to focus a field before keyboard input; use keyboard shortcuts to select or replace existing text. Open menus and choose their visible options with coordinate clicks.
Use stop only when the requested task is complete or infeasible; return requested information through stop.retrieved_data. Communication tools report or clarify task-related issues without completing the task. Do not reveal hidden chain-of-thought.'''

COORD_ACTIONS = {
    'mouse_click': ('x', 'y', 'button'),
    'mouse_dblclick': ('x', 'y', 'button'),
    'mouse_move': ('x', 'y'),
    'mouse_drag_and_drop': ('from_x', 'from_y', 'to_x', 'to_y'),
    'scroll_at': ('x', 'y', 'dx', 'dy'),
    'keyboard_type': ('text',),
    'keyboard_press': ('key',),
    'noop': ('wait_ms',),
}


def coordinate_action(action, viewport=None):
    """Serialize strictly allowed official primitives, with no code/selector escape."""
    name = action.get('action')
    if name not in COORD_ACTIONS:
        raise ValueError(f'Pure screenshot mode rejects non-coordinate action: {name!r}')
    allowed = COORD_ACTIONS[name]
    extras = set(action) - {'action', *allowed}
    if extras:
        raise ValueError(f'Unexpected coordinate action arguments: {sorted(extras)}')
    optional = {'button', 'wait_ms'}
    arguments = []
    for key in allowed:
        if key not in action:
            if key in optional: continue
            raise ValueError(f'Missing {name}.{key}')
        value = action[key]
        if key in {'text', 'key', 'button'}:
            if not isinstance(value, str) or (key == 'button' and value not in {'left', 'middle', 'right'}):
                raise ValueError(f'Invalid {key}')
        else:
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError(f'Invalid numeric {key}')
            if key not in {'dx', 'dy'} and value < 0:
                raise ValueError(f'Negative {key}')
            if key in {'x', 'y', 'from_x', 'from_y', 'to_x', 'to_y'} and value > 999:
                raise ValueError('Coordinates must be within 0-999')
            if name == 'scroll_at' and type(value) is not int:
                raise ValueError('scroll_at arguments use integer pixels')
            if key == 'wait_ms' and value > 10000:
                raise ValueError('Wait exceeds 10 seconds')
        if viewport and key in {'x', 'y', 'from_x', 'from_y', 'to_x', 'to_y'}:
            axis = 'width' if key.endswith('x') else 'height'
            value = round(value * (viewport[axis] - 1) / 999)
        arguments.append(f'{key}={value!r}')
    return name + '(' + ', '.join(arguments) + ')'

# Qwen cookbook supplies tool descriptions and coordinates; no local GUI instructions.
QWEN_VISUAL_SYSTEM_PROMPT = 'You are a helpful assistant.'
