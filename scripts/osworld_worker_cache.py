"""Seed isolated caches with the exact immutable setup downloads already cached."""
import hashlib
import json
from pathlib import Path
import shutil
import uuid


def download_steps(example):
    """Only original, declared downloads; never evaluator-generated outputs."""
    for role, steps in [('setup', example.get('config', [])),
                        ('evaluator_postconfig', example.get('evaluator', {}).get('postconfig', []))]:
        for step in steps:
            if step.get('type') == 'download':
                yield role, step


def seed_downloads(example, cache_root, source_root):
    target=Path(cache_root)/example['id']
    sources=[Path(source_root)/example['id']]
    # Joint reset uses a new pair ID, but immutable L0 fixtures remain cached
    # under each component's original ID. Resolve those IDs from the frozen
    # configs, never by splitting the pair name or searching scored outputs.
    for config_path in example.get('duplexbench_joint', {}).get('source_configs', {}).values():
        component=json.loads(Path(config_path).read_text())
        source=Path(source_root)/component['id']
        if source not in sources:
            sources.append(source)
    copied=[]
    for role, step in download_steps(example):
        for item in step.get('parameters',{}).get('files',[]):
            name=f"{uuid.uuid5(uuid.NAMESPACE_URL,item['url'])}_{Path(item['path']).name}"
            new=target/name
            if new.exists():continue
            old=next((source/name for source in sources
                      if (source/name).is_file() and (source/name).stat().st_size>0),None)
            if old is None:continue
            target.mkdir(parents=True,exist_ok=True)
            tmp=new.with_suffix(new.suffix+'.seed_tmp')
            shutil.copy2(old,tmp);tmp.replace(new)
            copied.append(dict(role=role,source=str(old),target=str(new),size=new.stat().st_size,
                               sha256=hashlib.sha256(new.read_bytes()).hexdigest()))
    return copied
