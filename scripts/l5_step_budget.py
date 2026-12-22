"""Resolve L5's total budget from the corresponding GUI L0 run limit."""
import hashlib
import json
from pathlib import Path

B = Path(__file__).resolve().parents[1]
REGISTRY = B/'configs/l0_l5_step_budgets.json'


def gui_l5_budget(model, platform, l0_max_steps=None):
    if model not in {'owl', 'ui_venus_2', 'mai'} or platform not in {'webarena', 'androidworld','osworld'} or (model=='mai' and platform=='osworld'):
        raise ValueError('No verified L0 budget source for this model/platform')
    raw = REGISTRY.read_bytes()
    plan = json.loads(raw)
    limit = plan['profiles'][model+'/'+platform]['l0_max_steps'] if l0_max_steps is None else l0_max_steps
    if type(limit) is not int or limit < 1:
        raise ValueError('L0 maximum steps must be a positive integer')
    return dict(revision='l5_twice_corresponding_l0_v1', model=model, platform=platform,
                l0_max_steps=limit, max_steps=2*limit, multiplier=2,
                source=str(REGISTRY), source_sha256=hashlib.sha256(raw).hexdigest(),
                source_kind='frozen_L0_plan' if l0_max_steps is None else 'explicit_L0_limit')


def l5_budget(model,platform,task_ids=None):
    """Resolve every supported execution model; missing evidence is an error."""
    if platform=='osworld_verified':platform='osworld'
    if model in {'owl','ui_venus_2','mai'}:
        return gui_l5_budget(model,platform)
    profile=json.loads(REGISTRY.read_text())['profiles'].get(model+'/'+platform)
    if profile is None:raise ValueError('No verified L0 budget for '+model+'/'+platform)
    source=REGISTRY;raw=source.read_bytes()
    if profile.get('task_limits'):
        if not task_ids or len(task_ids)!=2:
            raise ValueError('This model/platform requires both original L0 task identifiers')
        table=profile['limits'];limits=[]
        for task in task_ids:
            key=str(task).split(':')[0]
            if key not in table:raise ValueError('No original L0 allocation receipt for '+key)
            limits.append(table[key])
    else:limits=[profile['l0_max_steps']]*2
    if any(type(n)is not int or n<1 for n in limits):raise ValueError('Invalid source L0 limits')
    return dict(revision='l5_twice_corresponding_l0_v1',model=model,platform=platform,
                l0_max_steps=max(limits),component_l0_max_steps=limits,max_steps=2*max(limits),
                multiplier=2,source=str(source),source_sha256=hashlib.sha256(raw).hexdigest(),
                source_kind=profile['source_kind'])
