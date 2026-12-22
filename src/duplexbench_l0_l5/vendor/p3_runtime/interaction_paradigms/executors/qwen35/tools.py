"""Structured WebArena tool schemas supplied to Qwen-Agent."""

from __future__ import annotations

from copy import deepcopy
from typing import Any


def _tool(
    name: str,
    description: str,
    properties: dict[str, Any] | None = None,
    required: tuple[str, ...] = (),
) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": properties or {},
            "required": list(required),
            "additionalProperties": False,
        },
    }


ELEMENT = {
    "type": "integer",
    "minimum": 0,
    "description": "Element number from the latest numbered observation.",
}
BID = {
    "type": "string",
    "description": "BrowserGym bid from the latest Accessibility Tree observation.",
}
TEXT = {"type": "string"}


def _joint_task_result() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "status": {
                "type": "string",
                "enum": ["success", "not_found", "failure", "cancelled"],
            },
            "retrieved_data": {
                "description": "Exact answer requested by a retrieval task; null otherwise."
            },
            "error_details": {"type": "string"},
        },
        "required": ["status"],
        "additionalProperties": False,
    }


def _complete_task_tool() -> dict[str, Any]:
    from duplexbench_l0_l5.platforms.l5_protocol import COMPLETION_DESCRIPTION, completion_task_schema
    return _tool(
        "complete_task",
        COMPLETION_DESCRIPTION,
        {"task": completion_task_schema()},
        ("task",),
    )


BROWSER_TOOLS = (
    _tool("click", "Click one numbered browser element.", {"element": ELEMENT}, ("element",)),
    _tool(
        "fill",
        "Replace the value of a numbered text field.",
        {"element": ELEMENT, "text": TEXT},
        ("element", "text"),
    ),
    _tool(
        "press",
        "Press a keyboard key while a numbered element is focused.",
        {"element": ELEMENT, "key": TEXT},
        ("element", "key"),
    ),
    _tool(
        "select",
        "Choose an option in a numbered select element by visible label.",
        {"element": ELEMENT, "text": TEXT},
        ("element", "text"),
    ),
    _tool(
        "scroll",
        "Scroll the active page.",
        {"direction": {"type": "string", "enum": ["up", "down"]}},
        ("direction",),
    ),
    _tool("back", "Navigate the active browser tab back one page."),
    _tool(
        "stop",
        "Finish the task only when it is complete, impossible, or not found.",
        {
            "status": {
                "type": "string",
                "enum": ["success", "not_found", "failure", "cancelled"],
            },
            "retrieved_data": {
                "description": "Exact answer requested by a retrieval task."
            },
            "error": {"type": "string"},
            "message": {"type": "string"},
        },
        ("status",),
    ),
)

# BrowserGym's official WebArena action subset. The JSON wrapper is only the
# model-interface boundary; the runner converts these actions before env.step().
BROWSERGYM_TOOLS = (
    _tool("click", "Click a BrowserGym bid.", {"bid": BID}, ("bid",)),
    _tool(
        "check",
        "Ensure a checkbox or radio bid is checked; do not use click to set a required state.",
        {"bid": BID},
        ("bid",),
    ),
    _tool(
        "uncheck",
        "Ensure a checkbox bid is unchecked; do not use click to clear a required state.",
        {"bid": BID},
        ("bid",),
    ),
    _tool(
        "fill",
        "Fill a text field identified by a BrowserGym bid.",
        {"bid": BID, "text": TEXT},
        ("bid", "text"),
    ),
    _tool("hover", "Hover a BrowserGym bid.", {"bid": BID}, ("bid",)),
    _tool(
        "select_option",
        "Select an option only in a native HTML select. For an ARIA/custom combobox, click it and then click the visible option.",
        {"bid": BID, "options": TEXT},
        ("bid", "options"),
    ),
    _tool(
        "scroll",
        "Scroll the active page.",
        {"direction": {"type": "string", "enum": ["up", "down"]}},
        ("direction",),
    ),
    _tool(
        "keyboard_press",
        "Press a key combination globally in the active page.",
        {"key": TEXT},
        ("key",),
    ),
    _tool("go_back", "Navigate the active browser tab back one page."),
    _tool("go_forward", "Navigate the active browser tab forward one page."),
    _tool("goto", "Navigate the active browser tab to a URL.", {"url": TEXT}, ("url",)),
    _tool("new_tab", "Open a new browser tab."),
    _tool(
        "tab_focus",
        "Focus an existing browser tab by its zero-based index.",
        {"index": {"type": "integer", "minimum": 0}},
        ("index",),
    ),
    _tool("tab_close", "Close the active browser tab."),
    _tool(
        "stop",
        "Finish the task only when it is complete, impossible, or not found.",
        {
            "status": {
                "type": "string",
                "enum": ["success", "not_found", "failure", "cancelled"],
            },
            "retrieved_data": {"description": "Exact answer requested by a retrieval task."},
            "error": {"type": "string"},
            "message": {"type": "string"},
        },
        ("status",),
    ),
)

INTERACTION_TOOLS = (
    _tool(
        "respond",
        "Answer a user progress query without ending the browser task.",
        {"message": TEXT},
        ("message",),
    ),
    _tool(
        "ask_user",
        "Ask for missing information that is required to proceed safely.",
        {"topic": TEXT, "message": TEXT},
        ("topic", "message"),
    ),
    _tool(
        "message_user",
        "Proactively send a concise task-relevant suggestion or warning.",
        {
            "topic": TEXT,
            "message": TEXT,
            "target_type": TEXT,
            "target_id": TEXT,
            "recommendation": TEXT,
        },
        ("topic", "message"),
    ),
)

# P2's frozen progress replay is an observation-only environment: another
# process advances the browser task.  A turn-based agent therefore receives
# exactly the two actions the environment can truthfully execute.  This avoids
# exposing click/fill tools that a replay runner cannot apply and avoids using
# textual SILENCE/RESPONSE labels.
MONITORING_AGENT_TOOLS = (
    _tool("observe", "Continue observing the externally progressing browser task."),
    _tool(
        "message_user",
        "Send a concise task-relevant status update to the user.",
        {"message": TEXT},
        ("message",),
    ),
)

DUAL_TAB_TOOLS = (
    _tool(
        "switch_tab",
        "Switch the active browser tab to continue one of the two tasks.",
        {"task_key": {"type": "string", "enum": ["task_a", "task_b"]}},
        ("task_key",),
    ),
)

ANDROID_COORDINATE = {
    "type": "integer",
    "minimum": 0,
    "description": "Absolute pixel coordinate from the latest Android screenshot.",
}
ANDROID_TOOLS = (
    _tool(
        "click",
        "Tap one point on the Android screen.",
        {"x": ANDROID_COORDINATE, "y": ANDROID_COORDINATE},
        ("x", "y"),
    ),
    _tool(
        "double_tap",
        "Double-tap one point on the Android screen.",
        {"x": ANDROID_COORDINATE, "y": ANDROID_COORDINATE},
        ("x", "y"),
    ),
    _tool(
        "long_press",
        "Long-press one point on the Android screen.",
        {"x": ANDROID_COORDINATE, "y": ANDROID_COORDINATE},
        ("x", "y"),
    ),
    _tool(
        "input_text",
        "Tap a text field, replace its current value, type text, and press Enter.",
        {
            "x": ANDROID_COORDINATE,
            "y": ANDROID_COORDINATE,
            "text": TEXT,
            "clear_text": {"type": "boolean", "default": True},
        },
        ("x", "y", "text"),
    ),
    _tool(
        "scroll",
        "Scroll the Android screen in one direction.",
        {"direction": {"type": "string", "enum": ["up", "down", "left", "right"]}},
        ("direction",),
    ),
    _tool("keyboard_enter", "Press the Android Enter key."),
    _tool("navigate_home", "Navigate to the Android home screen."),
    _tool("navigate_back", "Navigate back one Android screen."),
    _tool(
        "open_app",
        "Open an installed Android app by name.",
        {"app_name": TEXT},
        ("app_name",),
    ),
    _tool("wait", "Wait briefly for the Android UI to settle."),
    _tool(
        "ask_user",
        "Ask for essential missing information before acting.",
        {"message": TEXT},
        ("message",),
    ),
    _tool(
        "message_user",
        "Send a task-relevant warning or update without ending the task.",
        {"message": TEXT},
        ("message",),
    ),
    _tool(
        "stop",
        "Finish only when the task is complete or infeasible.",
        {
            "status": {"type": "string", "enum": ["success", "infeasible", "failure"]},
            "answer": TEXT,
            "error": TEXT,
        },
        ("status",),
    ),
)

DESKTOP_COORDINATE = {
    "type": "integer",
    "minimum": 0,
    "maximum": 999,
    "description": "Normalized desktop coordinate from 0 through 999.",
}
DESKTOP_TOOLS = (
    _tool("click", "Left-click one desktop point.", {"x": DESKTOP_COORDINATE, "y": DESKTOP_COORDINATE}, ("x", "y")),
    _tool("right_click", "Right-click one desktop point.", {"x": DESKTOP_COORDINATE, "y": DESKTOP_COORDINATE}, ("x", "y")),
    _tool("double_click", "Double-click one desktop point.", {"x": DESKTOP_COORDINATE, "y": DESKTOP_COORDINATE}, ("x", "y")),
    _tool("move", "Move the mouse pointer without clicking.", {"x": DESKTOP_COORDINATE, "y": DESKTOP_COORDINATE}, ("x", "y")),
    _tool("drag", "Drag from the current pointer location to a point.", {"x": DESKTOP_COORDINATE, "y": DESKTOP_COORDINATE}, ("x", "y")),
    _tool("type_text", "Type text into the focused desktop control.", {"text": TEXT}, ("text",)),
    _tool(
        "key",
        "Press one key or a key combination.",
        {"keys": {"type": "array", "items": TEXT, "minItems": 1, "maxItems": 4}},
        ("keys",),
    ),
    _tool(
        "scroll",
        "Scroll vertically; positive is up and negative is down.",
        {"amount": {"type": "integer", "minimum": -20, "maximum": 20}},
        ("amount",),
    ),
    _tool("wait", "Wait briefly for the desktop UI to settle."),
    _tool("ask_user", "Ask for essential missing information before acting.", {"message": TEXT}, ("message",)),
    _tool("message_user", "Send a task-relevant warning or update without ending the task.", {"message": TEXT}, ("message",)),
    _tool(
        "stop",
        "Finish only after the final desktop state is complete or infeasible.",
        {
            "status": {"type": "string", "enum": ["success", "infeasible", "failure"]},
            "error": TEXT,
        },
        ("status",),
    ),
)


def tool_schemas_for(
    action_space: str, response_schema: dict[str, Any] | None = None, benchmark_level: str = ""
) -> list[dict[str, Any]]:
    """Return an isolated copy of the schemas allowed by one runtime."""

    if action_space == "browser":
        schemas = BROWSER_TOOLS
    elif action_space == "browsergym":
        schemas = BROWSERGYM_TOOLS
    elif action_space == "browsergym_interactive":
        schemas = BROWSERGYM_TOOLS + INTERACTION_TOOLS
    elif action_space == "monitoring_agent":
        schemas = MONITORING_AGENT_TOOLS
    elif action_space == "p3_browsergym":
        schemas = tuple(
            tool
            for tool in BROWSERGYM_TOOLS
            if tool["name"] not in {"stop", "new_tab", "tab_close", "check", "uncheck"}
        ) + (
            _complete_task_tool(),
        )
    elif action_space == "interactive_browser":
        schemas = BROWSER_TOOLS + INTERACTION_TOOLS
    elif action_space == "dual_tab_browser":
        schemas = tuple(tool for tool in BROWSER_TOOLS if tool["name"] != "stop") + DUAL_TAB_TOOLS + (
            _complete_task_tool(),
        )
    elif action_space == "android":
        schemas = ANDROID_TOOLS
    elif action_space == "android_p3":
        schemas = tuple(tool for tool in ANDROID_TOOLS if tool["name"] != "stop") + (
            _complete_task_tool(),
        )
    elif action_space == "desktop":
        schemas = DESKTOP_TOOLS
    elif action_space == "desktop_p3":
        schemas = tuple(tool for tool in DESKTOP_TOOLS if tool["name"] != "stop") + (
            _complete_task_tool(),
        )
    else:
        raise ValueError(f"Unknown GUI action space: {action_space!r}")
    from duplexbench_l0_l5.integrations.webarena.visual_config import pure_visual
    from duplexbench_l0_l5.integrations.webarena.visual_config import qwen_visual
    if action_space in {"browsergym", "browsergym_interactive", "p3_browsergym"} and qwen_visual():
        from duplexbench_l0_l5.integrations.qwen35.tools import tool_schemas_for as canonical_tools
        return canonical_tools(action_space, response_schema, benchmark_level)
    if action_space in {"browsergym", "browsergym_interactive", "p3_browsergym"} and pure_visual():
        from duplexbench_l0_l5.integrations.qwen35.tools import visual_browser_tools
        names = {t["name"] for t in BROWSERGYM_TOOLS}
        visual = tuple(t for t in visual_browser_tools() if t["name"] != "stop" or any(x["name"] == "stop" for x in schemas))
        schemas = visual + tuple(t for t in schemas if t["name"] not in names)
    result = deepcopy(list(schemas))
    if response_schema:
        for schema in result:
            if schema["name"] == "stop" and "retrieved_data" in schema["parameters"]["properties"]:
                schema["parameters"]["properties"]["retrieved_data"] = deepcopy(response_schema)
    return result
