"""Classify actions passed to OSWorld DesktopEnv.step by its action space."""

from __future__ import annotations

from typing import Any
import json
from pathlib import Path


CONTROL_ACTIONS = frozenset({"WAIT", "FAIL", "DONE"})
ACTION_SPACES = frozenset({"pyautogui", "claude_computer_use", "gemini_computer_use", "computer_13"})


def count_l0_gui_actions(artifact: str | Path, action_space: str = "pyautogui") -> int:
    """Count executed trajectory actions using the runtime boundary classifier.

    One dispatched action counts once, including moveTo. WAIT, DONE, FAIL and
    completion declarations do not count; model responses are not counted.
    """
    path = Path(artifact)
    if path.is_dir():
        path = path / "traj.jsonl"
    return sum(is_gui_action(row["action"], action_space)
               for line in path.read_text().splitlines() if line.strip()
               for row in [json.loads(line)] if "action" in row)


def is_gui_action(action: Any, action_space: str) -> bool:
    """Return whether DesktopEnv dispatches an executable desktop action.

    DesktopEnv.step treats the three control markers specially. In the Python
    command spaces it executes any other string, or a dict's ``command``.
    The computer_13 space dispatches any non-control action to its controller.
    Unknown shapes fail closed so an audit cannot silently grant CANCEL credit.
    """
    if action_space not in ACTION_SPACES:
        raise ValueError(f"unsupported OSWorld action space: {action_space!r}")
    if isinstance(action, str):
        return action not in CONTROL_ACTIONS
    if isinstance(action, dict):
        action_type = action.get("action_type")
        if not isinstance(action_type, str):
            raise ValueError("OSWorld dict action missing string action_type")
        if action_type in CONTROL_ACTIONS or action_type in {'complete_task', 'joint_protocol_error'}:
            return False
        if action_space == "computer_13":
            return True
        if not isinstance(action.get("command"), str):
            raise ValueError("Python command action missing string command")
        return True
    raise TypeError(f"unsupported OSWorld action shape: {type(action).__name__}")
