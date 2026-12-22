"""Qwen official-style mobile-use executor for AndroidWorld."""

from __future__ import annotations

import json
import base64
from io import BytesIO
import os
import re
from typing import Any

from openai import OpenAI
import numpy as np
from PIL import Image
from android_world.agents import m3a_utils
from android_world.agents.m3a import GUIDANCE, PROMPT_PREFIX

from ...integrations.gui import GuiActionRequest, GuiActionResult


_MOBILE_USE_TOOL = {
    "type": "function",
    "function": {
        "name": "mobile_use",
        "description": (
            "Use a touchscreen to interact with a mobile device, and take screenshots.\n"
            "* This is an interface to a mobile device with touchscreen.\n"
            "* Some applications may take time to start or process actions, so you may "
            "need to wait and take successive screenshots.\n"
            "* The screen's resolution is 1000x1000.\n"
            "* Click controls near their visual center."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": [
                        "click", "long_press", "scroll", "input_text",
                        "answer", "status", "open_app", "navigate_home",
                        "navigate_back", "keyboard_enter", "wait",
                    ],
                },
                "coordinate": {
                    "type": "array",
                    "items": {"type": "integer", "minimum": 0, "maximum": 999},
                    "minItems": 2,
                    "maxItems": 2,
                },
                "coordinate2": {
                    "type": "array",
                    "items": {"type": "integer", "minimum": 0, "maximum": 999},
                    "minItems": 2,
                    "maxItems": 2,
                },
                "index": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Required for click, long_press, or input_text; copy a visible SoM index.",
                },
                "text": {
                    "type": "string",
                    "description": "Required for input_text or answer.",
                },
                "app_name": {
                    "type": "string",
                    "description": "Required for open_app. Use the exact application name from the user request.",
                },
                "direction": {
                    "type": "string",
                    "enum": ["up", "down", "left", "right"],
                },
                "time": {"type": "number"},
                "button": {
                    "type": "string",
                    "enum": ["Back", "Home", "Menu", "Enter"],
                },
                "status": {"type": "string", "enum": ["success", "failure"]},
                "goal_status": {
                    "type": "string",
                    "enum": ["complete", "infeasible"],
                },
            },
            "required": ["action"],
        },
    },
}


# Keep AndroidWorld's official M3A policy stable in the system message.  Only
# episode/task state belongs in the user message.
_M3A_ACTION_SYSTEM_PROMPT = (
    PROMPT_PREFIX
    + "\n"
    + GUIDANCE
)

class AndroidWorldNativeQwenExecutor:
    """Implement the Qwen mobile-agent cookbook wire format."""

    adapter_id = "androidworld_qwen_mobile_use_official"

    def __init__(
        self,
        *,
        base_url: str,
        model: str = "Qwen3.5-9B",
        api_key: str = "local",
        reasoning_effort: str | None = None,
    ) -> None:
        self.model = model
        self.external_api = os.environ.get("DUPLEXBENCH_EXTERNAL_MODEL_API") == "1"
        max_retries = int(os.environ.get("DUPLEXBENCH_API_MAX_RETRIES", "0"))
        self.client = OpenAI(
            base_url=base_url,
            api_key=api_key,
            max_retries=max_retries if self.external_api else 2,
        )
        self.reasoning_effort = reasoning_effort or os.environ.get(
            "DUPLEXBENCH_REASONING_EFFORT"
        )
        self.reset()

    def reset(self) -> None:
        self._history: list[str] = []

    @staticmethod
    def _image_url(jpeg: bytes) -> str:
        return "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")

    @staticmethod
    def _labeled(jpeg: bytes, label: str) -> bytes:
        pixels = np.asarray(Image.open(BytesIO(jpeg)).convert("RGB"))
        pixels = pixels.copy()
        m3a_utils.add_screenshot_label(pixels, label)
        output = BytesIO()
        Image.fromarray(pixels).save(output, format="JPEG", quality=90)
        return output.getvalue()

    def _complete(
        self,
        system_prompt: str,
        user_prompt: str,
        images: list[bytes],
        max_tokens: int,
        timeout: float,
    ) -> str:
        content: list[dict[str, Any]] = [{"type": "text", "text": user_prompt}]
        content.extend(
            {"type": "image_url", "image_url": {"url": self._image_url(image)}}
            for image in images
        )
        completion = self.client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": content},
            ],
            max_tokens=max_tokens,
            temperature=0.0,
            timeout=timeout,
            extra_body={"chat_template_kwargs": {"enable_thinking": False}},
        )
        return completion.choices[0].message.content or ""

    @staticmethod
    def _extract_call(text: str) -> dict[str, Any]:
        match = re.search(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", text, re.S)
        if not match:
            raise ValueError("Qwen mobile-use response has no JSON tool_call")
        payload = json.loads(match.group(1))
        if payload.get("name") != "mobile_use" or not isinstance(payload.get("arguments"), dict):
            raise ValueError("Qwen mobile-use response has an invalid call")
        return payload["arguments"]

    @staticmethod
    def _extract_m3a_action(text: str) -> dict[str, Any]:
        # Prefer the final decodable object: local VLMs occasionally emit a
        # prose Action line and then correct themselves with valid JSON.
        decoder = json.JSONDecoder()
        candidates: list[dict[str, Any]] = []
        for match in re.finditer(r"\{", text):
            try:
                payload, _ = decoder.raw_decode(text[match.start() :])
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict) and (
                "action_type" in payload or "action" in payload
            ):
                candidates.append(payload)
        if not candidates:
            raise ValueError(
                "AndroidWorld M3A response has no JSON action: " + text[:500]
            )
        return candidates[-1]

    @staticmethod
    def _normalize(arguments: dict[str, Any]) -> dict[str, Any]:
        kind = str(arguments.get("action", arguments.get("action_type", ""))).casefold()
        coordinate = arguments.get("coordinate")
        if coordinate is None and arguments.get("x") is not None and arguments.get("y") is not None:
            coordinate = [arguments["x"], arguments["y"]]
        if kind == "click":
            return {"action": "click", "coordinate": coordinate, "index": arguments.get("index")}
        if kind == "long_press":
            return {
                "action": "long_press", "coordinate": coordinate,
                "index": arguments.get("index"),
                "time": arguments.get("time", 1.0),
            }
        if kind == "swipe":
            return {
                "action": "swipe", "coordinate": arguments.get("coordinate"),
                "coordinate2": arguments.get("coordinate2"),
            }
        if kind in {"type", "input_text"}:
            return {
                "action": "input_text",
                "coordinate": coordinate,
                "index": arguments.get("index"),
                "text": str(arguments.get("text", "")),
            }
        if kind == "system_button":
            return {"action": "system_button", "button": arguments.get("button")}
        if kind == "wait":
            return {"action": "wait", "time": arguments.get("time", 1.0)}
        if kind in {"navigate_home", "navigate_back", "keyboard_enter"}:
            return {"action": kind}
        if kind in {"press_home", "home"}:
            return {"action": "navigate_home"}
        if kind in {"press_back", "back"}:
            return {"action": "navigate_back"}
        if kind == "open_app":
            return {"action": "open_app", "app_name": arguments.get("app_name", "")}
        if kind == "scroll":
            return {
                "action": "scroll",
                "direction": arguments.get("direction", ""),
                "index": arguments.get("index"),
            }
        if kind == "status":
            status = str(arguments.get("goal_status", "infeasible")).casefold()
            return {"action": "stop", "status": "success" if status == "complete" else "failure"}
        if kind == "answer":
            return {"action": "stop", "status": "success", "answer": arguments.get("text", "")}
        if kind == "terminate":
            return {"action": "stop", "status": arguments.get("status", "success")}
        raise ValueError(f"unsupported official mobile_use action: {kind!r}")

    def execute(self, request: GuiActionRequest) -> GuiActionResult:
        image_url = request.observation.image_url()
        if image_url is None:
            raise ValueError("Qwen mobile-use requires a screenshot")
        raw_screenshot = request.observation.screenshot
        som_screenshot = request.observation.metadata.get("som_screenshot")
        ui_elements = str(request.observation.metadata.get("ui_elements", ""))
        if not isinstance(raw_screenshot, bytes) or not isinstance(som_screenshot, bytes):
            raise ValueError("Full M3A requires raw and SoM screenshot bytes")

        history = (
            "\n".join(self._history)
            if self._history
            else "You just started; no action has been performed yet."
        )
        action_prompt = (
            f"CURRENT USER GOAL/REQUEST:\n{request.prompt}\n\n"
            f"ACTION HISTORY:\n{history}\n\n"
            "The current raw screenshot and numbered screenshot are attached.\n\n"
            f"CURRENT UI ELEMENTS:\n{ui_elements or 'Not available'}"
        )
        content: list[dict[str, Any]] = [{"type": "text", "text": action_prompt}]
        content.extend(
            {"type": "image_url", "image_url": {"url": self._image_url(image)}}
            for image in (raw_screenshot, som_screenshot)
        )
        streaming = os.environ.get("DUPLEXBENCH_MODEL_STREAMING") == "1"
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": _M3A_ACTION_SYSTEM_PROMPT},
                {"role": "user", "content": content},
            ],
            "tools": [_MOBILE_USE_TOOL],
            "tool_choice": "required",
            "max_tokens": request.max_output_tokens,
            "timeout": float(
                os.environ.get("DUPLEXBENCH_MODEL_REQUEST_TIMEOUT", request.timeout)
            ),
            "stream": streaming,
        }
        if self.reasoning_effort:
            kwargs["reasoning_effort"] = self.reasoning_effort
        if not self.external_api:
            kwargs["temperature"] = 0.0
            kwargs["extra_body"] = {
                "chat_template_kwargs": {"enable_thinking": False}
            }
        completion = self.client.chat.completions.create(**kwargs)
        if streaming:
            content_parts: list[str] = []
            tool_calls: dict[int, dict[str, str]] = {}
            for chunk in completion:
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                content_delta = delta.content
                if isinstance(content_delta, str):
                    content_parts.append(content_delta)
                elif isinstance(content_delta, list):
                    content_parts.extend(
                        str(part.get("text", ""))
                        for part in content_delta
                        if isinstance(part, dict) and part.get("text")
                    )
                for call_delta in delta.tool_calls or []:
                    call = tool_calls.setdefault(
                        int(call_delta.index), {"name": "", "arguments": ""}
                    )
                    function = call_delta.function
                    if function is not None:
                        if function.name:
                            call["name"] += function.name
                        if function.arguments:
                            call["arguments"] += function.arguments
            calls = [tool_calls[index] for index in sorted(tool_calls)]
            visible_text = "".join(content_parts)
        else:
            message = completion.choices[0].message
            calls = [
                {
                    "name": call.function.name,
                    "arguments": call.function.arguments,
                }
                for call in (message.tool_calls or [])
            ]
            visible_text = message.content or ""
        if not calls or calls[0]["name"] != "mobile_use":
            raise ValueError(
                "Qwen returned no mobile_use action: " + visible_text[:500]
            )
        arguments = json.loads(calls[0]["arguments"])
        raw_text = visible_text or json.dumps(arguments, ensure_ascii=False)
        reason = visible_text
        action = self._normalize(arguments)
        if action.get("action") != "stop":
            self._history.append(
                "Executed action: " + json.dumps(arguments, ensure_ascii=False)
            )
        return GuiActionResult(
            action=action,
            raw_text=raw_text,
            provider_payload={
                "m3a_action": arguments,
                "reason": reason,
                "streaming": streaming,
                "reasoning_effort": self.reasoning_effort,
            },
        )
