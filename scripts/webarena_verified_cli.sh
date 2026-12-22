#!/usr/bin/env bash
set -euo pipefail
workspace="$(cd -- "$(dirname -- "$0")/../.." && pwd)"
export PYTHONPATH="$workspace/webarena-verified/src"
exec "${DUPLEXBENCH_EVAL_PYTHON:-python3}" -m webarena_verified "$@"
