#!/usr/bin/env python3
"""Run a disjoint shard against local environments. The default is an offline inventory."""
from argparse import ArgumentParser
from collections import Counter
from contextlib import ExitStack, contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import restore
from duplexbench_l0_l5.l1_native import atomic_json, event_spec
from duplexbench_l0_l5.model_capabilities import applicability, PROFILES
from duplexbench_l0_l5.online_interaction import action_one
from duplexbench_l0_l5.portable import read_catalog, resolve

ROOT = Path(__file__).resolve().parent
MANIFEST = json.loads((ROOT / "evaluation_examples/manifest.json").read_text())
MODES = ("interaction", "action-one", "adaptation", "intervention", "clarification")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def entries(data, split):
    def rows(name):
        return read_catalog(data / (name + ".jsonl"), MANIFEST["files"][name]["sha256"])

    if split == "action-one":
        wording = {}
        for _, ep in rows("interaction"):
            event, route = event_spec(ep)
            base = ep["base_task"]
            wording[base["platform"], str(base["task_id"]), route] = event["payload"]["text"]
        for ep in action_one((cfg for _, cfg in rows("base")), wording=wording):
            yield dict(id=ep["episode_id"], platform=ep["platform"], level="L1", execution="native"), ep
    elif split in ("intervention", "clarification"):
        yield from restore.select(data, None, only_split=split)
    else:
        for row, cfg in rows(split):
            if (row["id"], row["platform"], row["level"]) != (
                    cfg["episode_id"], cfg["base_task"]["platform"], cfg["level"]):
                raise ValueError("Catalog episode mismatch")
            yield row, cfg


def assigned(identifier, count, index):
    return int(hashlib.sha256(identifier.encode()).hexdigest(), 16) % count == index


def plan(args):
    for row, cfg in entries(args.data, args.split):
        if getattr(args, "id", None) and args.id != row["id"]:
            continue
        if args.platform and row["platform"] != args.platform:
            continue
        if not assigned(row["id"], args.shards, args.shard_index):
            continue
        route = cfg["oracle"]["route"] if row["level"] == "L1" else None
        applies, reason = applicability(args.model, row["platform"], row["level"], route=route)
        status = "scheduled"
        if not applies:
            status = "not_applicable"
        elif row["execution"] == "archive_required":
            status = "missing_fixture"
        elif row["execution"] == "native":
            cfg = resolve(cfg, ROOT.parent, MANIFEST)
        else:
            restore.check(row, cfg)
        yield dict(id=row["id"], model=args.model, platform=row["platform"], level=row["level"],
                   split=args.split, mode=row["execution"], status=status, applicability=reason,
                   config_sha256=digest(cfg), callback=args.callback), cfg


def result(run, job):
    if job["level"] in ("L1", "L2"):
        path = run / job["id"].replace(":", "_") / (job["level"].lower() + "_result.json")
        if not path.exists():
            return "missing_result"
        record = json.loads(path.read_text())
        if (record.get("model"), record.get("episode_id")) != (job["model"], job["id"]):
            raise ValueError("Unexpected result identity")
        if record.get("assessed") is True and type(record.get("passed")) is bool:
            return "pass" if record["passed"] else "fail"
        return "unassessed"
    receipt = run / "receipt.json"
    if not receipt.is_file():
        return "missing_result"
    value = json.loads(receipt.read_text())
    if value["id"] != job["id"] or value["stage"] != "preparation_only":
        raise ValueError("Unexpected preparation receipt")
    if not job["callback"]:
        return "prepared"
    case = run / "case.jsonl"
    if not case.exists() or json.loads(case.read_text())["case_id"] != job["id"]:
        return "missing_response"
    return "pending_judgment"


def execute(args, job, cfg):
    root = args.output / args.model / args.split / digest(job["id"])
    root.mkdir(parents=True, exist_ok=True)
    with (root / "lock").open("a") as lease:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        marker = root / "job.json"
        if marker.exists():
            if json.loads(marker.read_text()) != job:
                raise ValueError("The existing run uses a different input or callback")
        else:
            atomic_json(marker, job)
        previous = sorted(root.glob("attempt-*"))
        if previous:
            state = result(previous[-1] / "run", job)
            if state not in ("missing_result", "missing_response") or not args.retry_incomplete:
                return state
        path = root / f"attempt-{len(previous)+1:06d}"
        path.mkdir()
        run = path / "run"
        if job["mode"] == "native":
            ep = path / "episode.jsonl"
            ep.write_text(json.dumps(cfg, ensure_ascii=False) + "\n")
            cmd = [sys.executable, ROOT / "scripts" / f"run_native_{job['level'].lower()}.py",
                   "--model", args.model, "--episode", job["id"], "--episode-file", ep,
                   "--max-steps", "30"]
            if job["level"] == "L1" and args.model not in ("mai", "owl", "ui_venus_2", "qwen"):
                cmd += ["--l1-window", "30"]
            if args.model in ("moss", "minicpm_o_4_5"):
                cmd += ["--observer-python", args.observer_python, "--checkpoint", args.checkpoint]
            if args.model in ("gander", "venus"):
                item = args.speech.get(job["id"], {})
                keys = ["base_audio", "event_audio"] + (["base_asr", "event_asr"] if args.model == "gander" else [])
                for key in keys:
                    cmd += ["--" + key.replace("_", "-"), Path(item[key]).resolve()]
                cmd += ["--model-url", args.model_url]
        else:
            cmd = [sys.executable, ROOT / "restore.py", "--id", job["id"], "--data", args.data]
            if args.callback:
                role = "gui" if args.model in ("mai", "owl", "qwen", "ui_venus_2") else "duplex"
                cmd += ["--role", role, "--callback", args.callback]
        cmd += ["--worker-slot", str(args.worker_slot), "--output", run]
        env = os.environ.copy()
        env["PYTHONPATH"] = os.pathsep.join([str(ROOT / "src"), str(ROOT / "scripts"),
                                             str(ROOT.parent / "third_party/cua-lite"), env.get("PYTHONPATH", "")])
        env.setdefault("DUPLEXBENCH_EVAL_CLI", str(ROOT / "scripts/webarena_verified_cli.sh"))
        env.setdefault("DUPLEXBENCH_PLATFORM_PYTHON", sys.executable)
        env.setdefault("DUPLEXBENCH_DECODE_MODE", "greedy")
        if job["level"] == "L1" and args.model in ("owl", "mai", "ui_venus_2"):
            from duplexbench_l0_l5.integrations.l1_gui_contract import REVISION
            env["DUPLEXBENCH_L1_GUI_CONTRACT"] = REVISION
            env["DUPLEXBENCH_L1_LATEST_USER_EVENT"] = "0" if args.model == "mai" else "1"
        with (path / "runner.log").open("x") as log:
            rc = subprocess.run(cmd, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT).returncode
        state = result(run, job)
        atomic_json(path / "status.json", dict(id=job["id"], status=state, exit_code=rc))
        return state


@contextmanager
def reserve(platform, worker_slot):
    names = [f"{platform}-{worker_slot}"]
    if platform == "androidworld":
        for key in ("CONSOLE", "GRPC"):
            port = int(os.environ.get(f"DUPLEXBENCH_ANDROID_{key}_PORT", "0"))
            if not 0 < port <= 65535:
                raise ValueError(f"Set DUPLEXBENCH_ANDROID_{key}_PORT for this emulator")
            names.append(f"android-port-{port}")
    with ExitStack() as stack:
        for name in names:
            slot = stack.enter_context((Path("/tmp") / f"duplexgui-batch-{name}.lock").open("a"))
            fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument("--data", type=Path, required=True)
    p.add_argument("--split", choices=MODES, required=True)
    p.add_argument("--id", help="Select a single episode from this split")
    p.add_argument("--platform", choices=["webarena", "androidworld", "osworld"])
    p.add_argument("--model", choices=sorted(set(PROFILES) - {"joyai"}), required=True)
    p.add_argument("--callback", help="Local module:function for L3 or L4")
    p.add_argument("--speech-map", type=Path, help="JSON map keyed by episode ID")
    p.add_argument("--model-url")
    p.add_argument("--observer-python", type=Path)
    p.add_argument("--checkpoint", type=Path)
    p.add_argument("--output", type=Path)
    p.add_argument("--worker-slot", type=int)
    p.add_argument("--shards", type=int, default=1)
    p.add_argument("--shard-index", type=int, default=0)
    p.add_argument("--run", action="store_true", help="Use the provisioned environments and models")
    p.add_argument("--retry-incomplete", action="store_true", help="Keep the old attempt and retry missing outputs")
    args = p.parse_args()
    if not 0 <= args.shard_index < args.shards:
        p.error("Expected 0 <= shard-index < shards")
    if args.run and not (args.platform and args.worker_slot and 0 < args.worker_slot <= 55 and args.output):
        p.error("Live runs require --platform, --worker-slot from 1 to 55 and --output")
    if args.callback and args.split not in ("intervention", "clarification"):
        p.error("--callback applies to intervention and clarification")
    args.data = args.data.resolve()
    os.umask(0o077)
    items = list(plan(args))
    if args.id and not items:
        p.error("The requested ID does not match this split, platform and shard")
    todo = [(r, c) for r, c in items if r["status"] == "scheduled"]
    if args.run and todo and args.model in ("moss", "minicpm_o_4_5") and todo[0][0]["level"] == "L1":
        if not (args.observer_python and args.observer_python.is_file() and args.checkpoint and args.checkpoint.is_dir()):
            p.error("Provide the installed --observer-python and local --checkpoint directory")
        args.observer_python = str(args.observer_python.absolute())
        args.checkpoint = str(args.checkpoint.resolve())
        for r, _ in todo:
            r.update(checkpoint=args.checkpoint, observer_python=args.observer_python)
    if args.run and todo and args.model in ("venus", "gander") and todo[0][0]["mode"] == "native":
        if not args.speech_map or not args.model_url:
            p.error("Provide --speech-map and --model-url")
        args.speech = json.loads(args.speech_map.read_text())
        for r, _ in todo:
            keys = ["base_audio", "event_audio"] + (["base_asr", "event_asr"] if args.model == "gander" else [])
            if not all(Path(args.speech.get(r["id"], {}).get(k, "")).is_file() for k in keys):
                p.error("Missing audio or transcript for " + r["id"])
            r["speech_sha256"] = {k: hashlib.sha256(Path(args.speech[r["id"]][k]).read_bytes()).hexdigest()
                                  for k in keys}
    counts = Counter(r["status"] for r, _ in items)
    print(json.dumps(dict(total=len(items), **counts)), flush=True)
    if args.output:
        args.output = args.output.resolve()
        sub = args.output / args.model / args.split
        sub.mkdir(parents=True, exist_ok=True)
        suffix = "-" + digest(args.id) if args.id else ""
        dest = sub / f"{args.platform or 'all'}-{args.shard_index}-of-{args.shards}{suffix}.json"
        atomic_json(dest, [row for row, _ in items])
    if not args.run:
        return
    with reserve(args.platform, args.worker_slot):
        outcomes = Counter()
        for job, cfg in todo:
            status = execute(args, job, cfg)
            outcomes[status] += 1
            atomic_json(dest.with_suffix(".status.json"),
                        dict(planned=len(todo), remaining=len(todo)-sum(outcomes.values()), outcomes=dict(outcomes)))
            print(json.dumps(dict(id=job["id"], status=status)), flush=True)
            if status in ("missing_result", "missing_response"):
                raise SystemExit("Incomplete attempt preserved. Check runner.log before resuming.")


if __name__ == "__main__":
    main()
