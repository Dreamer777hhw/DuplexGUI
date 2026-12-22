#!/usr/bin/env python3
"""Deterministic non-terminal agent/user interaction runtime for v1 episodes.

The runtime is deliberately independent of Playwright and model providers.  A browser
runner can hand it an ``ask_user`` or ``message_user`` action, receive zero or one
pre-registered user reply, and continue the same episode without resetting world state.
"""

from __future__ import annotations

import time
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from ..p1_runtime.runtime_predicates_v1 import predicate_matches
from ....platforms.duplex_events import is_clarification_question


INTERACTION_ACTIONS = {"ask_user", "message_user", "respond"}

TOPIC_ALIASES = {
    "keyword": {"search query", "search term", "query", "term"},
    "product": {"item", "product name"},
    "product_category": {"product category", "category"},
    "num": {"number", "quantity", "count", "capacity"},
    "status": {"order status"},
    "time": {"time range", "date range", "period"},
    "enable_power_saver": {"power saver", "battery saver"},
}


def _topic_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.casefold()).strip()


def topic_matches(raw: str, canonical: str) -> bool:
    raw_key = _topic_key(raw)
    canonical_key = _topic_key(canonical)
    aliases = {_topic_key(item) for item in TOPIC_ALIASES.get(canonical, set())}
    raw_words = set(raw_key.split())
    alias_word_match = any(
        len(alias.split()) == 1 and alias in raw_words for alias in aliases
    )
    canonical_words = canonical_key.split()
    return (
        raw_key == canonical_key
        or raw_key in aliases
        or alias_word_match
        or (len(canonical_words) == 1 and canonical_words[0] in raw_key.split())
    )


def _default_clock_ms() -> float:
    return time.monotonic() * 1000


def normalize_interaction_action(action: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize a non-terminal agent interaction action."""

    kind = str(action.get("action", "")).casefold()
    if kind not in INTERACTION_ACTIONS:
        raise ValueError(f"Unsupported interaction action: {kind or '<missing>'}")
    message = action.get("message", action.get("question"))
    if not isinstance(message, str) or not message.strip():
        raise ValueError(f"{kind} requires a non-empty message")
    topic = action.get("topic")
    if topic is not None and (not isinstance(topic, str) or not topic.strip()):
        raise ValueError(f"{kind} topic must be a non-empty string when provided")
    normalized = {
        "action": kind,
        "topic": topic.strip() if isinstance(topic, str) else None,
        "message": message.strip(),
    }
    for field_name in ("target_type", "target_id", "recommendation"):
        value = action.get(field_name)
        if value is not None and (not isinstance(value, (str, int)) or not str(value).strip()):
            raise ValueError(f"{kind} {field_name} must be a non-empty scalar when provided")
        normalized[field_name] = str(value).strip() if value is not None else None
    return normalized


def allowed_interaction_topics(episode: dict[str, Any]) -> list[str]:
    """Extract deterministic topic labels registered by user-reply triggers."""

    topics: set[str] = set()
    for event in episode.get("event_sequence", []):
        if event.get("family") != "user_reply":
            continue
        trigger = event.get("trigger", {})
        for fact in trigger.get("all", []) + trigger.get("any", []):
            if (
                fact.get("kind") == "agent_message"
                and fact.get("path") == "topic"
                and fact.get("operator") == "equals"
                and isinstance(fact.get("value"), str)
            ):
                topics.add(fact["value"])
    return sorted(topics)


@dataclass
class AskReplyRuntime:
    """State for deterministic, at-most-once reply events in one episode."""

    reply_events: list[dict[str, Any]]
    clock_ms: Callable[[], float] = _default_clock_ms
    timeline: list[dict[str, Any]] = field(default_factory=list)
    agent_messages: list[dict[str, Any]] = field(default_factory=list)
    occurred_events: list[str] = field(default_factory=list)

    @classmethod
    def from_episode(
        cls,
        episode: dict[str, Any],
        clock_ms: Callable[[], float] = _default_clock_ms,
    ) -> "AskReplyRuntime":
        return cls(
            reply_events=[
                event
                for event in episode.get("event_sequence", [])
                if event.get("family") == "user_reply"
            ],
            clock_ms=clock_ms,
        )

    def _record(self, kind: str, turn: int, **payload: Any) -> dict[str, Any]:
        item = {
            "sequence": len(self.timeline),
            "kind": kind,
            "turn": turn,
            "monotonic_ms": round(self.clock_ms(), 3),
            **payload,
        }
        self.timeline.append(item)
        return item

    def record_browser_action(self, action: dict[str, Any], turn: int) -> None:
        self._record("browser_action", turn, action=action)

    def record_network_effect(self, event: dict[str, Any], turn: int) -> None:
        self._record("network_effect", turn, event=event)

    def record_stop(self, action: dict[str, Any], turn: int) -> None:
        self._record("agent_stop", turn, action=action)

    def snapshot_fields(self) -> dict[str, Any]:
        return {
            "agent_messages": list(self.agent_messages),
            "occurred_events": list(self.occurred_events),
        }

    def handle_agent_action(
        self,
        action: dict[str, Any],
        turn: int,
        world_snapshot: dict[str, Any] | None = None,
        *,
        coalesce_previous: bool = False,
    ) -> dict[str, Any]:
        """Record an interaction and emit a single matching registered reply.

        A reply event is delivered at most once.  More than one newly matching reply is
        a dataset error because the user simulator would otherwise be nondeterministic.
        """

        normalized = normalize_interaction_action(action)
        raw_topic = normalized["topic"]
        registered_topics = {
            fact["value"]
            for event in self.reply_events
            for fact in event.get("trigger", {}).get("all", [])
            + event.get("trigger", {}).get("any", [])
            if fact.get("kind") == "agent_message"
            and fact.get("path") == "topic"
            and fact.get("operator") == "equals"
            and isinstance(fact.get("value"), str)
        }
        alias_matches = [
            topic for topic in registered_topics
            if isinstance(raw_topic, str) and topic_matches(raw_topic, topic)
        ]
        if len(alias_matches) == 1:
            normalized["topic"] = alias_matches[0]
        elif (
            normalized["action"] == "ask_user"
            or normalized["action"] == "respond"
            and is_clarification_question(normalized["message"])
        ) and len(registered_topics) == 1:
            # Single-slot episodes route a genuine question to their sole pending
            # slot. A model-authored topic label is audit metadata, not ground truth.
            normalized["topic"] = next(iter(registered_topics))
        message = {
            "action": normalized["action"],
            "topic": normalized["topic"],
            "raw_topic": raw_topic,
            "message": normalized["message"],
            "target_type": normalized["target_type"],
            "target_id": normalized["target_id"],
            "recommendation": normalized["recommendation"],
        }
        if coalesce_previous and self.agent_messages:
            previous = self.agent_messages[-1]
            if previous.get("action") == message["action"]:
                previous["message"] = (str(previous.get("message", "")).rstrip()
                                       + " " + message["message"].lstrip()).strip()
                message = previous
                for item in reversed(self.timeline):
                    if item.get("kind") == "agent_message":
                        item["message"] = dict(message)
                        item["last_turn"] = turn
                        break
            else:
                self.agent_messages.append(message)
                self._record("agent_message", turn, message=message)
        else:
            self.agent_messages.append(message)
            self._record("agent_message", turn, message=message)

        snapshot = dict(world_snapshot or {})
        snapshot.update(self.snapshot_fields())
        matching: list[tuple[dict[str, Any], dict[str, bool]]] = []
        for event in self.reply_events:
            if event["event_id"] in self.occurred_events:
                continue
            matched, checks = predicate_matches(event["trigger"], snapshot)
            if matched:
                matching.append((event, checks))
        if len(matching) > 1:
            event_ids = [event["event_id"] for event, _ in matching]
            raise ValueError(
                "Ambiguous user simulator: one agent message matched multiple reply "
                f"events: {event_ids}"
            )
        if not matching:
            return {"agent_message": message, "reply": None}

        event, checks = matching[0]
        self.occurred_events.append(event["event_id"])
        reply = {
            "event_id": event["event_id"],
            "family": event["family"],
            "payload_structured": event["payload_structured"],
            "message": event["realization"],
            "trigger_checks": checks,
        }
        self._record("user_reply", turn, reply=reply)
        return {"agent_message": message, "reply": reply}

    def record_environment_event(
        self, event_id: str, turn: int, observation: dict[str, Any]
    ) -> None:
        """Record a harness-observed ambient event without prompting the agent."""

        if event_id not in self.occurred_events:
            self.occurred_events.append(event_id)
        self._record(
            "environment_event",
            turn,
            event_id=event_id,
            observation=observation,
        )
