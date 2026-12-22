"""Choose installed platform environments without relying on the shell's base Conda."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]


def direct_web(model, episode):
    return model in {'owl', 'ui_venus_2', 'mai'} and episode['base_task']['platform'] == 'webarena'


def web_command(command):
    python = os.environ.get('DUPLEXBENCH_WEB_PYTHON', 'python3')
    return [python, str(Path(__file__).resolve().parents[3]/'scripts/run_with_xvfb.py'), '--', python, *command[1:]]


def web_environment(env):
    env = dict(env)
    env['PYTHONPATH'] = os.pathsep.join([
        str(ROOT/'third_party/cua-lite'),
        str(Path(__file__).resolve().parents[3]/'src'), str(ROOT/'vendor/OSWorld'), env.get('PYTHONPATH','')])
    
    env['DUPLEXBENCH_WEB_MODE'] = 'axtree_bid'
    env['DUPLEXBENCH_EVAL_CLI'] = str(Path(__file__).resolve().parents[3]/'scripts/webarena_verified_cli.sh')
    return env
