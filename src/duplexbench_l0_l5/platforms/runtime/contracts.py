"""Typed contracts shared by P1-P3 runtimes."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from enum import Enum
from typing import Any


class RuntimeProfile(str, Enum):
    """Execution profiles with explicit reproducibility guarantees."""

    FORMAL = "formal"
    DIAGNOSTIC = "diagnostic"


class RuntimeStage(str, Enum):
    PREPARE = "prepare"
    EXECUTE = "execute"
    FINALIZE = "finalize"
    EVALUATE = "evaluate"


@dataclass(frozen=True)
class RuntimePolicy:
    """Environment policy applied before an episode starts."""

    profile: RuntimeProfile = RuntimeProfile.FORMAL
    reset_strategy: str = "recreate"
    skip_reset: bool = False

    def __post_init__(self) -> None:
        if self.profile == RuntimeProfile.FORMAL:
            if self.skip_reset:
                raise ValueError("formal runtime forbids skip_reset")
            if self.reset_strategy != "recreate":
                raise ValueError("formal runtime requires reset_strategy='recreate'")

    @classmethod
    def from_values(
        cls,
        profile: str | RuntimeProfile = RuntimeProfile.FORMAL,
        *,
        reset_strategy: str = "recreate",
        skip_reset: bool = False,
    ) -> "RuntimePolicy":
        return cls(RuntimeProfile(profile), reset_strategy, skip_reset)

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["profile"] = self.profile.value
        return result


@dataclass(frozen=True)
class RuntimeFailure:
    stage: RuntimeStage
    error_type: str
    message: str

    def to_dict(self) -> dict[str, str]:
        return {
            "stage": self.stage.value,
            "error_type": self.error_type,
            "message": self.message,
        }


class InfrastructureError(RuntimeError):
    """A runtime failure that must not be scored as model behavior."""

    def __init__(
        self,
        message: str,
        *,
        stage: RuntimeStage = RuntimeStage.PREPARE,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.stage = stage
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage.value,
            "error_type": type(self).__name__,
            "message": str(self),
            "details": self.details,
        }
