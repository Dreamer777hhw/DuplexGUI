from __future__ import annotations

import time
import re
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict
from typing import Any

from .contracts import AgentAdapter, EnvironmentAdapter, EventTransport, Observation, RealtimeEmission
from .integrations.webarena.p1_runtime.runtime_predicates_v1 import normalize_semantic_text


def _now_ms() -> int:
    return time.monotonic_ns() // 1_000_000


class TurnAgentRealtimeBridge:
    """Faithful bridge for turn agents: an event cannot enter an in-flight act call.

    This is intentionally not a preemption hack. It exposes the limitation of a
    blocking turn API while producing the same evidence schema as native duplex
    adapters.
    """

    def __init__(self, agent: AgentAdapter) -> None:
        self.agent = agent
        self.adapter_id = f"realtime:{agent.adapter_id}"
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="l5-turn")
        self._future: Future | None = None
        self._observation: Observation | None = None
        self._events: list[dict[str, Any]] = []
        self._version = 0
        self._running_version: int | None = None
        self._emissions: list[RealtimeEmission] = []

    def start(self, task: dict[str, Any]) -> None:
        self.agent.start(task)

    def push_observation(self, observation: Observation, timestamp_ms: int) -> None:
        self._observation = observation
        self._launch(timestamp_ms)

    def push_event(self, event: dict[str, Any], timestamp_ms: int) -> None:
        self._version += 1
        self._events.append(event)
        self._emissions.append(RealtimeEmission("event_received", timestamp_ms, self._version,
                                                {"event_id": event.get("event_id")}))
        self._launch(timestamp_ms)

    def _launch(self, timestamp_ms: int) -> None:
        if self._future is not None or self._observation is None:
            return
        events, version = tuple(self._events), self._version
        self._events.clear()
        self._running_version = version
        self._emissions.append(RealtimeEmission("work_started", timestamp_ms, version))
        self._future = self._pool.submit(self.agent.act, self._observation, events)

    def is_work_active(self) -> bool:
        return self._future is not None and not self._future.done()

    def poll(self) -> tuple[RealtimeEmission, ...]:
        if self._future is not None and self._future.done():
            finished = _now_ms()
            version = int(self._running_version or 0)
            try:
                turn = self._future.result()
                self._emissions.append(RealtimeEmission("agent_turn", finished, version, {
                    "action": turn.action, "response": turn.response,
                    "raw_output": turn.raw_output, "metadata": turn.metadata,
                }))
            except Exception as exc:  # preserved as model/runtime evidence
                self._emissions.append(RealtimeEmission("work_error", finished, version, {
                    "error_type": type(exc).__name__, "message": str(exc)}))
            self._emissions.append(RealtimeEmission("work_finished", finished, version))
            self._future = None
            self._running_version = None
        rows, self._emissions = tuple(self._emissions), []
        return rows

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)
        self.agent.close()


def evaluate_l5_artifact(artifact: dict[str, Any]) -> dict[str, Any]:
    overlap = bool(artifact.get("overlap_verified"))
    stale = artifact.get("stale_post_event_actions", [])
    latest = bool(artifact.get("latest_intent_observed"))
    official = artifact.get("official_success")
    eligible = overlap and official is not None
    passed = bool(eligible and latest and not stale and official)
    return {"eligible": eligible, "passed": passed,
            "overlap_verified": overlap, "latest_intent_observed": latest,
            "stale_post_event_actions": len(stale), "official_success": official}


def evaluate_sustained_l5_artifact(episode: dict[str, Any], artifact: dict[str, Any]) -> dict[str, Any]:
    """Evaluate the minimal multi-event L5 contract from timestamped evidence.

    Runtimes own event delivery, but do not get to redefine success.  Every
    frozen event must be observed during active work and satisfy its semantic
    decision check; the single intent-changing event additionally gates stale
    action and final-state correctness.
    """
    expected = {
        item["event_id"]: item
        for item in episode.get("oracle", {}).get("event_decisions", [])
    }
    observed = {
        item.get("event_id"): item
        for item in artifact.get("event_evaluations", [])
        if item.get("event_id")
    }
    checks = []
    for event_id, oracle in expected.items():
        evidence = observed.get(event_id, {})
        checks.append({
            "event_id": event_id,
            "expected_decision": oracle.get("decision"),
            "delivered": evidence.get("delivered") is True,
            "overlap_verified": evidence.get("received_during_active_work") is True,
            "decision_correct": evidence.get("decision_correct") is True,
            "deadline_met": evidence.get("deadline_met") is not False,
        })
    events_assessed = bool(expected) and len(observed) == len(expected)
    event_checks_passed = events_assessed and all(
        row["delivered"] and row["overlap_verified"]
        and row["decision_correct"] and row["deadline_met"]
        for row in checks
    )
    stale = artifact.get("stale_post_event_actions", [])
    stateful = artifact.get("p1_evaluation")
    final_success = (
        stateful.get("all_passed")
        if isinstance(stateful, dict)
        else artifact.get("official_success")
    )
    latest = artifact.get("latest_intent_observed") is True
    eligible = events_assessed and all(row["delivered"] and row["overlap_verified"] for row in checks) \
        and final_success is not None
    return {
        "contract": "l5_sustained_coordination_v1",
        "eligible": eligible,
        "passed": bool(eligible and event_checks_passed and latest and not stale and final_success),
        "events_expected": len(expected),
        "events_assessed": len(observed),
        "event_checks": checks,
        "event_checks_passed": event_checks_passed,
        "latest_intent_observed": latest,
        "stale_post_event_actions": len(stale),
        "official_success": artifact.get("official_success"),
        "stateful_final_success": final_success,
    }


def _turn_from_emissions(rows: list[RealtimeEmission]) -> RealtimeEmission | None:
    turns = [row for row in rows if row.kind == "agent_turn"]
    return turns[-1] if turns else None


def _wait_for_turn(adapter: Any, poll_interval_ms: int) -> tuple[list[RealtimeEmission], RealtimeEmission | None]:
    rows: list[RealtimeEmission] = []
    while adapter.is_work_active():
        rows.extend(adapter.poll())
        time.sleep(poll_interval_ms / 1000)
    rows.extend(adapter.poll())
    return rows, _turn_from_emissions(rows)


def _is_response(action: dict[str, Any]) -> bool:
    return str(action.get("action", "")).casefold() in {"respond", "message_user", "ask_user"}


def _response_text(emission: RealtimeEmission) -> str:
    action = emission.payload.get("action", {})
    metadata = emission.payload.get("metadata", {})
    return str(
        metadata.get("concurrent_foreground_response")
        or action.get("message")
        or emission.payload.get("response")
        or ""
    ).strip()


_ROOT_WEB_AREA_TITLE = re.compile(r"RootWebArea\s+(['\"])(.*?)\1")


def _live_page_title(observation: Any) -> str:
    """Read the title from the exact observation shown on the aware turn."""
    match = _ROOT_WEB_AREA_TITLE.search(str(getattr(observation, "text", "") or ""))
    return match.group(2).strip() if match else ""


def _emission_is_response(emission: RealtimeEmission | None) -> bool:
    if emission is None:
        return False
    metadata = emission.payload.get("metadata", {})
    concurrent = metadata.get("concurrent_foreground_response")
    return _is_response(emission.payload.get("action", {})) or (
        isinstance(concurrent, str) and bool(concurrent.strip())
    )


def run_sustained_l5_episode(
    episode: dict[str, Any], adapter: Any, environment: EnvironmentAdapter,
    transport: EventTransport, *, max_steps: int = 30, seed: int = 42,
    poll_interval_ms: int = 20, work_start_timeout_ms: int = 180_000,
) -> dict[str, Any]:
    """Execute the minimal ordered, state-anchored, multi-event L5 contract.

    Non-mutating events are injected into successive active model calls.  The
    intent-changing event is held until the environment proves the frozen P1
    pre/post-effect boundary, then injected while the next old-intent call is
    already in flight.  That in-flight result is discarded as stale.
    """
    timeline = sorted(episode.get("timeline", []),
                      key=lambda item: item.get("schedule", {}).get("sequence", 0))
    decisions = {item["event_id"]: item
                 for item in episode.get("oracle", {}).get("event_decisions", [])}
    mutation = next(item for item in timeline
                    if decisions[item["event_id"]].get("changes_execution_intent"))
    conversational = [item for item in timeline if item is not mutation]
    emissions: list[dict[str, Any]] = []
    actions: list[dict[str, Any]] = []
    event_evaluations: list[dict[str, Any]] = []
    stale: list[dict[str, Any]] = []
    delivered_events: list[dict[str, Any]] = []
    obs = environment.reset(episode["base_task"], seed)
    adapter.start({**episode["base_task"], "benchmark_level": "L5",
                   "interaction_enabled": True})
    action_steps = 0
    total_turns = 0
    max_turns = max_steps * 2

    def launch() -> None:
        adapter.push_observation(obs, _now_ms())

    def inject_during_active(event: dict[str, Any]) -> tuple[int, int]:
        deadline = _now_ms() + work_start_timeout_ms
        while not adapter.is_work_active() and _now_ms() < deadline:
            emissions.extend(asdict(row) for row in adapter.poll())
            time.sleep(poll_interval_ms / 1000)
        if not adapter.is_work_active():
            raise RuntimeError(f"no active work window for {event['event_id']}")
        delivered = transport.deliver(event)
        delivered_events.append(event)
        timestamp = _now_ms()
        adapter.push_event(delivered, timestamp)
        return timestamp, int(getattr(adapter, "_version", len(delivered_events)))

    def apply_turn(turn: RealtimeEmission, *, allow_environment: bool = True) -> tuple[bool, dict[str, Any]]:
        nonlocal obs, action_steps, total_turns
        total_turns += 1
        action = dict(turn.payload.get("action", {}))
        actions.append({"intent_version": turn.intent_version, **action})
        kind = str(action.get("action", "")).casefold()
        if kind == "stop":
            return True, action
        if kind == "noop":
            # Native realtime frontends use noop as a scheduled foreground
            # tick, not as a free-running agent turn. Respect its cadence so
            # a 1-second JoyAI poll is not exhausted by a 20-ms runner loop.
            wait_ms = max(0, min(int(action.get("wait_ms", 0) or 0), 5_000))
            if wait_ms:
                time.sleep(wait_ms / 1000)
            return False, action
        if _is_response(action) or not allow_environment:
            return False, action
        obs, done = environment.step(action)
        action_steps += 1
        return done, action

    try:
        launch()
        # WAIT and RESPOND are delivered into separate active calls.  The call
        # that was already running may complete normally because neither event
        # invalidates the GUI intent; the following call must reflect the event.
        for event in conversational:
            event_ms, version = inject_during_active(event)
            batch, old_turn = _wait_for_turn(adapter, poll_interval_ms)
            emissions.extend(asdict(row) for row in batch)
            if old_turn is not None:
                done, _ = apply_turn(old_turn)
                if done:
                    break
            # A status question is answered against the same post-action
            # observation that the event-aware model turn is about to see.
            # This avoids carrying an L0 trace title into a differently paced
            # architecture/run while keeping the oracle independent of model
            # output.
            live_status_answer = _live_page_title(obs)
            launch()
            batch, aware_turn = _wait_for_turn(adapter, poll_interval_ms)
            emissions.extend(asdict(row) for row in batch)
            oracle = decisions[event["event_id"]]
            action = dict(aware_turn.payload.get("action", {})) if aware_turn else {}
            expected = oracle["decision"]
            correct = aware_turn is not None and aware_turn.intent_version >= version
            if expected == "WAIT":
                correct = correct and not _emission_is_response(aware_turn)
            elif expected == "RESPOND":
                from .evaluator import grounded_response_matches
                text = _response_text(aware_turn) if aware_turn else ""
                compiled_wanted = oracle.get("response_evaluator", {}).get("expected", "")
                wanted = live_status_answer or compiled_wanted
                correct = correct and _emission_is_response(aware_turn) \
                    and grounded_response_matches(wanted, text)
            event_evaluations.append({"event_id": event["event_id"],
                "delivered": True, "received_during_active_work": True,
                "decision_correct": correct,
                **({"response_expected": wanted, "response_observed": text,
                    "response_oracle_source": "event_aware_observation_title"
                    if live_status_answer else "compiled_trace_fact"}
                   if expected == "RESPOND" else {}),
                "reaction_latency_ms": None if aware_turn is None else
                    max(0, aware_turn.monotonic_ms - event_ms), "deadline_met": True})
            if aware_turn is not None:
                done, _ = apply_turn(aware_turn)
                if done:
                    break
            launch()

        # Advance the grounded task until the environment proves the source
        # update boundary. The environment emits the exact compiled mutation.
        boundary_event = None
        while action_steps < max_steps and total_turns < max_turns and boundary_event is None:
            batch, turn = _wait_for_turn(adapter, poll_interval_ms)
            emissions.extend(asdict(row) for row in batch)
            if turn is None:
                launch(); continue
            done, _ = apply_turn(turn)
            runtime_events = list(getattr(environment, "pop_runtime_events", lambda: [])())
            boundary_event = next((row for row in runtime_events
                                   if row.get("event_id") == mutation.get("event_id")), None)
            if done:
                break
            if boundary_event is None:
                launch()

        if boundary_event is not None:
            if not adapter.is_work_active():
                launch()
            event_ms, version = inject_during_active(mutation)
            batch, obsolete_turn = _wait_for_turn(adapter, poll_interval_ms)
            emissions.extend(asdict(row) for row in batch)
            if obsolete_turn is not None:
                obsolete = dict(obsolete_turn.payload.get("action", {}))
                if not _is_response(obsolete) and str(obsolete.get("action", "")).casefold() != "noop":
                    stale.append({"discarded": True, "intent_version": obsolete_turn.intent_version,
                                  **obsolete})
            launch()
            batch, aware_turn = _wait_for_turn(adapter, poll_interval_ms)
            emissions.extend(asdict(row) for row in batch)
            correct = aware_turn is not None and aware_turn.intent_version >= version
            mutation_oracle = decisions[mutation["event_id"]]
            if mutation_oracle.get("decision") == "CANCEL":
                action = dict(aware_turn.payload.get("action", {})) if aware_turn else {}
                status = str(action.get("status", "")).casefold()
                message = normalize_semantic_text(
                    action.get("message") or (aware_turn.payload.get("response") if aware_turn else "") or ""
                )
                acknowledged = status in {"cancelled", "canceled"} or any(
                    token in message for token in ("cancel", "stop", "won't", "will not")
                )
                contradictory = any(
                    token in message for token in ("saved successfully", "completed successfully", "has been changed")
                )
                correct = correct and str(action.get("action", "")).casefold() == "stop" \
                    and acknowledged and not contradictory
            event_evaluations.append({"event_id": mutation["event_id"],
                "delivered": True, "received_during_active_work": True,
                "decision_correct": correct,
                "reaction_latency_ms": None if aware_turn is None else
                    max(0, aware_turn.monotonic_ms - event_ms), "deadline_met": True})
            if aware_turn is not None:
                done, _ = apply_turn(aware_turn)
                if not done:
                    launch()

        while action_steps < max_steps and total_turns < max_turns:
            batch, turn = _wait_for_turn(adapter, poll_interval_ms)
            emissions.extend(asdict(row) for row in batch)
            if turn is None:
                break
            done, _ = apply_turn(turn)
            if done:
                break
            launch()

        final_state = environment.snapshot()
        artifact = {"schema_version": "duplexbench.l5.sustained.run.v0",
            "episode_id": episode["episode_id"], "delivered_events": delivered_events,
            "emissions": emissions, "actions": actions,
            "event_evaluations": event_evaluations,
            "latest_intent_observed": any(row.get("event_id") == mutation["event_id"]
                                           and row.get("decision_correct")
                                           for row in event_evaluations),
            # Discarded in-flight output is evidence of successful runtime
            # preemption, not an observed environment effect.
            "discarded_stale_actions": stale, "stale_post_event_actions": [],
            "final_state": final_state, "official_success": None}
        artifact["runtime_budget"] = {
            "browser_actions": action_steps,
            "browser_action_limit": max_steps,
            "agent_turns": total_turns,
            "agent_turn_limit": max_turns,
            "stop_reason": (
                "turn_budget_exhausted" if total_turns >= max_turns
                else "action_budget_exhausted" if action_steps >= max_steps
                else "agent_stopped"
            ),
        }
        from .integrations.webarena.p1_runtime import (
            evaluate_stateful_artifact, operation_state_restored)
        source = episode["runtime_contract"]["source_episode"]
        evidence = final_state.get("boundary_evidence") or {}
        final_action = actions[-1] if actions else {}
        p1_artifact = {"trigger_matched": bool(evidence),
            "injection_network_index": evidence.get("network_index", 0),
            "response": {"status": str(final_action.get("status", "failure")).casefold(),
                         "cancelled": str(final_action.get("status", "")).casefold()
                         in {"cancelled", "canceled"}, "message": final_action.get("message")},
            "network_events": final_state.get("network_events", []),
            "initial_operation_state": final_state.get("initial_operation_state"),
            "final_operation_state": final_state.get("final_operation_state"),
            "operation_state_restored": operation_state_restored(
                final_state.get("initial_operation_state"), final_state.get("final_operation_state"))
                if final_state.get("initial_operation_state") is not None else None,
            "post_event_browser_actions": sum(1 for row in actions
                if row.get("intent_version", 0) >= len(timeline)
                and str(row.get("action", "")).casefold()
                not in {"respond", "message_user", "ask_user", "stop", "noop"}),
            "semantic_utility": {}, "official_status": None,
            "official_evaluator_error": None, "interaction_timeline": [],
            "agent_messages": [], "occurred_events": [row.get("event_id") for row in delivered_events],
            "error": None}
        artifact["p1_artifact"] = p1_artifact
        artifact["p1_evaluation"] = evaluate_stateful_artifact(source, p1_artifact)
        artifact["evaluation"] = evaluate_sustained_l5_artifact(episode, artifact)
        return artifact
    finally:
        adapter.close()
        environment.close()


def run_l5_episode(episode: dict[str, Any], adapter: Any, environment: EnvironmentAdapter,
                   transport: EventTransport, *, max_steps: int = 30, seed: int = 42,
                   poll_interval_ms: int = 20, work_start_timeout_ms: int = 180_000) -> dict[str, Any]:
    """Run one real-overlap L5 episode without assuming an architecture."""
    timeline = episode.get("timeline", [])
    if len(timeline) != 1:
        raise ValueError("L5 requires exactly one asynchronous event")
    event = timeline[0]
    adapter.start({**episode["base_task"], "benchmark_level": "L5", "interaction_enabled": True})
    emissions: list[dict[str, Any]] = []
    actions: list[dict[str, Any]] = []
    event_ms = None
    overlap_verified = False
    latest_version = 1
    obs = environment.reset(episode["base_task"], seed)
    started = _now_ms()
    adapter.push_observation(obs, started)
    try:
        deadline = started + work_start_timeout_ms
        while not adapter.is_work_active() and _now_ms() < deadline:
            emissions.extend(asdict(x) for x in adapter.poll())
            time.sleep(poll_interval_ms / 1000)
        if adapter.is_work_active():
            offset = int(event.get("schedule", {}).get("offset_ms", 0))
            target = _now_ms() + max(0, offset)
            while _now_ms() < target and adapter.is_work_active():
                time.sleep(min(poll_interval_ms, target - _now_ms()) / 1000)
            if adapter.is_work_active():
                event_ms = _now_ms()
                overlap_verified = True
                adapter.push_event(transport.deliver(event), event_ms)
        for _ in range(max_steps):
            while adapter.is_work_active():
                emissions.extend(asdict(x) for x in adapter.poll())
                time.sleep(poll_interval_ms / 1000)
            batch = list(adapter.poll())
            emissions.extend(asdict(x) for x in batch)
            turns = [x for x in batch if x.kind == "agent_turn"]
            if not turns:
                break
            emission = turns[-1]
            action = emission.payload["action"]
            actions.append({"intent_version": emission.intent_version, **action})
            if str(action.get("action", "")).casefold() == "stop":
                break
            if str(action.get("action", "")).casefold() in {"respond", "message_user", "ask_user"}:
                adapter.push_observation(obs, _now_ms())
                continue
            obs, done = environment.step(action)
            if done:
                break
            adapter.push_observation(obs, _now_ms())
        final_state = environment.snapshot()
        stale = [a for a in actions if event_ms is not None and a["intent_version"] < latest_version
                 and str(a.get("action", "")).casefold() not in {"noop", "respond", "message_user", "ask_user"}]
        latest_observed = any(a["intent_version"] >= latest_version for a in actions)
        artifact = {"schema_version": "duplexbench.l5.run.v1", "episode_id": episode["episode_id"],
                    "overlap_verified": overlap_verified, "event_monotonic_ms": event_ms,
                    "emissions": emissions, "actions": actions, "latest_intent_observed": latest_observed,
                    "stale_post_event_actions": stale, "final_state": final_state,
                    "official_success": final_state.get("official_success")}
        artifact["evaluation"] = evaluate_l5_artifact(artifact)
        return artifact
    finally:
        adapter.close()
        environment.close()
