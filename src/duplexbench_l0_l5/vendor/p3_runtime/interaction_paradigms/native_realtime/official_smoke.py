#!/usr/bin/env python3
"""Minimal official-style MOSS-VL-Realtime frame-session reproduction."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from .moss_controller import MossRealtimeController
from ..common.contracts import Frame


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("frames", type=Path)
    parser.add_argument("--task", required=True)
    parser.add_argument(
        "--model-path", default="/data/models/MOSS-VL-Realtime"
    )
    parser.add_argument("--fps", type=float, default=1.0)
    args = parser.parse_args()
    paths = sorted([*args.frames.glob("*.jpg"), *args.frames.glob("*.png")])
    if not paths:
        raise SystemExit(f"No JPG/PNG frames found under {args.frames}")
    controller = MossRealtimeController(args.model_path)
    controller.start(args.task)
    try:
        for index, path in enumerate(paths):
            controller.push_frame(
                Frame(timestamp=index / args.fps, image=path, frame_id=path.name)
            )
            time.sleep(1.0 / args.fps)
            for decision in controller.poll():
                print(json.dumps(decision.__dict__, ensure_ascii=False, default=str))
    finally:
        controller.close()


if __name__ == "__main__":
    main()
