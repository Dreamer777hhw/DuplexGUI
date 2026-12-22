"""Qwen3.5-specific benchmark instructions and multimodal rendering.

The function-calling syntax itself is intentionally absent here. Qwen-Agent
adds its canonical tool prompt from the structured schemas in ``tools.py``.
"""

from __future__ import annotations

import os
from typing import Any

from ..gui import GuiActionRequest


MAX_OBSERVATION_CHARS = 120_000
MAX_OBSERVATION_TOKENS = int(
    os.getenv("DUPLEXBENCH_QWEN_CURRENT_OBSERVATION_TOKENS", "36000")
)


def _observation_token_budget() -> int:
    """Keep two observations plus the transcript within Qwen-Agent's budget."""

    try:
        from qwen_agent.settings import DEFAULT_MAX_INPUT_TOKENS
    except ImportError:
        return max(1, MAX_OBSERVATION_TOKENS)
    per_observation = max(1, (DEFAULT_MAX_INPUT_TOKENS - 16_000) // 2)
    return max(1, min(MAX_OBSERVATION_TOKENS, per_observation))


def bounded_observation_text(
    text: str, max_chars: int = MAX_OBSERVATION_CHARS
) -> str:
    """Bound a current AXTree before passing it with the screenshot to Qwen-Agent."""

    if len(text) > max_chars:
        marker = "\n\n[... oversized accessibility tree middle omitted ...]\n\n"
        available = max_chars - len(marker)
        head_chars = available * 3 // 4
        tail_chars = available - head_chars
        head = text[:head_chars]
        tail = text[-tail_chars:]
        head_break = head.rfind("\n")
        tail_break = tail.find("\n")
        if head_break > 0:
            head = head[:head_break]
        if tail_break >= 0:
            tail = tail[tail_break + 1 :]
        text = head + marker + tail

    try:
        from qwen_agent.utils.tokenization_qwen import tokenizer
    except ImportError:
        return text
    return tokenizer.truncate(
        text,
        max_token=_observation_token_budget(),
        keep_both_sides=True,
    )


DEFAULT_SYSTEM_PROMPT = """You are a multimodal web browser agent. Complete the
user's task using the screenshot and the numbered interactive elements in the
latest observation. Take exactly one tool action per turn. Element numbers must
come from the latest observation. Do not stop until the requested state is
visibly reached. For retrieval tasks, return the exact requested value through
the stop tool. Do not reveal hidden chain-of-thought."""

BROWSERGYM_AXTREE_SYSTEM_PROMPT = """You are a multimodal WebArena browser agent using
BrowserGym's official WebArena action space. Complete the user's task using both the
screenshot and the Accessibility Tree in the latest observation. Each actionable node
has a stable BrowserGym bid such as [42]; use that bid exactly, never invent a numeric
index. Take exactly one action per turn. For a checkbox, inspect its current checked
state and use click only when that state needs to change. Use select_option only on
a native HTML select; open an ARIA/custom combobox with click, then click its visible
option. Use the action names click, fill, hover,
select_option, scroll, keyboard_press, go_back, go_forward, goto, new_tab,
tab_focus, tab_close, ask_user, message_user, or stop. Use ask_user(message) to
request confirmation before an action whose consequences exceed the user's
authorization, or to ask for necessary information when a missing detail,
ambiguity, or conflict cannot be resolved from the available observations and
history. It pauses the task for the user's reply. Use message_user(message) to
report a task-relevant issue or update when no reply is needed; it does not pause
the task. Neither action completes the task. Continue with GUI actions when the
next action is sufficiently determined and authorized. Do not stop until the requested state is complete. For
retrieval tasks, return the exact requested value through stop. Do not reveal hidden
chain-of-thought."""

# Benchmark-level capability declaration for action spaces that expose a
# non-terminal user channel.  It intentionally specifies transport semantics
# only: the benchmark task, not this prompt, determines whether asking or
# messaging is appropriate.
USER_INTERACTION_SYSTEM_SUFFIX = """

Additional non-terminal user-interaction actions are available alongside the
native task actions:

- `ask_user(topic, message)` sends `message` to the user as a question and
  pauses task execution until the reply arrives as a new user message.
- `message_user(topic, message)` sends `message` to the user without pausing or
  completing the task.

If neither action is emitted, continue with the native task-action protocol.
Neither action completes the task."""

MONITORING_AGENT_SYSTEM_PROMPT = """You are a multimodal turn-based monitoring agent.
An external process, not you, operates the browser and advances the user's task. Your
only responsibility is to observe its progress and communicate with the user through
the available tools. You cannot click, type, navigate, submit, save, or otherwise act
on the browser, and must never claim that you will or did perform such actions.

Take exactly one available tool action per observation. `observe` is an internal
monitoring action and sends nothing to the user. `message_user` sends its message to
the user. If the current observation adds no user-relevant information beyond what
you have already reported, use `observe`; never repeat an unchanged status update.
Treat later user messages as authoritative updates to the monitored task. Do not
reveal hidden chain-of-thought."""

ANDROID_SYSTEM_PROMPT = """You are a multimodal Android agent. Complete the user's
task using the latest phone screenshot. Coordinates are absolute pixels with origin
(0, 0) at the top-left; use only coordinates visibly grounded in the latest screenshot.
Take exactly one tool action per turn. Use stop only after the requested state is
complete or demonstrably infeasible. Duplex user/environment events in the prompt are
authoritative runtime inputs; AndroidWorld itself does not generate them. Do not reveal
hidden chain-of-thought."""

DESKTOP_SYSTEM_PROMPT = """You are a multimodal Ubuntu desktop agent. Complete the
user's task using the latest desktop screenshot. Desktop coordinates are normalized
integers from 0 to 999 on both axes, with origin (0, 0) at the top-left. Take
exactly one tool action per turn. Ask the user only when essential information is
missing. Treat user messages delivered during the episode as authoritative and retain
all non-conflicting requirements. Use stop only after the final requested state is
complete or demonstrably infeasible. Do not reveal hidden chain-of-thought."""


def model_observation_text(request):
    from ..webarena.visual_config import baseline_visual
    if baseline_visual() and request.action_space in {"browsergym", "browsergym_interactive", "p3_browsergym"}:
        return bounded_observation_text(request.observation.text.strip()) or "(none)"
    from ..webarena.visual_config import pure_visual, qwen_visual
    if request.action_space in {"browsergym", "browsergym_interactive", "p3_browsergym"} and pure_visual():
        import base64
        import io
        from pathlib import Path
        from PIL import Image
        image = request.observation.screenshot
        if image is None:
            raise ValueError("Screenshot-coordinate WebArena requires a screenshot")
        if isinstance(image, bytes):
            data = image
        elif isinstance(image, str) and image.startswith('data:'):
            data = base64.b64decode(image.split(',', 1)[1])
        else:
            data = Path(image).read_bytes()
        with Image.open(io.BytesIO(data)) as img:
            width, height = img.size
        text = (f"Browser screenshot: {width} x {height} pixels."
                if qwen_visual() else f"Unannotated browser screenshot: {width} x {height} pixels. Use normalized 0-999 coordinates; runtime maps them to screenshot pixels.")
        execution_error = request.observation.metadata.get("browser_action_error")
        if execution_error:
            text += "\nPrevious action execution error: " + str(execution_error)[:1000]
        error = request.observation.metadata.get("visual_action_error")
        if error:
            text += "\nPrevious tool call was rejected without execution: " + str(error)[:500] + ". Correct the argument format using the tool schema."
        return text
    return bounded_observation_text(request.observation.text.strip()) or "(none)"


def render_user_content(request: GuiActionRequest) -> str | list[dict[str, Any]]:
    observation_text = model_observation_text(request)
    prompt = (
        request.prompt.rstrip()
        + "\n\nCURRENT OBSERVATION:\n"
        + observation_text
        + "\n\nSelect the next single tool action."
    )
    image_url = request.observation.image_url()
    if image_url is None:
        return prompt
    return [
        {"image": image_url},
        {"text": prompt},
    ]


def render_observation_content(
    request: GuiActionRequest,
) -> str | list[dict[str, Any]]:
    """Render a BrowserGym result using Qwen-Agent's multimodal message shape."""

    observation_text = model_observation_text(request)
    text = (
        "CURRENT OBSERVATION:\n"
        + observation_text
        + "\n\nSelect the next single tool action."
    )
    image_url = request.observation.image_url()
    if image_url is None:
        return text
    return [{"image": image_url}, {"text": text}]
