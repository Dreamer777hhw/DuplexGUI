"""Normalized model interfaces for remote APIs and local model servers.

Benchmark runners should describe *what* they want a model to complete, rather
than encoding provider URLs, authentication and wire-format choices inline.
Both interfaces deliberately expose the same ``complete`` method and return a
normalized result so evaluator code is independent of model deployment.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import urlparse

import requests


InterfaceKind = Literal["remote_api", "local_server"]
WireAPI = Literal["responses", "chat"]


@dataclass(frozen=True)
class CompletionResult:
    """Provider-independent completion payload returned to benchmark runners."""

    text: str
    payload: dict[str, Any]
    wire_api: WireAPI


class ModelInterface(Protocol):
    """Contract implemented by every model deployment adapter."""

    kind: InterfaceKind
    model: str

    def complete(
        self,
        messages: list[dict[str, Any]],
        **kwargs: Any,
    ) -> CompletionResult: ...


@dataclass(frozen=True)
class ModelClient:
    """One model endpoint with a normalized completion operation.

    ``remote_api`` is for a hosted OpenAI-compatible or Responses-compatible
    service. ``local_server`` is for an already-running local model service
    such as vLLM; it defaults to the Chat Completions dialect.
    """

    kind: InterfaceKind
    api_key: str
    base_url: str
    model: str
    reasoning_effort: str = "low"
    max_output_tokens: int = 700
    actor_authorization: str | None = None

    @property
    def default_wire_api(self) -> WireAPI:
        return "chat" if self.kind == "local_server" else "responses"

    def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        wire_api: WireAPI | None = None,
        max_output_tokens: int | None = None,
        temperature: float = 0,
        disable_thinking: bool = True,
        retries: int = 1,
        timeout: float = 180,
    ) -> CompletionResult:
        """Send a text or image-text request and normalize either wire protocol."""

        selected_wire = wire_api or self.default_wire_api
        is_astra = self.model == "gpt-6-astra" or self.model.startswith("gpt-6-astra-")
        effort = self.reasoning_effort
        if is_astra and effort in {"none", "minimal"}:
            effort = "low"
        token_budget = max_output_tokens or self.max_output_tokens
        wire_messages = messages_for_wire(messages, selected_wire)
        if selected_wire == "responses":
            endpoint = f"{self.base_url}/responses"
            body: dict[str, Any] = {
                "model": self.model,
                "input": wire_messages,
                "max_output_tokens": token_budget,
                "reasoning": {"effort": effort},
            }
        else:
            endpoint = f"{self.base_url}/chat/completions"
            body = {
                "model": self.model,
                "messages": wire_messages,
                "max_tokens": token_budget,
                "temperature": temperature,
            }
            if is_astra:
                body.pop("temperature", None)
                body["max_completion_tokens"] = body.pop("max_tokens")
                body["reasoning_effort"] = effort
            elif disable_thinking:
                body["chat_template_kwargs"] = {"enable_thinking": False}

        last_error = None
        for attempt in range(retries):
            try:
                headers = {
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                }
                if self.actor_authorization:
                    headers["x-openai-actor-authorization"] = self.actor_authorization
                response = requests.post(
                    endpoint,
                    headers=headers,
                    json=body,
                    timeout=timeout,
                )
                if response.ok:
                    payload = response.json()
                    return CompletionResult(
                        text=(response_text(payload) if selected_wire == "responses" else chat_text(payload)),
                        payload=payload,
                        wire_api=selected_wire,
                    )
                last_error = f"HTTP {response.status_code}: {response.text[:500]}"
            except Exception as exc:  # pragma: no cover - network-specific branches
                last_error = f"{type(exc).__name__}: {exc}"
            if attempt + 1 < retries:
                time.sleep(2 * (attempt + 1))
        raise RuntimeError(f"Model completion failed after {retries} attempt(s): {last_error}")


def messages_for_wire(
    messages: list[dict[str, Any]], wire_api: WireAPI
) -> list[dict[str, Any]]:
    """Translate normalized multimodal messages to Chat or Responses content blocks."""

    converted: list[dict[str, Any]] = []
    for message in messages:
        content = message.get("content")
        if not isinstance(content, list):
            converted.append(dict(message))
            continue
        blocks: list[dict[str, Any]] = []
        for block in content:
            if not isinstance(block, dict):
                raise TypeError("multimodal message content blocks must be objects")
            block_type = block.get("type")
            if wire_api == "responses":
                if block_type in {"text", "input_text"}:
                    blocks.append({"type": "input_text", "text": str(block.get("text", ""))})
                elif block_type in {"image_url", "input_image"}:
                    image_url = block.get("image_url")
                    if isinstance(image_url, dict):
                        image_url = image_url.get("url")
                    blocks.append({"type": "input_image", "image_url": image_url})
                else:
                    blocks.append(dict(block))
            else:
                if block_type in {"text", "input_text"}:
                    blocks.append({"type": "text", "text": str(block.get("text", ""))})
                elif block_type in {"image_url", "input_image"}:
                    image_url = block.get("image_url")
                    if isinstance(image_url, dict):
                        image_url = image_url.get("url")
                    blocks.append(
                        {"type": "image_url", "image_url": {"url": image_url}}
                    )
                else:
                    blocks.append(dict(block))
        converted.append({**message, "content": blocks})
    return converted


class RemoteAPIModel(ModelClient):
    """Hosted Responses or OpenAI-compatible Chat API deployment."""

    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        reasoning_effort: str = "low",
        max_output_tokens: int = 700,
        actor_authorization: str | None = None,
    ) -> None:
        super().__init__(
            "remote_api",
            api_key,
            base_url,
            model,
            reasoning_effort,
            max_output_tokens,
            actor_authorization,
        )


class LocalModelServer(ModelClient):
    """Already-running local OpenAI-compatible deployment, such as vLLM."""

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str = "local",
        reasoning_effort: str = "low",
        max_output_tokens: int = 700,
    ) -> None:
        super().__init__(
            "local_server",
            api_key,
            base_url,
            model,
            reasoning_effort,
            max_output_tokens,
        )


def response_text(payload: dict[str, Any]) -> str:
    """Extract text from a Responses API payload."""

    direct = payload.get("output_text")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    chunks: list[str] = []
    for item in payload.get("output", []):
        if not isinstance(item, dict):
            continue
        for content in item.get("content", []):
            if not isinstance(content, dict):
                continue
            text = content.get("text") or content.get("output_text")
            if isinstance(text, str):
                chunks.append(text)
    if chunks:
        return "\n".join(chunks).strip()
    raise RuntimeError(f"Responses API returned no output text; keys={sorted(payload)}")


def chat_text(payload: dict[str, Any]) -> str:
    """Extract text from an OpenAI-compatible Chat Completions payload."""

    try:
        content = payload["choices"][0]["message"]["content"]
    except (IndexError, KeyError, TypeError) as exc:
        raise RuntimeError(f"Chat API returned no message content; keys={sorted(payload)}") from exc
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("Chat API returned empty message content")
    return content.strip()


def remote_api_from_env() -> RemoteAPIModel:
    """Create the hosted/API interface, accepting old CUSTOM_* names as aliases."""

    api_key = (
        os.getenv("DUPLEXBENCH_REMOTE_API_KEY")
        or os.getenv("CUSTOM_API_KEY")
        or os.getenv("OPENAI_API_KEY")
    )
    if not api_key:
        raise RuntimeError(
            "DUPLEXBENCH_REMOTE_API_KEY, CUSTOM_API_KEY, or OPENAI_API_KEY is required"
        )
    return RemoteAPIModel(
        api_key=api_key,
        base_url=(
            os.getenv("DUPLEXBENCH_REMOTE_BASE_URL")
            or os.getenv("CUSTOM_BASE_URL")
            or "https://api.openai.com/v1"
        ).rstrip("/"),
        model=(os.getenv("DUPLEXBENCH_REMOTE_MODEL") or os.getenv("CUSTOM_MODEL") or "gpt-6-astra"),
        reasoning_effort=(
            os.getenv("DUPLEXBENCH_REMOTE_REASONING_EFFORT")
            or os.getenv("CUSTOM_REASONING_EFFORT")
            or "low"
        ),
        actor_authorization=(
            os.getenv("DUPLEXBENCH_REMOTE_ACTOR_AUTHORIZATION")
            or os.getenv("CUSTOM_ACTOR_AUTHORIZATION")
        ),
    )


def local_server_from_env() -> LocalModelServer:
    """Create the local OpenAI-compatible server interface.

    A local service does not require a real secret, but vLLM still expects a
    bearer value. ``local`` is therefore the intentional default.
    """

    base_url = os.getenv("DUPLEXBENCH_LOCAL_BASE_URL") or os.getenv("CUSTOM_BASE_URL")
    if not base_url:
        raise RuntimeError(
            "DUPLEXBENCH_LOCAL_BASE_URL is required for --model-interface local_server"
        )
    return LocalModelServer(
        base_url=base_url.rstrip("/"),
        model=os.getenv("DUPLEXBENCH_LOCAL_MODEL") or os.getenv("CUSTOM_MODEL") or "Qwen3.5-9B",
        api_key=os.getenv("DUPLEXBENCH_LOCAL_API_KEY") or os.getenv("CUSTOM_API_KEY") or "local",
        reasoning_effort=os.getenv("DUPLEXBENCH_LOCAL_REASONING_EFFORT", "low"),
    )


def model_client_from_env(interface: str = "auto") -> ModelInterface:
    """Select an explicit interface, or infer local only for loopback URLs."""

    selected = interface.strip().lower()
    if selected == "auto":
        selected = os.getenv("DUPLEXBENCH_MODEL_INTERFACE", "auto").strip().lower()
    if selected == "auto":
        candidate = os.getenv("DUPLEXBENCH_LOCAL_BASE_URL") or os.getenv("CUSTOM_BASE_URL")
        host = urlparse(candidate).hostname if candidate else None
        selected = "local_server" if host in {"127.0.0.1", "localhost", "::1"} else "remote_api"
    if selected == "remote_api":
        return remote_api_from_env()
    if selected == "local_server":
        return local_server_from_env()
    raise ValueError("model interface must be one of: auto, remote_api, local_server")


def load_env_file(path: Path) -> None:
    """Load KEY=VALUE entries while preserving explicitly exported variables."""

    if not path.exists():
        raise FileNotFoundError(f"API env file does not exist: {path}")
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def api_config_from_env(model_interface: str = "auto") -> ModelInterface:
    """Backward-compatible name for the normalized model-interface factory."""

    return model_client_from_env(model_interface)
