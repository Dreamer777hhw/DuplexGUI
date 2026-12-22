"""Run a command on its own Xvfb display; clean up only that display."""
import argparse
import os
from pathlib import Path
import select
import shutil
import subprocess
import tempfile


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--xvfb', default=os.environ.get('DUPLEXBENCH_XVFB') or shutil.which('Xvfb') or str(
        Path(__file__).resolve().parents[2] / 'third_party/xvfb/usr/bin/Xvfb'))
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if not command:
        parser.error('a command is required')
    geometry = os.environ.get('DUPLEXBENCH_NATIVE_DISPLAY', '1280x960')
    dimensions = geometry.split('x')
    if len(dimensions) != 2 or not all(v.isdigit() and 320 <= int(v) <= 4096 for v in dimensions):
        raise ValueError('Invalid native display geometry')
    with tempfile.TemporaryDirectory(prefix='hhw-cualite-display-') as directory:
        authority = Path(directory) / 'Xauthority'
        authority.touch()
        read_fd, write_fd = os.pipe()
        with (Path(directory) / 'xvfb.log').open('w+') as log:
            server = subprocess.Popen([
                args.xvfb, '-displayfd', str(write_fd), '-screen', '0', geometry + 'x24',
                '-nolisten', 'tcp', '-ac',
            ], pass_fds=(write_fd,), stdout=log, stderr=log)
            os.close(write_fd)
            try:
                if not select.select([read_fd], [], [], 15)[0]:
                    raise RuntimeError('Xvfb did not allocate a display in 15 seconds')
                display = os.read(read_fd, 100).decode().strip()
                if not display.isdigit():
                    log.seek(0)
                    raise RuntimeError(f'Xvfb startup failed: {log.read()}')
                env = dict(os.environ, DISPLAY=f':{display}', XAUTHORITY=str(authority))
                clipboard_bin = Path(__file__).resolve().parents[2] / 'third_party/clipboard_runtime/usr/bin'
                if (clipboard_bin / 'xclip').is_file():
                    env['PATH'] = str(clipboard_bin) + os.pathsep + env.get('PATH', '')
                print(f'Owned isolated desktop DISPLAY=:{display}', flush=True)
                result = subprocess.run(command, env=env)
            finally:
                os.close(read_fd)
                server.terminate()
                server.wait(timeout=10)
    raise SystemExit(result.returncode)


if __name__ == '__main__':
    main()
