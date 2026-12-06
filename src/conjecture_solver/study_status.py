"""Shared, read-only native-study status and a quiet live terminal display.

This facade intentionally remains a ``.py`` file holding the canonical
``USAGE_COST_NOTE`` string literal while delegating implementation to the
acyclic ``_study_status`` subpackage.
"""

from __future__ import annotations

from ._study_status.core import study_status
from ._study_status.experiments import (
    build_live_experiments,
    build_live_swarm_imports,
    read_study_experiment,
)
from ._study_status.io import (
    MAX_STUDY_EXPERIMENT_CONSOLE_BYTES,
    read,
    supervisor_directory,
)
from ._study_status.snapshots import minimal_snapshot, native_snapshot_overlay
from ._study_status.terminal import TerminalProgress, status_line
from ._study_status.timeline import (
    _read_director_decisions_readonly,
    build_live_now,
    build_live_timeline,
)

USAGE_COST_NOTE = "Token counts only; check your provider for billing."

__all__ = [
    "MAX_STUDY_EXPERIMENT_CONSOLE_BYTES",
    "TerminalProgress",
    "USAGE_COST_NOTE",
    "_read_director_decisions_readonly",
    "build_live_experiments",
    "build_live_now",
    "build_live_swarm_imports",
    "build_live_timeline",
    "minimal_snapshot",
    "native_snapshot_overlay",
    "read",
    "read_study_experiment",
    "status_line",
    "study_status",
    "supervisor_directory",
]
