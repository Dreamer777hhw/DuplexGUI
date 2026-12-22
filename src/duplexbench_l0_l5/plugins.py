import importlib
from typing import Any

def load_factory(spec: str, **kwargs: Any) -> Any:
    if ":" not in spec:
        raise ValueError("factory must be package.module:function")
    module_name, name = spec.split(":", 1)
    return getattr(importlib.import_module(module_name), name)(**kwargs)
