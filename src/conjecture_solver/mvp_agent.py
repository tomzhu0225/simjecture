"""Minimal natural-language autonomous-research agent in a real sandbox.

Thin re-export facade preserving all public action models, sandbox/runner
classes, ``CampaignKernel``, ``time`` module seam, and security-gate AST/token
invariants across ``mvp_{schemas,sandbox,prompts,provenance,preflight,
adjudication,actions,prompting,reporting,runner}``.
"""

from __future__ import annotations

import time
from typing import Literal

from .mvp_runner import MVPAgentRunner
from .mvp_sandbox import BubblewrapSandbox
from .mvp_schemas import (
    _ARGV_OUTPUT_PATH_FLAGS,
    MVP_AGENT_ACTION_ADAPTER,
    ModelCompletionRetriesExhausted,
    MVPActionBase,
    MVPActionKind,
    MVPAdjudicationRecord,
    MVPAgentAction,
    MVPAgentReport,
    MVPArtifactInput,
    MVPAuthorAndRunCapabilityAction,
    MVPCapabilityExecutionStage,
    MVPCloseClaimAction,
    MVPExecutionActionBase,
    MVPFinishAction,
    MVPJudgeDecision,
    MVPJudgeVerdict,
    MVPLinkClaimEvidenceAction,
    MVPListClaimsAction,
    MVPListFilesAction,
    MVPListSkillsAction,
    MVPLoopStage,
    MVPLoopState,
    MVPMaterializeSkillResourceAction,
    MVPReadFileAction,
    MVPReadSkillAction,
    MVPRegisterClaimAction,
    MVPRegisterEvidenceContractAction,
    MVPRequestAdjudicationAction,
    MVPResearchRole,
    MVPRunCapabilityAction,
    MVPRunPythonAction,
    MVPSearchLiteratureAction,
    MVPWriteFileAction,
    SandboxCommandResult,
    _MVPAgentConfigBase,
    parse_mvp_action,
)
from .mvp_schemas import (
    BWRAP_ISOLATION_FLAGS as _SCHEMA_BWRAP_ISOLATION_FLAGS,
)

# Canonical fail-closed Bubblewrap isolation flags (checked by CI-SEC-SBX-003).
BWRAP_ISOLATION_FLAGS: tuple[str, ...] = (
    "--unshare-all",
    "--die-with-parent",
    "--new-session",
    "--clearenv",
)
if BWRAP_ISOLATION_FLAGS != _SCHEMA_BWRAP_ISOLATION_FLAGS:
    raise RuntimeError("BWRAP_ISOLATION_FLAGS diverged from mvp_schemas")


class MVPAgentConfig(_MVPAgentConfigBase):
    """MVP sandbox and loop configuration with fail-closed bubblewrap default."""

    execution_backend: Literal["bubblewrap", "proot-cooperative", "process-cooperative"] = (
        "bubblewrap"
    )


# Compatibility re-export for callers that historically imported all MVP
# runtime types from this module.  The import is safe at module end and keeps
# CampaignKernel available as a first-class model-neutral entry point.
from .campaign_kernel import CampaignKernel  # noqa: E402  # isort: skip

__all__ = [
    "BWRAP_ISOLATION_FLAGS",
    "MVP_AGENT_ACTION_ADAPTER",
    "BubblewrapSandbox",
    "CampaignKernel",
    "MVPActionBase",
    "MVPActionKind",
    "MVPAdjudicationRecord",
    "MVPAgentAction",
    "MVPAgentConfig",
    "MVPAgentReport",
    "MVPAgentRunner",
    "MVPArtifactInput",
    "MVPAuthorAndRunCapabilityAction",
    "MVPCapabilityExecutionStage",
    "MVPCloseClaimAction",
    "MVPExecutionActionBase",
    "MVPFinishAction",
    "MVPJudgeDecision",
    "MVPJudgeVerdict",
    "MVPLinkClaimEvidenceAction",
    "MVPListClaimsAction",
    "MVPListFilesAction",
    "MVPListSkillsAction",
    "MVPLoopStage",
    "MVPLoopState",
    "MVPMaterializeSkillResourceAction",
    "MVPReadFileAction",
    "MVPReadSkillAction",
    "MVPRegisterClaimAction",
    "MVPRegisterEvidenceContractAction",
    "MVPRequestAdjudicationAction",
    "MVPResearchRole",
    "MVPRunCapabilityAction",
    "MVPRunPythonAction",
    "MVPSearchLiteratureAction",
    "MVPWriteFileAction",
    "ModelCompletionRetriesExhausted",
    "SandboxCommandResult",
    "_ARGV_OUTPUT_PATH_FLAGS",
    "parse_mvp_action",
    "time",
]
