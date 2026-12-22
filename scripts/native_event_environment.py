"""Select the already established native desktop WebArena execution shell."""
import os
from pathlib import Path
import subprocess
import sys


def bootstrap(args, episode, entry):
    if args.model not in {'owl','ui_venus_2','mai'} or episode['base_task']['platform']!='webarena':
        return None
    bench=Path(entry).resolve().parents[1]
    if os.environ.get('DUPLEXBENCH_NATIVE_WEB_EVENT_BOOTSTRAPPED')=='1':
        return None
    env={**os.environ,'DUPLEXBENCH_NATIVE_WEB_EVENT_BOOTSTRAPPED':'1',
         'DUPLEXBENCH_DIRECT_ENTRY_SCRIPT':str(Path(entry).resolve())}
    return subprocess.call(['bash',str(bench/'scripts/run_direct_web_episode.sh'),*sys.argv[1:]],env=env)
