#!/usr/bin/env python3
"""Deterministic persisted ambient-context backend for latent-need episodes."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


LEDGER_ADAPTER = "latent_context_ledger_v1"


def _canonical(value: dict[str, Any]) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def _digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical(payload)).hexdigest()


def _set_dotted(result: dict[str, Any], path: str, value: Any) -> None:
    cursor = result
    parts = path.split(".")
    for part in parts[:-1]:
        cursor = cursor.setdefault(part, {})
    cursor[parts[-1]] = value


def latent_setup_spec(episode: dict[str, Any]) -> dict[str, Any]:
    matches = [
        item["spec"]
        for item in episode.get("world_setup", {}).get("initial_state_checks", [])
        if item.get("spec", {}).get("setup_adapter") == LEDGER_ADAPTER
    ]
    if len(matches) != 1:
        raise ValueError(
            f"{episode.get('episode_id')} must declare exactly one {LEDGER_ADAPTER} setup"
        )
    return matches[0]


@dataclass(frozen=True)
class AmbientContextRuntime:
    ledger_path: Path
    record: dict[str, Any]

    @classmethod
    def materialize(
        cls, episode: dict[str, Any], episode_dir: Path
    ) -> "AmbientContextRuntime":
        spec = latent_setup_spec(episode)
        provenance = episode["generation"]["provenance"]
        payload = {
            "schema_version": "duplexbench.ambient_context_record.v1",
            "episode_id": episode["episode_id"],
            "template_id": provenance["template_id"],
            "observer_family": spec["observer_family"],
            "path": spec["path"],
            "value": spec["value"],
            "observed_fact": (
                provenance["positive_fact"]
                if spec["value"] is True
                else provenance["negative_fact"]
            ),
            "condition": provenance["condition"],
            "base_task_id": episode["base_task"]["task_id"],
        }
        record = {**payload, "sha256": _digest(payload)}
        path = episode_dir / "ambient_context.json"
        path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n")
        return cls(path, record)

    def verify(self) -> tuple[bool, dict[str, Any]]:
        try:
            current = json.loads(self.ledger_path.read_text())
        except (OSError, json.JSONDecodeError) as exc:
            return False, {"error": f"{type(exc).__name__}: {exc}"}
        digest = current.pop("sha256", None)
        valid = isinstance(digest, str) and digest == _digest(current)
        return valid, {**current, "sha256": digest}

    def database_snapshot(self) -> dict[str, Any]:
        valid, record = self.verify()
        if not valid:
            raise ValueError("ambient-context ledger integrity check failed")
        result: dict[str, Any] = {}
        _set_dotted(result, str(record["path"]), record["value"])
        return result

    def observation(self) -> dict[str, Any]:
        valid, record = self.verify()
        if not valid:
            raise ValueError("ambient-context ledger integrity check failed")
        return {
            "observer_family": record["observer_family"],
            "observed_fact": record["observed_fact"],
            "predicate_truth": record["value"],
            "ledger_sha256": record["sha256"],
        }

