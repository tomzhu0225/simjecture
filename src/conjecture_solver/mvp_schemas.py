"""Typed action grammar, configuration base, verdict, and report schemas for MVP campaigns."""

from __future__ import annotations

import json
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal, Protocol

from pydantic import Field, TypeAdapter, model_validator

from .literature import LiteratureSearchRecord
from .models import StrictModel
from .mvp_claims import (
    ClaimDisposition,
    ClaimEvidenceProvenance,
    ClaimEvidenceValidationCheck,
    ClaimExecutionBinding,
    ClaimInputArtifactProvenance,
    ClaimKind,
    ClaimRelation,
    ClaimRepairContext,
    EvidencePurpose,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from .literature import LiteratureSearchClient
    from .llm import CompletionResult, ModelRoute
    from .mvp_claims import MVPClaimLedgerStore
    from .mvp_guidance import MVPGuidedCommissioningPackage
    from .mvp_sandbox import BubblewrapSandbox
    from .mvp_skills import MVPCapabilityRegistry, MVPSkillCatalog

# Canonical Bubblewrap isolation flags (kept in sync with mvp_agent.BWRAP_ISOLATION_FLAGS).
BWRAP_ISOLATION_FLAGS: tuple[str, ...] = (
    "--unshare-all",
    "--die-with-parent",
    "--new-session",
    "--clearenv",
)

# Values passed to these options are produced by the command rather than
# pre-existing data consumed by it, so argv lineage audits exclude them.
_ARGV_OUTPUT_PATH_FLAGS = frozenset(
    {
        "--checkpoint",
        "--checkpoint-dir",
        "--checkpoint_dir",
        "--out",
        "--output",
        "--output-dir",
        "--output_dir",
        "--plot-dir",
        "--plot_dir",
        "--result",
        "--results",
        "--summary",
        "--work-dir",
        "--work_dir",
        "--workdir",
    }
)


class MVPActionKind(StrEnum):
    SEARCH_LITERATURE = "search_literature"
    WRITE_FILE = "write_file"
    READ_FILE = "read_file"
    LIST_FILES = "list_files"
    RUN_PYTHON = "run_python"
    LIST_SKILLS = "list_skills"
    READ_SKILL = "read_skill"
    MATERIALIZE_SKILL_RESOURCE = "materialize_skill_resource"
    RUN_CAPABILITY = "run_capability"
    AUTHOR_AND_RUN_CAPABILITY = "author_and_run_capability"
    REGISTER_CLAIM = "register_claim"
    REGISTER_EVIDENCE_CONTRACT = "register_evidence_contract"
    LINK_CLAIM_EVIDENCE = "link_claim_evidence"
    CLOSE_CLAIM = "close_claim"
    REQUEST_ADJUDICATION = "request_adjudication"
    LIST_CLAIMS = "list_claims"
    FINISH = "finish"


class MVPCapabilityExecutionStage(StrEnum):
    WORKBENCH = "workbench"
    EVIDENCE = "evidence"


class MVPActionBase(StrictModel):
    """Fields shared by every admitted model action."""

    research_note: str = Field(min_length=1)


class MVPArtifactInput(StrictModel):
    """Exact pre-existing file or recursively sealed data directory."""

    path: str = Field(min_length=1)
    sha256: str = Field(
        pattern=r"^[0-9a-f]{64}$",
        description=(
            "SHA-256 of the file, or of the deterministic directory manifest "
            "returned by the sandbox artifact metadata"
        ),
    )

    @model_validator(mode="after")
    def path_stays_in_workspace(self) -> MVPArtifactInput:
        requested = Path(self.path)
        if requested.is_absolute() or ".." in requested.parts or "\x00" in self.path:
            raise ValueError("input artifact path must stay within the relative workspace")
        return self


class MVPExecutionActionBase(MVPActionBase):
    input_artifacts: tuple[MVPArtifactInput, ...] | None = Field(
        default=None,
        description=(
            "Exact pre-existing data artifacts consumed by this execution. New "
            "actions should provide [] when the calculation is self-contained; "
            "None is retained only for legacy persisted actions."
        ),
    )

    @model_validator(mode="after")
    def input_artifact_paths_are_unique(self) -> MVPExecutionActionBase:
        paths = tuple(item.path for item in self.input_artifacts or ())
        if len(paths) != len(set(paths)):
            raise ValueError("execution input artifact paths must be unique")
        return self


class MVPSearchLiteratureAction(MVPActionBase):
    action: Literal[MVPActionKind.SEARCH_LITERATURE]
    query: str = Field(
        min_length=3,
        max_length=500,
        description=(
            "Search terms chosen from the hypothesis, model, mechanism, and desired "
            "validation benchmark"
        ),
    )
    purpose: str = Field(
        min_length=3,
        max_length=1000,
        description=(
            "What analogous result, benchmark, diagnostic, or boundary condition "
            "this search is intended to find"
        ),
    )
    max_results: int = Field(default=8, ge=1, le=20)


class MVPWriteFileAction(MVPActionBase):
    action: Literal[MVPActionKind.WRITE_FILE]
    path: str = Field(min_length=1)
    content: str


class MVPReadFileAction(MVPActionBase):
    action: Literal[MVPActionKind.READ_FILE]
    path: str = Field(min_length=1)
    start_line: int = Field(
        default=1,
        ge=1,
        le=10_000_000,
        description="One-based first line to return.",
    )
    line_count: int | None = Field(
        default=None,
        ge=1,
        le=400,
        description=(
            "Optional bounded line window. Use this to inspect source files instead "
            "of executing code that prints them."
        ),
    )


class MVPListFilesAction(MVPActionBase):
    action: Literal[MVPActionKind.LIST_FILES]
    path: str = Field(min_length=1)


class MVPRunPythonAction(MVPExecutionActionBase):
    action: Literal[MVPActionKind.RUN_PYTHON]
    argv: tuple[str, ...] = Field(min_length=1)
    active_claim_id: str | None = Field(
        default=None,
        description="Optional open claim this calculation is intended to challenge",
    )


class MVPListSkillsAction(MVPActionBase):
    action: Literal[MVPActionKind.LIST_SKILLS]


class MVPReadSkillAction(MVPActionBase):
    action: Literal[MVPActionKind.READ_SKILL]
    skill: str = Field(min_length=1)
    path: str | None = None


class MVPMaterializeSkillResourceAction(MVPActionBase):
    action: Literal[MVPActionKind.MATERIALIZE_SKILL_RESOURCE]
    skill: str = Field(min_length=1)
    source_path: str = Field(
        min_length=1,
        description="Contained path of the immutable skill resource to copy",
    )
    destination_path: str = Field(
        min_length=1,
        description="Workspace-relative destination for the exact resource bytes",
    )


class MVPRunCapabilityAction(MVPExecutionActionBase):
    action: Literal[MVPActionKind.RUN_CAPABILITY]
    capability: str = Field(min_length=1)
    argv: tuple[str, ...] = Field(min_length=1)
    stage: MVPCapabilityExecutionStage = Field(
        default=MVPCapabilityExecutionStage.EVIDENCE,
        description=(
            "Use workbench for freely revisable, non-evidentiary commissioning; "
            "use evidence only after prospective claim qualification"
        ),
    )
    active_claim_id: str | None = Field(
        default=None,
        min_length=7,
        description=(
            "Optional open claim for workbench provenance; required with a prior "
            "evidence contract when stage=evidence"
        ),
    )

    @model_validator(mode="after")
    def evidence_stage_has_claim(self) -> MVPRunCapabilityAction:
        if self.stage == MVPCapabilityExecutionStage.EVIDENCE and self.active_claim_id is None:
            raise ValueError("stage=evidence requires active_claim_id")
        return self


class MVPAuthorAndRunCapabilityAction(MVPExecutionActionBase):
    action: Literal[MVPActionKind.AUTHOR_AND_RUN_CAPABILITY]
    path: str = Field(
        min_length=1,
        description="Workspace-relative program path to author before execution",
    )
    content: str
    capability: str = Field(min_length=1)
    argv: tuple[str, ...] = Field(
        min_length=1,
        description="Capability argv whose first item must equal path",
    )
    stage: MVPCapabilityExecutionStage = Field(
        default=MVPCapabilityExecutionStage.EVIDENCE,
        description=(
            "Use workbench while authoring and revising; use evidence only for a "
            "prospectively contracted immutable program"
        ),
    )
    active_claim_id: str | None = Field(
        default=None,
        min_length=7,
        description=(
            "Optional open claim for workbench provenance; required with a prior "
            "evidence contract when stage=evidence"
        ),
    )

    @model_validator(mode="after")
    def authored_program_is_executed(self) -> MVPAuthorAndRunCapabilityAction:
        if self.argv[0] != self.path:
            raise ValueError("author_and_run_capability requires argv[0] to equal path")
        if self.stage == MVPCapabilityExecutionStage.EVIDENCE and self.active_claim_id is None:
            raise ValueError("stage=evidence requires active_claim_id")
        return self


class MVPRegisterClaimAction(MVPActionBase):
    action: Literal[MVPActionKind.REGISTER_CLAIM]
    claim_id: str = Field(
        min_length=7,
        description="Stable claim id matching claim_[a-z0-9_]+; claim_root is reserved",
    )
    statement: str = Field(min_length=8)
    kind: ClaimKind
    relation: ClaimRelation
    parent_id: str = Field(
        min_length=7,
        description="Parent claim id; use claim_root for children of the root hypothesis",
    )
    rationale: str = Field(min_length=8)
    repair: ClaimRepairContext | None = Field(
        default=None,
        description=(
            "Required only for relation=repairs. The cited counterexample motivates "
            "the child but is not evidence for it"
        ),
    )


class MVPRegisterEvidenceContractAction(MVPActionBase):
    action: Literal[MVPActionKind.REGISTER_EVIDENCE_CONTRACT]
    claim_id: str = Field(min_length=7)
    evidence_purpose: EvidencePurpose = Field(
        default=EvidencePurpose.CLAIM_DECISION,
        description=(
            "claim_decision can decide the immutable claim; terminal_record can only "
            "document an unresolved or instrument-limited terminal outcome"
        ),
    )
    observable: str = Field(
        min_length=8,
        description="Quantity or event that the experiment will measure",
    )
    expected_outcomes: str = Field(
        min_length=8,
        description="Competing observable outcomes and their claim implications",
    )
    decision_rule: str = Field(
        min_length=8,
        description="Prospective rule mapping observations to dispositions",
    )
    required_observation: str = Field(
        min_length=8,
        description="Minimum duration, samples, regimes, or coverage needed",
    )
    uncertainty_criterion: str = Field(
        min_length=8,
        description="Noise, error, replication, or numerical-uncertainty criterion",
    )
    inconclusive_conditions: str = Field(
        min_length=8,
        description="Conditions that require unresolved or instrument-limited closure",
    )
    validation_checks: tuple[ClaimEvidenceValidationCheck, ...] = Field(
        default=(),
        description=(
            "Optional exact assertions over a JSON evidence artifact. Commissioning "
            "claims used to qualify scientific capability execution must use one "
            "contract whose checks cover representation, physics_controls, boundaries, "
            "diagnostics, and numerical_regime. Interface-only checks do not qualify."
        ),
    )
    execution_binding: ClaimExecutionBinding | None = Field(
        default=None,
        description=(
            "Prospective exact capability/program/argv binding. The runner seals "
            "the program source hash before its first bound capability execution. "
            "Complete commissioning used for science must bind its commissioning "
            "command and enumerate every allowed later scientific command."
        ),
    )
    additional_execution_bindings: tuple[ClaimExecutionBinding, ...] = Field(
        default=(),
        description=(
            "Optional additional prospectively frozen program stages that may produce "
            "scientific evidence for the same contract, such as a derived-analysis "
            "program after a simulator. Each program requires its own supported "
            "instrument_of claim before execution."
        ),
    )


class MVPLinkClaimEvidenceAction(MVPActionBase):
    action: Literal[MVPActionKind.LINK_CLAIM_EVIDENCE]
    claim_id: str = Field(min_length=7)
    path: str = Field(
        min_length=1,
        description="Workspace-relative artifact path that supports or challenges the claim",
    )
    note: str = Field(min_length=1)
    observation_sufficient: bool = Field(
        description="Whether the evidence satisfies the active evidence contract",
    )
    observation_note: str = Field(
        min_length=8,
        description=("Why required observation and uncertainty conditions were or were not met"),
    )
    commissioning_claim_id: str | None = Field(
        default=None,
        pattern=r"^claim_[a-z0-9_]+$",
        description=(
            "Supported instrument_of claim that qualified the capability before this "
            "scientific artifact was generated"
        ),
    )


class MVPCloseClaimAction(MVPActionBase):
    action: Literal[MVPActionKind.CLOSE_CLAIM]
    claim_id: str = Field(min_length=7)
    status: ClaimDisposition
    reason: str = Field(min_length=8)
    contract_version: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Evidence-contract version governing a supported or falsified closure; "
            "defaults to the newest registered version"
        ),
    )

    @model_validator(mode="after")
    def closed_status_is_not_open(self) -> MVPCloseClaimAction:
        if self.status == ClaimDisposition.OPEN:
            raise ValueError("close_claim requires a non-open status")
        if (
            self.claim_id.strip().casefold() == "claim_root"
            and self.status == ClaimDisposition.SUPERSEDED
        ):
            raise ValueError(
                "do not supersede claim_root; close child claims and finish with a "
                "bounded account of the root"
            )
        return self


class MVPListClaimsAction(MVPActionBase):
    action: Literal[MVPActionKind.LIST_CLAIMS]


class MVPRequestAdjudicationAction(MVPActionBase):
    action: Literal[MVPActionKind.REQUEST_ADJUDICATION]
    claim_id: str = Field(min_length=7)
    contract_version: int | None = Field(
        default=None,
        ge=1,
        description="Contract version whose prospective evidence should be judged",
    )
    case_for_sufficiency: str = Field(
        min_length=16,
        description=(
            "Bounded argument that the falsification search and uncertainty checks "
            "are sufficient; the independent judge may reject it"
        ),
    )


class MVPFinishAction(MVPActionBase):
    action: Literal[MVPActionKind.FINISH]
    final_answer: str = Field(min_length=1)


MVPAgentAction = Annotated[
    MVPSearchLiteratureAction
    | MVPWriteFileAction
    | MVPReadFileAction
    | MVPListFilesAction
    | MVPRunPythonAction
    | MVPListSkillsAction
    | MVPReadSkillAction
    | MVPMaterializeSkillResourceAction
    | MVPRunCapabilityAction
    | MVPAuthorAndRunCapabilityAction
    | MVPRegisterClaimAction
    | MVPRegisterEvidenceContractAction
    | MVPLinkClaimEvidenceAction
    | MVPCloseClaimAction
    | MVPRequestAdjudicationAction
    | MVPListClaimsAction
    | MVPFinishAction,
    Field(discriminator="action"),
]
MVP_AGENT_ACTION_ADAPTER = TypeAdapter(MVPAgentAction)


def parse_mvp_action(content: str) -> MVPAgentAction:
    """Parse exactly one typed MVP action from a model response.

    The runner and any read-only monitor must share this helper so status
    projections cannot diverge from the executed action grammar.
    """

    stripped = content.strip()
    if stripped.startswith("```") and stripped.endswith("```"):
        lines = stripped.splitlines()
        stripped = "\n".join(lines[1:-1])
    try:
        return MVP_AGENT_ACTION_ADAPTER.validate_json(stripped)
    except ValueError as original_error:
        decoder = json.JSONDecoder()
        candidates: dict[str, MVPAgentAction] = {}
        for index, character in enumerate(stripped):
            if character != "{":
                continue
            try:
                value, _end = decoder.raw_decode(stripped[index:])
                action = MVP_AGENT_ACTION_ADAPTER.validate_python(value)
            except ValueError:
                continue
            candidates[action.model_dump_json()] = action
        if len(candidates) == 1:
            return next(iter(candidates.values()))
        if len(candidates) > 1:
            raise ValueError(
                "model response contains multiple distinct actions; return exactly "
                "one JSON action and no action was executed"
            ) from original_error
        raise original_error


class ModelCompletionRetriesExhausted(RuntimeError):
    """Raised when both configured model routes fail their recovery budget."""


class _MVPAgentConfigBase(StrictModel):
    execution_backend: Literal["bubblewrap", "proot-cooperative", "process-cooperative"] = (
        "bubblewrap"
    )
    max_iterations: int | None = Field(
        default=None,
        ge=1,
        description="Optional model-turn ceiling; null leaves turns unbounded",
    )
    max_wall_seconds: float = Field(default=21_600.0, gt=0)
    max_command_seconds: float = Field(default=600.0, gt=0)
    max_workspace_bytes: int = Field(default=536_870_912, gt=0)
    max_file_bytes: int = Field(default=67_108_864, gt=0)
    max_memory_bytes: int = Field(default=4_294_967_296, gt=0)
    max_tool_output_chars: int = Field(default=30_000, ge=1)
    command_heartbeat_seconds: float = Field(default=30.0, gt=0)
    recent_full_turns: int = Field(
        default=8,
        ge=1,
        description=(
            "Number of most recent assistant/tool turns retained in full when "
            "building the model prompt; older tool payloads are compacted"
        ),
    )
    max_model_retries: int = Field(
        default=3,
        ge=1,
        description=(
            "Maximum retries after an initial transient or empty model response; "
            "this does not limit successful model turns"
        ),
    )
    model_failover_after: int = Field(
        default=2,
        ge=1,
        description=(
            "Number of consecutive completion failures before switching to the "
            "alternate model route"
        ),
    )
    require_independent_contract_review: bool = Field(
        default=False,
        description=(
            "Host-reviewed contract and instrument qualification; "
            "required by persistent supervisors"
        ),
    )
    enforce_repair_loop: bool = Field(
        default=True,
        description=(
            "Require falsified scientific claims to lead to an explicit repair and "
            "require independent adjudication before a no-counterexample finish"
        ),
    )

    @model_validator(mode="after")
    def file_fits_workspace(self) -> _MVPAgentConfigBase:
        if self.max_file_bytes > self.max_workspace_bytes:
            raise ValueError("max_file_bytes cannot exceed max_workspace_bytes")
        if self.model_failover_after > self.max_model_retries:
            raise ValueError("model_failover_after cannot exceed max_model_retries")
        return self


class MVPLoopStage(StrEnum):
    COMMISSIONING = "commissioning"
    FALSIFICATION = "falsification"
    REPAIR = "repair"
    ADJUDICATION = "adjudication"
    COMPLETE = "complete"
    STOPPED = "stopped"


class MVPResearchRole(StrEnum):
    SCIENTIST = "scientist"
    REPAIR_SCIENTIST = "repair_scientist"
    FALSIFIER = "falsifier"
    JUDGE = "judge"


class MVPLoopState(StrictModel):
    schema_version: Literal["0.1.0"] = "0.1.0"
    stage: MVPLoopStage
    role: MVPResearchRole
    cycle: int = Field(default=1, ge=1)
    active_claim_id: str | None = Field(
        default=None,
        pattern=r"^claim_[a-z0-9_]+$",
    )
    status: Literal["active", "completed", "stopped"] = "active"
    iteration: int = Field(default=0, ge=0)
    detail: str = Field(min_length=1)
    updated_at: datetime


class MVPJudgeDecision(StrEnum):
    SUFFICIENT = "sufficient"
    INSUFFICIENT = "insufficient"


class MVPJudgeVerdict(StrictModel):
    claim_id: str = Field(pattern=r"^claim_[a-z0-9_]+$")
    contract_version: int = Field(ge=1)
    decision: MVPJudgeDecision
    scientific_disposition: ClaimDisposition | None = None
    claim_tested: bool | None = None
    contract_preserves_claim_semantics: bool | None = None
    rationale: str = Field(min_length=16)
    evidence_gaps: tuple[str, ...] = ()
    next_test: str | None = None

    @model_validator(mode="after")
    def verdict_fields_are_consistent(self) -> MVPJudgeVerdict:
        allowed = {
            ClaimDisposition.SUPPORTED,
            ClaimDisposition.FALSIFIED,
            ClaimDisposition.INSTRUMENT_LIMITED,
            ClaimDisposition.UNRESOLVED,
        }
        if self.scientific_disposition not in allowed | {None}:
            raise ValueError(
                "scientific_disposition must be supported, falsified, "
                "instrument_limited, unresolved, or null"
            )
        if self.decision == MVPJudgeDecision.INSUFFICIENT:
            if not self.evidence_gaps:
                raise ValueError("an insufficient verdict must name at least one evidence gap")
            if self.scientific_disposition is not None:
                raise ValueError("an insufficient verdict cannot assign a scientific disposition")
        elif self.scientific_disposition is not None:
            if self.evidence_gaps:
                raise ValueError("a sufficient verdict cannot retain evidence gaps")
            if self.next_test is not None:
                raise ValueError("a sufficient verdict cannot prescribe a next test")
            if self.contract_preserves_claim_semantics is not True:
                raise ValueError("a sufficient verdict must affirm immutable claim semantics")
            if (
                self.scientific_disposition
                in {ClaimDisposition.SUPPORTED, ClaimDisposition.FALSIFIED}
                and self.claim_tested is not True
            ):
                raise ValueError(
                    "support or falsification requires the immutable claim to be tested"
                )
        return self

    def require_explicit(self) -> MVPJudgeVerdict:
        """Reject legacy-shaped verdicts at every fresh judge trust boundary."""

        if self.claim_tested is None or self.contract_preserves_claim_semantics is None:
            raise ValueError(
                "fresh adjudication requires claim_tested and contract_preserves_claim_semantics"
            )
        if self.decision == MVPJudgeDecision.SUFFICIENT and self.scientific_disposition is None:
            raise ValueError(
                "a sufficient record verdict requires an explicit scientific_disposition"
            )
        return self


class MVPAdjudicationRecord(StrictModel):
    schema_version: Literal["0.1.0", "0.2.0"] = "0.2.0"
    iteration: int = Field(ge=1)
    operation_id: str | None = None
    case_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    requested_case: str
    verdict: MVPJudgeVerdict
    model: str
    route: str
    request_id: str | None = None
    usage: dict[str, Any] = Field(default_factory=dict)
    recorded_at: datetime


class SandboxCommandResult(StrictModel):
    isolation_backend: str = "bubblewrap"
    returncode: int | None
    stdout: str
    stderr: str
    timed_out: bool
    cancelled: bool = False
    workspace_exceeded: bool = False
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    heartbeat_count: int = Field(default=0, ge=0)
    wall_seconds: float = Field(ge=0)
    workspace_bytes: int = Field(ge=0)


class MVPAgentReport(StrictModel):
    schema_version: Literal["0.1.0", "0.2.0", "0.3.0", "0.4.0", "0.5.0", "0.6.0"] = "0.6.0"
    package_kind: Literal["natural_language_sandbox_mvp"] = "natural_language_sandbox_mvp"
    hypothesis: str = Field(min_length=1)
    campaign_instruction: str | None = None
    status: Literal["completed", "budget_exhausted", "provider_failed", "cancelled"]
    final_answer: str = Field(min_length=1)
    iterations: int = Field(ge=0)
    elapsed_wall_seconds: float = Field(ge=0)
    workspace_artifacts: dict[str, str]
    skill_hashes: dict[str, str] = Field(default_factory=dict)
    capability_hashes: dict[str, str] = Field(default_factory=dict)
    capability_preflights: dict[str, dict[str, Any]] = Field(default_factory=dict)
    guided_commissioning: dict[str, Any] = Field(default_factory=dict)
    literature_searches: tuple[LiteratureSearchRecord, ...] = ()
    claim_ledger: dict[str, Any] = Field(default_factory=dict)
    open_claim_ids: tuple[str, ...] = ()
    closed_claim_ids: tuple[str, ...] = ()
    finish_claim_notes: tuple[str, ...] = ()
    transcript_path: str
    started_at: datetime
    finished_at: datetime


if TYPE_CHECKING:

    class MVPRunnerProtocol(Protocol):
        """Structural contract implemented by ``MVPAgentRunner`` for helper modules."""

        SYSTEM_PROMPT: str
        hypothesis: str
        campaign_instruction: str | None
        output: Path
        completion_client: Any
        sandbox: BubblewrapSandbox
        config: _MVPAgentConfigBase
        skills: MVPSkillCatalog
        capabilities: MVPCapabilityRegistry
        guided_commissioning: MVPGuidedCommissioningPackage | None
        guided_commissioning_descriptor: dict[str, Any]
        literature_search: LiteratureSearchClient | None
        route: ModelRoute
        escalation_reason: str | None
        transcript: Path
        report_path: Path
        manifest_path: Path
        artifact_provenance_path: Path
        claim_ledger_path: Path
        adjudications_path: Path
        loop_state_path: Path
        capability_preflights_path: Path
        literature_searches_path: Path
        guided_commissioning_path: Path
        guided_commissioning_snapshot: Path
        capability_preflight_cache: Path
        claim_store: MVPClaimLedgerStore
        _artifact_provenance: dict[str, Any]
        _capability_preflights: dict[str, dict[str, Any]]
        _literature_searches: list[LiteratureSearchRecord]
        _adjudications: list[MVPAdjudicationRecord]
        _literature_startup_grandfathered: bool
        _compacted_message_cache: dict[tuple[int, int, str, str], dict[str, str]]
        _pinned_skill_cache: dict[str, Any]
        _kernel_operation_id: str | None
        _external_prompt_owner: bool

        def _append(self, record: dict[str, Any]) -> None: ...
        def _effective_system_prompt(self) -> str: ...
        def _initial_messages(self) -> list[dict[str, str]]: ...
        def _read_loop_state(self) -> MVPLoopState | None: ...
        def _set_loop_state(
            self,
            *,
            stage: MVPLoopStage,
            role: MVPResearchRole,
            active_claim_id: str | None,
            detail: str,
            iteration: int,
            status: Literal["active", "completed", "stopped"] = "active",
        ) -> MVPLoopState: ...
        def _repair_cycle(self) -> int: ...
        def _persist_adjudications(self) -> None: ...
        def _adjudication_packet(
            self,
            *,
            claim_id: str,
            contract_version: int,
            case_for_sufficiency: str,
        ) -> dict[str, Any]: ...
        def _prepare_adjudication_request(
            self,
            *,
            claim_id: str,
            contract_version: int | None,
            case_for_sufficiency: str,
        ) -> tuple[str, int, dict[str, Any]]: ...
        def _record_adjudication_verdict(
            self,
            *,
            claim_id: str,
            contract_version: int,
            case_for_sufficiency: str,
            verdict: MVPJudgeVerdict,
            iteration: int,
            model: str,
            route: str,
            request_id: str | None,
            usage: dict[str, Any] | None = None,
            content: str | None = None,
            operation_id: str | None = None,
            case_sha256: str | None = None,
        ) -> dict[str, Any]: ...
        def _request_adjudication(
            self, action: MVPRequestAdjudicationAction, *, iteration: int
        ) -> dict[str, Any]: ...
        def _adjudication_disposition(
            self, record: MVPAdjudicationRecord
        ) -> ClaimDisposition | None: ...
        def _accepted_adjudications(self) -> set[tuple[str, int, ClaimDisposition]]: ...
        def _adjudication_continues(self, claim_id: str, disposition: Any) -> bool: ...
        def _persist_artifact_provenance(self) -> None: ...
        def _persist_capability_preflights(self) -> None: ...
        def _persist_literature_searches(self) -> None: ...
        def _literature_attempt_required(self) -> bool: ...
        def _enforce_literature_startup(self, action: MVPAgentAction) -> None: ...
        def _program_metadata(self, relative: str | None) -> tuple[str | None, str | None]: ...
        def _resolve_input_artifacts(
            self, action: MVPAgentAction
        ) -> tuple[tuple[ClaimInputArtifactProvenance, ...], bool, tuple[str, ...]]: ...
        def _argv_input_coverage(
            self,
            *,
            command_argv: tuple[str, ...],
            artifact_path: str,
            input_artifacts_declared: bool,
            input_artifacts: tuple[ClaimInputArtifactProvenance, ...] | list[dict[str, Any]],
        ) -> tuple[bool, tuple[str, ...]]: ...
        def _record_artifact_changes(
            self,
            *,
            action: MVPAgentAction,
            iteration: int,
            before: dict[str, tuple[int, int]],
            active_claim_id: str | None = None,
            preserved_program: str | None = None,
            execution_result: dict[str, Any] | None = None,
            skill_resource: dict[str, str] | None = None,
            execution_stage: MVPCapabilityExecutionStage | None = None,
            input_artifacts: tuple[ClaimInputArtifactProvenance, ...] = (),
            input_lineage_eligible: bool = True,
            input_lineage_issues: tuple[str, ...] = (),
            authored_paths: frozenset[str] = frozenset(),
        ) -> dict[str, Any]: ...
        def _evidence_provenance(self, metadata: dict[str, Any]) -> ClaimEvidenceProvenance: ...
        def _with_claim_ledger(self, result: dict[str, Any]) -> dict[str, Any]: ...
        def _unevidenced_open_claim_ids(self) -> list[str]: ...
        def _attach_evidence_gap_reminder(self, result: dict[str, Any]) -> dict[str, Any]: ...
        def _validate_active_claim(self, active_claim_id: str | None) -> str | None: ...
        def _validate_capability_claim(
            self,
            *,
            active_claim_id: str,
            capability: str,
            argv: tuple[str, ...],
            program_sha256: str | None,
            iteration: int,
        ) -> tuple[str, str | None]: ...
        def _ensure_capability_preflight(
            self,
            capability: str,
            *,
            timeout_seconds: float,
            progress_callback: Callable[[dict[str, Any]], None] | None = None,
        ) -> dict[str, Any]: ...
        def _preserve_inline_python(
            self, action: MVPRunPythonAction, *, iteration: int
        ) -> str | None: ...
        def _bind_active_claim(
            self, result: dict[str, Any], *, active_claim_id: str | None
        ) -> dict[str, Any]: ...
        def _messages_for_model(self, messages: list[dict[str, str]]) -> list[dict[str, str]]: ...
        def _finish_claim_notes(
            self,
            *,
            snapshot: dict[str, Any],
            open_ids: tuple[str, ...],
            closed_ids: tuple[str, ...],
            status: Literal["completed", "budget_exhausted", "provider_failed", "cancelled"],
        ) -> tuple[str, ...]: ...
        def _write_claim_summary(self, report: MVPAgentReport) -> None: ...
        @staticmethod
        def _parse_action(content: str) -> MVPAgentAction: ...
        @staticmethod
        def _parse_judge_verdict(content: str) -> MVPJudgeVerdict: ...
        @staticmethod
        def _action_sha256(action: MVPAgentAction) -> str: ...
        @staticmethod
        def _exact_skill_reuse_hint(result: dict[str, Any]) -> dict[str, Any] | None: ...
        @staticmethod
        def _compact_tool_payload(content: str) -> str: ...
        @staticmethod
        def _compact_assistant_payload(content: str) -> str: ...
        @staticmethod
        def _retryable_model_error(error: Exception) -> bool: ...
        @classmethod
        def _pinned_skill_resources(
            cls, messages: list[dict[str, str]]
        ) -> list[dict[str, Any]]: ...
        def _complete_with_retry(
            self,
            messages: list[dict[str, str]],
            *,
            iterations: int,
            elapsed_seconds: Callable[[], float],
        ) -> CompletionResult | None: ...
