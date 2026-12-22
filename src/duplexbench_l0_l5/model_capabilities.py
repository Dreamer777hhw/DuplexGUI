"""Declared evaluation scope, independent of runtime readiness or model scores.

`venus` is the historical Realtime-Venus identifier. UI-Venus-2 must always
use `ui_venus_2` so the two protocols cannot silently share a profile.
"""
from itertools import product

PLATFORMS = ('webarena', 'osworld', 'androidworld')
LEVELS = tuple(f'L{i}' for i in range(6))
DIRECT_MODELS = frozenset({'qwen', 'owl', 'ui_venus_2', 'mai'})
OBSERVER_MODELS = frozenset({'moss', 'minicpm_o_4_5'})
PROFILES = {
    **{name: {'delegate': False, 'role': 'direct_gui_agent'}
       for name in ('qwen', 'owl', 'ui_venus_2', 'mai')},
    **{name: {'delegate': True, 'role': 'native_foreground_and_delegate'}
       for name in ('joyai', 'gander', 'venus')},
    'moss': {'delegate': False, 'role': 'native_realtime_observer'},
    'minicpm_o_4_5': {'delegate': False, 'role': 'native_duplex_observer'},
}


def applicability(model, platform, level, *, route=None):
    if model not in PROFILES or platform not in PLATFORMS or level not in LEVELS:
        raise ValueError(f'Unknown evaluation combination: {model}/{platform}/{level}')
    if route is not None and (level != 'L1' or route not in {'WAIT', 'RESPOND', 'DELEGATE'}):
        raise ValueError('route is only valid for L1 WAIT/RESPOND/DELEGATE')
    if platform == 'osworld' and model in {'qwen', 'mai'}:
        return False, 'excluded_by_user_scope'
    if model in OBSERVER_MODELS and level in {'L0', 'L2', 'L5'}:
        return False, 'observer_has_no_task_control'
    if route == 'DELEGATE' and not PROFILES[model]['delegate']:
        return False, 'no_native_delegation'
    if model in OBSERVER_MODELS and level in {'L3', 'L4'}:
        return True, 'observation_and_judgment_only'
    return True, 'in_scope'


def matrix():
    """An in-scope cell is pending until real smoke evidence is attached."""
    rows = []
    for model, platform, level in product(PROFILES, PLATFORMS, LEVELS):
        applicable, reason = applicability(model, platform, level)
        rows.append(dict(model=model, platform=platform, level=level,
                         applicable=applicable, reason=reason,
                         status='pending' if applicable else 'not_applicable',
                         smoke_evidence=[]))
    return rows
