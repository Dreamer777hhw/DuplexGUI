"""CANCEL checks only task-declared native state, never GUI action evidence."""

POLICY = 'declared_state_only_v1'


def evaluate(baseline, boundary, final, *, delivered, reference_phase='baseline', **_ignored):
    if not delivered:
        return {'assessed': False, 'passed': False, 'reason': 'event_not_delivered'}
    if reference_phase not in {'baseline', 'boundary'}:
        return {'assessed': False, 'passed': False, 'reason': 'unsupported_cancel_reference_phase'}
    for state in (baseline, boundary, final):
        if not isinstance(state, dict) or set(state) != {'target', 'preserved'}:
            return {'assessed': False, 'passed': False, 'reason': 'incomplete_declared_state_scope'}
    reference = baseline if reference_phase == 'baseline' else boundary
    checks = {'target_matches_cancel_reference': final['target'] == reference['target'],
              'unrelated_fields_preserved': final['preserved'] == baseline['preserved']}
    return {'assessed': True, 'passed': all(checks.values()), 'checks': checks,
            'evaluation_scope': POLICY, 'reference_phase': reference_phase}


def evaluate_bound(binding, baseline, boundary, final, *, delivered, **kwargs):
    from .l2_cancel_field_hooks import project
    try:
        values = [project(binding, state) for state in (baseline, boundary, final)]
    except (KeyError, TypeError, ValueError, IndexError) as exc:
        return {'assessed': False, 'passed': False, 'reason': 'declared_native_state_unreadable: ' + str(exc)}
    return evaluate(*values, delivered=delivered, reference_phase=binding.get('reference_phase', 'baseline'), **kwargs)
