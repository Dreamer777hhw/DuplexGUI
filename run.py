#!/usr/bin/env python3
"""Inspect, validate and run DuplexGUI episodes using the native workers."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))
from duplexbench_l0_l5.portable import read_catalog, resolve

MANIFEST = json.loads((ROOT / "evaluation_examples/manifest.json").read_text())
NATIVE = {"base": "L0", "interaction": "L1", "adaptation": "L2"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["list", "verify", "materialize", "run"])
    parser.add_argument("--split", choices=MANIFEST["files"])
    parser.add_argument("--platform", choices=["androidworld", "osworld", "webarena"])
    parser.add_argument("--data", type=Path, default=ROOT / "data", help="Directory with the JSONL files")
    parser.add_argument("--id", help="Exact public episode ID")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--model", default="qwen")
    parser.add_argument("--dry-run", action="store_true", help="Check the native runner plan without starting a model")
    args, extra = parser.parse_known_args()
    if extra and args.command != "run":
        parser.error(f"Unexpected options {extra}")
    if args.command == "run" and (not args.id or args.split not in ("interaction", "adaptation")):
        parser.error("Use --split interaction or adaptation and --id for native execution")
    if args.command == "materialize" and not args.output:
        parser.error("Provide an empty destination using --output")
    counts = Counter()
    for split in ([args.split] if args.split else MANIFEST["files"]):
        filename = args.data / (split + ".jsonl")
        for row, config in read_catalog(filename, MANIFEST["files"][split]["sha256"]):
            if args.id and row["id"] != args.id:
                continue
            if args.platform and row["platform"] != args.platform:
                continue
            counts[split, row["platform"]] += 1
            if args.command == "list":
                print(row["id"], row["platform"], row["instruction"], sep="\t")
                continue
            if split in NATIVE:
                if config["episode_id"] != row["id"] or config["level"] != NATIVE[split]:
                    raise ValueError("Task metadata mismatch")
                config = resolve(config, ROOT.parent, MANIFEST)
            if split in ("intervention", "clarification"):
                import restore
                from web_checkpoint_checks import bind
                row, config = bind(row, config)
                restore.check(row, config)
            if args.command == "materialize":
                dest = args.output / split / row["platform"] / (row["id"].replace(":", "_") + ".json")
                if not dest.resolve().is_relative_to(args.output.resolve()):
                    raise ValueError("Invalid task path")
                dest.parent.mkdir(parents=True, exist_ok=True)
                with dest.open("x") as f:
                    json.dump(config, f, ensure_ascii=False, indent=2)
            if args.command == "run":
                if not args.dry_run and not (ROOT / "configs/config.json").is_file():
                    parser.error("Copy configs/config.example.json to configs/config.json and configure local sites")
                os.umask(0o077)
                output = (args.output or ROOT / "outputs" / args.id.replace(":", "_")).resolve()
                # The runner keeps its input checksum. Materialize a persistent, inspectable input.
                import hashlib
                body = (json.dumps(config, ensure_ascii=False) + "\n").encode()
                cached = ROOT / ".cache/episodes" / (hashlib.sha256(body).hexdigest() + ".jsonl")
                cached.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=cached.parent, delete=False) as tmp:
                    tmp.write(body)
                os.replace(tmp.name, cached)
                command = [sys.executable, str(ROOT / "scripts" / f"run_native_{config['level'].lower()}.py"),
                           "--model", args.model, "--episode", args.id, "--episode-file", str(cached),
                           "--output", str(output)]
                if args.dry_run:
                    command.append("--dry-run")
                env = os.environ.copy()
                env["PYTHONPATH"] = os.pathsep.join([str(ROOT / "src"), str(ROOT / "scripts"),
                                                     str(ROOT.parent / "third_party/cua-lite"), env.get("PYTHONPATH", "")])
                env.setdefault("DUPLEXBENCH_EVAL_CLI", str(ROOT / "scripts/webarena_verified_cli.sh"))
                env.setdefault("DUPLEXBENCH_PLATFORM_PYTHON", sys.executable)
                return subprocess.call(command + extra, cwd=ROOT, env=env)
    if not counts:
        parser.error("No matching records")
    if args.command != "list":
        for (split, platform), count in sorted(counts.items()):
            print(split, platform, count)
        print("Records", sum(counts.values()))


if __name__ == "__main__":
    sys.exit(main())
