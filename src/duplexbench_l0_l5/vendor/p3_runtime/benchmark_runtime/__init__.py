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
from .entrypoints import (
    RUNTIME_ENTRYPOINTS,
    RuntimeEntrypoint,
    audit_runtime_entrypoints,
    audit_standard_support_modules,
)

__all__ = [
    "BrowserRecordingSpec",
    "EnvironmentPreparationError",
    "EpisodeArtifacts",
    "EpisodeRuntime",
    "InfrastructureError",
    "RuntimePolicy",
    "RUNTIME_ENTRYPOINTS",
    "RuntimeEntrypoint",
    "RuntimeProfile",
    "RuntimeStage",
    "WebArenaEnvironment",
    "action_error",
    "audit_runtime_entrypoints",
    "audit_standard_support_modules",
    "counts_as_successful_task_action",
]
