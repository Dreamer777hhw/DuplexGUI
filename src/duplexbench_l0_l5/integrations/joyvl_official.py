"""Load the unmodified upstream HTTP-only JoyVL interaction runtime.

Frontend decisions, memory formatting and chunk boundaries remain upstream.
"""
from __future__ import annotations

import asyncio
import importlib
from pathlib import Path
import sys
import time
import types


def load_official_joyvl(source_root):
    """Load HTTP-only JoyVL without initializing the unrelated GPU engine.

    The current vLLM-Omni package initializer patches a newer vLLM engine.
    Namespace packages let Python import the original HTTP runtime files in a
    separate process without those GPU imports. No source is copied or changed.
    """
    root = Path(source_root).resolve()
    package = root / 'vllm_omni'
    if not (package / 'experimental/fullduplex/joyvl/serving/session.py').is_file():
        raise FileNotFoundError('complete official JoyVL source required')
    for name in ('vllm_omni', 'vllm_omni.experimental',
                 'vllm_omni.experimental.fullduplex'):
        directory = root.joinpath(*name.split('.'))
        if name in sys.modules:
            existing = sys.modules[name]
            if str(directory) not in getattr(existing, '__path__', []):
                raise RuntimeError('another vLLM-Omni source is already loaded')
            continue
        module = types.ModuleType(name)
        module.__path__ = [str(directory)]
        module.__package__ = name
        sys.modules[name] = module
    return importlib.import_module(
        'vllm_omni.experimental.fullduplex.joyvl.serving.session')
