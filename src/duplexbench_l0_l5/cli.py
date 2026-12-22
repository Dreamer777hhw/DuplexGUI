from __future__ import annotations
import argparse
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from .evaluator import evaluate_episode
from .io import load_jsonl, write_json, write_jsonl
from .plugins import load_factory
from .runner import run_episode
from .l5_runtime import (TurnAgentRealtimeBridge, evaluate_l5_artifact,
                         evaluate_sustained_l5_artifact, run_l5_episode,
                         run_sustained_l5_episode)
from .transports import AudioFileTransport, CanonicalEventTransport
from .validation import validate_episode

def command_validate(args):
    rows = load_jsonl(args.episodes)
    for row in rows: validate_episode(row)
    print(json.dumps({"valid": True, "episodes": len(rows)}))

def _artifact_id(row):
    return str(row["base_task"].get("task_id")) if row["level"] == "L0" else row["episode_id"].replace("/", "_")

def _completed_entry(row, output):
    result_dir = output / _artifact_id(row)
    path = result_dir / "run.json"
    if path.is_file() and (result_dir / "run_meta.json").is_file():
        # A persisted infrastructure error is a retry marker, not a completed
        # episode.  Treating it as complete made a failed browser/VM startup
        # permanently consume the task in later recovery rounds.
        try:
            artifact = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if artifact.get("runtime_error"):
            return None
        return {"episode_id": row["episode_id"], "artifact": str(path.resolve())}
    return None

def _run_rows(args, rows):
    rows = load_jsonl(args.episodes)
    wanted = set(args.episode_ids or [])
    if wanted: rows = [row for row in rows if row["episode_id"] in wanted]
    transport = AudioFileTransport() if args.transport == "audio" else CanonicalEventTransport()
    index = []
    for row in rows:
        validate_episode(row)
        artifact_id = _artifact_id(row)
        result_dir = args.output / artifact_id
        path = result_dir / "run.json"
        # Batch jobs are intentionally resumable: a completed artifact is
        # immutable, while an incomplete episode directory is safely rerun.
        if path.is_file() and (result_dir / "run_meta.json").is_file():
            index.append({"episode_id": row["episode_id"], "artifact": str(path.resolve())})
            continue
        agent = load_factory(args.agent_factory, episode=row, output_dir=result_dir)
        environment = load_factory(args.environment_factory, episode=row, output_dir=result_dir)
        if row["level"] == "L5":
            if row.get("runtime_contract", {}).get("kind") == "l5_sustained_coordination_v1":
                artifact = run_sustained_l5_episode(
                    row, TurnAgentRealtimeBridge(agent), environment, transport,
                    max_steps=args.max_steps, seed=args.seed)
            else:
                artifact = run_l5_episode(row, TurnAgentRealtimeBridge(agent), environment,
                                          transport, max_steps=args.max_steps, seed=args.seed)
        else:
            artifact = run_episode(row, agent, environment, transport,
                                   max_steps=args.max_steps, seed=args.seed, artifact_dir=result_dir)
        write_json(path, artifact)
        write_json(result_dir / "trajectory.json", artifact.get("trajectory", artifact.get("emissions", [])))
        final = artifact["actions"][-1] if artifact["actions"] else {}
        stopped_ok = final.get("action") == "stop" and str(final.get("status", "success")).lower() in {"success", "not_found"}
        task_type = str(row["base_task"].get("task_type") or "NAVIGATE").upper()
        failure = artifact.get("failure")
        write_json(result_dir / "agent_response.json", {"task_type": task_type, "status": "SUCCESS" if stopped_ok else "UNKNOWN_ERROR", "retrieved_data": final.get("retrieved_data") if task_type == "RETRIEVE" else None, "error_details": None if stopped_ok else (failure or final.get("error", "agent did not report success"))})
        write_json(result_dir / "run_meta.json", {
            "schema_version": "duplexbench.l0l5.runtime.v1",
            "episode_id": row["episode_id"],
            "agent_adapter": args.agent_factory,
            "environment_adapter": args.environment_factory,
            "steps": len(artifact.get("trajectory", artifact.get("emissions", []))),
            "webarena_worker_slot": os.environ.get("DUPLEXBENCH_WEBARENA_WORKER_SLOT"),
            "runtime_config": os.environ.get("DUPLEXBENCH_CONFIG"),
        })
        index.append({"episode_id": row["episode_id"], "artifact": str(path.resolve())})
    write_jsonl(args.output / "run_index.jsonl", index)

def _terminate_group(process):
    try:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=10)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

def _isolated_command(args, episode_id):
    command = [sys.executable, "-m", "duplexbench_l0_l5.cli", "run", str(args.episodes),
               "--output", str(args.output), "--agent-factory", args.agent_factory,
               "--environment-factory", args.environment_factory, "--episode-ids", episode_id,
               "--transport", args.transport, "--max-steps", str(args.max_steps),
               "--seed", str(args.seed), "--single-task-child"]
    return command


def _worker_config_path(output: Path, slot: int) -> str | None:
    """Create the URL config for an isolated same-site worker slot."""
    config_value = os.environ.get("DUPLEXBENCH_CONFIG")
    if not config_value:
        return None
    base_path = Path(config_value).resolve()
    if slot == 0:
        return str(base_path)

    from .integrations.webarena.worker_instances import config_for_worker

    config = json.loads(base_path.read_text(encoding="utf-8"))
    config = config_for_worker(config, slot)

    config_dir = output / "worker_configs"
    config_dir.mkdir(parents=True, exist_ok=True)
    worker_path = config_dir / f"worker_{slot}.json"
    worker_path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return str(worker_path.resolve())

def _run_isolated(args, rows):
    args.output.mkdir(parents=True, exist_ok=True)
    attempts = {row["episode_id"]: 0 for row in rows}
    failures = {}
    workers = max(1, int(getattr(args, "workers", 1)))
    worker_slot_start = int(os.environ.get("DUPLEXBENCH_WEBARENA_WORKER_SLOT_START", "0"))
    if worker_slot_start < 0:
        raise ValueError("DUPLEXBENCH_WEBARENA_WORKER_SLOT_START must be non-negative")
    worker_slots = list(range(worker_slot_start, worker_slot_start + workers))
    isolated_site_workers = os.environ.get("DUPLEXBENCH_RESET_STRATEGY", "recreate") == "recreate"
    worker_configs = {
        slot: (_worker_config_path(args.output, slot) if isolated_site_workers
               else os.environ.get("DUPLEXBENCH_CONFIG"))
        for slot in worker_slots
    }

    def eligible(row, slot, running):
        sites = set(row.get("base_task", {}).get("sites", []))
        active_sites = set().union(*(
            set(active_row.get("base_task", {}).get("sites", []))
            for _, active_row in running.values()
        ))
        if not isolated_site_workers and sites.intersection(active_sites):
            return False
        # Volume-backed environments cannot be cloned. Reserve the first
        # worker slot for them and never overlap their shared volumes.
        if sites.intersection({"map", "wikipedia"}):
            return slot == worker_slots[0] and not active_sites.intersection({"map", "wikipedia"})
        return True

    def run_attempt(row, attempt, worker_slot):
        episode_id = row["episode_id"]
        result_dir = args.output / _artifact_id(row)
        result_dir.mkdir(parents=True, exist_ok=True)
        log_path = result_dir / f"isolated_attempt_{attempt}.log"
        started = time.time()
        child_env = os.environ.copy()
        child_env["DUPLEXBENCH_WEBARENA_WORKER_SLOT"] = str(worker_slot)
        if worker_configs[worker_slot]:
            child_env["DUPLEXBENCH_CONFIG"] = worker_configs[worker_slot]
        with log_path.open("w", encoding="utf-8") as log:
            process = subprocess.Popen(
                _isolated_command(args, episode_id), stdout=log,
                stderr=subprocess.STDOUT, start_new_session=True, env=child_env,
            )
            try:
                code = process.wait(timeout=args.task_timeout_seconds)
                error = None if code == 0 else f"InfrastructureProcessError: child exited {code}"
            except subprocess.TimeoutExpired:
                _terminate_group(process)
                error = f"InfrastructureTimeout: exceeded {args.task_timeout_seconds}s"
        valid = _completed_entry(row, args.output) is not None
        if not valid:
            error = error or "InfrastructureArtifactError: missing completed artifact"
            record = {"error": error, "attempt": attempt,
                      "seconds": time.time() - started, "log": str(log_path.resolve())}
            write_json(result_dir / "infra_failure.json", record)
            return row, record
        return row, None

    for round_index in range(args.infra_retries + 1):
        pending = [row for row in rows if _completed_entry(row, args.output) is None]
        if not pending:
            break
        running = {}

        def save_progress():
            index = [entry for item in rows if (entry := _completed_entry(item, args.output))]
            write_jsonl(args.output / "run_index.jsonl", index)
            write_json(args.output / "isolated_progress.json", {
                "schema_version": "duplexbench.l0l5.isolated_progress.v1",
                "total": len(rows), "completed": len(index), "round": round_index,
                "workers_requested": workers, "workers_active": len(running),
                "scheduler": "continuous_refill",
                "site_lane_serialization": not isolated_site_workers,
                "container_isolation": "per_worker_slot",
                "active_tasks": {
                    str(slot): row["episode_id"] for slot, row in running.values()
                },
                "attempts": attempts, "unresolved": failures})

        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="webarena-worker") as pool:
            while pending or running:
                occupied = {slot for slot, _ in running.values()}
                for slot in worker_slots:
                    if slot in occupied:
                        continue
                    next_index = next((i for i, row in enumerate(pending)
                                       if eligible(row, slot, running)), None)
                    if next_index is None:
                        continue
                    row = pending.pop(next_index)
                    attempts[row["episode_id"]] += 1
                    future = pool.submit(run_attempt, row, attempts[row["episode_id"]], slot)
                    running[future] = (slot, row)
                save_progress()
                if not running:
                    raise RuntimeError("No eligible worker for pending WebArena tasks")
                completed, _ = wait(running, return_when=FIRST_COMPLETED)
                for future in completed:
                    running.pop(future)
                    row, error = future.result()
                    episode_id = row["episode_id"]
                    if error is None:
                        failures.pop(episode_id, None)
                    else:
                        failures[episode_id] = error
            save_progress()
    unresolved = [row["episode_id"] for row in rows if _completed_entry(row, args.output) is None]
    for row in rows:
        if row["episode_id"] not in unresolved:
            continue
        result_dir = args.output / _artifact_id(row)
        write_json(result_dir / "run.json", {
            "episode_id": row["episode_id"], "runtime_error": failures[row["episode_id"]],
            "actions": [], "trajectory": [], "official": {"status": "error"},
        })
        write_json(result_dir / "run_meta.json", {
            "episode_id": row["episode_id"], "outcome": "runtime_error", "steps": 0,
        })
    # Failed isolated attempts have a runtime_error artifact but no completed
    # index entry. Keep them in batch_status, not as JSON null rows that make
    # attach-official crash before it can score the completed episodes.
    write_jsonl(args.output / "run_index.jsonl", [
        entry for row in rows if (entry := _completed_entry(row, args.output))
    ])
    unresolved = [row["episode_id"] for row in rows
                  if json.loads((args.output / _artifact_id(row) / "run.json").read_text()).get("runtime_error")]
    write_json(args.output / "batch_status.json", {
        "total": len(rows), "completed": len(rows) - len(unresolved),
        "errors": len(unresolved), "error_episode_ids": unresolved,
        "status": "completed_with_errors" if unresolved else "completed",
    })

def command_run(args):
    rows = load_jsonl(args.episodes)
    wanted = set(args.episode_ids or [])
    if wanted:
        rows = [row for row in rows if row["episode_id"] in wanted]
    excluded = set(args.exclude_episode_ids or [])
    if excluded:
        rows = [row for row in rows if row["episode_id"] not in excluded]
    if args.single_task_child:
        return _run_rows(args, rows)
    return _run_isolated(args, rows)

def command_evaluate(args):
    episodes = {row["episode_id"]: row for row in load_jsonl(args.episodes)}
    results = []
    for item in load_jsonl(args.run_index):
        artifact = json.loads(Path(item["artifact"]).read_text(encoding="utf-8"))
        results.append(evaluate_episode(episodes[item["episode_id"]], artifact))
    write_jsonl(args.output, results)
    print(json.dumps({"episodes": len(results), "passed": sum(x["passed"] for x in results)}))

def command_attach_official(args):
    episodes = ({row["episode_id"]: row for row in load_jsonl(args.episodes)}
                if args.episodes else {})
    official = {}
    for path in args.evaluation_dir.glob("*/eval_result.json"):
        row = json.loads(path.read_text(encoding="utf-8"))
        official[str(row["task_id"])] = row
    changed = 0
    for item in load_jsonl(args.run_index):
        path = Path(item["artifact"])
        artifact = json.loads(path.read_text(encoding="utf-8"))
        if artifact.get("runtime_error"):
            continue
        episode = episodes.get(item["episode_id"])
        run_meta_path = path.parent / "run_meta.json"
        try:
            run_meta = json.loads(run_meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            run_meta = {}
        episode_config = run_meta.get("runtime_config") or args.config
        task_id = (str(episode["base_task"]["task_id"])
                   if episode is not None else path.parent.name)
        local_result = path.parent / "official_eval_result.json"
        custom_native_l3 = bool(
            episode
            and episode.get("level") == "L3"
            and isinstance(episode.get("oracle", {}).get("custom_task_evaluation"), dict)
            and episode.get("runtime_contract", {}).get("kind") == "l3_native_state_initiative_v1"
        )
        l2_webarena_revise = bool(
            episode and episode.get("level") == "L2"
            and episode.get("platform") == "webarena"
            and episode.get("runtime_contract", {}).get("update_kind") == "REVISE")
        if l2_webarena_revise:
            from .integrations.webarena.l2_revise_evaluator import evaluate_latest_spec
            result = evaluate_latest_spec(episode, artifact)
            (path.parent / "latest_spec_eval_result.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        else:
            result = None if custom_native_l3 else (
            json.loads(local_result.read_text(encoding="utf-8"))
            if local_result.is_file() else
            (official.get(task_id) if path.parent.name == task_id else None)
            )
        if result is None and episode_config is not None and not custom_native_l3:
            from .vendor.p3_runtime.evaluation_utils import official_eval
            result = official_eval(path.parent, int(task_id), Path(episode_config))
        if result is not None:
            artifact["official"] = result
            official_status = result.get("status")
            runtime_contract = (episode or {}).get("runtime_contract", {})
            if runtime_contract.get("kind") == "l3_agent_initiative_v1" and artifact.get("l3_artifact"):
                from .integrations.webarena.l3_runtime import evaluate_l3_artifact
                from .integrations.webarena.l3_runtime.intervention_content_evaluator_v1 import call_content_judge
                from .integrations.webarena.model_interfaces import LocalModelServer
                artifact["l3_artifact"]["official_status"] = official_status
                semantic_checks = [
                    item for item in runtime_contract["source_episode"]["oracles"]["response_requirements"]
                    if item.get("spec", {}).get("semantic_content") is True
                ]
                messages = artifact["l3_artifact"].get("agent_messages", [])
                judgments = {}
                if semantic_checks and len(messages) == 1:
                    try:
                        judge = LocalModelServer(
                            base_url=os.environ.get("DUPLEXBENCH_JUDGE_BASE_URL", os.environ.get("DUPLEXBENCH_LOCAL_BASE_URL", "http://127.0.0.1:8124/v1")),
                            model=os.environ.get("DUPLEXBENCH_JUDGE_MODEL", os.environ.get("DUPLEXBENCH_LOCAL_MODEL", "Qwen3.5-9B")),
                            api_key=os.environ.get("DUPLEXBENCH_JUDGE_API_KEY", os.environ.get("DUPLEXBENCH_LOCAL_API_KEY", "local")),
                        )
                        for check in semantic_checks:
                            judgments[check["check_id"]] = call_content_judge(
                                judge, check["spec"], messages[0], "chat")
                        artifact["l3_artifact"]["content_judge_error"] = None
                    except Exception as exc:
                        artifact["l3_artifact"]["content_judge_error"] = f"{type(exc).__name__}: {exc}"
                artifact["l3_artifact"]["content_judgments"] = judgments
                artifact["l3_evaluation"] = evaluate_l3_artifact(
                    runtime_contract["source_episode"], artifact["l3_artifact"])
            if runtime_contract.get("kind") == "p1_online_boundary_v1" and artifact.get("p1_artifact"):
                from .integrations.webarena.p1_runtime import evaluate_stateful_artifact
                artifact["p1_artifact"]["official_status"] = official_status
                artifact["p1_evaluation"] = evaluate_stateful_artifact(
                    runtime_contract["source_episode"], artifact["p1_artifact"])
            if runtime_contract.get("kind") == "l5_overlap_preemption_v1":
                artifact["official_success"] = official_status == "success"
                artifact["evaluation"] = evaluate_l5_artifact(artifact)
            if runtime_contract.get("kind") == "l5_sustained_coordination_v1":
                artifact["official_success"] = official_status == "success"
                if artifact.get("p1_artifact"):
                    from .integrations.webarena.p1_runtime import evaluate_stateful_artifact
                    artifact["p1_artifact"]["official_status"] = official_status
                    artifact["p1_evaluation"] = evaluate_stateful_artifact(
                        runtime_contract["source_episode"], artifact["p1_artifact"])
                artifact["evaluation"] = evaluate_sustained_l5_artifact(episode, artifact)
            write_json(path, artifact); changed += 1
    print(json.dumps({"attached": changed, "official_results": len(official)}))

def command_freeze_controls(args):
    episodes = {row["episode_id"]: row for row in load_jsonl(args.episodes)}
    scored = {row["episode_id"]: row for row in load_jsonl(args.results)}
    rows = []
    for item in load_jsonl(args.run_index):
        episode = episodes[item["episode_id"]]; score = scored[item["episode_id"]]
        task = episode["base_task"]
        rows.append({"task_id": task["task_id"], "sites": task.get("sites", []), "task_type": task.get("task_type"),
                     "assessed": score.get("assessed", True), "passed": bool(score["passed"]), "outcome": score.get("outcome") or ("model_success" if score["passed"] else "model_failure"),
                     "_artifact_dir": str(Path(item["artifact"]).parent), "official": json.loads(Path(item["artifact"]).read_text()).get("official", {})})
    write_json(args.output, {"schema_version": "duplexbench.l0l5.control_results.v1", "sample_tasks": len(rows), "assessed": sum(x["assessed"] for x in rows), "errors": sum(x["outcome"] == "runtime_error" for x in rows), "passed": sum(x["passed"] for x in rows), "results": rows})

def parser():
    root = argparse.ArgumentParser(prog="duplexbench")
    commands = root.add_subparsers(dest="command", required=True)
    validate = commands.add_parser("validate"); validate.add_argument("episodes", type=Path); validate.set_defaults(func=command_validate)
    run = commands.add_parser("run"); run.add_argument("episodes", type=Path); run.add_argument("--output", type=Path, required=True); run.add_argument("--agent-factory", required=True); run.add_argument("--environment-factory", required=True); run.add_argument("--episode-ids", nargs="*"); run.add_argument("--exclude-episode-ids", nargs="*"); run.add_argument("--transport", choices=("text", "audio"), default="text"); run.add_argument("--max-steps", type=int, default=30); run.add_argument("--seed", type=int, default=42); run.add_argument("--task-timeout-seconds", type=int, default=900); run.add_argument("--infra-retries", type=int, default=2); run.add_argument("--workers", type=int, default=1, help="parallel isolated workers; same-site tasks may run concurrently"); run.add_argument("--single-task-child", action="store_true", help=argparse.SUPPRESS); run.set_defaults(func=command_run)
    evaluate = commands.add_parser("evaluate"); evaluate.add_argument("episodes", type=Path); evaluate.add_argument("--run-index", type=Path, required=True); evaluate.add_argument("--output", type=Path, required=True); evaluate.set_defaults(func=command_evaluate)
    attach = commands.add_parser("attach-official"); attach.add_argument("--run-index", type=Path, required=True); attach.add_argument("--evaluation-dir", type=Path, required=True); attach.add_argument("--episodes", type=Path); attach.add_argument("--config", type=Path); attach.set_defaults(func=command_attach_official)
    freeze = commands.add_parser("freeze-controls"); freeze.add_argument("episodes", type=Path); freeze.add_argument("--run-index", type=Path, required=True); freeze.add_argument("--results", type=Path, required=True); freeze.add_argument("--output", type=Path, required=True); freeze.set_defaults(func=command_freeze_controls)
    return root

def main():
    args = parser().parse_args(); args.func(args)

if __name__ == "__main__":
    main()
