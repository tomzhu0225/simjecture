"""Domain-neutral working-claim ledger models and enums."""

from __future__ import annotations

import re
from enum import StrEnum
from pathlib import PurePosixPath
from typing import Any, Literal

from pydantic import Field, model_validator

from .evidence_paths import EVIDENCE_PATH_PATTERN
from .models import StrictModel

CLAIM_ID_PATTERN = re.compile(r"^claim_[a-z0-9_]+$")
ROOT_CLAIM_ID = "claim_root"


class ClaimKind(StrEnum):
    SCIENTIFIC = "scientific"
    INSTRUMENT = "instrument"
    DIAGNOSTIC = "diagnostic"
    CONTROL = "control"


class ClaimRelation(StrEnum):
    ROOT = "root"
    REPAIRS = "repairs"
    REFINES = "refines"
    ALTERNATE = "alternate"
    DIAGNOSTIC_OF = "diagnostic_of"
    INSTRUMENT_OF = "instrument_of"
    CONTROL_FOR = "control_for"
    SUCCEEDS = "succeeds"


class ClaimDisposition(StrEnum):
    OPEN = "open"
    SUPPORTED = "supported"
    WEAKENED = "weakened"
    FALSIFIED = "falsified"
    SUPERSEDED = "superseded"
    UNRESOLVED = "unresolved"
    INSTRUMENT_LIMITED = "instrument_limited"


class EvidencePurpose(StrEnum):
    """The scientific role a prospective evidence contract may serve."""

    CLAIM_DECISION = "claim_decision"
    TERMINAL_RECORD = "terminal_record"


class CommissioningAspect(StrEnum):
    """Domain-neutral aspects required before a scientific capability run."""

    INTERFACE = "interface"
    REPRESENTATION = "representation"
    PHYSICS_CONTROLS = "physics_controls"
    BOUNDARIES = "boundaries"
    DIAGNOSTICS = "diagnostics"
    NUMERICAL_REGIME = "numerical_regime"


REQUIRED_SCIENTIFIC_COMMISSIONING_ASPECTS = frozenset(
    {
        CommissioningAspect.REPRESENTATION,
        CommissioningAspect.PHYSICS_CONTROLS,
        CommissioningAspect.BOUNDARIES,
        CommissioningAspect.DIAGNOSTICS,
        CommissioningAspect.NUMERICAL_REGIME,
    }
)


class ClaimEvidenceValidationCheck(StrictModel):
    """One exact assertion over a JSON evidence summary."""

    aspect: CommissioningAspect | None = Field(
        default=None,
        description=(
            "Commissioning aspect tested by this assertion. Instrument evidence "
            "used to unlock scientific capability execution must cover every required "
            "aspect in one prospectively registered contract."
        ),
    )
    json_path: str = Field(
        pattern=EVIDENCE_PATH_PATTERN,
        max_length=1024,
        description="Object keys and nonnegative array indices: rows.0.N, rows[0].N or $.rows[0].N",
    )
    expected_value: str | int | float | bool | None


class ClaimEvidenceValidationResult(StrictModel):
    """Deterministic evaluation of one prospective JSON assertion."""

    aspect: CommissioningAspect | None = None
    json_path: str
    expected_value: str | int | float | bool | None
    actual_value: str | int | float | bool | None = None
    passed: bool
    error: str | None = None


class ClaimExecutionBinding(StrictModel):
    """Prospective command identity for commissioning and later science runs."""

    capability: str = Field(pattern=r"^[a-z][a-z0-9_.-]*$")
    program_path: str = Field(min_length=1)
    program_sha256: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{64}$",
        description=(
            "Runner-attested source identity sealed before the first bound capability execution"
        ),
    )
    commissioning_argv: tuple[str, ...] = Field(min_length=1)
    allowed_scientific_argv: tuple[tuple[str, ...], ...] = ()

    @model_validator(mode="after")
    def paths_and_commands_are_consistent(self) -> ClaimExecutionBinding:
        path = PurePosixPath(self.program_path)
        if (
            path.is_absolute()
            or self.program_path in {"", "."}
            or ".." in path.parts
            or "\x00" in self.program_path
        ):
            raise ValueError("execution binding program_path must stay in the workspace")
        commands = (self.commissioning_argv, *self.allowed_scientific_argv)
        for argv in commands:
            if not argv:
                raise ValueError("execution binding commands cannot be empty")
            if argv[0] != self.program_path:
                raise ValueError("every bound command must use program_path as argv[0]")
            if any("\x00" in item for item in argv):
                raise ValueError("execution binding arguments cannot contain NUL bytes")
        if len(set(self.allowed_scientific_argv)) != len(self.allowed_scientific_argv):
            raise ValueError("allowed_scientific_argv cannot contain duplicates")
        return self

    def allows_evidence_argv(self, argv: tuple[str, ...], *, instrument: bool) -> bool:
        """Return whether a prospectively bound command may produce claim evidence."""

        if instrument:
            return argv == self.commissioning_argv
        return argv in self.allowed_scientific_argv


class ClaimEvidenceContract(StrictModel):
    """Prospective, domain-neutral rule for interpreting evidence for one claim."""

    version: int = Field(ge=1)
    evidence_purpose: EvidencePurpose = Field(
        default=EvidencePurpose.CLAIM_DECISION,
        description=(
            "Whether this contract may decide the scientific claim or only document "
            "a terminal unresolved/instrument-limited outcome. The default preserves "
            "the meaning of contracts written before this field existed."
        ),
    )
    observable: str = Field(min_length=8)
    expected_outcomes: str = Field(min_length=8)
    decision_rule: str = Field(min_length=8)
    required_observation: str = Field(min_length=8)
    uncertainty_criterion: str = Field(min_length=8)
    inconclusive_conditions: str = Field(min_length=8)
    validation_checks: tuple[ClaimEvidenceValidationCheck, ...] = ()
    execution_binding: ClaimExecutionBinding | None = None
    additional_execution_bindings: tuple[ClaimExecutionBinding, ...] = ()
    registered_iteration: int = Field(ge=0)

    @model_validator(mode="after")
    def execution_pipeline_is_unambiguous(self) -> ClaimEvidenceContract:
        if self.additional_execution_bindings and self.execution_binding is None:
            raise ValueError("additional_execution_bindings require a primary execution_binding")
        seen_commands: set[tuple[str, tuple[str, ...]]] = set()
        for binding in self.all_execution_bindings():
            for argv in binding.allowed_scientific_argv:
                identity = (binding.capability, argv)
                if identity in seen_commands:
                    raise ValueError(
                        "scientific execution commands cannot be duplicated across "
                        "execution bindings"
                    )
                seen_commands.add(identity)
        return self

    def all_execution_bindings(self) -> tuple[ClaimExecutionBinding, ...]:
        """Return the primary and any prospectively declared pipeline stages."""

        if self.execution_binding is None:
            return ()
        return (self.execution_binding, *self.additional_execution_bindings)


class ClaimInputArtifactProvenance(StrictModel):
    """Content-addressed direct input recorded for one generating execution."""

    path: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    bytes: int = Field(ge=0)
    tracked: bool
    evidence_eligible: bool
    generated_iteration: int | None = Field(default=None, ge=0)
    action: str | None = None
    action_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    operation_id: str | None = Field(default=None, max_length=256)


class ClaimEvidenceProvenance(StrictModel):
    """Immutable identity and generating-action metadata for a workspace artifact."""

    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    bytes: int = Field(ge=0)
    tracked: bool
    generated_iteration: int | None = Field(default=None, ge=0)
    action: str | None = None
    action_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    command_argv: tuple[str, ...] = ()
    capability: str | None = None
    program_path: str | None = None
    program_sha256: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{64}$",
    )
    execution_succeeded: bool | None = None
    execution_returncode: int | None = None
    execution_timed_out: bool | None = None
    execution_workspace_exceeded: bool | None = None
    execution_stage: Literal["workbench", "evidence"] | None = None
    operation_id: str | None = Field(default=None, max_length=256)
    job_id: str | None = Field(default=None, max_length=256)
    job_status: (
        Literal[
            "queued",
            "running",
            "cancel_requested",
            "succeeded",
            "failed",
            "cancelled",
            "outcome_unknown",
        ]
        | None
    ) = None
    input_artifacts_declared: bool = False
    input_artifacts: tuple[ClaimInputArtifactProvenance, ...] = ()
    input_lineage_eligible: bool = True
    input_lineage_issues: tuple[str, ...] = ()
    argv_input_coverage_eligible: bool = True
    argv_input_coverage_issues: tuple[str, ...] = ()
    evidence_eligible: bool = True


class ClaimEvidenceLink(StrictModel):
    path: str = Field(min_length=1)
    note: str = Field(min_length=1)
    iteration: int = Field(ge=0)
    contract_version: int | None = Field(default=None, ge=1)
    observation_sufficient: bool | None = None
    observation_note: str | None = None
    validation_passed: bool | None = None
    validation_results: tuple[ClaimEvidenceValidationResult, ...] = ()
    commissioning_claim_id: str | None = Field(
        default=None,
        pattern=r"^claim_[a-z0-9_]+$",
    )
    provenance: ClaimEvidenceProvenance | None = None


class ClaimRepairContext(StrictModel):
    """Auditable explanation of how a successor accommodates a counterexample."""

    counterexample_paths: tuple[str, ...] = Field(
        min_length=1,
        description=(
            "Evidence paths on the falsified parent that motivate this repair; "
            "they motivate the child but do not support it"
        ),
    )
    accommodation: str = Field(
        min_length=8,
        description="Why the cited counterexample is no longer outside the repaired claim",
    )
    semantic_change: str = Field(
        min_length=8,
        description="The smallest stated change from the falsified parent claim",
    )
    falsification_condition: str = Field(
        min_length=8,
        description="What future observation would falsify the repaired claim",
    )


class MVPClaim(StrictModel):
    id: str = Field(pattern=r"^claim_[a-z0-9_]+$")
    statement: str = Field(min_length=8)
    kind: ClaimKind
    relation: ClaimRelation
    parent_id: str | None = None
    status: ClaimDisposition = ClaimDisposition.OPEN
    rationale: str = Field(min_length=8)
    repair: ClaimRepairContext | None = None
    evidence_contracts: tuple[ClaimEvidenceContract, ...] = ()
    evidence: tuple[ClaimEvidenceLink, ...] = ()
    closed_reason: str | None = None
    decisive_contract_version: int | None = Field(default=None, ge=1)
    created_iteration: int = Field(ge=0)
    updated_iteration: int = Field(ge=0)

    @model_validator(mode="after")
    def relation_and_parent_are_consistent(self) -> MVPClaim:
        if self.relation == ClaimRelation.ROOT:
            if self.id != ROOT_CLAIM_ID:
                raise ValueError("only claim_root may use relation=root")
            if self.parent_id is not None:
                raise ValueError("root claim cannot have a parent_id")
        else:
            if self.parent_id is None:
                raise ValueError("non-root claims require parent_id")
            if not CLAIM_ID_PATTERN.match(self.parent_id):
                raise ValueError("parent_id must match claim_[a-z0-9_]+")
        if self.status != ClaimDisposition.OPEN and (
            self.closed_reason is None or not self.closed_reason.strip()
        ):
            raise ValueError("closed claims require closed_reason")
        if self.status == ClaimDisposition.OPEN and self.closed_reason is not None:
            raise ValueError("open claims cannot carry closed_reason")
        if self.relation == ClaimRelation.REPAIRS and self.repair is None:
            raise ValueError("relation=repairs requires structured repair context")
        if self.relation != ClaimRelation.REPAIRS and self.repair is not None:
            raise ValueError("repair context is only valid with relation=repairs")
        if self.status == ClaimDisposition.OPEN and self.decisive_contract_version is not None:
            raise ValueError("open claims cannot carry a decisive contract version")
        if self.decisive_contract_version is not None and self.decisive_contract_version not in {
            contract.version for contract in self.evidence_contracts
        }:
            raise ValueError("decisive contract version is not registered on this claim")
        if self.decisive_contract_version is not None:
            decisive_contract = next(
                contract
                for contract in self.evidence_contracts
                if contract.version == self.decisive_contract_version
            )
            if (
                self.status in {ClaimDisposition.SUPPORTED, ClaimDisposition.FALSIFIED}
                and decisive_contract.evidence_purpose != EvidencePurpose.CLAIM_DECISION
            ):
                raise ValueError("supported or falsified claims require a claim_decision contract")
            if (
                self.status in {ClaimDisposition.INSTRUMENT_LIMITED, ClaimDisposition.UNRESOLVED}
                and decisive_contract.evidence_purpose != EvidencePurpose.TERMINAL_RECORD
            ):
                raise ValueError(
                    "contract-backed unresolved or instrument-limited claims require "
                    "a terminal_record contract"
                )
        return self


class MVPClaimLedger(StrictModel):
    schema_version: Literal[
        "0.1.0",
        "0.2.0",
        "0.3.0",
        "0.4.0",
        "0.5.0",
        "0.6.0",
        "0.7.0",
        "0.8.0",
        "0.9.0",
        "0.10.0",
    ] = "0.10.0"
    root_hypothesis: str = Field(min_length=1)
    claims: tuple[MVPClaim, ...] = ()

    def by_id(self) -> dict[str, MVPClaim]:
        return {claim.id: claim for claim in self.claims}

    def open_claims(self) -> tuple[MVPClaim, ...]:
        return tuple(claim for claim in self.claims if claim.status == ClaimDisposition.OPEN)

    def compact_summary(self, *, max_claims: int = 24) -> dict[str, Any]:
        """Short ledger view safe to inject into tool results / context."""
        ordered = sorted(self.claims, key=lambda claim: claim.updated_iteration)
        tail = ordered[-max_claims:] if max_claims > 0 else []
        return {
            "schema_version": self.schema_version,
            "root_hypothesis": self.root_hypothesis,
            "claim_count": len(self.claims),
            "open_count": len(self.open_claims()),
            "claims": [
                {
                    "id": claim.id,
                    "kind": claim.kind.value,
                    "relation": claim.relation.value,
                    "parent_id": claim.parent_id,
                    "status": claim.status.value,
                    "statement": claim.statement,
                    "repair": (
                        claim.repair.model_dump(mode="json") if claim.repair is not None else None
                    ),
                    "evidence_contract_count": len(claim.evidence_contracts),
                    "evidence_count": len(claim.evidence),
                    "decisive_contract_version": claim.decisive_contract_version,
                }
                for claim in tail
            ],
        }
