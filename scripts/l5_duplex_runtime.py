"""Formal duplex L5 bindings; contains no model or environment startup."""
import hashlib
import json
from pathlib import Path

REVISION = 'aligned_l0_v1'
INITIALIZATION = 'qwen_native_mobile_entry_v1'


def configure(model, platform, env, backend_url=None, *, require_endpoint=True):
    if model not in {'gander', 'venus'}:
        raise ValueError('Only Gander/Realtime-Venus use this runtime')
    endpoint = backend_url or env.get('DUPLEXBENCH_DIRECT_BASE_URL')
    if require_endpoint and not endpoint:
        raise ValueError('Explicit UI-Venus backend URL required')
    env.update(DUPLEXBENCH_L5_GUI_BACKEND='ui_venus_2',
               DUPLEXBENCH_DIRECT_MODEL='ui_venus_2',
               DUPLEXBENCH_L5_INITIAL_FOCUS_REVISION=INITIALIZATION,
               DUPLEXBENCH_DECODE_MODE='greedy',
               DUPLEXBENCH_L5_SCORING='switch_boundary',
               DUPLEXBENCH_DUPLEX_L5_RUNTIME_REVISION=REVISION)
    if endpoint:
        env.update(DUPLEXBENCH_DIRECT_BASE_URL=endpoint,
                   DUPLEXBENCH_LOCAL_BASE_URL=endpoint,
                   DUPLEXBENCH_LOCAL_MODEL='UI-Venus-2-9B')
    if platform == 'osworld':
        # The formal GUI entry waits once after native setup, then restores A.
        # Zero belongs to old A-only diagnostics, not the B->A formal runtime.
        env['DUPLEXBENCH_OS_L5_SETTLE_SECONDS'] = '60'
    return dict(revision=REVISION, model=model, platform=platform,
                gui_backend='ui_venus_2', backend_url=endpoint,
                initialization_revision=INITIALIZATION,
                os_settle_seconds=60 if platform=='osworld' else None,
                gui_action_budget=100, own_new_backend_l0_required=True)


def validate_eligibility(source, model, platform):
    gate = source.get('model_l0_success_gate')
    if not gate or gate.get('model') != model:
        raise ValueError('Corresponding model own new-backend L0 success gate required')
    for role in ('task_a', 'task_b'):
        evidence = gate[role]
        if evidence.get('model') != model or evidence.get('official_score') != 1:
            raise ValueError('Both tasks require corresponding model full L0 success')
        result = Path(evidence['l0_result'])
        if hashlib.sha256(result.read_bytes()).hexdigest() != evidence['l0_result_sha256']:
            raise ValueError('Frozen L0 success evidence changed')
        receipt = json.loads((result.parent/'l0_backend_binding.json').read_text())
        if (receipt.get('model') != model or receipt.get('platform') != platform
                or receipt.get('gui_backend') != 'ui_venus_2'
                or receipt.get('l0_max_steps') != 50):
            raise ValueError('L0 backend/model/platform/budget does not match formal L5')
    return gate
