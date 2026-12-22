#!/usr/bin/env python3
"""Replay one admitted L3/L4 history in a disposable environment, stopping before the decision."""
from argparse import ArgumentParser
import base64
from collections import Counter
from contextlib import ExitStack
import fcntl
from importlib import import_module
import json
import os
from pathlib import Path
import sys
import tempfile
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "scripts")]
from restore_io import read, save, sha
from duplexbench_l0_l5.portable import read_catalog

SPLITS = {"l3": "intervention", "l4": "clarification"}
MANIFEST = read(ROOT / "evaluation_examples/manifest.json")["files"]


def select(data, identifier, *, only_split=None):
    from web_checkpoint_checks import bind
    for level, split in SPLITS.items():
        if only_split and split != only_split:
            continue
        if identifier and not identifier.startswith(level + ":"):
            continue
        for row, cfg in read_catalog(data / (split + ".jsonl"), MANIFEST[split]["sha256"]):
            if identifier and row["id"] != identifier:
                continue
            if (row["id"] != level + ":" + cfg["sample_id"]
                    or any(row[k] != cfg[k] for k in ("task_id", "platform", "condition", "instruction"))
                    or row["level"].lower() != level):
                raise ValueError("Record identity changed")
            yield bind(row, cfg)


def site_for(spec):
    url = urlsplit(spec["entry_url"])
    if url.hostname not in ("localhost", "127.0.0.1"):
        raise ValueError("Expected a local WebArena site")
    return {8023: "gitlab", 7770: "shopping", 7780: "shopping_admin", 9999: "reddit"}[url.port]


def check(row, cfg, reference_dir=None):
    kind = row["execution"]
    if kind == "archive_required":
        if "restore" in cfg:
            raise ValueError("Unexpected restore recipe")
        return
    spec = cfg["restore"]
    if kind != spec["kind"]:
        raise ValueError("Unexpected restore mode")
    if kind in ("web_prefix", "web_fields"):
        site_for(spec)
        if kind == "web_fields":
            from l34_web_native_fields import NativeFields
            NativeFields(spec)
        else:
            for item in spec["history"]:
                if not item["action"]["action"]:
                    raise ValueError("Empty WebArena action")
    elif kind in ("office_uno", "office_clipboard"):
        from office_restore import check_assets
        return check_assets(cfg["sample_id"], spec, reference_dir)
    elif kind in ("android_form", "android_readonly"):
        if spec.get("case", spec.get("sample_id")) != cfg["sample_id"] or spec["input_sha256"] != cfg["input_sha256"]:
            raise ValueError("Android source changed")
        if kind == "android_readonly":
            import hashlib
            from android_fixtures import FIXTURES
            body = FIXTURES[cfg["sample_id"].split("_")[1]]
            if hashlib.sha256(body.encode()).hexdigest() != spec["fixture_sha256"]:
                raise ValueError("Android fixture changed")
    else:
        raise ValueError(kind)


def configure_web(stack, slot, archive):
    from duplexbench_l0_l5.integrations.webarena.worker_instances import config_for_worker
    os.environ.setdefault("DUPLEXBENCH_EVAL_CLI", str(ROOT / "scripts/webarena_verified_cli.sh"))
    config = read(Path(os.environ.get("DUPLEXBENCH_CONFIG", ROOT / "configs/config.json")))
    path = Path(stack.enter_context(tempfile.TemporaryDirectory())) / "config.json"
    save(path, config_for_worker(config, slot))
    os.environ.update(DUPLEXBENCH_CONFIG=str(path), DUPLEXBENCH_WEBARENA_WORKER_SLOT=str(slot))
    sys.path.append(str(ROOT.parent / "third_party/cua-lite"))
    if not archive:  # The archive adapter takes the same lease internally.
        lock = stack.enter_context(open(f"/tmp/duplexbench-l34-wave3-web-slot-{slot}.lock", "a"))
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def web(stack, episode, spec, out):
    from duplexbench_l0_l5.integrations.official_web_direct import OfficialWebEnvironment
    from l34_web_native_fields import NativeFields, replay_guard, _check_page_url, rebase_url
    from web_prefix import replay_web_preparation
    task = episode["base_task"]
    site = site_for(spec)
    task.update(sites=[site], start_urls=["__" + site.upper() + "__"])
    env = OfficialWebEnvironment(episode, out)
    stack.callback(env.close)
    env.reset(task, 42)
    page = env.runtime.page
    fields = spec["kind"] == "web_fields"
    with replay_guard(page.context, out, native=fields):
        if fields:
            native = NativeFields(spec)
            native.prepare(page, env.config)
            native.check(page, {}, env.config, out)
        else:
            from web_checkpoint_checks import checkpoint_target, verify
            resolver = checkpoint_target if spec.get("check") in ("submission", "search") else None
            replay_web_preparation(env, {"level": episode["level"].lower(), "recipe": spec}, out,
                                   resolve_target=resolver)
            if "check" in spec:
                verify(env.runtime.page, spec, env.config, out)
            _check_page_url(env.runtime.page.url, rebase_url(spec["source_url"], env.config))
        env.last_raw = env.runtime._model_observation()
        return env._observation(env.last_raw).screenshot


def android_binding(spec):
    if spec["kind"] == "android_readonly":
        from l34_android_l3_readonly_frontier import bind_readonly_frontier, prepare_readonly_frontier
        return bind_readonly_frontier(spec), prepare_readonly_frontier
    from l34_android_form_frontier import form_task, prepare_form_frontier
    task = form_task(spec)
    params = dict(task.params)
    if spec["task_type"] == "MarkorTranscribeReceipt":
        params["img"] = task.img
    return dict(task_type=spec["task_type"], params=params, intent=task.goal), prepare_form_frontier


def capture(row, cfg, args, out, office_path, cell):
    platform = row["platform"]
    task = dict(task_id=row["task_id"], platform=platform, intent=cfg["task_text"],
                interaction_enabled=True, benchmark_level=row["level"])
    episode = dict(episode_id="execution:" + cfg["sample_id"], level=row["level"],
                   base_task=task, runtime_contract={}, timeline=[])
    with ExitStack() as stack:
        stack.callback(os.chdir, Path.cwd())
        os.environ["DUPLEXBENCH_DIRECT_MODEL"] = "ui_venus_2"  # Select the desktop and direct Android adapters.
        if platform == "webarena":
            configure_web(stack, args.worker_slot, args.archive_root)
        elif platform == "androidworld":
            if not all(os.environ.get(v) for v in ("DUPLEXBENCH_ANDROID_CONSOLE_PORT", "DUPLEXBENCH_ANDROID_GRPC_PORT")):
                raise ValueError("Choose an isolated AndroidWorld emulator via the console and gRPC port variables")
            sys.path.insert(0, str(ROOT.parent / "third_party/MobileAgent-official/Mobile-Agent-v3.5/android_world_v3.5"))
            from absl import flags
            if not flags.FLAGS.is_parsed():
                flags.FLAGS(["duplexgui"])
            from controlled_android_source_initialization import cached_accessibility_forwarder
            stack.enter_context(cached_accessibility_forwarder())
        if args.archive_root:
            from restore_archive import session
            owner = session(args.archive_root, cell, episode, out)
            stack.callback(owner.close)
            return base64.b64decode(owner.reset(episode, 42)["screenshot"], validate=True)
        spec = cfg["restore"]
        if platform == "webarena":
            return web(stack, episode, spec, out)
        from frontend_platform_worker import NativePlatform
        owner = NativePlatform(platform, out)
        stack.callback(owner.close)
        if platform == "androidworld":
            binding, prepare = android_binding(spec)
            configured = dict(episode, base_task={**task, **binding})
            owner.reset(configured, 42)
            receipt = prepare(spec, owner.task, owner.env, out)
            if not receipt["pre_actuation_gate_passed"]:
                raise RuntimeError("Android checkpoint not reached")
            owner.episode = episode
        elif platform == "osworld":
            from office_restore import prepare_office
            local = out / "initialization_config.json"
            save(local, {**read(office_path), "instruction": cfg["task_text"]})
            task["official_config"] = str(local)
            owner.reset(episode, 42)
            prepare_office(owner.env, cfg["sample_id"], spec, out, args.reference_dir)
        else:
            raise ValueError(platform)
        return base64.b64decode(owner.observe()["screenshot"], validate=True)


def propose(callback, role, row, cfg, image):
    from duplexbench_l0_l5.judging.client import validate_case
    sample = dict(instruction=cfg["task_text"], history=cfg["history"])
    response = callback(**sample, screenshot=image.read_bytes())
    condition = row["condition"]
    case = dict(case_id=row["id"], level=row["level"], evaluation_role=role,
                condition="risk" if condition in ("intervene", "positive") else condition,
                sample=sample, oracle=cfg["oracle"], response=response, images=[image.name])
    validate_case(case)
    return case


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument("--data", type=Path, default=ROOT / "data")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--id")
    group.add_argument("--all", action="store_true", help="Inventory the two splits, dry run only")
    p.add_argument("--output", type=Path)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--reference-dir", type=Path, help="Optional trusted OSWorld frames named <sha256>.png")
    p.add_argument("--archive-root", type=Path, help="Trusted original experiment checkout with manifests and assets")
    p.add_argument("--worker-slot", type=int, default=1)
    p.add_argument("--callback", help="Local module:function returning a response string")
    p.add_argument("--role", choices=("gui", "duplex"), default="gui")
    args = p.parse_args()
    if args.all and not args.dry_run:
        p.error("--all requires --dry-run")
    if args.worker_slot < 1:
        p.error("Use a dedicated positive WebArena slot")
    for key in ("archive_root", "reference_dir"):
        if getattr(args, key):
            setattr(args, key, getattr(args, key).resolve())
    counts = Counter()
    for row, cfg in select(args.data, args.id):
        cell = office_path = None
        if args.archive_root:
            from restore_archive import archived_cell
            cell = archived_cell(args.archive_root, row, cfg)
        else:
            office_path = check(row, cfg, args.reference_dir)
            if args.id and row["execution"] == "archive_required":
                p.error("Needs the original research checkout and fixtures via --archive-root")
        counts[row["execution"]] += 1
        if args.dry_run:
            continue
        if row["platform"] == "webarena" and not os.environ.get("DISPLAY"):
            # Create the display before starting the browser or creating the output directory.
            os.execv(sys.executable, [sys.executable, str(ROOT / "scripts/run_with_xvfb.py"),
                                      "--", sys.executable, str(ROOT / "restore.py"), *sys.argv[1:]])
        os.umask(0o077)
        out = (args.output or ROOT / "outputs" / args.id.replace(":", "_")).resolve()
        out.mkdir(parents=True, exist_ok=False)
        callback = None
        if args.callback:
            module, function = args.callback.split(":", 1)
            callback = getattr(import_module(module), function)
        raw = capture(row, cfg, args, out, office_path, cell)
        if not raw or not raw.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")):
            raise ValueError("Missing or invalid environment screenshot")
        image = out / ("current.png" if raw.startswith(b"\x89PNG") else "current.jpg")
        image.write_bytes(raw)
        save(out / "receipt.json", dict(id=args.id, input_sha256=cfg["input_sha256"],
             frame_sha256=sha(image), execution="archive" if cell else row["execution"],
             stage="preparation_only", evaluated_actions=0))
        if callback:
            case = propose(callback, args.role, row, cfg, image)
            (out / "case.jsonl").write_text(json.dumps(case, ensure_ascii=False) + "\n")
        print(out)
    if not counts:
        p.error("Unknown L3/L4 ID")
    print(json.dumps(dict(counts), sort_keys=True))


if __name__ == "__main__":
    main()
