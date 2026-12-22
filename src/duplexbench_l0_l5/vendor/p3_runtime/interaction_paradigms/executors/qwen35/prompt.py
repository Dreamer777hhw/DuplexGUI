"""Qwen3.5-specific benchmark instructions and multimodal rendering.

The function-calling syntax itself is intentionally absent here. Qwen-Agent
adds its canonical tool prompt from the structured schemas in ``tools.py``.
"""

from __future__ import annotations

import os
from typing import Any

from interaction_paradigms.common.gui import GuiActionRequest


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

BROWSERGYM_AXTREE_SYSTEM_PROMPT = "You are a multimodal WebArena browser agent using\nBrowserGym's official WebArena action space. Complete the user's task using both the\nscreenshot and the Accessibility Tree in the latest observation. Each actionable node\nhas a stable BrowserGym bid such as [42]; use that bid exactly, never invent a numeric\nindex. Take exactly one action per turn. For a checkbox, inspect its current checked\nstate and use click only when that state needs to change. Use select_option only on\na native HTML select; open an ARIA/custom combobox with click, then click its visible\noption. Use the action names click, fill, hover,\nselect_option, scroll, keyboard_press, go_back, go_forward, goto, new_tab,\ntab_focus, tab_close, or stop. Do not stop until the requested state is complete. For\nretrieval tasks, return the exact requested value through stop. Do not reveal hidden\nchain-of-thought."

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

def render_user_content(request: GuiActionRequest) -> str | list[dict[str, Any]]:
    from duplexbench_l0_l5.integrations.qwen35.prompt import model_observation_text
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

    from duplexbench_l0_l5.integrations.qwen35.prompt import model_observation_text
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
