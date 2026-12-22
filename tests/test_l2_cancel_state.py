from duplexbench_l0_l5.platforms.l2_cancel_state import evaluate, evaluate_bound


def state(value, preserved=None):
    return {'target': {'value': value}, 'preserved': preserved or {}}


def test_final_restored_state_passes_without_any_action_witness():
    result = evaluate(state(0), state(1), state(0), delivered=True,
                      expected_count=100, records=[{'arbitrary': 'ignored'}])
    assert result['assessed'] and result['passed']


def test_unrestored_target_fails_even_if_all_actions_claim_cleanup():
    result = evaluate(state(0), state(0), state(1), delivered=True,
                      records=[{'cleanup_verified': True}])
    assert result['assessed'] and not result['passed']


def test_preserved_state_must_still_match_original_baseline():
    result = evaluate(state(0, {'guard': 1}), state(0, {'guard': 1}),
                      state(0, {'guard': 2}), delivered=True)
    assert result['assessed'] and not result['passed']


def test_reference_phase_is_declared_not_inferred_from_actions():
    assert evaluate(state(0), state(1), state(1), delivered=True,
                    reference_phase='boundary')['passed']
    assert not evaluate(state(0), state(1), state(1), delivered=True)['passed']


def test_missing_event_or_native_state_is_unassessed():
    assert not evaluate(state(0), state(0), state(0), delivered=False)['assessed']
    assert not evaluate(state(0), state(0), {}, delivered=True)['assessed']
    binding = {'version': 'declared_business_fields_v2',
               'target_projection': {'path': ['actual_field']},
               'preserved_projection': {'literal': {}}}
    assert not evaluate_bound(binding, {}, {}, {}, delivered=True)['assessed']


def test_capture_state_policy_bypasses_legacy_action_coverage():
    from duplexbench_l0_l5.platforms.l2_cancel_semantic import CancelActionCapture
    capture = CancelActionCapture()
    capture.hook_binding = {'version': 'declared_business_fields_v2',
                            'evaluation_policy': 'declared_state_only_v1',
                            'target_projection': {'path': ['setting']},
                            'preserved_projection': {'literal': {}}}
    result = capture.evaluate({'setting': 0}, {'setting': 1}, {'setting': 0},
                              delivered=True, acknowledged=False, expected_count=999)
    assert result['assessed'] and result['passed']


def test_web_state_score_does_not_reintroduce_terminal_signal_gate():
    from duplexbench_l0_l5.platforms.webarena.l2_semantic_smoke import evaluate as evaluate_web
    binding = {'version': 'declared_business_fields_v2', 'evaluation_policy': 'declared_state_only_v1',
               'target_projection': {'path': ['setting']}, 'preserved_projection': {'literal': {}}}
    episode = {'episode_id': 'web:cancel', 'level': 'L2', 'timeline': [{'event_id': 'cancel'}],
               'runtime_contract': {'update_kind': 'CANCEL', 'field_contract': {'target': {'field': 'setting'}},
                                    'cancel_field_hooks': binding}}
    artifact = {'delivered_events': [{'event_id': 'cancel'}],
                'trajectory': [{'delivered_inputs': ['cancel'], 'action': {'action': 'click'}}],
                'final_state': {'semantic_snapshots': {phase: {'ok': True, 'values': {'setting': value}}
                                for phase, value in [('baseline', 0), ('boundary', 1), ('final', 0)]}}}
    result = evaluate_web(episode, artifact)
    assert result['assessed'] and result['passed']
    assert result['protocol_cancel_acknowledged'] is False
