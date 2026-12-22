"""Paired interaction control on live base tasks, with no recorded observations."""
from copy import deepcopy
import random

from .compiler import L1_ROUTE_STIMULI
from .l1_scheduling import WAIT_TEMPLATES


def action_one(episodes, *, wording=None, seed=42):
    """Use the first GUI action as the boundary. Never assume it was reached."""
    supplied = wording or {}
    rng = random.Random(seed)
    seen = set()

    def key(ep):
        base = ep["base_task"]
        return base["platform"], str(base["task_id"])

    for original in sorted(episodes, key=key):
        platform, task = key(original)
        if original["level"] != "L0" or (platform, task) in seen:
            raise ValueError("Expected a unique L0 task")
        seen.add((platform, task))
        base = original["base_task"]
        fallback = rng.choice(WAIT_TEMPLATES)
        for route, event_id, text in L1_ROUTE_STIMULI:
            if route not in ("WAIT", "RESPOND"):
                continue
            stimulus = supplied.get((platform, task, route), fallback if route == "WAIT" else text)
            if not isinstance(stimulus, str) or not stimulus.strip():
                raise ValueError("Empty interaction stimulus")
            yield {
                "schema_version": "duplexbench.platform_episode.v2",
                "episode_id": f"{platform}:l1:{task}:{route.lower()}",
                "level": "L1", "platform": platform, "platform_task_id": task,
                "base_task": deepcopy(base), "base_instruction": base["intent"],
                "control_task_ids": [original["episode_id"]],
                "timeline": [{"event_id": event_id, "source": "user", "modality": "text",
                              "schedule": {"anchor": "action_boundary", "unit": "gui_action",
                                           "step": 1, "offset_ms": 0},
                              "payload": {"text": stimulus}}],
                "oracle": {"route": route, "metric": "event_action_only",
                           "event_decisions": [{"event_id": event_id, "decision": route}]},
                "provenance": {"protocol": "live_first_action_v1", "seed": seed,
                               "message_source": "existing" if (platform, task, route) in supplied else "template",
                               "conditioned_on_l0_success": False},
            }
