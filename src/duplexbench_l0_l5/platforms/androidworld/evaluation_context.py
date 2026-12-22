"""Observation-only facade for official Android evaluators at L5 boundaries.

Native controller queries remain available, including database/file reads.
This facade blocks GUI actions/reset APIs; it is not a sandbox for arbitrary
third-party Python or shell commands.
"""

class ObservationalEnv:
    def __init__(self, env):
        self._env = env

    def __getattr__(self, name):
        if name in {'execute_action','execute_actions','reset','close'}:
            raise ValueError('Evaluator attempted environment mutation: '+name)
        return getattr(self._env, name)
