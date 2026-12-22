#!/usr/bin/env python3
"""Isolated worker for one WebArena-Verified evaluator invocation."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from webarena_verified.api import WebArenaVerified


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--task-id", type=int, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--response", type=Path, required=True)
    parser.add_argument("--network-har", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    evaluator = WebArenaVerified(config=args.config)
    result = evaluator.evaluate_task(
        task_id=args.task_id,
        agent_response=json.loads(args.response.read_text()),
        network_trace=args.network_har,
    )
    args.output.write_text(
        json.dumps(
            result.model_dump(mode="json", exclude_none=True),
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
