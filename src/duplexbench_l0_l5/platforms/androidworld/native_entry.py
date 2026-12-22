"""Apply AndroidWorld's episode entry after task initialization, once per run."""

from typing import Any


def enter_initialized_task(env: Any, task: Any) -> dict:
    """Match episode_runner -> agent.reset -> env.reset, without data reset.

    Call after all task initializers and before the first observation. Do not
    call when creating a delegated agent or resuming either live workspace.
    """
    go_home = bool(task.start_on_home_screen)
    env.reset(go_home=go_home)
    return {
        'entrypoint': 'android_world.episode_runner.run_episode:agent.reset',
        'start_on_home_screen': go_home,
        'phase': 'after_joint_initialization_before_first_observation',
        'task_data_reinitialized': False,
    }
