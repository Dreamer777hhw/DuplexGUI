#!/usr/bin/env python3
"""Replay image frames against an already running official JoyAI webinfer."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from .controller import JoyAIController, wait_until_next_tick
from ..common.contracts import Frame


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("frames", type=Path, help="Directory containing ordered JPG/PNG frames")
    parser.add_argument("--task", required=True)
    parser.add_argument("--base-url", default="http://127.0.0.1:8070/v1")
    parser.add_argument("--model", default="JoyAI-VL-Interaction-Preview")
    args = parser.parse_args()
    paths = sorted([*args.frames.glob("*.jpg"), *args.frames.glob("*.png")])
    if not paths:
        raise SystemExit(f"No JPG/PNG frames found under {args.frames}")
    controller = JoyAIController(args.base_url, args.model)
    controller.start(args.task)
    try:
        for index, path in enumerate(paths):
            started = time.monotonic()
            controller.push_frame(Frame(timestamp=float(index), image=path, frame_id=path.name))
            for decision in controller.poll():
                print(json.dumps(decision.__dict__, ensure_ascii=False, default=str))
            wait_until_next_tick(started)
    finally:
        controller.reset_remote()
        controller.close()


if __name__ == "__main__":
    main()
