"""Auditable inventory of benchmark execution entry points.

Only standardized entries may produce current formal runtime evidence.  Legacy
entries remain listed for reproducibility, but their outputs are diagnostic.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal


EntrypointStatus = Literal["formal", "diagnostic", "legacy_diagnostic"]


@dataclass(frozen=True)
class RuntimeEntrypoint:
    path: str
    scenarios: tuple[str, ...]
    status: EntrypointStatus
    standardized: bool
    note: str


RUNTIME_ENTRYPOINTS = (
    RuntimeEntrypoint(
        "scripts/run_v1_online_api.py",
        ("P1", "P2", "P4"),
        "formal",
        True,
        "Current event-driven WebArena runner.",
    ),
    RuntimeEntrypoint(
        "scripts/run_p2_latent_browser_witness_v1.py",
        ("P2",),
        "formal",
        True,
        "Latent-need browser and ambient-event witness.",
    ),
    RuntimeEntrypoint(
        "scripts/run_verified_browsergym.py",
        ("P1-control", "P3-control"),
        "formal",
        True,
        "Official single-task control runner used for matched admission.",
    ),
    RuntimeEntrypoint(
        "scripts/run_p3_browsergym_joint.py",
        ("P3",),
        "formal",
        True,
        "Current joint A+B BrowserGym runner.",
    ),
    RuntimeEntrypoint(
        "scripts/run_p3_concurrent_paradigm_v1.py",
        ("P3-legacy-paradigm",),
        "diagnostic",
        True,
        "Legacy screenshot+DOM paradigm runner; formal profile is rejected. Current JoyAI/MOSS runs use the official BrowserGym P1-P3 runners through formal_bridge.",
    ),
    RuntimeEntrypoint(
        "scripts/run_p1_shared_state_replay_v1.py",
        ("P1",),
        "diagnostic",
        True,
        "Shared-boundary fingerprint verifier; not a model score.",
    ),
    RuntimeEntrypoint(
        "scripts/run_androidworld_control.py",
        ("AndroidWorld-control",),
        "diagnostic",
        True,
        "AndroidWorld original-task control runner; formal status waits for mobile P1/P3 compilers.",
    ),
    RuntimeEntrypoint(
        "scripts/run_v1_stateful_witnesses.py",
        ("P1-legacy",),
        "legacy_diagnostic",
        False,
        "Pre-boundary P1 witness protocol.",
    ),
    RuntimeEntrypoint(
        "scripts/run_v02_dynamic_api.py",
        ("P1-legacy",),
        "legacy_diagnostic",
        False,
        "v0.2 dynamic protocol retained for artifact reproduction.",
    ),
    RuntimeEntrypoint(
        "scripts/run_v03_online_api.py",
        ("P1-legacy",),
        "legacy_diagnostic",
        False,
        "v0.3 online protocol retained for artifact reproduction.",
    ),
    RuntimeEntrypoint(
        "scripts/run_verified_api.py",
        ("control-legacy",),
        "legacy_diagnostic",
        False,
        "Custom DOM control runner superseded by BrowserGym controls.",
    ),
    RuntimeEntrypoint(
        "scripts/run_p3_async_api.py",
        ("P3-legacy",),
        "legacy_diagnostic",
        False,
        "Cancelled/stale-result P3 protocol superseded by concurrent A+B.",
    ),
)

STANDARD_SUPPORT_MODULES = (
    "benchmark_runtime",
    "scripts/model_interfaces.py",
    "scripts/webarena_runtime_v1.py",
    "scripts/webarena_browser_actions.py",
    "scripts/webarena_gui_adapter.py",
    "scripts/browsergym_adapter.py",
    "scripts/webarena_request_utils.py",
    "scripts/webarena_task_contract.py",
    "scripts/v1_gui_agent.py",
    "interaction_paradigms",
    "androidworld_runtime",
)

LEGACY_RUNNER_MODULES = (
    "run_verified_api",
    "run_v1_stateful_witnesses",
    "run_v02_dynamic_api",
    "run_v03_online_api",
    "run_p3_async_api",
)


def audit_runtime_entrypoints(root: Path) -> list[dict[str, object]]:
    """Return machine-readable entrypoint classification and import checks."""

    report = []
    for entry in RUNTIME_ENTRYPOINTS:
        path = root / entry.path
        exists = path.is_file()
        source = path.read_text(encoding="utf-8") if exists else ""
        imports_shared_runtime = "from benchmark_runtime import" in source
        legacy_imports = sorted(
            name
            for name in LEGACY_RUNNER_MODULES
            if f"from {name} import" in source
        )
        passed = exists and (
            imports_shared_runtime and not legacy_imports
            if entry.standardized
            else entry.status == "legacy_diagnostic"
        )
        report.append(
            {
                "path": entry.path,
                "scenarios": list(entry.scenarios),
                "status": entry.status,
                "standardized": entry.standardized,
                "exists": exists,
                "imports_shared_runtime": imports_shared_runtime,
                "legacy_runner_imports": legacy_imports,
                "passed": passed,
                "note": entry.note,
            }
        )
    return report


def audit_standard_support_modules(root: Path) -> list[dict[str, object]]:
    """Check that shared runtime/model/browser modules do not depend on runners."""

    report = []
    for relative in STANDARD_SUPPORT_MODULES:
        path = root / relative
        files = sorted(path.rglob("*.py")) if path.is_dir() else [path]
        legacy_imports: list[dict[str, str]] = []
        for source_path in files:
            source = source_path.read_text(encoding="utf-8")
            for name in LEGACY_RUNNER_MODULES:
                if f"from {name} import" in source:
                    legacy_imports.append(
                        {"path": str(source_path.relative_to(root)), "module": name}
                    )
        report.append(
            {
                "path": relative,
                "exists": path.exists(),
                "legacy_runner_imports": legacy_imports,
                "passed": path.exists() and not legacy_imports,
            }
        )
    return report
