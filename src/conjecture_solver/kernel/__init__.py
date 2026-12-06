"""Modular internals for the model-independent campaign execution kernel."""

from __future__ import annotations

from .adjudication import KernelAdjudicationMixin
from .jobs import KernelJobsMixin
from .observations import KernelObservationsMixin
from .operations import KernelOperationsMixin
from .resources import KernelResourcesMixin
from .store import KernelStoreMixin
from .types import (
    ACTION_JOURNAL_FILE,
    BUDGET_FILE,
    RESOURCE_SNAPSHOT_DIRECTORY,
    RESOURCE_SNAPSHOT_RECORD,
    RUNTIME_SCHEMA_VERSION,
    SNAPSHOT_MAX_ARTIFACTS,
    SNAPSHOT_MAX_JOBS,
    SNAPSHOT_MAX_LITERATURE_SEARCHES,
    CampaignBudgetExceededError,
    CampaignOperationFailedError,
    CampaignOperationInProgressError,
    CampaignWriterBusyError,
    _failed_operation_replay_message,
)

__all__ = [
    "ACTION_JOURNAL_FILE",
    "BUDGET_FILE",
    "RESOURCE_SNAPSHOT_DIRECTORY",
    "RESOURCE_SNAPSHOT_RECORD",
    "RUNTIME_SCHEMA_VERSION",
    "SNAPSHOT_MAX_ARTIFACTS",
    "SNAPSHOT_MAX_JOBS",
    "SNAPSHOT_MAX_LITERATURE_SEARCHES",
    "CampaignBudgetExceededError",
    "CampaignOperationFailedError",
    "CampaignOperationInProgressError",
    "CampaignWriterBusyError",
    "KernelAdjudicationMixin",
    "KernelJobsMixin",
    "KernelObservationsMixin",
    "KernelOperationsMixin",
    "KernelResourcesMixin",
    "KernelStoreMixin",
    "_failed_operation_replay_message",
]
