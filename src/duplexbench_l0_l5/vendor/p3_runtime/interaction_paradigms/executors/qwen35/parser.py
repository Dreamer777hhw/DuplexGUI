"""Qwen3.5 action-output normalization."""

from __future__ import annotations

import json
from typing import Any


def parse_qwen35_function_call(response: list[dict[str, Any]]) -> tuple[dict[str, Any], str]:
    """Normalize one Qwen-Agent function call into the benchmark action shape."""

    calls = [item["function_call"] for item in response if item.get("function_call")]
    visible_text = "\n".join(
        str(item.get("content", "")).strip()
        for item in response
        if item.get("content")
    ).strip()
    if len(calls) != 1:
        raise ValueError(
            f"Qwen3.5 must return exactly one tool call; received {len(calls)}: "
            f"{visible_text[:300]}"
        )
    call = calls[0]
    name = call.get("name")
    if not isinstance(name, str) or not name:
        raise ValueError(f"Qwen3.5 returned an invalid tool name: {name!r}")
    arguments = call.get("arguments", "{}")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments or "{}")
        except json.JSONDecodeError as exc:
            raise ValueError(f"Qwen3.5 returned invalid tool arguments: {arguments[:300]}") from exc
    if not isinstance(arguments, dict):
        raise ValueError(f"Qwen3.5 tool arguments must be an object: {arguments!r}")
    action = ({"action": "computer_use", "parameters": arguments}
              if name == "computer_use" else {"action": name, **arguments})
    raw_text = visible_text or json.dumps(
        {"name": name, "arguments": arguments}, ensure_ascii=False
    )
    return action, raw_text


def parse_qwen35_action(text: str, operation: str) -> dict[str, Any]:
    """Compatibility parser for historical artifacts, not the live adapter."""

    cleaned = text.strip()
    start = cleaned.find("{")
    if start < 0:
        raise ValueError(f"Qwen3.5 returned no JSON action: {text[:300]}")
    value, _ = json.JSONDecoder().raw_decode(cleaned[start:])
    if operation.upper() == "RETRIEVE" and (
        isinstance(value, list)
        or isinstance(value, dict) and "action" not in value
    ):
        return {"action": "stop", "status": "success", "retrieved_data": value}
    if not isinstance(value, dict) or not isinstance(value.get("action"), str):
        raise ValueError(f"Invalid Qwen3.5 GUI action: {value!r}")
    return value
