"""Qwen's unmodified BaseTool schema, with BrowserGym execution methods.

The upstream cookbook configures a 1000x1000 coordinate space. Only the
execution backend is supplied here; no local JSON schema is defined.
"""
from copy import deepcopy
import math
from .upstream.agent_function_call import ComputerUse


def computer_use_function():
    return deepcopy(ComputerUse({'display_width_px': 1000, 'display_height_px': 1000}).function)


def terminal_action(params):
    tool = ComputerUse({'display_width_px': 1000, 'display_height_px': 1000})
    params = tool._verify_json_format_args(params)
    if params.get('action') == 'terminate':
        status = params.get('status')
        if status not in {'success', 'failure'}:
            raise ValueError('ComputerUse terminate requires success/failure status')
        return {'action': 'stop', 'status': status}
    if params.get('action') == 'answer':
        if not isinstance(params.get('text'), str):
            raise ValueError('ComputerUse answer requires text')
        return {'action': 'stop', 'status': 'success', 'retrieved_data': params['text']}
    return None


class BrowserGymComputerUse(ComputerUse):
    """Implement the official tool's backend through BrowserGym coord actions."""

    def __init__(self, viewport):
        super().__init__({'display_width_px': 1000, 'display_height_px': 1000})
        self.viewport = viewport
        self.pointer = (0, 0)
        self._params = {}

    def call(self, params, **kwargs):
        # Upstream click dispatch intentionally passes only the button. Retain
        # its coordinate argument for the backend, without editing upstream.
        self._params = self._verify_json_format_args(params)
        try:
            return super().call(self._params, **kwargs)
        except (KeyError, TypeError) as exc:
            raise ValueError(f'Invalid ComputerUse arguments: {exc}') from exc

    def _point(self, coordinate):
        if not isinstance(coordinate, (list, tuple)) or len(coordinate) != 2:
            raise ValueError('ComputerUse coordinate must be [x, y]')
        if any(type(v) not in (int, float) or not math.isfinite(v) or not 0 <= v <= 1000 for v in coordinate):
            raise ValueError('ComputerUse coordinates must be finite numbers in 0..1000')
        # Same /1000 convention as the Qwen cookbook; clamp the edge to a pixel.
        return tuple(min(self.viewport[axis] - 1, int(v / 1000 * self.viewport[axis]))
                     for v, axis in zip(coordinate, ('width', 'height')))

    def _mouse_click(self, button):
        point = self._point(self._params['coordinate']) if 'coordinate' in self._params else self.pointer
        self.pointer = point
        x, y = point
        if button in {'double_click', 'triple_click'}:
            return f'mouse_dblclick({x}, {y}, button="left")'
        button = {'left_click': 'left', 'right_click': 'right', 'middle_click': 'middle'}[button]
        return f'mouse_click({x}, {y}, button={button!r})'

    def _mouse_move(self, coordinate):
        self.pointer = self._point(coordinate)
        return f'mouse_move({self.pointer[0]}, {self.pointer[1]})'

    def _left_click_drag(self, coordinate):
        origin = self.pointer
        target = self._point(coordinate)
        self.pointer = target
        return f'mouse_drag_and_drop({origin[0]}, {origin[1]}, {target[0]}, {target[1]})'

    def _key(self, keys):
        if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k for k in keys):
            raise ValueError('ComputerUse keys must be a nonempty string array')
        aliases = {'CTRL': 'Control', 'CONTROL': 'Control', 'ALT': 'Alt', 'SHIFT': 'Shift',
                   'SUPER': 'Meta', 'CMD': 'Meta', 'ENTER': 'Enter', 'RETURN': 'Enter',
                   'ESC': 'Escape', 'ESCAPE': 'Escape', 'BACKSPACE': 'Backspace',
                   'DELETE': 'Delete', 'TAB': 'Tab', 'SPACE': 'Space',
                   'PAGEUP': 'PageUp', 'PAGEDOWN': 'PageDown', 'HOME': 'Home', 'END': 'End',
                   'UP': 'ArrowUp', 'DOWN': 'ArrowDown', 'LEFT': 'ArrowLeft', 'RIGHT': 'ArrowRight'}
        normalized = [aliases.get(k.upper(), k.lower() if len(k) == 1 else k) for k in keys]
        return f'keyboard_press({"+".join(normalized)!r})'

    def _type(self, text):
        if not isinstance(text, str):
            raise ValueError('ComputerUse type requires text')
        return f'keyboard_type({text!r})'

    def _wheel(self, pixels, horizontal=False):
        if type(pixels) not in (int, float) or not math.isfinite(pixels):
            raise ValueError('ComputerUse scroll pixels must be finite')
        x, y = self._point(self._params['coordinate']) if 'coordinate' in self._params else self.pointer
        # Qwen positive scroll means up; BrowserGym positive dy means down.
        dx, dy = (-int(pixels), 0) if horizontal else (0, -int(pixels))
        return f'scroll_at({x}, {y}, {dx}, {dy})'

    def _scroll(self, pixels):
        return self._wheel(pixels)

    def _hscroll(self, pixels):
        return self._wheel(pixels, horizontal=True)

    def _wait(self, time):
        if type(time) not in (int, float) or not math.isfinite(time) or not 0 <= time <= 10:
            raise ValueError('ComputerUse wait must be between 0 and 10 seconds')
        return f'noop({time * 1000!r})'

    def _answer(self, text):
        return terminal_action({'action': 'answer', 'text': text})

    def _terminate(self, status):
        return terminal_action({'action': 'terminate', 'status': status})
