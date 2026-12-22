#!/usr/bin/env bash
set -euo pipefail
bench="$(cd -- "$(dirname -- "$0")/.." && pwd)"
workspace="$(dirname "$bench")"
export PYTHONPATH="$workspace/third_party/cua-lite:$bench/src:$workspace/vendor/OSWorld"
export DUPLEXBENCH_EVAL_CLI="$bench/scripts/webarena_verified_cli.sh"
export DUPLEXBENCH_WEB_MODE=axtree_bid PYTHONUNBUFFERED=1
unset HTTP_PROXY HTTPS_PROXY ALL_PROXY http_proxy https_proxy all_proxy
export NO_PROXY=localhost,127.0.0.1,::1 no_proxy=localhost,127.0.0.1,::1
python="${DUPLEXBENCH_WEB_PYTHON:-python3}"
exec "$python" "$bench/scripts/run_with_xvfb.py" -- "$python" "${DUPLEXBENCH_DIRECT_ENTRY_SCRIPT:?}" "$@"
