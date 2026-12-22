"""Bind explicit revised native evaluators to captured original-fixture state."""
from copy import deepcopy
from pathlib import PurePosixPath

from . import l2_pool200_common as common

# These have additional UI, source-derived, or code obligations beyond the
# supplied revised native metric and are implemented in dedicated adapters.
CUSTOM_FIELDS = {'resized_image_dimensions', 'debug_focus_review', 'imap_filter_download_policy',
                 'validation_list', 'zoom_percent', 'slide1_transition', 'do_not_track_review'}


def supports(pair):
    return common.revised_native(pair) is not None and common.field(pair) not in CUSTOM_FIELDS


def _result_paths(evaluator):
    return set(common.file_paths(evaluator.get('result', {})))


def read_state(pair, env):
    if not supports(pair):
        raise ValueError('explicit revised native evaluator unavailable')
    evaluator = common.revised_native(pair)
    extra = ['/home/user/.config/vlc/vlcrc'] if common.field(pair) == 'qt-slider-colours' else []
    scope, raw = common.source_state(pair, env, extra)
    apps, live_exports = common.application_state(pair, env)
    scope['applications'] = apps
    cache = getattr(env, '_pool200_native_baselines', None)
    if cache is None:
        cache = {};env._pool200_native_baselines = cache
    initial = cache.setdefault(pair['task_id'], deepcopy(scope))
    mutable = _result_paths(evaluator)
    if common.field(pair) == 'qt-slider-colours':
        mutable.add('/home/user/.config/vlc/vlcrc')
    # Originally absent outputs may legitimately exist at the old path too.
    # No old-goal-absence requirement is introduced by a filename revision.
    for path in common.file_paths(pair['source_task']['evaluator'].get('result', {})):
        if initial['files'].get(path) is None:
            mutable.add(path)
    preserved = {path: value for path, value in scope['files'].items() if path not in mutable}
    target = {'scope': scope}
    if common.field(pair) in {'files.autoSaveDelay', 'workbench.colorTheme', 'workspace.folders', 'author.email'}:
        for path in mutable:
            value = scope['files'].get(path)
            if value and value.get('format') == 'json':
                other = deepcopy(value['value'])
                allowed = {'files.autoSaveDelay': ('files.autoSaveDelay', 'files.autoSave'),
                           'workbench.colorTheme': ('workbench.colorTheme',),
                           'workspace.folders': ('folders',)}.get(common.field(pair), ())
                for key in allowed:other.pop(key, None)
                preserved[path] = {'other_settings': other}
    if common.field(pair) == 'author.email':
        import yaml
        for path in mutable:
            if raw.get(path) is None:continue
            value=yaml.safe_load(raw[path]);other=deepcopy(value)
            other.pop('name',None)
            if isinstance(other.get('author'),dict):
                other['author'].pop('name',None);other['author'].pop('email',None)
            preserved[path]={'other_yaml_fields':other}
    if common.field(pair) == 'qt-slider-colours':
        import re
        path='/home/user/.config/vlc/vlcrc'
        values={}
        for line in (raw.get(path) or b'').decode('utf-8').splitlines():
            if not line.strip() or line.lstrip().startswith('#'):continue
            if '=' in line:
                key,value=line.split('=',1)
                if key in values:raise ValueError('ambiguous VLC configuration key')
                values[key]=value
        values.pop('qt-slider-colours',None);preserved[path]={'other_vlc_values':values}
    goal = {'assessed': False, 'passed': False, 'reason': 'cancel_does_not_score_update_goal'}
    if getattr(env, '_pool200_episode_kind', 'REVISE') != 'CANCEL':
        goal = common.native_goal(env, evaluator, raw)
        # A saved output cannot conceal a conflicting unsaved live model.
        live = {path: data for path, data in live_exports.items() if path in _result_paths(evaluator)}
        if live:
            live_goal = common.native_goal(env, evaluator, {**raw, **live})
            goal['passed'] = goal['passed'] and live_goal['passed']
            goal['live_native_metric_scores'] = live_goal['native_metric_scores']
    return {'target': target, 'preserved': preserved,
            'evidence': {'goal': goal, 'reader': 'actual_native_file_and_application_observations'}}


baseline_goal_satisfied = common.baseline_goal_satisfied
evaluate_update = common.evaluate_update
