"""Shared execution substrate for DuplexBench benchmark scenarios."""

from .actions import action_error, counts_as_successful_task_action
from .artifacts import EpisodeArtifacts
from .browser import BrowserRecordingSpec
from .contracts import (
    InfrastructureError,
    RuntimePolicy,
    RuntimeProfile,
    RuntimeStage,
)
from .environment import EnvironmentPreparationError, WebArenaEnvironment
from .episode import EpisodeRuntime

__all__ = [
    "BrowserRecordingSpec",
    "EnvironmentPreparationError",
    "EpisodeArtifacts",
    "EpisodeRuntime",
    "InfrastructureError",
    "RuntimePolicy",
    "RuntimeProfile",
    "RuntimeStage",
    "WebArenaEnvironment",
    "action_error",
    "counts_as_successful_task_action",
]
