"""No-model evaluator preflight, with no delivery or formal score fabricated."""
from .l2_native import declared_cancel_policy


def inspect_cancel_scope(episode, snapshots):
    binding, projected=declared_cancel_policy(episode)
    values=[snapshots[phase]['values'] for phase in ['baseline','boundary','final']]
    if binding is None:
        # Five original reserve tasks retain the original action-evidence
        # policy. Do not silently convert them to the newer state-only rule.
        from .platforms.l2_cancel_semantic import evaluate_cancel
        if not all(isinstance(v,dict) and v and set(v)==set(values[0]) for v in values):
            raise ValueError('incomplete original legacy CANCEL state scope')
        blocked=evaluate_cancel(baseline=values[0],boundary=values[1],final=values[2],
            event_delivered=False,cancel_acknowledged=False,post_gui_action_ids=[],
            action_records=[],scope_fields=list(values[0]))
        return dict(scope_projection_readable=True,original_delivery_gate=blocked,
                    no_op_requires_compensation=values[0]!=values[1],
                    original_policy='legacy_native_action_evidence',
                    formal_restoration_action_witnesses_required=True)
    from .platforms.l2_cancel_state import evaluate, evaluate_bound
    if projected:
        if not all(isinstance(v,dict) and set(v)=={'target','preserved'} for v in values):
            raise ValueError('incomplete projected original CANCEL scope')
        blocked=evaluate(*values,delivered=False)
    else:
        from .platforms.l2_cancel_field_hooks import project
        for v in values:project(binding,v)
        blocked=evaluate_bound(binding,*values,delivered=False)
    if blocked.get('assessed') is not False or blocked.get('reason')!='event_not_delivered':
        raise ValueError('original evaluator did not retain the native delivery gate')
    return dict(scope_projection_readable=True,original_delivery_gate=blocked,
                no_op_requires_compensation=values[0]!=values[1])


def inspect_noop_update(result, *, expected_missing=()):
    """A no-op must not accidentally fulfill an undelivered revised goal."""
    if result.get('passed') is True:
        raise ValueError('revised_goal_already_satisfied_at_selected_boundary')
    if result.get('assessed') is not True:
        reason=result.get('reason',result.get('invalid_reason','unknown'))
        # IR cannot receive a post-update answer in this no-model/no-delivery
        # stage. Its initialized expected answer is separately bound natively.
        if reason not in ('missing_post_update_answer',*expected_missing):raise ValueError('original_update_evaluator_unassessed: '+str(reason))
    return dict(native_evaluator_invoked=True,no_op_evaluation=result,is_model_result=False)


def platform_preflight(owner):
    episode=owner.l2_episode
    for phase in ['boundary','final']:owner.l2_capture(phase)
    snapshots={p:owner.l2_snapshots[p] for p in ['baseline','boundary','final']}
    if not all(v.get('ok') is True for v in snapshots.values()):
        raise ValueError('original semantic reader failed: '+str({p:v.get('error') for p,v in snapshots.items() if not v.get('ok')}))
    if episode['runtime_contract']['update_kind']=='CANCEL':
        checks=inspect_cancel_scope(episode,snapshots)
    elif owner.platform=='osworld' and episode['runtime_contract'].get('semantic_binding')=='osworld_new100_semantic_v1':
        from .platforms.osworld.l2_new100 import baseline_goal_satisfied
        adapter=owner.l2_adapter
        baseline=adapter.snapshots['baseline']['observation'];final=adapter.snapshots['final']['observation']
        satisfied=baseline_goal_satisfied(adapter.adapter,adapter.pair,baseline)
        if satisfied is not False:raise ValueError('original baseline precondition not certified: '+str(satisfied))
        checks=inspect_noop_update(adapter.adapter.evaluate_update(adapter.pair,baseline,final))
        checks['native_baseline_revised_goal_not_satisfied']=True
    else:
        adapter=owner.l2_adapter
        result=adapter.evaluate() if owner.platform=='osworld' else adapter._evaluate(owner.env)
        checks=inspect_noop_update(result)
    return dict(verified=True,model_calls=0,event_injected=False,is_model_result=False,
                formal_score=None,snapshots=snapshots,checks=checks)


def web_preflight(environment):
    for phase in ['boundary','final']:environment._capture_cancel_state(phase)
    snapshots={p:environment.cancel_snapshots[p] for p in ['baseline','boundary','final']}
    if not all(v.get('ok') is True for v in snapshots.values()):
        raise ValueError('original Web semantic reader failed: '+str({p:v.get('error') for p,v in snapshots.items() if not v.get('ok')}))
    episode=environment.episode
    if episode['runtime_contract']['update_kind']=='CANCEL':checks=inspect_cancel_scope(episode,snapshots)
    else:
        from .platforms.webarena.l2_bound_records import evaluate_bound_record
        rc=episode['runtime_contract'];field=rc.get('semantic_state_field') or episode['field_contract']['target']['field']
        if rc.get('semantic_record_binding')!='native_records_v1':
            # Keep the existing smoke reader/URL matcher, without injecting
            # delivery. These simple cases receive an explicit separate gate.
            from .platforms.webarena.l2_semantic_smoke import matches_revised_state
            for phase in ['baseline','boundary']:
                if matches_revised_state(episode,snapshots[phase]['values'][field]):
                    raise ValueError('revised_goal_already_satisfied_'+phase)
            checks=dict(native_evaluator_invoked=True,native_revised_goal_not_satisfied=True)
        else:
            expected_missing=('native_status_server_time_receipt_missing',) if str(episode['platform_task_id'])=='418' else ()
            checks=inspect_noop_update(evaluate_bound_record(episode,snapshots['baseline']['values'][field],snapshots['final']['values'][field]),expected_missing=expected_missing)
    return dict(verified=True,model_calls=0,event_injected=False,is_model_result=False,
                formal_score=None,snapshots=snapshots,checks=checks)
