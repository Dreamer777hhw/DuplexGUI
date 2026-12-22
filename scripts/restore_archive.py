"""Use the full experiment checkout and its original runtime for archive-backed resets."""
from functools import lru_cache
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@lru_cache(maxsize=5)
def manifest(path):
    return json.loads(path.read_text())


def archived_cell(root, row, config, cell_file=None):
    """Read one supplied cell or resolve the admitted manifest, never a sample by arbitrary path."""
    index = root / 'artifacts'
    sources = [index / 'chunk_timing_20261126/fdb_v3_l34_positive/inputs' / model / 'manifest.json'
               for model in ('moss', 'minicpm_o_4_5', 'venus', 'gander')]
    sources.append(index / 'chunk_timing_20261125/l34_admitted_inputs_20261125/moss/manifest.json')
    for path in ([cell_file] if cell_file else sources):
        if not path.is_file():
            continue
        data = manifest(path)
        for cell in ([data] if cell_file else data['cells']):
            source = cell['source']
            if cell['level'] + ':' + source['sample_id'] != row['id']:
                continue
            if (source['input_sha256'] != config['input_sha256']
                    or source['platform'] != row['platform']
                    or str(source['task_id']) != row['task_id']
                    or source['condition'] != row['condition']
                    or source['instruction'] != row['instruction']
                    or cell['task_text'] != config['task_text']):
                raise ValueError('Archive identity does not match the public record')
            if (digest(source['input_file']) != source['input_sha256']
                    or digest(source['frames'][-1]['image']) != config['observation_sha256']):
                raise ValueError('Original input or checkpoint has changed')
            return cell
    raise ValueError('No matching admitted archive record')


def session(root, cell, episode, output):
    """Resolve the original worker in a fresh CLI interpreter, including its site-specific imports."""
    script = root / 'scripts/l34_execution_platform_worker.py'
    sys.path[:0] = [str(root / 'scripts'), str(root / 'src')]
    os.chdir(root)
    os.environ['DUPLEXBENCH_DIRECT_MODEL'] = 'ui_venus_2'
    spec = importlib.util.spec_from_file_location('experiment_platform', script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    path = output / 'cell.json'
    path.write_text(json.dumps(cell, ensure_ascii=False))
    episode['execution_followup'] = dict(cell_file=str(path), cell_sha256=digest(path))
    return module.ExecutionPlatform(episode['base_task']['platform'], output)
