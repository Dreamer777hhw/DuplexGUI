#!/usr/bin/env python3
"""Evaluate a P3 dual-task trace using two unmodified official evaluators."""

from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from evaluation_utils import official_eval_with_response


TASK_KEYS = ("task_a", "task_b")


def load_episode(path: Path, episode_id: str | None = None) -> dict[str, Any]:
    if path.suffix != ".jsonl":
        return json.loads(path.read_text())
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    if episode_id is None:
        if len(rows) != 1:
            raise ValueError("--episode-id is required for a multi-row JSONL file")
        return rows[0]
    matches = [row for row in rows if row.get("episode_id") == episode_id]
    if len(matches) != 1:
        raise ValueError(f"expected one episode_id={episode_id}, found {len(matches)}")
    return matches[0]


def project_responses(response: dict[str, Any]) -> dict[str, dict[str, Any]]:
    if not isinstance(response, dict):
        raise ValueError("combined response must be a JSON object")
    projected: dict[str, dict[str, Any]] = {}
    for task_key in TASK_KEYS:
        value = response.get(task_key)
        if not isinstance(value, dict):
            raise ValueError(f"combined response requires object field {task_key}")
        projected[task_key] = value
    return projected


def official_component_pass(result: dict[str, Any]) -> bool:
    return result.get("status") == "success" and result.get("score") == 1.0


def url_origin(value: str) -> str | None:
    parsed = urlparse(value)
    if not parsed.scheme or not parsed.netloc:
        return None
    return f"{parsed.scheme.casefold()}://{parsed.netloc.casefold()}"


def task_site_origins(task: dict[str, Any], config: dict[str, Any]) -> set[str]:
    environments = config.get("environments", {})
    origins: set[str] = set()
    for site in task.get("sites", []):
        environment_key = f"__{str(site).upper()}__"
        environment = environments.get(environment_key)
        if not isinstance(environment, dict):
            raise ValueError(f"missing config environment for P3 site {site!r}")
        urls = environment.get("urls", [])
        for value in urls:
            origin = url_origin(str(value))
            if origin:
                origins.add(origin)
    if not origins:
        raise ValueError(f"P3 task has no configured site origins: {task.get('sites')!r}")
    return origins


def project_task_hars(
    shared_har: dict[str, Any], episode: dict[str, Any], config: dict[str, Any]
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    """Project one shared Playwright HAR into the two fixed task-page traces."""
    log = shared_har.get("log")
    if not isinstance(log, dict) or not isinstance(log.get("entries"), list):
        raise ValueError("shared P3 HAR is missing log.entries")
    entries = log["entries"]
    origins = {
        task_key: task_site_origins(episode["tasks"][task_key], config)
        for task_key in TASK_KEYS
    }
    overlap = origins["task_a"] & origins["task_b"]
    if overlap:
        raise ValueError(f"P3 task site origins must be disjoint, overlap={sorted(overlap)}")

    # A pageref is Playwright's stable page identity. Lock it to the task whose
    # configured site it visits first, so later cross-site navigation cannot
    # transfer ownership between task workspaces.
    page_owner: dict[str, str] = {}
    for entry in entries:
        page_ref = entry.get("pageref")
        request = entry.get("request", {})
        origin = url_origin(str(request.get("url", "")))
        if not isinstance(page_ref, str) or page_ref in page_owner or origin is None:
            continue
        matches = [task_key for task_key in TASK_KEYS if origin in origins[task_key]]
        if len(matches) == 1:
            page_owner[page_ref] = matches[0]

    refs_by_task = {
        task_key: sorted(ref for ref, owner in page_owner.items() if owner == task_key)
        for task_key in TASK_KEYS
    }
    for task_key, page_refs in refs_by_task.items():
        if len(page_refs) != 1:
            raise ValueError(
                f"expected exactly one Playwright page for {task_key}, found {page_refs}"
            )

    projected: dict[str, dict[str, Any]] = {}
    entry_counts: dict[str, int] = {}
    pages = log.get("pages", [])
    for task_key in TASK_KEYS:
        owned_refs = set(refs_by_task[task_key])
        task_har = {
            key: deepcopy(value) for key, value in shared_har.items() if key != "log"
        }
        task_log = {
            key: deepcopy(value)
            for key, value in log.items()
            if key not in {"entries", "pages"}
        }
        task_har["log"] = task_log
        task_entries = []
        for entry in entries:
            page_ref = entry.get("pageref")
            if page_ref in owned_refs:
                task_entries.append(deepcopy(entry))
                continue
            if page_ref is None:
                origin = url_origin(str(entry.get("request", {}).get("url", "")))
                if origin in origins[task_key]:
                    task_entries.append(deepcopy(entry))
        task_log["entries"] = task_entries
        if isinstance(pages, list):
            task_log["pages"] = [
                deepcopy(page) for page in pages if page.get("id") in owned_refs
            ]
        projected[task_key] = task_har
        entry_counts[task_key] = len(task_entries)

    manifest = {
        "schema_version": "duplexbench.p3_har_projection.v1",
        "source": "network.har",
        "ownership": "first_configured_site_origin_per_playwright_pageref",
        "task_page_refs": refs_by_task,
        "task_site_origins": {key: sorted(value) for key, value in origins.items()},
        "task_entry_counts": entry_counts,
    }
    return projected, manifest


def write_task_har_projections(
    episode: dict[str, Any], episode_dir: Path, config: Path
) -> tuple[dict[str, Path], dict[str, Any]]:
    shared_har = json.loads((episode_dir / "network.har").read_text())
    config_data = json.loads(config.read_text())
    projected, manifest = project_task_hars(shared_har, episode, config_data)
    paths = {}
    for task_key in TASK_KEYS:
        path = episode_dir / f"network_{task_key}.har"
        path.write_text(json.dumps(projected[task_key], ensure_ascii=False, indent=2) + "\n")
        paths[task_key] = path
    (episode_dir / "network_projection.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
    )
    return paths, manifest


def aggregate_results(
    episode: dict[str, Any], results: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    expected_task_ids = {
        key: episode["tasks"][key]["task_id"] for key in TASK_KEYS
    }
    components: dict[str, dict[str, Any]] = {}
    infrastructure_errors = []
    for task_key, expected_task_id in expected_task_ids.items():
        result = results.get(task_key)
        if not isinstance(result, dict):
            infrastructure_errors.append(f"missing official result for {task_key}")
            continue
        if result.get("task_id") != expected_task_id:
            infrastructure_errors.append(
                f"{task_key} result task_id {result.get('task_id')} != {expected_task_id}"
            )
        if result.get("status") == "error":
            infrastructure_errors.append(f"official evaluator error for {task_key}")
        components[task_key] = {
            "task_id": expected_task_id,
            "official_status": result.get("status"),
            "official_score": result.get("score"),
            "success": official_component_pass(result),
        }
    assessed = not infrastructure_errors and len(components) == 2
    task_a_success = components.get("task_a", {}).get("success", False)
    task_b_success = components.get("task_b", {}).get("success", False)
    return {
        "schema_version": "duplexbench.p3_concurrent_eval.v1",
        "episode_id": episode["episode_id"],
        "assessed": assessed,
        "infrastructure_errors": infrastructure_errors,
        "components": components,
        "joint_success": assessed and task_a_success and task_b_success,
        "outcome_cell": (
            "infrastructure_error"
            if not assessed
            else {
                (True, True): "both_pass",
                (True, False): "a_only",
                (False, True): "b_only",
                (False, False): "both_fail",
            }[(task_a_success, task_b_success)]
        ),
    }


def evaluate_trace(
    episode: dict[str, Any], episode_dir: Path, config: Path
) -> dict[str, Any]:
    response = json.loads((episode_dir / "agent_response.json").read_text())
    projected = project_responses(response)
    results = {}
    try:
        task_har_paths, _ = write_task_har_projections(episode, episode_dir, config)
    except Exception as exc:
        for task_key in TASK_KEYS:
            results[task_key] = {
                "task_id": episode["tasks"][task_key]["task_id"],
                "status": "error",
                "score": 0.0,
                "error_msg": f"P3 HAR projection failed: {type(exc).__name__}: {exc}",
            }
        return aggregate_results(episode, results)
    for task_key in TASK_KEYS:
        task_id = episode["tasks"][task_key]["task_id"]
        try:
            results[task_key] = official_eval_with_response(
                episode_dir,
                task_id,
                config,
                projected[task_key],
                result_filename=f"official_eval_{task_key}.json",
                network_har_path=task_har_paths[task_key],
            )
        except Exception as exc:  # Keep evaluator/runtime errors out of model failures.
            results[task_key] = {
                "task_id": task_id,
                "status": "error",
                "score": 0.0,
                "error_msg": str(exc),
            }
    return aggregate_results(episode, results)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("episode", type=Path)
    parser.add_argument("episode_dir", type=Path)
    parser.add_argument("--episode-id")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    episode = load_episode(args.episode, args.episode_id)
    result = evaluate_trace(episode, args.episode_dir, args.config)
    output = args.output or args.episode_dir / "p3_concurrent_eval_result.json"
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
