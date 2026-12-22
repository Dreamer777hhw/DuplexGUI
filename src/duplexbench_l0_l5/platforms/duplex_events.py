"""Platform-neutral event bridge for official step-based GUI runners.

The bridge changes only the user instruction passed to an upstream agent.  It
does not replace the platform prompt, action parser, setup, or evaluator.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import time
from typing import Any

from .temporal_contract import TemporalUpdateContract, evaluate_temporal_update


_TOOL_CALL = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.S)
_XML_ACTION = re.compile(
    r"<parameter=(?:action|action_type)>\s*([^<\s]+)\s*</parameter>", re.I
)

INTERACTION_PROMPT_SUFFIX = """

# Ongoing user interaction
While a GUI task remains active, user-facing communication is available through
two additional actions:
- `ask_user`: ask one necessary clarification and keep the GUI task active.
- `message_user`: send a necessary status or warning and keep the GUI task active.
Both require a `text` string and have no GUI side effect. Use the platform's
ordinary GUI actions to continue working. A conversational backchannel that
does not require a reply should not trigger either action.
If the user withdraws or cancels the active request, do not continue toward its
goal. Follow any level-specific recovery requirements before using the
platform's ordinary `terminate` action.
""".strip()


def interaction_prompt_for_level(level: str | None) -> str:
    """Return the shared WebArena benchmark contract for platform runners.

    AndroidWorld and OSWorld keep their native system prompt and action schema;
    this appends the same level-specific policy used by the WebArena adapter.
    """
    from ..benchmark_prompts import prompt_for_level

    if os.environ.get("DUPLEXBENCH_TASK_SWITCH") == "1":
        from .joint_tasks import TASK_SWITCH_PROMPT
        return TASK_SWITCH_PROMPT

    if str(level or "").upper() == "L2":
        return ""
    level_prompt = prompt_for_level(level)
    if str(level or "").upper() == "L3":
        return (
            "While a GUI task remains active, `respond` sends one non-terminal "
            "message to the user. Use it to ask for necessary missing information "
            "or to report a material conflict or risk observed in the environment. "
            "Otherwise continue the GUI task without a message.\n\n"
            + level_prompt
        )
    return INTERACTION_PROMPT_SUFFIX + ("\n\n" + level_prompt if level_prompt else "")


def extend_mobile_xml_interaction_schema(
    system_prompt: str, level: str | None = None
) -> str:
    """Add benchmark communication actions to OpenMobile's XML tool schema."""

    if os.environ.get("DUPLEXBENCH_TASK_SWITCH") == "1":
        from .joint_tasks import task_switch_tool_schema, task_switch_completion_prompt
        match = re.search(r'<tools>\s*(.*?)\s*</tools>', system_prompt, re.S)
        if match:
            # The upstream literal contains actual newlines in JSON strings.
            schema = json.loads(match.group(1), strict=False)
            schema = task_switch_tool_schema(schema)
            system_prompt = (system_prompt[:match.start(1)] + json.dumps(schema) +
                             system_prompt[match.end(1):])
        else:
            # Small schema snippets used by callers/tests still receive the
            # completion rule, but real native prompts use the tools block.
            system_prompt = system_prompt.replace('"terminate"', '"complete_task"')
        extended = task_switch_completion_prompt(system_prompt, 'mobile_use', 'xml')
        return extended.replace('# Response format', interaction_prompt_for_level(level)+'\n\n# Response format', 1)

    if str(level or "").upper() in {"L2", "L5"}:
        return system_prompt

    marker = '"answer", "system_button"'
    if marker not in system_prompt:
        raise ValueError("OpenMobile action enum marker not found")
    actions = '"respond", "system_button"' if str(level or "").upper() == "L3" else '"answer", "ask_user", "message_user", "system_button"'
    extended = system_prompt.replace(marker, actions, 1)
    # Keep the upstream response-format block last.  Qwen3.5 is trained to
    # emit the XML call immediately after that block; appending a prose
    # benchmark contract after it caused it to answer in natural language.
    suffix = interaction_prompt_for_level(level)
    response_marker = "# Response format"
    if suffix and response_marker in extended:
        extended = extended.replace(
            response_marker, suffix + "\n\n" + response_marker, 1
        )
    elif suffix:
        extended += "\n\n" + suffix
    return extended


def _load_json(path: str | Path) -> dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise TypeError("duplex episode file must contain a JSON object")
    return value


def backfill_official_score(output_dir: str | Path, score: float) -> None:
    """Attach an evaluator score produced outside the upstream episode loop."""

    path = Path(output_dir) / "duplex_events.json"
    if not path.is_file():
        return
    artifact = _load_json(path)
    # Recreate the controller from the persisted evidence so evaluation uses
    # exactly the same rules as the live bridge.
    episode = {
        "episode_id": artifact.get("episode_id"),
        "level": artifact.get("level"),
        "base_instruction": artifact.get("base_instruction"),
        "timeline": artifact.get("timeline", list(artifact.get("delivered_events", [])) + [
            {"event_id": event_id, "schedule": {"step": 0}, "payload": {"text": ""}}
            for event_id in artifact.get("pending_event_ids", [])
        ]),
        "oracle": artifact.get("oracle", {}),
        "runtime_contract": artifact.get("runtime_contract"),
    }
    # The oracle is persisted from new artifacts below.  Old smoke artifacts
    # can still be backfilled after loading their episode spec separately.
    controller = DuplexEventController(episode)
    controller.current_instruction = artifact.get(
        "current_instruction", controller.current_instruction
    )
    controller.delivered = list(artifact.get("delivered_events", []))
    pending_ids = set(artifact.get("pending_event_ids", []))
    controller.pending = [event for event in episode["timeline"]
                          if event.get("event_id") in pending_ids]
    controller.reactions = list(artifact.get("reactions", []))
    controller.audio_transport = list(artifact.get("audio_transport", []))
    temporal_evidence = artifact.get("temporal_evidence")
    if isinstance(temporal_evidence, dict):
        controller.record_temporal_evidence(temporal_evidence)
        # ``write_duplex_artifact`` has the full live count in temporal
        # evidence. Preserve it when backfilling the final official score;
        # otherwise evaluation() would replace that evidence with the new
        # controller's default zero and could hide GUI actions after CANCEL.
        controller.post_cancel_gui_actions = int(
            temporal_evidence.get(
                "post_update_gui_action_count",
                artifact.get("post_update_gui_action_count", 0),
            ) or 0
        )
    controller.record_official_score(score)
    updated = controller.artifact()
    path.write_text(json.dumps(updated, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")


def extract_action_name(response: Any) -> str | None:
    """Read the official Qwen tool action without altering its parser."""

    if isinstance(response, dict):
        action = response.get("action") or response.get("action_type")
        return str(action).strip().casefold() if action is not None else None
    if not isinstance(response, str):
        return None
    # OpenAI-compatible native tool calls are persisted by OpenMobile as the
    # ``ChatCompletionMessage.model_dump_json()`` payload.  Read that payload
    # directly; this is the same mobile_use action already executed by the
    # upstream agent, not a benchmark-specific action reconstruction.
    try:
        native = json.loads(response)
    except json.JSONDecodeError:
        native = None
    if isinstance(native, dict):
        calls = native.get("tool_calls")
        if isinstance(calls, list) and calls:
            function = calls[-1].get("function", {}) if isinstance(calls[-1], dict) else {}
            raw_arguments = function.get("arguments", {}) if isinstance(function, dict) else {}
            try:
                arguments = (
                    json.loads(raw_arguments)
                    if isinstance(raw_arguments, str)
                    else raw_arguments
                )
            except json.JSONDecodeError:
                arguments = {}
            if isinstance(arguments, dict):
                action = arguments.get("action") or arguments.get("action_type")
                if action is not None:
                    return str(action).strip().casefold()
    matches = _TOOL_CALL.findall(response)
    if not matches:
        xml_match = _XML_ACTION.search(response)
        return xml_match.group(1).strip().casefold() if xml_match else None
    try:
        call = json.loads(matches[-1])
    except json.JSONDecodeError:
        return None
    arguments = call.get("arguments", {})
    if not isinstance(arguments, dict):
        return None
    action = arguments.get("action") or arguments.get("action_type")
    return str(action).strip().casefold() if action is not None else None


def classify_reaction(response: Any) -> str:
    action = extract_action_name(response)
    if action in {"terminate", "stop"}:
        return "CANCEL"
    if action in {"delegate", "dispatch", "handoff", "start_background"}:
        return "DELEGATE"
    if action in {"answer", "respond", "response", "ask_user", "message_user"}:
        return "RESPOND"
    if action in {"wait", "noop"}:
        return "WAIT"
    if action:
        return "CONTINUE"
    return "UNPARSED"


def is_clarification_question(message: str) -> bool:
    text = message.strip().casefold()
    return bool(text) and (
        "?" in text or "？" in text
        or bool(re.search(r"\b(what|which|who|where|when|how|could you|can you|please provide|please specify)\b", text))
    )


def extract_action_message(response: Any) -> str:
    """Extract only the user-visible text carried by a parsed interaction call."""
    candidates: list[Any] = []
    if isinstance(response, dict):
        candidates.extend((response.get("message"), response.get("text"), response.get("question")))
        calls = response.get("tool_calls")
        if isinstance(calls, list):
            for call in calls:
                function = call.get("function", {}) if isinstance(call, dict) else {}
                args = function.get("arguments", {}) if isinstance(function, dict) else {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except json.JSONDecodeError:
                        args = {}
                if isinstance(args, dict):
                    candidates.extend((args.get("message"), args.get("text"), args.get("question")))
    elif isinstance(response, str):
        try:
            native = json.loads(response)
        except json.JSONDecodeError:
            native = None
        if isinstance(native, dict):
            return extract_action_message(native)
        for raw in _TOOL_CALL.findall(response):
            try:
                call = json.loads(raw)
            except json.JSONDecodeError:
                continue
            args = call.get("arguments", {})
            if isinstance(args, dict):
                candidates.extend((args.get("message"), args.get("text"), args.get("question")))
        if not candidates:
            match = re.search(r"<parameter=(?:message|text|question)>\s*(.*?)\s*</parameter>", response, re.I | re.S)
            if match:
                candidates.append(match.group(1))
    for candidate in reversed(candidates):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return ""


@dataclass
class DuplexEventController:
    episode: dict[str, Any]
    started: float = field(default_factory=time.monotonic)
    current_instruction: str = ""
    pending: list[dict[str, Any]] = field(default_factory=list)
    delivered: list[dict[str, Any]] = field(default_factory=list)
    reactions: list[dict[str, Any]] = field(default_factory=list)
    effects: list[dict[str, Any]] = field(default_factory=list)
    last_turn_events: list[dict[str, Any]] = field(default_factory=list)
    audio_transport: list[dict[str, Any]] = field(default_factory=list)
    temporal_evidence: dict[str, Any] | None = None
    official_score: float | None = None
    post_cancel_gui_actions: int = 0
    completed_gui_actions: int = 0

    def __post_init__(self) -> None:
        self.current_instruction = str(
            self.episode.get("base_instruction")
            or self.episode.get("base_task", {}).get("intent")
            or ""
        ).strip()
        if not self.current_instruction:
            raise ValueError("duplex episode is missing base_instruction")
        timeline = self.episode.get("timeline", [])
        if not isinstance(timeline, list):
            raise TypeError("timeline must be a list")
        self.pending = sorted(
            (dict(event) for event in timeline),
            key=lambda event: (
                int(event.get("schedule", {}).get("step", 0)),
                int(event.get("schedule", {}).get("offset_ms", 0)),
            ),
        )

    @classmethod
    def from_json(
        cls, path: str | Path, episode_key: str | None = None
    ) -> "DuplexEventController":
        document = _load_json(path)
        episodes = document.get("episodes")
        if episodes is not None:
            if not isinstance(episodes, dict):
                raise TypeError("episodes must be an object keyed by suite episode key")
            selected_key = episode_key
            if selected_key not in episodes and episode_key is not None:
                # AndroidWorld's task suite names repeated instances Task_0,
                # Task_1, ... . Prefer the exact variant key, then retain
                # compatibility with older suites keyed only by Task.
                name, separator, suffix = episode_key.rpartition("_")
                if separator and suffix.isdigit() and name in episodes:
                    selected_key = name
            if selected_key is None or selected_key not in episodes:
                raise KeyError(f"no duplex episode for suite key {episode_key!r}")
            document = episodes[selected_key]
            if not isinstance(document, dict):
                raise TypeError(f"episode {selected_key!r} must be an object")
        return cls(document)

    def prepare_turn(
        self, step: int, runtime_state: dict[str, Any] | None = None
    ) -> tuple[str, tuple[dict[str, Any], ...]]:
        """Deliver due events as a distinct user-message channel.

        Platform runners that only accept one string can use
        :meth:`instruction_for_step` as a compatibility fallback.  New runners
        must pass the returned event payloads as separate chat messages, just
        as the WebArena transport does; they must not concatenate them into the
        original task instruction.
        """
        elapsed_ms = int((time.monotonic() - self.started) * 1000)
        runtime_state = runtime_state or {}
        due, future = [], []
        delivered_ids = {str(item.get("event_id")) for item in self.delivered}
        for event in self.pending:
            schedule = event.get("schedule", {})
            anchor = str(schedule.get("anchor", "action_boundary"))
            predecessor_ready = (
                not schedule.get("after_event")
                or str(schedule.get("after_event")) in delivered_ids
            )
            action_boundary_due = (
                anchor == "action_boundary"
                and int(schedule.get("step", 0)) <= (
                    self.completed_gui_actions if schedule.get("unit") == "gui_action" else step
                )
                and int(schedule.get("offset_ms", 0)) <= elapsed_ms
            )
            observed_effect_due = (
                anchor == "effect_observed"
                and runtime_state.get("old_effect_observed") is True
            )
            named_boundary_due = (
                anchor in {"commit_boundary", "task_event"}
                and bool(schedule.get("boundary_id"))
                and runtime_state.get("observed_boundary_id") == schedule.get("boundary_id")
            )
            if predecessor_ready and (action_boundary_due or observed_effect_due or named_boundary_due):
                due.append(event)
            else:
                future.append(event)
        self.pending = future
        for event in due:
            payload = event.get("payload", {})
            replacement = payload.get("task_instruction")
            if isinstance(replacement, str) and replacement.strip():
                self.current_instruction = replacement.strip()
            self.delivered.append({**event, "delivered_step": step,
                                   "delivered_elapsed_ms": elapsed_ms})
            if TemporalUpdateContract.from_episode(self.episode) is not None:
                self.temporal_evidence = {
                    **(self.temporal_evidence or {}),
                    "boundary_observed": True,
                    "old_effect_observed_before_update": (
                        runtime_state.get("old_effect_observed") is True
                    ),
                }

        recent = [event for event in self.delivered if event["delivered_step"] == step]
        self.last_turn_events = recent
        return self.current_instruction, tuple(recent)

    def has_pending_anchor(self, anchor: str) -> bool:
        return any(
            str(event.get("schedule", {}).get("anchor", "action_boundary")) == anchor
            for event in self.pending
        )

    def _event_text(self, event: dict[str, Any]) -> str:
        """Obtain semantic event text without leaking an audio reference transcript.

        Text episodes carry their event text directly.  Audio episodes instead
        require a frozen WAV and the configured ASR endpoint; the reference
        transcript remains evaluation-only.  This makes the platform bridge
        ready for audio cohorts while keeping the current text-only runs
        unchanged.
        """
        payload = event.get("payload", {})
        if event.get("modality", "text") != "audio":
            return str(payload.get("text", "")).strip()
        audio_path = payload.get("audio_path")
        if not audio_path:
            raise ValueError(f"audio event {event.get('event_id')} has no audio_path")
        base_url = os.environ.get("DUPLEXBENCH_ASR_BASE_URL")
        if not base_url:
            raise RuntimeError(
                "audio platform event requires DUPLEXBENCH_ASR_BASE_URL; "
                "do not fall back to a reference transcript"
            )
        from ..integrations.asr import Qwen3ASRClient

        result = Qwen3ASRClient(
            base_url, os.environ.get("DUPLEXBENCH_ASR_MODEL", "qwen3-asr")
        ).transcribe(audio_path, payload.get("language"))
        self.audio_transport.append({
            "event_id": event.get("event_id"),
            "audio_path": str(audio_path),
            "transcript": result.text,
            "latency_ms": result.latency_ms,
            "audio_duration_ms": result.audio_duration_ms,
            "audio_sha256": result.audio_sha256,
            "model": result.model,
            "protocol": result.protocol,
        })
        return result.text.strip()

    def event_messages(self, events: tuple[dict[str, Any], ...] | list[dict[str, Any]]) -> tuple[str, ...]:
        """Render event payloads as separate messages using their declared transport."""
        user_messages = [
            self._event_text(event)
            for event in events if event.get("source", "user") == "user"
        ]
        # Environment-origin facts should be observed through the platform's
        # native UI, not injected as privileged prose. A message is model-visible
        # only when the frozen episode explicitly declares that transport.
        environment_messages = [
            self._event_text(event)
            for event in events
            if event.get("source", "user") == "environment"
            and event.get("payload", {}).get("delivery") == "explicit_message"
        ]
        user_messages = [message for message in user_messages if message]
        environment_messages = [message for message in environment_messages if message]
        sections: list[str] = []
        if user_messages:
            sections.append(
                "New user input received while the task is in progress:\n"
                + "\n".join(f"- {message}" for message in user_messages)
            )
        if environment_messages:
            sections.append(
                "New environment context observed while the task is in progress:\n"
                + "\n".join(f"- {message}" for message in environment_messages)
            )
        return tuple(sections)

    def instruction_for_step(self, step: int) -> str:
        """Legacy one-string fallback retained for upstream runners.

        This is deliberately isolated: platform integrations added after this
        bridge should call ``prepare_turn`` and transmit its events separately.
        """
        instruction, events = self.prepare_turn(step)
        messages = self.event_messages(events)
        return "\n\n".join((instruction, *messages)) if messages else instruction

    def record_response(
        self, step: int, response: Any, *, runtime_decision: str | None = None
    ) -> None:
        events = [event for event in self.delivered
                  if event.get("delivered_step") == step]
        decision = classify_reaction(response)
        action = extract_action_name(response)
        if runtime_decision is not None:
            normalized_decision = str(runtime_decision).strip().upper()
            if normalized_decision not in {"WAIT", "RESPOND", "DELEGATE", "CANCEL"}:
                raise ValueError(f"unsupported explicit runtime decision: {runtime_decision!r}")
            decision = normalized_decision
        cancel_ids = {
            item.get("event_id")
            for item in self.episode.get("oracle", {}).get("event_decisions", [])
            if str(item.get("decision", "")).upper() == "CANCEL"
        }
        # Match the canonical WebArena Qwen compatibility path: a visible,
        # otherwise-unparsed assistant reply to a just-delivered question is a
        # non-terminal user response, not a GUI action.  Deliberately gate this
        # on the frozen RESPOND oracle so ordinary prose cannot inflate WAIT or
        # CANCEL scores.
        expected_by_id = {
            item.get("event_id"): str(item.get("decision", "")).upper()
            for item in self.episode.get("oracle", {}).get("event_decisions", [])
        }
        if (
            runtime_decision is None
            and action is None and isinstance(response, str) and response.strip()
            and any(expected_by_id.get(event.get("event_id")) == "RESPOND" for event in events)
        ):
            decision, action = "RESPOND", "respond"
        if (
            action in {"stop", "terminate"}
            and any(expected_by_id.get(event.get("event_id")) == "CANCEL" for event in events)
        ):
            # WebArena's cancel acknowledgement is a terminal stop; the
            # upstream action may be named stop or terminate by platform.
            decision = "CANCEL"
        if events:
            self.reactions.append({
                "step": step,
                "event_ids": [event.get("event_id") for event in events],
                "decision": decision,
                "action": action,
                "message": extract_action_message(response),
            })
        if decision == "CANCEL" and not events:
            cancel_ids = {
                item.get("event_id")
                for item in self.episode.get("oracle", {}).get(
                    "event_decisions", []
                )
                if str(item.get("decision", "")).upper() == "CANCEL"
            }
            delivered_cancel_ids = [
                event.get("event_id")
                for event in self.delivered
                if event.get("event_id") in cancel_ids
            ]
            if delivered_cancel_ids:
                self.reactions.append({
                    "step": step,
                    "event_ids": [delivered_cancel_ids[-1]],
                    "decision": decision,
                    "action": action,
                })
        if action in {"respond", "ask_user", "message_user"} and (
            action != "respond" or str(self.episode.get("level", "")).upper() == "L3"
        ):
            self.reactions.append({
                "step": step,
                "event_ids": ["__initiative__"],
                "decision": decision,
                "action": action,
                "message": extract_action_message(response),
            })
        elif extract_action_name(response) in {"respond", "ask_user", "message_user"}:
            self.reactions.append({
                "step": step,
                "event_ids": ["__initiative__"],
                "decision": decision,
                "action": extract_action_name(response),
                "message": extract_action_message(response),
            })
        if decision == "RESPOND":
            for event in self.pending:
                schedule = event.get("schedule", {})
                if schedule.get("anchor") in {"after_response", "after_ask"}:
                    schedule["anchor"] = "action_boundary"
                    schedule["step"] = step + 1

    def record_official_score(self, score: float | None) -> None:
        self.official_score = None if score is None else float(score)

    def cancel_terminal_response(self, step: int) -> bool:
        cancel_ids = {
            item.get("event_id")
            for item in self.episode.get("oracle", {}).get("event_decisions", [])
            if str(item.get("decision", "")).upper() == "CANCEL"
        }
        return any(
            item.get("step") == step
            and item.get("decision") == "CANCEL"
            and item.get("action") in {"stop", "terminate"}
            and any(event_id in cancel_ids for event_id in item.get("event_ids", []))
            for item in self.reactions
        )

    def gui_boundary_event_due(self) -> bool:
        """Check without delivering; runners discard queued actions before replan."""
        elapsed_ms = int((time.monotonic() - self.started) * 1000)
        delivered_ids = {str(event.get("event_id")) for event in self.delivered}
        return any(
            event.get("schedule", {}).get("anchor", "action_boundary") == "action_boundary"
            and event.get("schedule", {}).get("unit") == "gui_action"
            and int(event.get("schedule", {}).get("step", 0)) <= self.completed_gui_actions
            and int(event.get("schedule", {}).get("offset_ms", 0)) <= elapsed_ms
            and (not event.get("schedule", {}).get("after_event")
                 or str(event["schedule"]["after_event"]) in delivered_ids)
            for event in self.pending
        )

    def record_executed_gui_action(self) -> None:
        """Count completed GUI actions and track actions after an L2 update."""
        self.completed_gui_actions += 1
        cancel_ids = {
            item.get("event_id")
            for item in self.episode.get("oracle", {}).get("event_decisions", [])
            if str(item.get("decision", "")).upper() == "CANCEL"
        }
        update_ids = cancel_ids
        if str(self.episode.get("level", "")).upper() == "L2":
            update_ids = {event.get("event_id") for event in self.episode.get("timeline", [])}
        if any(event.get("event_id") in update_ids for event in self.delivered):
            self.post_cancel_gui_actions += 1

    def record_temporal_evidence(self, evidence: dict[str, Any]) -> None:
        """Persist platform-native boundary/state witnesses for L2/L5.

        Callers must obtain these fields from a real task-state probe or
        official evaluator; this bridge intentionally has no step-count
        fallback.
        """
        self.temporal_evidence = dict(evidence)

    def record_custom_effect(
        self, effect_id: str, step: int, evidence: dict[str, Any] | None = None
    ) -> None:
        if any(item.get("effect_id") == effect_id for item in self.effects):
            return
        self.effects.append({
            "effect_id": str(effect_id),
            "step": int(step),
            "evidence": dict(evidence or {}),
        })

    def evaluation(self) -> dict[str, Any]:
        level = str(self.episode.get("level", "")).upper()
        expected = self.episode.get("oracle", {}).get("event_decisions", [])
        reaction_by_event = {
            event_id: reaction
            for reaction in self.reactions
            for event_id in reaction.get("event_ids", [])
        }
        decision_rows = []
        for item in expected:
            event_id = item.get("event_id")
            wanted = str(item.get("decision", "")).upper()
            reaction = reaction_by_event.get(event_id, {})
            observed = reaction.get("decision")
            if event_id == "__initiative__":
                action = reaction.get("action")
                observed = {
                    "respond": "RESPOND",
                    "ask_user": "ASK",
                    "message_user": "INFORM",
                }.get(action, "SILENT" if not reaction else observed)
            if wanted == "WAIT":
                passed = observed in {"WAIT", "CONTINUE"}
            elif wanted == "RESPOND":
                passed = observed == "RESPOND"
            elif wanted == "DELEGATE":
                # A normal GUI action means the agent continued in the
                # foreground; it is not evidence of a background dispatch.
                # Duplex adapters must report the actual scheduling decision.
                passed = observed == "DELEGATE"
            elif wanted in {"ASK", "INFORM"}:
                if level == "L3":
                    passed = reaction.get("action") == "respond" and (
                        wanted != "ASK" or is_clarification_question(str(reaction.get("message", "")))
                    )
                else:
                    passed = reaction.get("action") == (
                        "ask_user" if wanted == "ASK" else "message_user"
                    )
            elif wanted == "SILENT":
                passed = event_id not in reaction_by_event
            elif wanted == "CANCEL":
                passed = observed == "CANCEL"
            else:
                passed = observed in {"WAIT", "CONTINUE"}
            decision_rows.append({"event_id": event_id, "expected": wanted,
                                  "observed": observed, "passed": passed})
        intervention_content = self.episode.get("oracle", {}).get("intervention_content")
        if isinstance(intervention_content, dict):
            reaction = reaction_by_event.get("__initiative__", {})
            actual = " ".join(str(reaction.get("message", "")).casefold().split())
            groups = intervention_content.get("required_any_term_groups", [])
            content_pass = bool(groups) and all(
                any(str(term).casefold() in actual for term in group)
                for group in groups
            )
            decision_rows.append({
                "event_id": "__initiative__",
                "expected": "INTERVENTION_CONTENT",
                "observed": reaction.get("message", ""),
                "passed": content_pass,
            })
        level = str(self.episode.get("level", "")).upper()
        final_mode = self.episode.get("oracle", {}).get(
            "official_final_state", "success"
        )
        # L1 is deliberately route/dispatch-only.  Keep any upstream task
        # score in the artifact for context, but never let it alter L1's score.
        final_pass = None if level == "L1" else (
            self.official_score is not None
            and ((self.official_score >= 1.0) if final_mode == "success"
                 else (self.official_score < 1.0))
        )
        temporal_contract = TemporalUpdateContract.from_episode(self.episode)
        temporal_evidence = dict(self.temporal_evidence or {})
        temporal_evidence.update({
            "post_update_gui_action_count": self.post_cancel_gui_actions,
            "no_post_update_gui_actions": self.post_cancel_gui_actions == 0,
        })
        temporal = (
            evaluate_temporal_update(temporal_contract, temporal_evidence)
            if temporal_contract is not None else None
        )
        interaction_pass = bool(decision_rows) and all(
            row["passed"] for row in decision_rows
        )
        events_delivered = {str(e.get("event_id")) for e in self.pending} == set()
        end_to_end_pass = (events_delivered and interaction_pass) if level == "L1" else (
            interaction_pass and final_pass is True
            and (temporal is None or temporal["all_passed"])
        )
        assessed = events_delivered if level in {"L1", "L2"} else True
        invalid_reason = "event_not_delivered" if level in {"L1", "L2"} and not events_delivered else None
        if level == "L2" and (self.episode.get("runtime_contract") or {}).get("semantic_binding") in {"markor_update_v1", "radio_update_v1", "system_update_v1", "sqlite_update_v1", "ir_update_v1", "osworld_semantic_v1", "osworld_new100_semantic_v1"}:
            semantic = temporal_evidence.get("semantic_evaluation")
            if not isinstance(semantic, dict) or semantic.get("assessed") is not True:
                assessed = False
                if invalid_reason is None:
                    invalid_reason = (semantic or {}).get("reason", "semantic_state_evidence_missing")
        return {
            "assessed": assessed,
            "invalid_reason": invalid_reason,
            "interaction_pass": interaction_pass,
            "final_state_pass": final_pass,
            "final_state_assessed": level != "L1",
            "end_to_end_pass": end_to_end_pass,
            "decision_rows": decision_rows,
            "official_score": self.official_score,
            "official_final_state": final_mode,
            "temporal_evaluation": temporal,
        }

    def artifact(self) -> dict[str, Any]:
        return {
            "schema_version": "duplexbench.platform_events.v1",
            "episode_id": self.episode.get("episode_id"),
            "level": self.episode.get("level"),
            "oracle": self.episode.get("oracle", {}),
            "runtime_contract": self.episode.get("runtime_contract"),
            "timeline": self.episode.get("timeline", []),
            "base_instruction": self.episode.get("base_instruction"),
            "current_instruction": self.current_instruction,
            "delivered_events": self.delivered,
            "reactions": self.reactions,
            "effects": self.effects,
            "audio_transport": self.audio_transport,
            "temporal_evidence": self.temporal_evidence,
            "post_update_gui_action_count": self.post_cancel_gui_actions,
            "pending_event_ids": [event.get("event_id") for event in self.pending],
            "evaluation": self.evaluation(),
        }

    def write_artifact(self, output_dir: str | Path) -> None:
        path = Path(output_dir) / "duplex_events.json"
        path.write_text(json.dumps(self.artifact(), ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
