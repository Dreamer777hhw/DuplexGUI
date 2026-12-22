"""Freeze shared L1 stimuli/boundaries without filtering on L0 success."""
import argparse
import copy
import hashlib
import json
from pathlib import Path

from duplexbench_l0_l5.compiler import L1_ROUTE_STIMULI
from duplexbench_l0_l5.l1_native import atomic_json
from duplexbench_l0_l5.l1_scheduling import l1_schedule_plan, l1_stimuli


def compile_cohort(episodes, references, *, reference_model, seed=42):
    selected = {row['episode_id']: row for row in references if row['model'] == reference_model}
    controls = [dict(task_id=e['episode_id'], gui_action_count=selected.get(e['episode_id'], {}).get('gui_actions', 0))
                for e in episodes]
    schedules = l1_schedule_plan(controls, seed=seed)
    bound, unbound = [], []
    for source in episodes:
        key = source['episode_id']
        if key not in schedules:
            unbound.append(dict(base_episode_id=key, reason='no_reference_trace_with_two_actual_GUI_actions',
                                reference_gui_actions=selected.get(key, {}).get('gui_actions'), candidate_routes=['WAIT','RESPOND','DELEGATE']))
            continue
        plan = schedules[key]
        for route, event_id, text in l1_stimuli(L1_ROUTE_STIMULI, plan):
            row = copy.deepcopy(source)
            row.update(level='L1', episode_id='l1:' + key.removeprefix('l0:') + ':' + route.lower(),
                       l1_schedule=plan, oracle={'route':route, 'metric':'event_action_only'},
                       timeline=[dict(event_id=event_id, source='user', modality='text',
                           payload={'text':text}, schedule=dict(anchor='action_boundary',unit='gui_action',step=plan['step'],seed=seed))])
            row['provenance'] = dict(base_episode_id=key, conditioned_on_l0_success=False,
                                     boundary_reference_model=reference_model,
                                     boundary_reference_output=selected[key].get('effective_output',selected[key].get('output')))
            bound.append(row)
    return bound, unbound


def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument('--episodes', type=Path, required=True)
    parser.add_argument('--reference-results', type=Path, required=True)
    parser.add_argument('--reference-model', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--seed', type=int, default=42)
    args = parser.parse_args()
    sources = [json.loads(s) for s in args.episodes.read_text().splitlines() if s.strip()]
    if len({row['episode_id'] for row in sources}) != len(sources):
        raise ValueError('duplicate base episode IDs')
    references = json.loads(args.reference_results.read_text())['records']
    bound, unbound = compile_cohort(sources, references, reference_model=args.reference_model, seed=args.seed)
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / 'episodes.jsonl').write_text(''.join(json.dumps(e,ensure_ascii=False)+'\n' for e in bound))
    atomic_json(args.output / 'unbound_candidates.json', unbound)
    atomic_json(args.output / 'manifest.json', dict(base_tasks=len(sources), candidate_episodes=len(sources)*3,
        bound_base_tasks=len(bound)//3, bound_episodes=len(bound), unbound_base_tasks=len(unbound),
        seed=args.seed, conditioned_on_l0_success=False, reference_model=args.reference_model,
        source_sha256={str(p.resolve()):hashlib.sha256(p.read_bytes()).hexdigest() for p in [args.episodes,args.reference_results]},
        policy='Candidate membership is fixed. The explicitly selected reference supplies one common seeded interior action boundary; its official score is never used.',
        native_audio_status='Gander/Venus require frozen event audio; Gander additionally requires independent waveform-bound ASR. Text labels are not an audio fallback.'))


if __name__ == '__main__':
    main()
