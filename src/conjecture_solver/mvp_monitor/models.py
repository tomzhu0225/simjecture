"""Leaf data models and state containers for ``mvp_monitor``.

Kept free of ``study_status`` imports so ``_study_status`` can construct
``MVPRunSnapshot`` objects without creating a circular dependency.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from pydantic import Field

from ..models import StrictModel
from ..mvp_agent import MVPLoopState

if TYPE_CHECKING:
    from ..mvp_agent import MVPAgentAction

TERMINAL_REPORT_STATUSES = frozenset(
    {"completed", "cancelled", "provider_failed", "budget_exhausted"}
)
OPERATOR_INPUT_DIR = "operator_input"
DEFAULT_RECENT_EVENT_LIMIT = 40
_CANONICAL_CLAIM_ID_RE = re.compile(r"^claim_[a-z0-9_]+$")
_MAX_RETAINED_EVENTS = 80
_MAX_CONSOLE_EXCERPT_CHARS = 12_000
_MAX_PROJECTED_EXECUTIONS = 100
_EXECUTION_ACTION_NAMES = frozenset(
    {"run_python", "run_capability", "author_and_run_capability"}
)


def _canonical_claim_id(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned if _CANONICAL_CLAIM_ID_RE.fullmatch(cleaned) else None


def utc_now() -> datetime:
    return datetime.now(UTC)


class RunPhase(StrEnum):
    """Operator-facing phase derived from durable artifacts, not process liveness."""

    INITIALIZED = "initialized"
    INCOMPLETE = "incomplete"
    PAUSED = "paused"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    PROVIDER_FAILED = "provider_failed"
    BUDGET_EXHAUSTED = "budget_exhausted"


class TranscriptCursor(StrictModel):
    """Byte-oriented resume point for an append-only transcript."""

    inode: int | None = None
    offset: int = Field(default=0, ge=0)
    size: int = Field(default=0, ge=0)
    mtime_ns: int | None = None


class RunIdentity(StrictModel):
    run_directory: str
    campaign_id: str | None = None
    hypothesis: str | None = None
    campaign_instruction: str | None = None
    manifest_schema_version: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    skill_hashes: dict[str, str] = Field(default_factory=dict)
    capability_hashes: dict[str, str] = Field(default_factory=dict)


class ClaimSummary(StrictModel):
    id: str
    status: str
    kind: str | None = None
    relation: str | None = None
    parent_id: str | None = None
    statement: str = ""
    evidence_count: int = Field(default=0, ge=0)
    sufficient_evidence_count: int = Field(default=0, ge=0)
    contract_count: int = Field(default=0, ge=0)
    closed_reason: str | None = None
    active: bool = False


class CurrentAction(StrictModel):
    iteration: int = Field(ge=1)
    action_name: str | None = None
    description: str
    pending: bool
    capability: str | None = None
    stage: str | None = None
    active_claim_id: str | None = None
    path: str | None = None
    model: str | None = None
    route: str | None = None
    research_note: str | None = None
    argv: tuple[str, ...] = ()
    durable_job_id: str | None = None
    wait_elapsed_seconds: float | None = Field(default=None, ge=0)


class HeartbeatObservation(StrictModel):
    iteration: int = Field(ge=1)
    elapsed_wall_seconds: float | None = None
    stdout_bytes: int | None = None
    stderr_bytes: int | None = None
    workspace_bytes: int | None = None
    observed_at: datetime | None = None
    age_seconds: float | None = None


class HumanizedEvent(StrictModel):
    sequence: int = Field(default=0, ge=0)
    kind: str
    iteration: int | None = None
    summary: str
    action_name: str | None = None
    research_note: str | None = None
    model: str | None = None
    route: str | None = None
    research_role: str | None = None
    outcome: str | None = None
    capability: str | None = None
    stage: str | None = None
    active_claim_id: str | None = None
    argv: tuple[str, ...] = ()
    console_excerpt: str | None = None
    returncode: int | None = None
    timed_out: bool | None = None
    elapsed_wall_seconds: float | None = None
    stdout_bytes: int | None = None
    stderr_bytes: int | None = None
    workspace_bytes: int | None = None


class ComputeExecutionSummary(StrictModel):
    machine: str | None = None
    remote_job: str | None = None
    transport_status: str | None = None
    assigned_gpu_ids: list[str] = Field(default_factory=list)
    id: str
    iteration: int = Field(ge=1)
    action_name: str
    description: str
    status: str
    capability: str | None = None
    stage: str | None = None
    active_claim_id: str | None = None
    argv: tuple[str, ...] = ()
    model: str | None = None
    route: str | None = None
    research_note: str | None = None
    console_excerpt: str | None = None
    returncode: int | None = None
    timed_out: bool | None = None
    elapsed_wall_seconds: float | None = None
    stdout_bytes: int | None = None
    stderr_bytes: int | None = None
    workspace_bytes: int | None = None


class ModelTokenUsage(StrictModel):
    model: str
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    turns: int = Field(default=0, ge=0)


class TokenUsageSummary(StrictModel):
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    cached_tokens: int = Field(default=0, ge=0)
    reasoning_tokens: int = Field(default=0, ge=0)
    turns: int = Field(default=0, ge=0)
    turns_missing_usage: int = Field(default=0, ge=0)
    by_model: tuple[ModelTokenUsage, ...] = ()
    label: str = "tokens: 0 in / 0 out / 0 total (0 turns)"


class TerminalReportSummary(StrictModel):
    status: str
    final_answer: str
    iterations: int = Field(ge=0)
    elapsed_wall_seconds: float = Field(ge=0)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    open_claim_ids: tuple[str, ...] = ()
    closed_claim_ids: tuple[str, ...] = ()
    finish_claim_notes: tuple[str, ...] = ()
    workspace_artifact_count: int = Field(default=0, ge=0)


class ArtifactPaths(StrictModel):
    run_directory: str
    manifest: str | None = None
    transcript: str | None = None
    report: str | None = None
    claim_ledger: str | None = None
    claim_summary: str | None = None
    loop_state: str | None = None
    adjudications: str | None = None
    artifact_provenance: str | None = None
    workspace: str | None = None
    controller_log: str | None = None
    operator_input: str | None = None


class ContainedArtifact(StrictModel):
    relative_path: str
    bytes: int = Field(ge=0)
    kind: str


class RecentRun(StrictModel):
    run_directory: str
    campaign_id: str | None = None
    phase: RunPhase
    hypothesis: str | None = None
    modified_at: datetime | None = None


class MVPRunSnapshot(StrictModel):
    phase: RunPhase
    phase_label: str
    identity: RunIdentity
    configured_wall_seconds: float | None = None
    elapsed_wall_seconds: float | None = None
    elapsed_is_estimate: bool = False
    iterations: int = Field(default=0, ge=0)
    action_counts: dict[str, int] = Field(default_factory=dict)
    claims: tuple[ClaimSummary, ...] = ()
    open_claim_ids: tuple[str, ...] = ()
    closed_claim_ids: tuple[str, ...] = ()
    current_action: CurrentAction | None = None
    loop_state: MVPLoopState
    latest_heartbeat: HeartbeatObservation | None = None
    recent_events: tuple[HumanizedEvent, ...] = ()
    execution_total: int = Field(default=0, ge=0)
    executions: tuple[ComputeExecutionSummary, ...] = ()
    report: TerminalReportSummary | None = None
    artifacts: ArtifactPaths
    workspace_bytes: int = Field(default=0, ge=0)
    last_model: str | None = None
    last_capability: str | None = None
    token_usage: TokenUsageSummary = Field(default_factory=TokenUsageSummary)
    pending_control: str | None = None
    warnings: tuple[str, ...] = ()
    transcript_cursor: TranscriptCursor = Field(default_factory=TranscriptCursor)


@dataclass
class _UsageState:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0
    usage_turns: int = 0
    missing_usage_turns: int = 0
    model_usage: dict[str, dict[str, int]] = field(default_factory=dict)

    def reset(self) -> None:
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.total_tokens = 0
        self.cached_tokens = 0
        self.reasoning_tokens = 0
        self.usage_turns = 0
        self.missing_usage_turns = 0
        self.model_usage.clear()


@dataclass
class _TranscriptState:
    assistant: dict[int, dict[str, Any]] = field(default_factory=dict)
    tools: dict[int, dict[str, Any]] = field(default_factory=dict)
    parsed_actions: dict[int, MVPAgentAction | None] = field(default_factory=dict)
    parsed_tools: dict[int, dict[str, Any] | None] = field(default_factory=dict)
    finalized_executions: dict[int, ComputeExecutionSummary] = field(default_factory=dict)
    last_heartbeat: dict[str, Any] | None = None
    last_heartbeat_observed_at: datetime | None = None
    events: list[HumanizedEvent] = field(default_factory=list)
    action_counts: Counter[str] = field(default_factory=Counter)
    last_model: str | None = None
    last_route: str | None = None
    last_capability: str | None = None
    parse_warnings: list[str] = field(default_factory=list)
    usage: _UsageState = field(default_factory=_UsageState)
    next_event_sequence: int = 0

    def reset(self) -> None:
        self.assistant.clear()
        self.tools.clear()
        self.parsed_actions.clear()
        self.parsed_tools.clear()
        self.finalized_executions.clear()
        self.last_heartbeat = None
        self.last_heartbeat_observed_at = None
        self.events.clear()
        self.action_counts.clear()
        self.last_model = None
        self.last_route = None
        self.last_capability = None
        self.parse_warnings.clear()
        self.usage.reset()
        self.next_event_sequence = 0
