"""Evaluate local VM state in place, then restore the continuation snapshot."""
import copy
import ast
import tempfile
import time
import shutil
from pathlib import Path
from urllib.parse import urlparse

from .qemu_state import qmp, snapshot, snapshot_job


class RollbackRestoreError(RuntimeError):
    """The model must not continue after a failed VM restoration."""


def supports_local_file_evaluator(evaluator):
    """Admit file getters and local GUI-only postconfig, without task IDs."""
    results = evaluator.get('result', [])
    results = results if isinstance(results, list) else [results]
    if not results or any(not isinstance(r, dict) or r.get('type') != 'vm_file' for r in results):
        return False
    for step in evaluator.get('postconfig', []):
        kind = step.get('type')
        if kind in {'sleep', 'activate_window', 'close_window'}:
            continue
        command = step.get('parameters', {}).get('command')
        if kind != 'execute' or not isinstance(command, list) or len(command) != 3:
            return False
        if command[0] not in {'python', 'python3'} or command[1] != '-c':
            return False
        try:
            tree = ast.parse(command[2])
        except (SyntaxError, TypeError):
            return False
        for node in ast.walk(tree):
            if isinstance(node, ast.Import) and any(a.name not in {'time', 'pyautogui'} for a in node.names):
                return False
            if isinstance(node, (ast.ImportFrom, ast.Assign, ast.FunctionDef, ast.ClassDef)):
                return False
            if isinstance(node, ast.Call):
                f = node.func
                if not isinstance(f, ast.Attribute) or not isinstance(f.value, ast.Name):
                    return False
                if f.value.id == 'time' and f.attr == 'sleep':
                    continue
                if f.value.id != 'pyautogui' or f.attr not in {'hotkey', 'press', 'write', 'typewrite', 'click', 'doubleClick'}:
                    return False
    return True


def restore(env, tag, devices):
    container = env.provider.container
    if qmp(container, 'query-status')['status'] == 'running':
        qmp(container, 'stop')
    snapshot_job(container, 'snapshot-load', tag, devices)
    qmp(container, 'cont')
    env.provider._wait_for_vm_ready(timeout=120)


def seed_expected_cloud_files(env, evaluator, destination):
    """Reuse original reference fixtures, never previously scored VM files."""
    def visit(node):
        if isinstance(node, list):
            for value in node:
                visit(value)
        elif isinstance(node, dict):
            if node.get('type') == 'cloud_file':
                paths = node.get('path', [])
                dests = node.get('dest', [])
                paths = paths if isinstance(paths, list) else [paths]
                dests = dests if isinstance(dests, list) else [dests]
                for url, dest in zip(paths, dests):
                    # Native fixture URLs encode the source task directory.
                    # Use their original basename rather than a mutable VM
                    # result file that might share the evaluator dest name.
                    parsed = urlparse(url)
                    if parsed.hostname != 'huggingface.co' or '/ubuntu_osworld_file_cache/resolve/' not in parsed.path:
                        continue
                    parts = Path(parsed.path).parts
                    if len(parts) < 2 or not dest:
                        continue
                    source = Path.cwd() / 'cache' / parts[-2] / parts[-1]
                    if source.is_file() and source.stat().st_size:
                        target = Path(destination) / dest
                        target.parent.mkdir(parents=True, exist_ok=True)
                        if source.resolve() != target.resolve():
                            shutil.copyfile(source, target)
            else:
                for value in node.values():
                    visit(value)
    visit(evaluator.get('expected', {}))


def evaluate(env, evaluator, evidence, official_evaluate):
    state = evidence['isolated_snapshot']
    container = env.provider.container
    tag = 'duplex_evaluation_continuation'
    timing = {}
    start = time.monotonic()
    devices = snapshot(container, tag)
    timing['capture_continuation_s'] = time.monotonic() - start
    try:
        start = time.monotonic()
        restore(env, state['tag'], state['devices'])
        timing['restore_candidate_s'] = time.monotonic() - start
        # Native getters may write host-side caches and mutate evaluator
        # attributes. Keep these separate even though the VM is shared.
        with tempfile.TemporaryDirectory(prefix='duplex-os-rollback-eval-') as cache:
            seed_expected_cloud_files(env, evaluator, cache)
            evaluation_env = copy.copy(env)
            evaluation_env.setup_controller = copy.copy(env.setup_controller)
            evaluation_env.setup_controller.cache_dir = cache
            evaluation_env.cache_dir = cache
            evaluation_env.cache_dir_base = cache
            evaluation_env.action_history = copy.deepcopy(env.action_history)
            start = time.monotonic()
            score = official_evaluate(evaluation_env, evaluator, run_postconfig=True)
            timing['native_evaluation_s'] = time.monotonic() - start
    finally:
        start = time.monotonic()
        try:
            restore(env, tag, devices)
        except Exception as exc:
            raise RollbackRestoreError('Cannot restore model continuation state') from exc
        timing['restore_continuation_s'] = time.monotonic() - start
    return {'assessed': True, 'success': score == 1.0, 'official_score': score,
            'evaluation_transport': 'inplace_qemu_snapshot_rollback',
            'official_postconfig_executed': True, 'snapshot_tag': state['tag'],
            'rollback_restored': True, 'timing': timing}
