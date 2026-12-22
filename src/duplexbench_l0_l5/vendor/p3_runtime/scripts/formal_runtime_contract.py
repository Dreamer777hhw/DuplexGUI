"""Canonical platform contract shared by every formal WebArena dimension."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any


WEBARENA_FORMAL_CONTRACT = {
    "platform_adapter_family": "webarena_browsergym_v1",
    "observation_contract": "browsergym_axtree_v1",
    "browser_action_space": "browsergym_webarena_v1",
    "prompt_base_contract": "browsergym_axtree_tool_agent_v1",
}


def formal_contract_metadata(**extensions: Any) -> dict[str, Any]:
    root = Path(__file__).resolve().parent.parent
    source_paths = sorted((root / "scripts").glob("*.py")) + sorted(
        (root / "interaction_paradigms").rglob("*.py")
    )
    digest = hashlib.sha256()
    for path in source_paths:
        digest.update(str(path.relative_to(root)).encode())
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return {
        **WEBARENA_FORMAL_CONTRACT,
        "formal_source_tree_sha256": digest.hexdigest(),
        **extensions,
    }


def assert_formal_contract(metadata: dict[str, Any], *, source: str) -> None:
    mismatches = {
        key: {"expected": expected, "actual": metadata.get(key)}
        for key, expected in WEBARENA_FORMAL_CONTRACT.items()
        if metadata.get(key) != expected
    }
    if mismatches:
        raise ValueError(f"formal runtime contract mismatch in {source}: {mismatches}")
    required = (
        "formal_source_tree_sha256",
        "runtime_entrypoint_sha256",
        "platform_adapter_sha256",
        "platform_adapter_id",
        "model_action_space",
        "wire_api",
        "max_output_tokens",
    )
    missing = [key for key in required if metadata.get(key) in (None, "")]
    if missing:
        raise ValueError(
            f"formal runtime evidence missing in {source}: {missing}"
        )


def file_sha256(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
