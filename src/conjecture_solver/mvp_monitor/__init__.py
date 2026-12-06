"""Read-only projection of durable natural-language MVP run artifacts.

The monitor never writes to a run directory. Claim ledgers and terminal reports
remain authoritative; model prose is only used to name the current typed action.
"""

from __future__ import annotations

from .actions import action_details, humanize_action
from .discovery import discover_recent_runs, installed_capability_descriptors
from .formatting import (
    claim_status_marker,
    format_age,
    format_bytes,
    format_duration,
    format_human_status,
    phase_label,
)
from .io import (
    contained_path,
    directory_bytes,
    list_contained_artifacts,
    load_json_object,
    read_new_transcript_records,
)
from .models import (
    DEFAULT_RECENT_EVENT_LIMIT,
    OPERATOR_INPUT_DIR,
    TERMINAL_REPORT_STATUSES,
    ArtifactPaths,
    ClaimSummary,
    ComputeExecutionSummary,
    ContainedArtifact,
    CurrentAction,
    HeartbeatObservation,
    HumanizedEvent,
    ModelTokenUsage,
    MVPRunSnapshot,
    RecentRun,
    RunIdentity,
    RunPhase,
    TerminalReportSummary,
    TokenUsageSummary,
    TranscriptCursor,
    utc_now,
)
from .monitor import MVPRunMonitor, load_run_snapshot
from .watch import watch_run

__all__ = [
    "ArtifactPaths",
    "ClaimSummary",
    "ComputeExecutionSummary",
    "ContainedArtifact",
    "CurrentAction",
    "DEFAULT_RECENT_EVENT_LIMIT",
    "HeartbeatObservation",
    "HumanizedEvent",
    "MVPRunMonitor",
    "MVPRunSnapshot",
    "ModelTokenUsage",
    "OPERATOR_INPUT_DIR",
    "RecentRun",
    "RunIdentity",
    "RunPhase",
    "TERMINAL_REPORT_STATUSES",
    "TerminalReportSummary",
    "TokenUsageSummary",
    "TranscriptCursor",
    "action_details",
    "claim_status_marker",
    "contained_path",
    "directory_bytes",
    "discover_recent_runs",
    "format_age",
    "format_bytes",
    "format_duration",
    "format_human_status",
    "humanize_action",
    "installed_capability_descriptors",
    "list_contained_artifacts",
    "load_json_object",
    "load_run_snapshot",
    "phase_label",
    "read_new_transcript_records",
    "utc_now",
    "watch_run",
]
