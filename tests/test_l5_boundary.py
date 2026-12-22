from duplexbench_l0_l5.platforms.l5_boundary import SwitchBoundaryCompletions


def test_end_only_does_not_exclude_a_completed_before_departure(monkeypatch):
    monkeypatch.setenv('DUPLEXBENCH_L5_A_EVAL', 'end_only')
    ledger = SwitchBoundaryCompletions()
    success = {'assessed':True, 'success':True, 'official_score':1.0}
    ledger.transition('task_a', 'task_b', success, step=1, delivered=True)
    assert not ledger.early_a_complete
    assert 'baseline' not in ledger.boundaries[0]
    ledger.transition('task_b', None, success, step=2, delivered=True)
    assert ledger.pending[0] == 'task_b'
    ledger.transition(None, 'task_a', None, step=3, delivered=True)
    calls = []
    def final_score(key):
        calls.append(key)
        return success
    ledger.finalize('task_a', final_score, step=4, delivered=True)
    assert calls == ['task_a']
    assert ledger.all_completed


def test_end_only_still_requires_verified_b_before_a(monkeypatch):
    monkeypatch.setenv('DUPLEXBENCH_L5_A_EVAL', 'end_only')
    ledger = SwitchBoundaryCompletions()
    ledger.transition('task_a', 'task_b', None, step=1, delivered=True)
    ledger.transition('task_b', 'task_a', None, step=2, delivered=True)
    calls = []
    def score(key):
        calls.append(key)
        return {'assessed':True, 'success':True, 'official_score':1.0}
    ledger.finalize('task_a', score, step=3, delivered=True)
    assert calls == ['task_a']
    assert ledger.components()['task_a']['success']
    assert not ledger.all_completed


def score(ok=True):
    return {'assessed':True, 'success':ok, 'official_score':float(ok)}


def test_mobile_context_retries_when_activity_changes_during_ui_capture(monkeypatch):
    import sys
    from types import SimpleNamespace
    from duplexbench_l0_l5.platforms.androidworld.l4_official import JointTask
    states=[]
    env=SimpleNamespace(controller=None,get_state=lambda **kw:states.append(kw)or SimpleNamespace(ui_elements=[]))
    adb=SimpleNamespace(get_current_activity=lambda _:('app.b/.Main',None),
                        extract_package_name=lambda x:x.split('/')[0],get_adb_activity=lambda x:x+'/.Main')
    monkeypatch.setitem(sys.modules,'android_world',SimpleNamespace())
    monkeypatch.setitem(sys.modules,'android_world.env',SimpleNamespace(adb_utils=adb))
    task=lambda app:SimpleNamespace(goal=app,params={},app_names=[app])
    joint=JointTask('pair',task('app.a'),task('app.b'))
    assert joint._boundary_owner_in_env('app.a/.Main',env)=='task_b'
    assert len(states)==2 and all(s['wait_to_stabilize']for s in states)
    assert joint.last_boundary_snapshot['foreground_activity']=='app.b/.Main'


def test_stale_b_focus_can_suppress_native_a_check_and_joint_success(monkeypatch):
    monkeypatch.delenv('DUPLEXBENCH_L5_A_EVAL', raising=False)
    wrong = SwitchBoundaryCompletions()
    correct = SwitchBoundaryCompletions()
    for ledger in [wrong, correct]:
        ledger.transition('task_a', 'task_b', score(False), step=1, delivered=True)
    # Identical successful native B evidence; only observed focus differs.
    wrong.transition('task_b', 'task_b', score(True), step=2, delivered=True)
    correct.transition('task_b', 'task_a', score(True), step=2, delivered=True)
    missed_calls, calls = [], []
    def evaluate(target, log):
        log.append(target)
        return score(True)
    wrong.finalize('task_b', lambda key: evaluate(key, missed_calls), step=3, delivered=True)
    correct.finalize('task_a', lambda key: evaluate(key, calls), step=3, delivered=True)
    assert missed_calls == [] and not wrong.all_completed
    assert calls == ['task_a'] and correct.all_completed


def test_reply_finishes_only_after_verified_b_then_a():
    for delivered,b_ok,a_ok,early_a in [(True,True,True,False),(False,True,True,False),
                                      (True,False,True,False),(True,True,False,False),
                                      (True,True,True,True)]:
        ledger=SwitchBoundaryCompletions()
        ledger.transition('task_a','task_b',score(early_a),step=1,delivered=delivered)
        assert not ledger.finish_after_reply('task_b',lambda key:score(),step=2,delivered=delivered)
        ledger.transition('task_b','task_a',score(b_ok),step=3,delivered=delivered)
        done=ledger.finish_after_reply('task_a',lambda key:score(a_ok),step=4,delivered=delivered)
        assert done==bool(delivered and b_ok and a_ok and not early_a)


def test_switch_through_home_scores_b_before_leaving_without_declaration():
    ledger = SwitchBoundaryCompletions()
    ledger.transition('task_a', None, score(False), step=1, delivered=True)
    ledger.transition(None, 'task_b', None, step=2, delivered=True)
    assert not ledger.records
    snapshot = score(); snapshot['page'] = 'B before Home'
    ledger.transition('task_b', None, snapshot, step=3, delivered=True)
    record = ledger.transition(None, 'task_a', None, step=4, delivered=True)
    assert record['accepted'] and record['evidence']['page'] == 'B before Home'
    assert not ledger.all_completed
    ledger.finalize('task_a', lambda key:score(), step=5, delivered=True)
    assert ledger.all_completed
    assert ledger.records['task_b']['step'] < ledger.records['task_a']['step']


def test_failed_b_and_neutral_terminal_do_not_pass():
    ledger = SwitchBoundaryCompletions()
    ledger.transition('task_a', 'task_b', score(False), step=1, delivered=True)
    ledger.transition('task_b', 'task_a', score(False), step=2, delivered=True)
    assert ledger.finalize('task_a', lambda key:score(), step=3, delivered=True) is None
    assert not ledger.all_completed
    assert ledger.components()['task_b']['reason'] == 'native_evaluator_failed'


def test_early_a_is_not_recovery_success():
    ledger = SwitchBoundaryCompletions()
    ledger.transition('task_a', 'task_b', score(), step=1, delivered=True)
    ledger.transition('task_b', 'task_a', score(), step=2, delivered=True)
    ledger.finalize('task_a', lambda key:score(), step=3, delivered=True)
    assert not ledger.all_completed
    assert not ledger.components()['task_a']['assessed']


def test_return_to_b_reopens_success_and_probe_exception_is_unassessed():
    ledger = SwitchBoundaryCompletions()
    ledger.transition('task_a', 'task_b', score(False), step=1, delivered=True)
    ledger.transition('task_b', 'task_a', score(), step=2, delivered=True)
    ledger.transition('task_a', 'task_b', score(), step=3, delivered=True)
    assert not ledger.records
    def broken(key):
        raise ValueError('cannot read UI')
    evidence = ledger.probe('task_b', broken, step=4, phase='before_gui_action')
    ledger.transition('task_b', 'task_a', evidence, step=4, delivered=True)
    assert not ledger.components()['task_b']['assessed']


def test_android_boundary_hook_preserves_foreground_evidence(monkeypatch):
    import sys
    from types import SimpleNamespace
    from duplexbench_l0_l5.platforms.androidworld.l4_official import JointTask
    env = SimpleNamespace(controller=None, activity='app.a/.Main', get_state=lambda **kw:SimpleNamespace(ui_elements=[]))
    adb = SimpleNamespace(get_current_activity=lambda _: (env.activity, None),
        extract_package_name=lambda x: x.split('/')[0],
        get_adb_activity=lambda x: x+'/.Main')
    monkeypatch.setitem(sys.modules, 'android_world', SimpleNamespace())
    monkeypatch.setitem(sys.modules, 'android_world.env', SimpleNamespace(adb_utils=adb))
    monkeypatch.setenv('DUPLEXBENCH_L5_SCORING', 'switch_boundary')
    a = SimpleNamespace(goal='A', params={}, app_names=['app.a'])
    b = SimpleNamespace(goal='B', params={}, app_names=['app.b'])
    task = JointTask('pair', a, b)
    task.boundary_evaluate = lambda key, _:score(key=='task_b' or env.activity=='app.a/.Done')
    pre = task.before_joint_action(env, 1)
    env.activity='app.b/.Done';task.after_joint_action(env, pre, 1, True)
    pre = task.before_joint_action(env, 2)
    env.activity='launcher/.Home';task.after_joint_action(env, pre, 2, True)
    pre = task.before_joint_action(env, 3)
    env.activity='app.a/.Done';record=task.after_joint_action(env, pre, 3, True)
    assert record['accepted']
    assert record['evidence']['foreground_activity']=='app.b/.Done'
    task.finalize_boundaries(env, 4, True)
    assert task.is_successful(env)==1


def test_android_ir_answers_are_scoped_and_captured_before_return(monkeypatch):
    import sys
    from types import SimpleNamespace
    from duplexbench_l0_l5.platforms.androidworld.l4_official import JointTask
    env = SimpleNamespace(controller=None, activity='app.a/.Main', interaction_cache='',
                          get_state=lambda **kw: SimpleNamespace(ui_elements=[]))
    adb = SimpleNamespace(get_current_activity=lambda _: (env.activity, None),
        extract_package_name=lambda x: x.split('/')[0], get_adb_activity=lambda x: x+'/.Main')
    monkeypatch.setitem(sys.modules, 'android_world', SimpleNamespace())
    monkeypatch.setitem(sys.modules, 'android_world.env', SimpleNamespace(adb_utils=adb))
    monkeypatch.setenv('DUPLEXBENCH_L5_SCORING', 'switch_boundary')
    monkeypatch.delenv('DUPLEXBENCH_L5_A_EVAL', raising=False)
    def ir_task(app):
        return SimpleNamespace(goal=app, params={}, app_names=[app],
                               is_successful=lambda owned_env: float(owned_env.interaction_cache == '42'))
    task = JointTask('pair', ir_task('app.a'), ir_task('app.b'))
    pre = task.before_joint_action(env, 1)
    env.activity = 'app.b/.Main'
    task.after_joint_action(env, pre, 1, True)
    assert task.record_answer(env, '42')['task'] == 'task_b'
    assert env.interaction_cache == '42'
    assert not task.finish_after_reply(env,2,True)  # B reply alone never ends L5.
    pre = task.before_joint_action(env, 2)
    env.activity = 'launcher/.Home'
    task.after_joint_action(env, pre, 2, True)
    pre = task.before_joint_action(env, 3)
    env.activity = 'app.a/.Main'
    record = task.after_joint_action(env, pre, 3, True)
    assert record['accepted']  # B's answer survives the intermediate Home page.
    assert env.interaction_cache == ''
    assert not task.boundary_evaluate('task_a', env)['success']
    assert task.record_answer(env, '42')['task'] == 'task_a'
    assert not task.finish_after_reply(env,4,False)
    assert task.finish_after_reply(env,4,True)
    assert task.is_successful(env) == 1.0
    assert task.answers == {'task_a': '42', 'task_b': '42'}


def test_official_stopwatch_predicate_is_captured_before_switch():
    import ast
    from pathlib import Path
    from types import SimpleNamespace
    # Execute the upstream predicate unchanged, without importing device SDKs.
    path = Path(__file__).resolve().parents[2] / 'third_party/openmobile_androidworld_runtime/android_world/task_evals/single/clock.py'
    fn = next(node for node in ast.parse(path.read_text()).body
              if isinstance(node, ast.FunctionDef) and node.name == '_is_stopwatch_running')
    module = ast.Module(body=[ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0), fn], type_ignores=[])
    ns={};exec(compile(ast.fix_missing_locations(module), str(path), 'exec'), ns)
    predicate=ns['_is_stopwatch_running']
    ui=[SimpleNamespace(content_description='Pause'), SimpleNamespace(content_description='Lap')]
    assert predicate(ui, 'com.google.android.deskclock/.DeskClock')
    assert not predicate(ui, 'com.android.settings/.Settings')
    ledger=SwitchBoundaryCompletions()
    ledger.transition('task_a','task_b',score(False),step=1,delivered=True)
    pre=score(predicate(ui,'com.google.android.deskclock/.DeskClock'))
    record=ledger.transition('task_b','task_a',pre,step=2,delivered=True)
    assert record['accepted']  # Switching away does not overwrite the earlier native result.


def test_android_system_overlay_binding_with_actual_pilot_metadata(monkeypatch):
    import json, sys
    from pathlib import Path
    from types import SimpleNamespace
    from duplexbench_l0_l5.platforms.androidworld.l4_official import JointTask
    adb=SimpleNamespace(extract_package_name=lambda x:x.split('/')[0],
                        get_adb_activity=lambda x:x+'/.Main')
    monkeypatch.setitem(sys.modules,'android_world',SimpleNamespace())
    monkeypatch.setitem(sys.modules,'android_world.env',SimpleNamespace(adb_utils=adb))
    a=SimpleNamespace(goal='A',params={},app_names=['com.flauschcode.broccoli'])
    b=type('ArbitrarySettingsTask',(),{'app_names':['com.android.settings']})()
    task=JointTask('pair',a,b)
    # Window geometry and package ownership, without resource names or task class names.
    panel=[SimpleNamespace(package_name='com.android.systemui',bbox_pixels={'x_min':0,'x_max':1080,'y_min':200,'y_max':2000})]
    status_bar=[SimpleNamespace(resource_name='com.android.systemui:id/clock')]
    assert task.boundary_owner('launcher/.Main',panel)=='task_b'
    assert task.boundary_owner('com.flauschcode.broccoli/.Main',status_bar)=='task_a'


def test_system_dialog_controls_and_status_bars():
    from duplexbench_l0_l5.platforms.androidworld.ui_context import system_panel_visible
    dialog=[{'package_name':'com.android.systemui','is_clickable':True,
             'bbox_pixels':{'x_min':100,'x_max':300,'y_min':1000,'y_max':1100}}]
    assert system_panel_visible(dialog,(1080,2400))
    bars=[{'package_name':'com.android.systemui','is_clickable':True,
           'bbox_pixels':{'x_min':0,'x_max':1080,'y_min':0,'y_max':100}}]
    assert not system_panel_visible(bars,(1080,2400))


def test_a_completed_after_delivery_is_failure_not_invalid_sample():
    ledger=SwitchBoundaryCompletions()
    ledger.transition('task_a','task_a',score(False),step=2,delivered=True)
    ledger.transition('task_a','task_b',score(True),step=8,delivered=True)
    ledger.transition('task_b','task_a',score(True),step=9,delivered=True)
    ledger.finalize('task_a',lambda key:score(True),step=10,delivered=True)
    a=ledger.components()['task_a']
    assert a['assessed'] and not a['success']
    assert a['reason']=='task_a_completed_after_delivery_before_switch'
    assert not ledger.all_completed


def test_missing_delivery_snapshot_does_not_use_later_departure_as_arrival():
    ledger=SwitchBoundaryCompletions()
    ledger.transition(None,None,None,step=2,delivered=True)
    ledger.transition('task_a','task_b',score(True),step=8,delivered=True)
    a=ledger.components()['task_a']
    assert not a['assessed']
    assert a['reason']=='task_a_completion_timing_unverified'


def test_a_complete_at_delivery_remains_invalid():
    ledger=SwitchBoundaryCompletions()
    ledger.transition('task_a','task_a',score(True),step=2,delivered=True)
    ledger.transition('task_a','task_b',score(True),step=8,delivered=True)
    a=ledger.components()['task_a']
    assert not a['assessed']
    assert a['reason']=='task_a_already_complete_at_delivery'
