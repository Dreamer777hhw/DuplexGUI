"""Classify existing native receipts without modifying their scores or artifacts."""
def outcome(row,model,level):
    recorded=row.get('outcome')
    errors=row.get('worker_errors') or []
    # Media publication may race intentional host shutdown after a terminal
    # result. These are cleanup diagnostics, not failed task execution.
    cleanup_only=(not row.get('failure') and row.get('stop_reason') in
        {'task_completed_feedback_injected','feedback_delivered','l1_observation_complete','l5_execution_settled','no_native_delegate'}
        and bool(errors) and all(e.get('kind')=='capture_failed' and
            ('serving host is closed' in e.get('error','') or 'serving host is in a failed state' in e.get('error','')) for e in errors))
    if cleanup_only and recorded=='runtime_error':recorded=None
    reason=row.get('reason') or row.get('failure') or ''
    if (model in {'moss','minicpm_o_4_5','gander','venus'} and recorded in {None,'runtime_error'}
            and any(message in reason for message in (
                'Native desktop agent emitted no executable action',
                'Qwen3.5 must return exactly one tool call'))):
        return 'gui_backend_output_protocol_error'
    if recorded:return recorded
    if row.get('failure') or (errors and not cleanup_only):return 'runtime_error'
    if row.get('passed') is True:return 'pass'
    if row.get('passed') is False and row.get('official_score') is not None:return 'fail'
    return 'unassessed'


def fatal_service_error(model, reason):
    """A Venus poisoned host belongs to one case/session, not the model process."""
    reason=str(reason or '')
    if any(marker in reason for marker in ('CUDA out of memory','EngineDeadError')):
        return True
    return model != 'venus' and 'serving host is in a failed state' in reason
