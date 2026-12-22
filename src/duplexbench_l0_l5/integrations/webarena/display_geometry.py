"""Shared dimensions for the isolated WebArena desktop and its observer."""

import os


def native_display_size():
    dimensions = os.environ.get('DUPLEXBENCH_NATIVE_DISPLAY', '1280x960').split('x')
    if len(dimensions) != 2 or not all(
            value.isdigit() and 320 <= int(value) <= 4096 for value in dimensions):
        raise ValueError('Invalid native display geometry')
    return tuple(map(int, dimensions))
