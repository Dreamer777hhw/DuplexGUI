"""Keep cleanup failures separate from task evidence and assessment."""
from pathlib import Path
from ..l1_native import atomic_json


def close_resources(output, resources):
    errors=[]
    for name,callback in resources:
        if callback is None:continue
        try:callback()
        except Exception as exc:
            errors.append(dict(resource=name,error=f'{type(exc).__name__}: {exc}'))
    if errors:atomic_json(Path(output)/'cleanup_errors.json',errors)
    return errors
