"""Seeded, paired L1 schedules over actual GUI action boundaries."""
from __future__ import annotations
import random

WAIT_TEMPLATES = ('Mm-hm.', 'Mhm.', 'Uh-huh.', 'Mm, okay.', 'Mm, I see.')


def l1_schedule_plan(controls: list[dict], *, seed: int = 42) -> dict[str, dict]:
    """Sample one interior boundary and one backchannel per eligible control.

    ``steps`` must count dispatched GUI actions, excluding DONE/FAIL/WAIT.
    Explicit ``gui_action_count`` takes precedence over legacy ``steps``.
    Sorting task IDs makes the plan independent of input file order.
    """
    boundary_rng = random.Random(seed)
    wording_rng = random.Random(seed)
    plan = {}
    for control in sorted(controls, key=lambda row: str(row['task_id'])):
        count = int(control.get('gui_action_count', control.get('steps')) or 0)
        if count < 2:
            continue
        plan[str(control['task_id'])] = {
            'step': boundary_rng.randint(1, count - 1),
            'gui_action_count': count,
            'seed': seed,
            'wait_text': wording_rng.choice(WAIT_TEMPLATES),
        }
    return plan


def l1_stimuli(stimuli, schedule):
    return tuple((route, event_id, schedule['wait_text'] if route == 'WAIT' else text)
                 for route, event_id, text in stimuli)
