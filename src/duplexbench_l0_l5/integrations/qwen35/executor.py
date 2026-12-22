"""Qwen3.5 GUI executor backed by Qwen-Agent's official tool-call layer."""

from __future__ import annotations

from collections.abc import Iterator
import hashlib
import json
import os
from typing import Any

from ..gui import (
    GuiActionRequest,
    GuiActionResult,
    GuiObservation,
)
from ..webarena.model_interfaces import ModelClient

from .parser import parse_qwen35_function_call
from .prompt import (
    ANDROID_SYSTEM_PROMPT,
    BROWSERGYM_AXTREE_SYSTEM_PROMPT,
    DEFAULT_SYSTEM_PROMPT,
    DESKTOP_SYSTEM_PROMPT,
    MONITORING_AGENT_SYSTEM_PROMPT,
    USER_INTERACTION_SYSTEM_SUFFIX,
    render_observation_content,
    render_user_content,
)
from .tools import tool_schemas_for


def _preserve_qwen_truncation_metadata() -> None:
    """Keep metadata and support consecutive user events during truncation."""
    import inspect
    import qwen_agent.llm.base as base

    original = base._truncate_input_messages_roughly
    if getattr(original, "_duplex_safe_truncation_v2", False):
        return
    source = inspect.getsource(original)
    old = "return Message(role=msg.role, content=content)"
    if source.count(old) != 1:
        raise RuntimeError("Unsupported Qwen-Agent truncation implementation")
    source = source.replace(
        old,
        "updated = copy.deepcopy(msg)\n        updated.content = content\n        return updated",
    )
    # A user observation followed by a user event is a valid conversation.
    # Upstream incorrectly assumes that a one-message turn must be the last.
    singleton = "if len(indexed_messages1) == 1:\n            assert is_last_turn"
    if source.count(singleton) != 1:
        raise RuntimeError("Unsupported Qwen-Agent singleton-turn truncation")
    source = source.replace(singleton, "if len(indexed_messages1) == 1:")
    namespace: dict[str, Any] = {}
    exec(compile(source, inspect.getfile(original), "exec"), original.__globals__, namespace)
    patched = namespace["_truncate_input_messages_roughly"]
    patched._duplex_preserves_metadata = True
    patched._duplex_safe_truncation_v2 = True
    base._truncate_input_messages_roughly = patched


def _openai_compatible_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Adapt Qwen-Agent's tool history to the Chat Completions wire schema."""

    converted: list[dict[str, Any]] = []
    for message in messages:
        role = message.get("role")
        if role == "tool":
            call_id = (
                message.get("tool_call_id")
                or message.get("id")
                or (message.get("extra") or {}).get("function_id")
            )
            if not call_id:
                raise ValueError("Qwen-Agent tool result has no matching tool call ID")
            content = message.get("content", "")
            images: list[dict[str, Any]] = []
            if isinstance(content, list):
                text_parts: list[str] = []
                for part in content:
                    if part.get("type") == "text":
                        text_parts.append(str(part.get("text", "")))
                    elif part.get("type") == "image_url":
                        images.append(part)
                    else:
                        raise ValueError(
                            f"Unsupported tool observation content: {part.get('type')!r}"
                        )
                content = "\n".join(text_parts)
            converted.append({
                "role": "tool",
                "tool_call_id": str(call_id),
                "content": content,
            })
            if images:
                converted.append({"role": "user", "content": images})
        else:
            converted.append({
                key: message[key]
                for key in ("role", "content", "tool_calls", "name")
                if key in message
            })
    return converted


class Qwen35GuiExecutor:
    """Render, call and parse Qwen3.5 without leaking details into runners."""

    adapter_id = "qwen35"

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8124/v1",
        model: str = "Qwen3.5-9B",
        *,
        api_key: str = "local",
        client: ModelClient | None = None,
        system_prompt: str = DEFAULT_SYSTEM_PROMPT,
        qwen_llm: Any | None = None,
    ) -> None:
        self.model = getattr(client, "model", model)
        self.base_url = getattr(client, "base_url", base_url)
        self.api_key = getattr(client, "api_key", api_key)
        self.system_prompt = system_prompt
        self._llm = qwen_llm
        self._conversation: list[dict[str, Any]] = []
        self._pending_function_name: str | None = None
        self._pending_function_extra: dict[str, Any] = {}
        self.last_request_sha256: str | None = None
        self.last_request_transport_sha256: str | None = None
        self.last_request_roles: list[str] = []

    def _model(self) -> Any:
        if self._llm is None:
            try:
                from qwen_agent.llm import get_chat_model
            except ImportError as exc:
                raise RuntimeError(
                    "Qwen35GuiExecutor requires qwen-agent==0.0.34 in the runner environment"
                ) from exc
            external_api = os.environ.get("DUPLEXBENCH_EXTERNAL_MODEL_API") == "1"
            _preserve_qwen_truncation_metadata()
            generate_cfg: dict[str, Any] = {
                # Formal benchmark calls are single-attempt. Transport
                # failures are infrastructure errors, never hidden by
                # retrying the same model turn.
                "max_retries": int(os.environ.get("DUPLEXBENCH_API_MAX_RETRIES", "0")),
                # Qwen3.5's Qwen-Agent example uses the OpenAI-compatible
                # server's native tool-call API.
                "use_raw_api": True,
            }
            if not external_api:
                generate_cfg.update(
                    {
                        "extra_body": {
                            "chat_template_kwargs": {"enable_thinking": False}
                        },
                        "temperature": 0,
                        "seed": 42,
                    }
                )
            reasoning_effort = os.environ.get("DUPLEXBENCH_REASONING_EFFORT")
            if reasoning_effort:
                generate_cfg["reasoning_effort"] = reasoning_effort
            self._llm = get_chat_model(
                {
                    "model": self.model,
                    "model_type": "qwenvl_oai",
                    "model_server": self.base_url,
                    "api_key": self.api_key,
                    "generate_cfg": generate_cfg,
                }
            )
            if external_api:
                self._install_direct_openai_client()
            self._normalize_vllm_stream_nulls(self._llm)
        return self._llm

    def _install_direct_openai_client(self) -> None:
        """Pass the external API timeout and retry policy through Qwen-Agent."""

        from openai import OpenAI

        max_retries = int(os.environ.get("DUPLEXBENCH_API_MAX_RETRIES", "0"))
        client = OpenAI(
            base_url=self.base_url,
            api_key=self.api_key,
            max_retries=max_retries,
        )

        def complete(*args: Any, **kwargs: Any) -> Any:
            request_timeout = kwargs.pop("request_timeout", None)
            # Qwen-Agent's OpenAI provider has Qwen-oriented sampling defaults.
            # Do not forward them to an unrelated GPT endpoint.
            for key in ("temperature", "top_p", "seed", "extra_body"):
                kwargs.pop(key, None)
            if "messages" in kwargs:
                kwargs["messages"] = _openai_compatible_messages(kwargs["messages"])
            kwargs["timeout"] = float(
                os.environ.get(
                    "DUPLEXBENCH_MODEL_REQUEST_TIMEOUT",
                    request_timeout if request_timeout is not None else "60",
                )
            )
            reasoning_effort = os.environ.get("DUPLEXBENCH_REASONING_EFFORT")
            if reasoning_effort:
                kwargs["reasoning_effort"] = reasoning_effort
            return client.chat.completions.create(*args, **kwargs)

        self._llm._chat_complete_create = complete

    @staticmethod
    def _normalize_vllm_stream_nulls(llm: Any) -> None:
        """Bridge vLLM's valid first tool delta to Qwen-Agent 0.0.34.

        vLLM starts a tool call with a name and ``arguments=null`` before
        streaming the argument string. Qwen-Agent constructs its Pydantic
        ``FunctionCall`` on that first delta and requires a string immediately.
        Normalizing only the absent delta fields preserves the final payload.
        """

        original = llm._chat_complete_create

        def complete(*args: Any, **kwargs: Any) -> Any:
            result = original(*args, **kwargs)
            if not kwargs.get("stream"):
                return result

            def normalized_chunks() -> Iterator[Any]:
                for chunk in result:
                    if chunk.choices:
                        for tool_call in chunk.choices[0].delta.tool_calls or []:
                            if tool_call.function.name is None:
                                tool_call.function.name = ""
                            if tool_call.function.arguments is None:
                                tool_call.function.arguments = ""
                    yield chunk

            return normalized_chunks()

        llm._chat_complete_create = complete

    def _system_message(self, request: GuiActionRequest) -> dict[str, Any]:
        content = request.system_prompt or (
                ANDROID_SYSTEM_PROMPT
                if request.action_space in {"android", "android_p3"}
                else DESKTOP_SYSTEM_PROMPT
                if request.action_space in {"desktop", "desktop_p3"}
                else BROWSERGYM_AXTREE_SYSTEM_PROMPT
                if request.action_space
                in {"browsergym", "browsergym_interactive", "p3_browsergym"}
                else MONITORING_AGENT_SYSTEM_PROMPT
                if request.action_space == "monitoring_agent"
                else self.system_prompt
            )
        from ..webarena.visual_config import pure_visual, qwen_visual, VISUAL_SYSTEM_PROMPT, QWEN_VISUAL_SYSTEM_PROMPT
        if request.action_space in {"browsergym", "browsergym_interactive", "p3_browsergym"} and pure_visual():
            if request.system_prompt and "bid" in request.system_prompt.lower():
                raise ValueError("Legacy bid prompt cannot be used in screenshot_coord mode")
            content = request.system_prompt or (QWEN_VISUAL_SYSTEM_PROMPT if qwen_visual() else VISUAL_SYSTEM_PROMPT)
            from ..webarena.visual_config import baseline_visual, BASELINE_VISUAL_SYSTEM_PROMPT
            if baseline_visual():
                from ..webarena.visual_config import baseline_action_set
                content = request.system_prompt or BASELINE_VISUAL_SYSTEM_PROMPT.format(
                    action_names=', '.join(baseline_action_set().action_set))
        # Keep the existing interaction protocol outside L2/L5. L5 uses only
        # its peer completion schema and independent arriving user message.
        if request.action_space == "browsergym_interactive" and str(request.benchmark_level or "").upper() not in {"L2", "L5"}:
            suffix = ("Additional non-terminal action: `respond(message)` sends one message to the user without completing the GUI task."
                      if str(request.benchmark_level or "").upper() == "L3"
                      else USER_INTERACTION_SYSTEM_SUFFIX)
            content = content.rstrip() + "\n\n" + suffix.strip()
        if request.benchmark_prompt:
            content = content.rstrip() + "\n\n" + request.benchmark_prompt.strip()
        return {"role": "system", "content": content}

    def _messages_for_request(
        self, request: GuiActionRequest
    ) -> list[dict[str, Any]]:
        if not request.conversation_mode:
            return [
                self._system_message(request),
                {"role": "user", "content": render_user_content(request)},
                *(
                    {"role": "user", "content": message}
                    for message in request.user_messages
                ),
            ]

        if not self._conversation:
            self._conversation.extend(
                [
                    self._system_message(request),
                    {"role": "user", "content": render_user_content(request)},
                ]
            )
        else:
            if self._pending_function_name is None:
                raise RuntimeError(
                    "Qwen conversation has no pending BrowserGym function call"
                )
            # Qwen-Agent's official multi-step format requires every assistant
            # function_call to be followed by a same-name function result.
            # The BrowserGym observation is the result of that function.
            self._conversation.append(
                {
                    "role": "function",
                    "name": self._pending_function_name,
                    "content": render_observation_content(request),
                    "extra": self._pending_function_extra,
                }
            )
            from duplexbench_l0_l5.integrations.webarena.visual_config import qwen_visual
            if qwen_visual() and request.action_space in {"browsergym", "browsergym_interactive", "p3_browsergym"}:
                # OpenAI tool results are text; screenshots belong to a user
                # multimodal message. Keep the tool identity and full history.
                observation_content = self._conversation[-1]["content"]
                if isinstance(observation_content, list):
                    images = [part for part in observation_content if self._is_image_content_item(part)]
                    texts = [part.get("text", "") for part in observation_content if isinstance(part, dict) and "text" in part]
                    self._conversation[-1]["content"] = "\n".join(texts)
                    if images:
                        self._conversation.append({"role": "user", "content": images})
            self._pending_function_name = None
            self._pending_function_extra = {}
        self._conversation.extend(
            {"role": "user", "content": message}
            for message in request.user_messages
        )
        return self._conversation

    @staticmethod
    def _is_image_content_item(item: Any) -> bool:
        if isinstance(item, dict):
            return (
                "image" in item
                or "image_url" in item
                or item.get("type") in {"image", "image_url"}
            )
        return getattr(item, "type", None) in {"image", "image_url"}

    @classmethod
    def _drop_superseded_screenshots(
        cls, messages: list[dict[str, Any]]
    ) -> None:
        """Keep the newest frame while preserving every historical text/tool turn."""

        image_message_indexes = [
            index
            for index, message in enumerate(messages)
            if isinstance(message.get("content"), list)
            and any(cls._is_image_content_item(item) for item in message["content"])
        ]
        if len(image_message_indexes) < 2:
            return
        for index in image_message_indexes[:-1]:
            message = messages[index]
            message["content"] = [
                item
                for item in message["content"]
                if not cls._is_image_content_item(item)
            ] or (
                "[Earlier screenshot omitted; the corresponding observation text "
                "and tool history are retained.]"
            )

    def execute(self, request: GuiActionRequest) -> GuiActionResult:
        messages = self._messages_for_request(request)
        if request.conversation_mode:
            self._drop_superseded_screenshots(messages)
        request_message_count = len(messages)

        def qwen_message_default(value: Any) -> object:
            model_dump = getattr(value, "model_dump", None)
            if callable(model_dump):
                return model_dump()
            raise TypeError(
                f"Object of type {type(value).__name__} is not JSON serializable"
            )

        def plain(value: Any) -> Any:
            model_dump = getattr(value, "model_dump", None)
            if callable(model_dump):
                value = model_dump()
            if isinstance(value, dict):
                return {
                    key: plain(item)
                    for key, item in value.items()
                    if key != "function_id"
                }
            if isinstance(value, (list, tuple)):
                return [plain(item) for item in value]
            return value

        transport = json.dumps(
            messages,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=qwen_message_default,
        ).encode("utf-8")
        semantic = json.dumps(
            plain(messages),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        self.last_request_transport_sha256 = hashlib.sha256(transport).hexdigest()
        self.last_request_sha256 = hashlib.sha256(semantic).hexdigest()
        self.last_request_roles = [str(message["role"]) for message in messages]
        responses = self._model().chat(
            list(messages),
            functions=tool_schemas_for(request.action_space, request.response_schema, request.benchmark_level),
            stream=True,
            extra_generate_cfg={
                "max_tokens": request.max_output_tokens,
                "request_timeout": float(
                    os.environ.get("DUPLEXBENCH_MODEL_REQUEST_TIMEOUT", request.timeout)
                ),
                **(
                    {"reasoning_effort": os.environ["DUPLEXBENCH_REASONING_EFFORT"]}
                    if os.environ.get("DUPLEXBENCH_REASONING_EFFORT")
                    else {}
                ),
            },
        )
        response: list[dict[str, Any]] = []
        for response in responses:
            pass
        if not response:
            raise ValueError("Qwen3.5 returned an empty response")
        calls = [item for item in response if item.get("function_call")]
        visible_text = "\n".join(
            str(item.get("content", "")).strip()
            for item in response if item.get("content")
        ).strip()
        normalized_response = response
        if (
            not calls
            and visible_text
            and request.action_space == "browsergym_interactive"
            and request.user_messages
        ):
            # Qwen sometimes answers a newly delivered user question as native
            # assistant text even though the interaction action space exposes
            # `respond`. Preserve that native behavior while normalizing the
            # benchmark-facing action and multi-turn function transcript.
            action = {"action": "respond", "message": visible_text}
            raw_text = visible_text
            normalized_response = [{
                "role": "assistant",
                "content": "",
                "function_call": {
                    "name": "respond",
                    "arguments": json.dumps(
                        {"message": visible_text}, ensure_ascii=False
                    ),
                },
            }]
        else:
            action, raw_text = parse_qwen35_function_call(response)
            allowed = {tool['name'] for tool in tool_schemas_for(
                request.action_space, request.response_schema, request.benchmark_level)}
            if action.get('action') not in allowed:
                from ..native_output_error import NativeOutputProtocolError
                raise NativeOutputProtocolError(
                    f"Model called an unavailable tool: {action.get('action')!r}; allowed: {sorted(allowed)}")
        if request.conversation_mode:
            self._conversation.extend(normalized_response)
            self._pending_function_name = str(action["action"])
            matching = next(
                (
                    message
                    for message in reversed(normalized_response)
                    if message.get("function_call")
                    and message["function_call"].get("name") == action["action"]
                ),
                None,
            )
            self._pending_function_extra = dict(
                matching.get("extra", {}) if matching is not None else {}
            )
        from ..webarena.visual_config import qwen_visual
        if qwen_visual() and request.action_space in {"browsergym", "browsergym_interactive", "p3_browsergym"} and action.get("action") == "computer_use":
            from .computer_use import terminal_action
            terminal = terminal_action(action["parameters"])
            if terminal is not None:
                if request.action_space == "p3_browsergym":
                    raise ValueError("Use complete_task for the concurrent-task completion protocol")
                action = terminal
        return GuiActionResult(
            action=action,
            raw_text=raw_text,
            provider_payload={
                "messages": response,
                "normalized_plaintext_response": normalized_response is not response,
                "conversation_message_count": request_message_count,
                "request_hash_contract": "qwen_messages_without_transport_ids_v1",
            },
        )

    def next_action(
        self,
        *,
        task: str,
        operation: str,
        observation: str | GuiObservation,
        history: list[str],
        wire_api: str = "chat",
    ) -> tuple[dict[str, Any], str]:
        """Compatibility wrapper for pre-registry callers."""

        normalized_observation = (
            observation
            if isinstance(observation, GuiObservation)
            else GuiObservation(text=observation)
        )
        prompt = f"""TASK TYPE: {operation}

CURRENT TASK:
{task}

RECENT ACTIONS:
{chr(10).join(history[-8:]) if history else '(none)'}"""
        result = self.execute(
            GuiActionRequest(
                prompt=prompt,
                operation=operation,
                observation=normalized_observation,
                wire_api=wire_api,
            )
        )
        return result.action, result.raw_text
