"""Android screenshot and action adapter for the shared GUI executor."""

from __future__ import annotations

from dataclasses import dataclass
import io
import re
from typing import Any

from PIL import Image

from ...integrations.gui import GuiObservation

from .client import AndroidWorldClient


@dataclass(frozen=True)
class AndroidWorldState:
    observation: GuiObservation
    width: int
    height: int


class AndroidWorldGuiAdapter:
    platform_id = "androidworld"
    action_space = "android"
    observation_mode = "screenshot_coordinates"

    def __init__(
        self,
        client: AndroidWorldClient,
        *,
        screenshot_quality: int = 85,
    ) -> None:
        if not 1 <= screenshot_quality <= 100:
            raise ValueError("screenshot_quality must be between 1 and 100")
        self.client = client
        self.screenshot_quality = screenshot_quality

    def observe(self) -> AndroidWorldState:
        m3a_observation = self.client.m3a_observation(wait_to_stabilize=True)
        width = m3a_observation["width"]
        height = m3a_observation["height"]
        return AndroidWorldState(
            observation=GuiObservation(
                text=m3a_observation["ui_elements"],
                screenshot=m3a_observation["raw_screenshot"],
                mime_type="image/jpeg",
                metadata={
                    "platform": self.platform_id,
                    "width": width,
                    "height": height,
                    "observation_mode": self.observation_mode,
                    "model_coordinate_space": "relative_0_999",
                    "som_screenshot": m3a_observation["som_screenshot"],
                    "ui_elements": m3a_observation["ui_elements"],
                },
            ),
            width=width,
            height=height,
        )

    def normalize_action(
        self, action: dict[str, Any], state: AndroidWorldState
    ) -> dict[str, Any] | None:
        kind = str(action.get("action", "")).strip().casefold()
        if kind == "stop":
            return None
        allowed = {
            "click",
            "double_tap",
            "long_press",
            "input_text",
            "type",
            "keyboard_enter",
            "navigate_home",
            "navigate_back",
            "scroll",
            "swipe",
            "system_button",
            "open_app",
            "wait",
            "ask_user",
            "message_user",
            "complete_task",
            "answer",
        }
        if kind not in allowed:
            raise ValueError(f"Unsupported AndroidWorld action: {kind!r}")
        normalized: dict[str, Any] = {"action_type": kind}
        if kind in {"click", "double_tap", "long_press", "input_text"}:
            index = action.get("index")
            if index is not None:
                normalized["index"] = int(index)
                if kind == "input_text":
                    normalized["text"] = str(action.get("text", ""))
                    normalized["clear_text"] = bool(action.get("clear_text", True))
                return normalized
            x_value, y_value = action.get("x"), action.get("y")
            coordinate = action.get("coordinate")
            relative_coordinate = False
            if x_value is None and isinstance(coordinate, (list, tuple)) and len(coordinate) >= 2:
                x_value, y_value = coordinate[:2]
                relative_coordinate = True
            if isinstance(x_value, (list, tuple)) and len(x_value) == 2:
                x_value, y_value = x_value
            if isinstance(x_value, str):
                numbers = re.findall(r"-?\d+(?:\.\d+)?", x_value)
                if len(numbers) == 2:
                    x_value, y_value = numbers
            if x_value is None or y_value is None:
                raise ValueError(f"Android {kind} requires x and y")
            model_x, model_y = float(x_value), float(y_value)
            if relative_coordinate:
                if not (0 <= model_x <= 999 and 0 <= model_y <= 999):
                    raise ValueError(
                        f"Android relative coordinates ({model_x}, {model_y}) outside 0-999"
                    )
                x = min(state.width - 1, round(model_x * state.width / 1000))
                y = min(state.height - 1, round(model_y * state.height / 1000))
            else:
                x, y = int(model_x), int(model_y)
                if not (0 <= x < state.width and 0 <= y < state.height):
                    raise ValueError(
                        f"Android absolute coordinates ({x}, {y}) outside {state.width}x{state.height}"
                    )
            normalized.update({"x": x, "y": y})
        if kind == "input_text":
            normalized["text"] = str(action.get("text", ""))
            normalized["clear_text"] = bool(action.get("clear_text", True))
        if kind == "type":
            normalized = {"action_type": "input_text", "text": str(action.get("text", ""))}
        if kind == "swipe":
            start, end = action.get("coordinate"), action.get("coordinate2")
            if not (isinstance(start, (list, tuple)) and len(start) >= 2 and isinstance(end, (list, tuple)) and len(end) >= 2):
                raise ValueError("Android swipe requires coordinate and coordinate2")
            coords = [float(value) for value in (*start[:2], *end[:2])]
            if not all(0 <= value <= 999 for value in coords):
                raise ValueError("Android swipe coordinates outside 0-999")
            normalized = {"action_type": "swipe", "x": coords[0] * state.width / 1000,
                          "y": coords[1] * state.height / 1000,
                          "x2": coords[2] * state.width / 1000,
                          "y2": coords[3] * state.height / 1000}
        if kind == "system_button":
            button = str(action.get("button", "")).casefold()
            mapping = {"back": "navigate_back", "home": "navigate_home", "enter": "keyboard_enter"}
            if button not in mapping:
                raise ValueError(f"unsupported Android system button: {button!r}")
            normalized = {"action_type": mapping[button]}
        if kind == "scroll":
            direction = str(action.get("direction", "")).casefold()
            if direction not in {"up", "down", "left", "right"}:
                raise ValueError(f"Invalid Android scroll direction: {direction!r}")
            normalized["direction"] = direction
            if action.get("index") is not None:
                normalized["index"] = int(action["index"])
        if kind == "open_app":
            app_name = str(action.get("app_name", "")).strip()
            if not app_name:
                raise ValueError(
                    f"Android open_app requires app_name; received {action!r}"
                )
            normalized["app_name"] = app_name
        if kind == "answer":
            normalized["text"] = str(action.get("text", ""))
        if kind in {"ask_user", "message_user"}:
            message = str(action.get("message", "")).strip()
            if not message:
                raise ValueError(f"Android {kind} requires message")
            normalized["message"] = message
        if kind == "complete_task":
            task_key = str(action.get("task_key", "")).casefold()
            if task_key not in {"task_a", "task_b"}:
                raise ValueError("Android complete_task requires task_a or task_b")
            normalized["task_key"] = task_key
            normalized["status"] = str(action.get("status", "success")).casefold()
        return normalized

    def execute(
        self, state: AndroidWorldState, action: dict[str, Any]
    ) -> dict[str, Any] | None:
        normalized = self.normalize_action(action, state)
        if normalized is None:
            return None
        if normalized["action_type"] not in {"ask_user", "message_user", "complete_task"}:
            self.client.execute_action(normalized)
        return normalized
