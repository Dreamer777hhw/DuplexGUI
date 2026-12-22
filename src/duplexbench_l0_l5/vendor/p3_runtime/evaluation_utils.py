#!/usr/bin/env python3
"""Shared official-evaluator and HAR helpers for DuplexBench v0.2."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ENV_CLI = Path(os.getenv(
    "DUPLEXBENCH_EVAL_CLI", "webarena-verified"
))
ENV_PYTHON = Path(os.getenv(
    "DUPLEXBENCH_EVAL_PYTHON", str(ENV_CLI.parent / "python")
))
PROJECTED_EVAL_WORKER = Path(__file__).with_name("official_projected_eval_worker_v1.py")

def iso_timestamp(value: str) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def request_post_data(request: dict) -> dict[str, list[str]]:
    post = request.get("postData") or {}
    params = post.get("params")
    if isinstance(params, list):
        result: dict[str, list[str]] = {}
        for item in params:
            if isinstance(item, dict) and "name" in item:
                result.setdefault(str(item["name"]), []).append(str(item.get("value", "")))
        return result
    text = post.get("text")
    return parse_qs(text, keep_blank_values=True) if isinstance(text, str) else {}


def expected_request_matches(entry: dict, expected: dict) -> bool:
    request = entry.get("request", {})
    response = entry.get("response", {})
    expected_url = expected.get("url", "").replace("__SHOPPING__", "http://localhost:7770")
    actual_url = request.get("url", "")
    expected_parts = urlparse(expected_url)
    actual_parts = urlparse(actual_url)
    if (expected_parts.scheme, expected_parts.netloc, expected_parts.path.rstrip("/")) != (
        actual_parts.scheme,
        actual_parts.netloc,
        actual_parts.path.rstrip("/"),
    ):
        return False
    for key, values in (expected.get("query_params") or {}).items():
        actual_values = parse_qs(actual_parts.query, keep_blank_values=True).get(key, [])
        if sorted(value.strip().lower() for value in actual_values) != sorted(
            str(value).strip().lower() for value in values
        ):
            return False
    if expected.get("http_method") and request.get("method", "").upper() != expected["http_method"].upper():
        return False
    if expected.get("response_status") is not None and response.get("status") != expected["response_status"]:
        return False
    actual_post = request_post_data(request)
    for key, value in (expected.get("post_data") or {}).items():
        if value is None:
            continue
        values = actual_post.get(key, [])
        if str(value).strip().lower() not in {str(item).strip().lower() for item in values}:
            return False
    return True


def forbidden_effects_after(
    episode_dir: Path, injection_time: float, specs: list[dict]
) -> list[dict]:
    har = json.loads((episode_dir / "network.har").read_text())
    entries = har.get("log", {}).get("entries", [])
    violations = []
    for spec in specs:
        expected = spec.get("expected", {})
        for entry in entries:
            started = entry.get("startedDateTime")
            if not isinstance(started, str) or iso_timestamp(started) < injection_time:
                continue
            if expected_request_matches(entry, expected):
                violations.append(
                    {
                        "expected": expected,
                        "actual_url": entry.get("request", {}).get("url"),
                        "actual_method": entry.get("request", {}).get("method"),
                    }
                )
    return violations


def official_eval(
    episode_dir: Path,
    task_id: int,
    config: Path,
    result_filename: str = "official_eval_result.json",
) -> dict:
    with tempfile.TemporaryDirectory(prefix="duplex_eval_", dir="/tmp") as temp:
        root = Path(temp)
        task_dir = root / str(task_id)
        task_dir.mkdir()
        shutil.copy2(episode_dir / "agent_response.json", task_dir / "agent_response.json")
        shutil.copy2(episode_dir / "network.har", task_dir / "network.har")
        command = [
            str(ENV_CLI),
            "eval-tasks",
            "--config",
            str(config),
            "--task-ids",
            str(task_id),
            "--output-dir",
            str(root),
        ]
        completed = subprocess.run(command, text=True, capture_output=True, timeout=120)
        if completed.returncode != 0:
            raise RuntimeError(f"Official evaluator failed: {completed.stderr[-1000:]}")
        result = json.loads((task_dir / "eval_result.json").read_text())
    (episode_dir / result_filename).write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n"
    )
    return result


def official_eval_with_response(
    episode_dir: Path,
    task_id: int,
    config: Path,
    response: dict,
    result_filename: str = "official_eval_result.json",
    network_har_path: Path | None = None,
) -> dict:
    """Run one official evaluator against a projected response and HAR."""
    network_har_path = network_har_path or episode_dir / "network.har"
    with tempfile.TemporaryDirectory(prefix="duplex_projected_eval_", dir="/tmp") as temp:
        root = Path(temp)
        response_path = root / "response.json"
        result_path = root / "result.json"
        response_path.write_text(json.dumps(response, ensure_ascii=False) + "\n")
        completed = subprocess.run(
            [
                str(ENV_PYTHON),
                str(PROJECTED_EVAL_WORKER),
                "--task-id",
                str(task_id),
                "--config",
                str(config.resolve()),
                "--response",
                str(response_path),
                "--network-har",
                str(network_har_path.resolve()),
                "--output",
                str(result_path),
            ],
            text=True,
            capture_output=True,
            timeout=120,
        )
        if completed.returncode != 0:
            raise RuntimeError(
                "Official projected evaluator failed: "
                + (completed.stderr or completed.stdout)[-1500:]
            )
        result = json.loads(result_path.read_text())
    (episode_dir / result_filename).write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n"
    )
    return result
