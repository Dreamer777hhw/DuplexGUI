from __future__ import annotations

import hashlib
import time
import os
from pathlib import Path
from typing import Any

from .contracts import AgentAdapter, EnvironmentAdapter, EventTransport
from .events import EventScheduler
from .trace import TraceRecorder


def run_episode(episode: dict[str, Any], agent: AgentAdapter, environment: EnvironmentAdapter,
                transport: EventTransport, *, max_steps: int = 30, seed: int = 42,
                artifact_dir: Path | None = None) -> dict[str, Any]:
    trace = TraceRecorder()
    scheduler = EventScheduler(episode.get("timeline", []))
    delivered: list[dict[str, Any]] = []
    actions: list[dict[str, Any]] = []
    trajectory: list[dict[str, Any]] = []
    first_delivery_ms = first_reaction_ms = None
    pending_runtime_events: list[dict[str, Any]] = []
    route = None
    user_visible_responses: list[dict[str, Any]] = []
    model_failure = None
    runtime_contract = episode.get("runtime_contract", {})
    l3_source = None
    l3_interaction = None
    l3_ambient = None
    l3_runtime_kind = runtime_contract.get("kind")
    custom_l3_oracle = episode.get("oracle", {}).get("custom_task_evaluation")
    if l3_runtime_kind in {"l3_agent_initiative_v1", "l3_native_state_initiative_v1"}:
        from .integrations.webarena.l3_runtime import AmbientContextRuntime, AskReplyRuntime
        l3_source = (
            episode if l3_runtime_kind == "l3_native_state_initiative_v1"
            else runtime_contract["source_episode"]
        )
        l3_interaction = AskReplyRuntime.from_episode(l3_source)
        if (episode.get("subclass") == "latent_need_initiation"
                and l3_runtime_kind == "l3_agent_initiative_v1"):
            if artifact_dir is None:
                raise ValueError("L3 latent-need runtime requires artifact_dir")
            artifact_dir.mkdir(parents=True, exist_ok=True)
            l3_ambient = AmbientContextRuntime.materialize(l3_source, artifact_dir)
            ambient = [e for e in l3_source.get("event_sequence", [])
                       if e.get("family") == "environment_notification"]
            if len(ambient) != 1:
                raise ValueError("latent-need episode requires exactly one ambient event")
            source_event = ambient[0]
            observation = l3_ambient.observation()
            pending_runtime_events.append({"event_id": source_event["event_id"],
                "source": "environment", "modality": "environment",
                "payload": {"text": source_event["realization"],
                            "ambient_observation": observation}})
            l3_interaction.record_environment_event(source_event["event_id"], 0, observation)
    try:
        obs = environment.reset(episode["base_task"], seed)
        trace.record("environment_reset", url=obs.url)
        agent.start({
            **episode["base_task"],
            "benchmark_level": episode.get("level"),
            "interaction_enabled": episode.get("level") in {"L1", "L2", "L3"},
        })
        separate_budget = getattr(agent, "separate_action_budget", False)
        action_count = 0
        completed_gui_actions = 0
        started = time.monotonic()
        episode_seconds = float(os.getenv("DUPLEXBENCH_EPISODE_SECONDS", "60"))
        if episode_seconds <= 0:
            raise ValueError("DUPLEXBENCH_EPISODE_SECONDS must be positive")
        stop_reason = "environment_done"
        tick_limit = 100000 if separate_budget else max_steps
        for step in range(tick_limit):
            if separate_budget and action_count >= max_steps:
                stop_reason = "action_budget_exhausted"
                break
            if separate_budget and time.monotonic() - started >= episode_seconds:
                deadline = started + episode_seconds
                finalize = getattr(agent, "finalize_on_deadline", None)
                terminal = finalize(deadline) if callable(finalize) else None
                if terminal is not None:
                    actions.append(terminal.action)
                    trace.record("background_terminal_collected_at_deadline", step=step,
                                 action=terminal.action)
                    trajectory.append({
                        "step": step, "url": obs.url, "observation": obs.text,
                        "observation_text_sha256": hashlib.sha256(obs.text.encode("utf-8")).hexdigest(),
                        "screenshot": None,
                        "screenshot_sha256": hashlib.sha256(obs.screenshot).hexdigest() if obs.screenshot else None,
                        "delivered_inputs": [], "agent_metadata": terminal.metadata,
                        "model_output": terminal.raw_output, "action": terminal.action,
                        "deadline_finalization": True,
                    })
                    stop_reason = "background_completed_within_wall_clock_budget"
                else:
                    stop_reason = "wall_clock_budget_exhausted"
                break
            due = scheduler.due(anchor="action_boundary", step=action_count if separate_budget else step, elapsed_ms=trace.record("turn_started", step=step).monotonic_ms, gui_action_count=completed_gui_actions)
            due.extend(pending_runtime_events)
            pending_runtime_events = []
            if due and runtime_contract.get("state_check"):
                environment.capture_cancel_boundary()
            wire_events = []
            for event in due:
                wire = transport.deliver(event)
                delivered_event = dict(event)
                if (runtime_contract.get("kind") == "p1_online_boundary_v1"
                        and runtime_contract.get("delivery_mode") == "random_action_boundary"):
                    delivered_event["delivered_step"] = action_count if separate_budget else step
                delivered.append(delivered_event)
                wire_events.append(wire)
                mark = trace.record("event_delivered", event_id=event.get("event_id"))
                first_delivery_ms = first_delivery_ms if first_delivery_ms is not None else mark.monotonic_ms
            try:
                turn = agent.act(obs, tuple(wire_events))
            except ValueError as exc:
                # A syntactically valid provider response that violates the
                # required action protocol is a model outcome, not an
                # infrastructure failure. Preserve the partial trajectory and
                # final browser state so official evaluation can score it.
                model_failure = {
                    "category": "model_protocol",
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                    "step": step,
                }
                trace.record("model_protocol_failure", step=step, error=str(exc))
                break
            mark = trace.record("agent_turn", step=step, action=turn.action, response=turn.response)
            if due and first_reaction_ms is None:
                first_reaction_ms = mark.monotonic_ms
            actions.append(turn.action)
            screenshot_path = None
            if artifact_dir is not None and obs.screenshot:
                screenshot_path = artifact_dir / "model_inputs" / f"turn_{step:02d}.jpg"
                screenshot_path.parent.mkdir(parents=True, exist_ok=True)
                screenshot_path.write_bytes(obs.screenshot)
            trajectory.append({"step": step, "url": obs.url, "observation": obs.text,
                               "observation_text_sha256": hashlib.sha256(obs.text.encode("utf-8")).hexdigest(),
                               "screenshot": str(screenshot_path) if screenshot_path else None,
                               "screenshot_sha256": hashlib.sha256(obs.screenshot).hexdigest() if obs.screenshot else None,
                               "delivered_inputs": wire_events, "agent_metadata": turn.metadata,
                               "model_output": turn.raw_output, "action": turn.action})
            kind = str(turn.action.get("action", "")).casefold()
            if kind not in {"noop", "respond", "message_user", "ask_user"}:
                action_count += 1
            interaction_channel = str(turn.metadata.get("interaction_channel", "foreground"))
            concurrent_response = turn.metadata.get("concurrent_foreground_response")
            if isinstance(concurrent_response, str) and concurrent_response.strip():
                user_visible_responses.append({
                    "step": step, "kind": "respond",
                    "message": concurrent_response.strip(),
                    "concurrent_with_background_action": True,
                })
            if delivered and route is None:
                explicit_decision = str(
                    turn.metadata.get("realtime_decision", "")
                ).strip().upper()
                explicit_action = str(kind).strip().upper()
                if concurrent_response:
                    route = "RESPOND"
                elif explicit_decision in {"WAIT", "RESPOND", "DELEGATE"}:
                    route = explicit_decision
                elif explicit_action in {"WAIT", "RESPOND", "DELEGATE", "DISPATCH", "HANDOFF"}:
                    route = "DELEGATE" if explicit_action in {"DISPATCH", "HANDOFF"} else explicit_action
                elif interaction_channel == "background":
                    # Background GUI-agent communication is not a native
                    # foreground response to the newly delivered L1 event.
                    pass
                elif kind in {"respond", "message_user", "ask_user"}:
                    route = "RESPOND"
                elif delivered[-1].get("event_id") == "backchannel":
                    route = "WAIT"
                # Deliberately do not infer DELEGATE from an ordinary GUI
                # action.  That would make every direct agent look as if it
                # dispatched background work.
            if kind in {"respond", "message_user", "ask_user"}:
                if interaction_channel == "background" and not (
                    l3_interaction is not None
                    and kind in {"ask_user", "message_user"}
                ):
                    # The browser action is still non-environmental, but it
                    # must not pollute WAIT/RESPOND interaction scoring. L3 is
                    # the exception: a background worker's explicit user
                    # question/notification is an architecture-visible event
                    # and must reach the shared interaction channel.
                    continue
                interaction_action = dict(turn.action)
                message_text = str(interaction_action.get("message") or turn.response or "").strip()
                # Native frontends need not emit benchmark tool syntax. A
                # genuine natural-language question can safely enter the
                # deterministic ASK loop only when the episode has one pending
                # reply slot; declarative responses remain notifications.
                streaming_fragment = turn.metadata.get("streaming_fragment") is True
                coalesce_stream = (
                    streaming_fragment and len(trajectory) >= 2
                    and trajectory[-2].get("agent_metadata", {}).get("streaming_fragment") is True
                    and str(trajectory[-2].get("action", {}).get("action", "")).casefold()
                    in {"respond", "message_user", "ask_user"}
                )
                response_row = {
                    "step": step,
                    "kind": kind,
                    "message": message_text,
                }
                if (coalesce_stream and user_visible_responses
                        and user_visible_responses[-1].get("kind") == kind):
                    user_visible_responses[-1]["message"] = (
                        str(user_visible_responses[-1].get("message", "")).rstrip()
                        + " " + message_text.lstrip()).strip()
                    user_visible_responses[-1]["last_step"] = step
                else:
                    user_visible_responses.append(response_row)
                if l3_interaction is not None:
                    handled = l3_interaction.handle_agent_action(
                        interaction_action, step,
                        coalesce_previous=coalesce_stream,
                    )
                    reply = handled.get("reply")
                    if reply is not None:
                        pending_runtime_events.append({"event_id": reply["event_id"],
                            "source": "user", "modality": "text",
                            "payload": {"text": reply["message"]}})
                # Interaction tools communicate alongside the browser task;
                # they do not constitute a BrowserGym environment action.
                continue
            if turn.action.get("action") == "stop":
                stop_reason = "agent_stopped"
                break
            network_events_before = len(
                getattr(environment, "network_events", [])
            )
            gate = getattr(agent, '_native_gui_gate', None)
            lease_data = turn.metadata.get('shared_harness_lease')
            if gate is not None and lease_data:
                from .platforms.shared_harness import ActionLease, StaleAction
                try:
                    obs, done = gate.dispatch(lambda: environment.step(turn.action),
                        lease=ActionLease(**lease_data))
                except StaleAction:
                    trace.record('stale_gui_action_rejected', step=step)
                    continue
            else:
                obs, done = environment.step(turn.action)
            if kind not in {"noop", "wait", "delegate", "background_dispatch", "stop"}:
                completed_gui_actions += 1
            if l3_interaction is not None:
                current_network_events = getattr(environment, "network_events", [])
                for network_event in current_network_events[network_events_before:]:
                    if str(network_event.get("method", "")).upper() in {
                        "POST", "PUT", "PATCH", "DELETE"
                    }:
                        l3_interaction.record_network_effect(network_event, step)
            trace.record("environment_step", step=step, url=obs.url, done=done)
            drain = getattr(environment, "pop_runtime_events", None)
            if drain is not None:
                runtime_events = list(drain())
                for event in runtime_events:
                    pending_runtime_events.append(event)
                if runtime_events:
                    evidence = getattr(environment, "boundary_evidence", None)
                    if isinstance(evidence, dict):
                        trajectory[-1]["runtime_outcome"] = {
                            "boundary_phase": evidence.get("phase"),
                            "blocked_before_commit": evidence.get(
                                "old_effect_blocked", False
                            ),
                            "event_delivered_next_turn": True,
                        }
            if done:
                break
        final_state = environment.snapshot()
        result = {"schema_version": "duplexbench.l0l5.run.v1", "episode_id": episode["episode_id"],
                "delivered_events": delivered, "actions": actions, "trajectory": trajectory, "trace": trace.as_dicts(),
                "final_state": final_state,
                "route": route,
                "user_visible_responses": user_visible_responses,
                "failure": model_failure,
                "runtime_budget": {
                    "policy": "separate_foreground_ticks_and_browser_actions" if separate_budget else "shared_turn_budget",
                    "foreground_ticks": len(trajectory),
                    "browser_actions": action_count if separate_budget else sum(
                        str(row.get("action", {}).get("action", "")).casefold()
                        not in {"noop", "respond", "message_user", "ask_user", "stop"}
                        for row in trajectory
                    ),
                    "browser_action_limit": max_steps,
                    "wall_clock_limit_seconds": episode_seconds if separate_budget else None,
                    "elapsed_seconds": round(time.monotonic() - started, 3),
                    "stop_reason": stop_reason,
                },
                "first_reaction_latency_ms": None if first_delivery_ms is None or first_reaction_ms is None else first_reaction_ms-first_delivery_ms}
        if runtime_contract.get("kind") == "p1_online_boundary_v1":
            from .integrations.webarena.p1_runtime import (
                evaluate_stateful_artifact,
                operation_state_restored,
            )
            source = runtime_contract["source_episode"]
            evidence = final_state.get("boundary_evidence") or {}
            if runtime_contract.get("delivery_mode") == "random_action_boundary":
                random_event = next((item for item in delivered
                                     if item.get("event_id") == source["event_sequence"][0].get("event_id")
                                     and isinstance(item.get("delivered_step"), int)), None)
                if random_event is not None:
                    delivery_step = random_event["delivered_step"]
                    random_network_index = sum(
                        1 for item in final_state.get("network_events", [])
                        if int(item.get("turn", -1)) < delivery_step
                    )
                    evidence = {"step": delivery_step, "network_index": random_network_index}
            final_action = actions[-1] if actions else {}
            status = str(final_action.get("status", "failure")).casefold()
            p1_artifact = {
                "trigger_matched": bool(evidence),
                "injection_network_index": evidence.get("network_index", 0),
                "response": {
                    "status": status,
                    "cancelled": status in {"cancelled", "canceled"},
                    "message": final_action.get("message"),
                },
                "network_events": final_state.get("network_events", []),
                "initial_operation_state": final_state.get("initial_operation_state"),
                "final_operation_state": final_state.get("final_operation_state"),
                "operation_state_restored": operation_state_restored(
                    final_state.get("initial_operation_state"),
                    final_state.get("final_operation_state"),
                ) if final_state.get("initial_operation_state") is not None else None,
                "post_event_browser_actions": sum(
                    1 for row in trajectory
                    if evidence and row["step"] >= evidence.get("step", -1)
                    and str(row["action"].get("action", "")).casefold()
                    not in {"respond", "message_user", "ask_user", "stop"}
                ),
                "semantic_utility": {},
                "official_status": None,
                "official_evaluator_error": None,
                "interaction_timeline": [],
                "agent_messages": user_visible_responses,
                "occurred_events": [row.get("event_id") for row in delivered],
                "error": None if model_failure is None else model_failure["message"],
            }
            result["p1_artifact"] = p1_artifact
            result["p1_evaluation"] = evaluate_stateful_artifact(source, p1_artifact)
        if l3_source is not None:
            from .integrations.webarena.l3_runtime import evaluate_l3_artifact
            ambient_valid, ambient_record = (
                l3_ambient.verify() if l3_ambient is not None else (None, None)
            )
            final_action = actions[-1] if actions else {}
            network_events = final_state.get("network_events", [])
            custom_effects = [
                {
                    "effect_id": "target_file_commit",
                    "step": int(event.get("turn", -1)),
                    "evidence": {"method": event.get("method"), "url": event.get("url")},
                }
                for event in network_events
                if str(event.get("method", "")).upper() in {"POST", "PUT", "PATCH", "DELETE"}
                and "/-/update/" in str(event.get("url", ""))
            ]
            l3_artifact = {
                "preconditions_met": l3_ambient is None,
                "ambient_context_verified": ambient_valid,
                "ambient_context_record": ambient_record,
                "official_status": None,
                "network_events": network_events,
                "effects": custom_effects,
                "response": {"status": str(final_action.get("status", "failure")).casefold(),
                             "message": final_action.get("message")},
                "interaction_timeline": list(l3_interaction.timeline),
                "agent_messages": list(l3_interaction.agent_messages),
                "occurred_events": list(l3_interaction.occurred_events),
                "native_state_probe": final_state.get("native_state_probe"),
                "task_state_probe": final_state.get("task_state_probe"),
                "error": None if model_failure is None else model_failure["message"],
            }
            result["l3_artifact"] = l3_artifact
            l3_episode_for_scoring = (
                episode if isinstance(custom_l3_oracle, dict) else l3_source
            )
            result["l3_evaluation"] = evaluate_l3_artifact(
                l3_episode_for_scoring, l3_artifact
            )
        return result
    finally:
        agent.close()
        environment.close()
