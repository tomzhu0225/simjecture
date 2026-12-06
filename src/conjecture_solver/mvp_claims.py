"""Domain-neutral working-claim ledger for the natural-language MVP.

This is not a domain-specific daughter schema. Claims are free-text scientific,
instrument, diagnostic, or control statements with lineage and evidence links.
The agent still designs all physics and experiments; the ledger only forces
identity, parent relation, and disposition so audits do not depend on scanning
the full transcript.
"""

from __future__ import annotations

import json
import math
import os
import re
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from pydantic import Field, model_validator

from .evidence_paths import EVIDENCE_PATH_PATTERN, evidence_value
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


def _validation_scalars_equal(actual: Any, expected: Any) -> bool:
    """Compare JSON scalars without treating booleans as numeric values."""

    if isinstance(actual, bool) or isinstance(expected, bool):
        return type(actual) is type(expected) and actual == expected
    if isinstance(actual, (int, float)) and isinstance(expected, (int, float)):
        return math.isfinite(actual) and math.isfinite(expected) and actual == expected
    return type(actual) is type(expected) and actual == expected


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
        tail = ordered[-max_claims:]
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


class MVPClaimLedgerStore:
    """Durable claim ledger beside the MVP report and transcript."""

    def __init__(self, path: str | Path, *, root_hypothesis: str) -> None:
        self.path = Path(path).resolve()
        self.root_hypothesis = root_hypothesis.strip()
        if not self.root_hypothesis:
            raise ValueError("root hypothesis cannot be empty")
        self._ledger = self._load_or_create()

    @property
    def ledger(self) -> MVPClaimLedger:
        return self._ledger

    def _load_or_create(self) -> MVPClaimLedger:
        if self.path.exists():
            ledger = MVPClaimLedger.model_validate_json(self.path.read_text())
            if ledger.root_hypothesis != self.root_hypothesis:
                raise ValueError("claim ledger belongs to a different root hypothesis")
            return ledger
        root = MVPClaim(
            id=ROOT_CLAIM_ID,
            statement=self.root_hypothesis,
            kind=ClaimKind.SCIENTIFIC,
            relation=ClaimRelation.ROOT,
            parent_id=None,
            status=ClaimDisposition.OPEN,
            rationale="Immutable root hypothesis supplied by the campaign operator.",
            repair=None,
            evidence_contracts=(),
            evidence=(),
            closed_reason=None,
            decisive_contract_version=None,
            created_iteration=0,
            updated_iteration=0,
        )
        ledger = MVPClaimLedger(root_hypothesis=self.root_hypothesis, claims=(root,))
        self._persist(ledger)
        return ledger

    def _persist(self, ledger: MVPClaimLedger) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        temporary.write_text(ledger.model_dump_json(indent=2) + "\n")
        os.replace(temporary, self.path)

    def _replace_claim(self, claim: MVPClaim) -> MVPClaimLedger:
        claims = [existing for existing in self._ledger.claims if existing.id != claim.id]
        claims.append(claim)
        claims.sort(key=lambda item: (item.created_iteration, item.id))
        self._ledger = MVPClaimLedger(
            root_hypothesis=self.root_hypothesis,
            claims=tuple(claims),
        )
        self._persist(self._ledger)
        return self._ledger

    def register(
        self,
        *,
        claim_id: str,
        statement: str,
        kind: ClaimKind,
        relation: ClaimRelation,
        parent_id: str,
        rationale: str,
        repair: ClaimRepairContext | None = None,
        iteration: int,
    ) -> dict[str, Any]:
        claim_id = claim_id.strip().casefold()
        parent_id = parent_id.strip().casefold()
        if relation == ClaimRelation.ROOT:
            raise ValueError("cannot re-register the root claim")
        if claim_id == ROOT_CLAIM_ID:
            raise ValueError("claim_root is reserved")
        if not CLAIM_ID_PATTERN.match(claim_id):
            raise ValueError("claim_id must match claim_[a-z0-9_]+")
        existing = self._ledger.by_id()
        if claim_id in existing:
            raise ValueError(f"claim_id already exists: {claim_id}")
        if parent_id not in existing:
            raise ValueError(f"unknown parent_id: {parent_id}")
        parent = existing[parent_id]
        relation_kinds = {
            ClaimRelation.INSTRUMENT_OF: ClaimKind.INSTRUMENT,
            ClaimRelation.DIAGNOSTIC_OF: ClaimKind.DIAGNOSTIC,
            ClaimRelation.CONTROL_FOR: ClaimKind.CONTROL,
        }
        expected_kind = relation_kinds.get(relation)
        if expected_kind is not None:
            if kind != expected_kind or parent.kind != ClaimKind.SCIENTIFIC:
                if relation == ClaimRelation.CONTROL_FOR:
                    raise ValueError(
                        f"relation={relation.value} requires a "
                        f"{expected_kind.value} claim whose parent is scientific "
                        f"(got kind={kind.value}, parent_kind={parent.kind.value}); "
                        "for non-scientific exact-reuse smokes use control_for "
                        "with parent_id of a scientific claim such as claim_root, "
                        "not an instrument claim"
                    )
                raise ValueError(
                    f"relation={relation.value} requires a {expected_kind.value} "
                    "claim whose parent is scientific"
                )
        elif relation in {
            ClaimRelation.REPAIRS,
            ClaimRelation.REFINES,
            ClaimRelation.ALTERNATE,
        }:
            if kind != ClaimKind.SCIENTIFIC or parent.kind != ClaimKind.SCIENTIFIC:
                raise ValueError(f"relation={relation.value} requires scientific child and parent")
            if relation == ClaimRelation.REPAIRS:
                if parent.status != ClaimDisposition.FALSIFIED:
                    raise ValueError("relation=repairs requires a falsified scientific parent")
                if repair is None:
                    raise ValueError(
                        "relation=repairs requires counterexample accommodation, "
                        "semantic change, and a falsification condition"
                    )
                if " ".join(statement.casefold().split()) == " ".join(
                    parent.statement.casefold().split()
                ):
                    raise ValueError(
                        "a repair cannot repeat the falsified parent statement unchanged"
                    )
                parent_paths = {evidence.path for evidence in parent.evidence}
                unknown_paths = sorted(set(repair.counterexample_paths) - parent_paths)
                if unknown_paths:
                    raise ValueError(
                        "repair cites evidence not linked to its parent: "
                        + ", ".join(unknown_paths)
                    )
                if parent.decisive_contract_version is not None:
                    decisive_paths = {
                        evidence.path
                        for evidence in self._qualifying_contract_evidence(
                            parent,
                            contract_version=parent.decisive_contract_version,
                        )
                    }
                    ineligible_paths = sorted(set(repair.counterexample_paths) - decisive_paths)
                    if ineligible_paths:
                        raise ValueError(
                            "repair counterexamples were not decisive evidence for the "
                            "falsified parent: " + ", ".join(ineligible_paths)
                        )
        elif repair is not None:
            raise ValueError("repair context requires relation=repairs")
        elif relation == ClaimRelation.SUCCEEDS:
            if kind != parent.kind:
                raise ValueError(
                    "relation=succeeds requires child and predecessor to have the same claim kind"
                )
            if parent.status == ClaimDisposition.OPEN:
                raise ValueError("relation=succeeds requires a closed predecessor claim")
        claim = MVPClaim(
            id=claim_id,
            statement=statement,
            kind=kind,
            relation=relation,
            parent_id=parent_id,
            status=ClaimDisposition.OPEN,
            rationale=rationale,
            repair=repair,
            evidence_contracts=(),
            evidence=(),
            closed_reason=None,
            decisive_contract_version=None,
            created_iteration=iteration,
            updated_iteration=iteration,
        )
        ledger = self._replace_claim(claim)
        return {
            "registered": claim.model_dump(mode="json"),
            "claim_ledger": ledger.compact_summary(),
        }

    def register_evidence_contract(
        self,
        *,
        claim_id: str,
        observable: str,
        expected_outcomes: str,
        decision_rule: str,
        required_observation: str,
        uncertainty_criterion: str,
        inconclusive_conditions: str,
        evidence_purpose: EvidencePurpose = EvidencePurpose.CLAIM_DECISION,
        validation_checks: tuple[ClaimEvidenceValidationCheck, ...] = (),
        execution_binding: ClaimExecutionBinding | None = None,
        additional_execution_bindings: tuple[ClaimExecutionBinding, ...] = (),
        iteration: int,
    ) -> dict[str, Any]:
        claim_id = claim_id.strip().casefold()
        existing = self._ledger.by_id()
        if claim_id not in existing:
            raise ValueError(f"unknown claim_id: {claim_id}")
        claim = existing[claim_id]
        if claim.status != ClaimDisposition.OPEN:
            raise ValueError(f"claim is already closed: {claim_id}")
        if evidence_purpose == EvidencePurpose.TERMINAL_RECORD:
            if claim.kind != ClaimKind.SCIENTIFIC:
                raise ValueError("terminal_record contracts are valid only for scientific claims")
            if not self._claim_decision_attempt_evidence(claim):
                raise ValueError(
                    "a terminal_record contract on a scientific claim requires at "
                    "least one provenance-tracked attempt linked under an earlier "
                    "claim_decision contract"
                )
        bindings = tuple(
            binding
            for binding in (execution_binding, *additional_execution_bindings)
            if binding is not None
        )
        if any(
            binding.commissioning_argv in binding.allowed_scientific_argv for binding in bindings
        ):
            raise ValueError(
                "commissioning_argv is reserved for instrument qualification and "
                "cannot also appear in allowed_scientific_argv"
            )
        declared_aspects = {check.aspect for check in validation_checks if check.aspect is not None}
        is_bound_instrument_contract = (
            claim.kind == ClaimKind.INSTRUMENT
            and claim.relation == ClaimRelation.INSTRUMENT_OF
            and execution_binding is not None
        )
        is_interface_discovery = declared_aspects == {CommissioningAspect.INTERFACE}
        if (
            is_bound_instrument_contract
            and not is_interface_discovery
            and not REQUIRED_SCIENTIFIC_COMMISSIONING_ASPECTS.issubset(declared_aspects)
        ):
            missing = sorted(
                aspect.value
                for aspect in (REQUIRED_SCIENTIFIC_COMMISSIONING_ASPECTS - declared_aspects)
            )
            raise ValueError(
                "a bound instrument_of contract must be either interface-only "
                "discovery or complete scientific commissioning; missing required "
                f"aspects {missing}"
            )
        is_complete_instrument_contract = (
            claim.kind == ClaimKind.INSTRUMENT
            and claim.relation == ClaimRelation.INSTRUMENT_OF
            and REQUIRED_SCIENTIFIC_COMMISSIONING_ASPECTS.issubset(declared_aspects)
        )
        if is_complete_instrument_contract and (
            execution_binding is None or not execution_binding.allowed_scientific_argv
        ):
            raise ValueError(
                "complete instrument commissioning requires a prospective "
                "execution_binding with at least one exact allowed_scientific_argv "
                "command"
            )
        if claim.kind == ClaimKind.INSTRUMENT and additional_execution_bindings:
            raise ValueError(
                "instrument claims bind one program; register a separate instrument_of "
                "claim for each additional evidence-pipeline program"
            )
        contract = ClaimEvidenceContract(
            version=len(claim.evidence_contracts) + 1,
            evidence_purpose=evidence_purpose,
            observable=observable,
            expected_outcomes=expected_outcomes,
            decision_rule=decision_rule,
            required_observation=required_observation,
            uncertainty_criterion=uncertainty_criterion,
            inconclusive_conditions=inconclusive_conditions,
            validation_checks=validation_checks,
            execution_binding=execution_binding,
            additional_execution_bindings=additional_execution_bindings,
            registered_iteration=iteration,
        )
        updated = MVPClaim(
            id=claim.id,
            statement=claim.statement,
            kind=claim.kind,
            relation=claim.relation,
            parent_id=claim.parent_id,
            status=claim.status,
            rationale=claim.rationale,
            repair=claim.repair,
            evidence_contracts=claim.evidence_contracts + (contract,),
            evidence=claim.evidence,
            closed_reason=claim.closed_reason,
            decisive_contract_version=claim.decisive_contract_version,
            created_iteration=claim.created_iteration,
            updated_iteration=iteration,
        )
        ledger = self._replace_claim(updated)
        result: dict[str, Any] = {
            "registered_evidence_contract": contract.model_dump(mode="json"),
            "claim_ledger": ledger.compact_summary(),
        }
        if claim.evidence:
            allowed_dispositions = (
                "supported or falsified"
                if evidence_purpose == EvidencePurpose.CLAIM_DECISION
                else "contract-backed unresolved or instrument-limited"
            )
            result["adaptive_contract_warning"] = (
                "This contract was registered after evidence was already linked. "
                "Only evidence generated under this contract can justify a new "
                f"{allowed_dispositions} disposition."
            )
        return result

    @staticmethod
    def _claim_decision_attempt_evidence(
        claim: MVPClaim,
    ) -> tuple[ClaimEvidenceLink, ...]:
        """Return prospective, tracked attempts made under decision contracts.

        An attempt need not have produced a sufficient observation: failed or
        inconclusive attempts are precisely what a later terminal record may need to
        document. It must still come from a fresh, tracked evidence-stage execution,
        so a workbench artifact or merely registering and replacing a contract cannot
        manufacture eligibility for terminal closure.
        """

        decision_contracts = {
            contract.version: contract
            for contract in claim.evidence_contracts
            if contract.evidence_purpose == EvidencePurpose.CLAIM_DECISION
        }
        attempts: list[ClaimEvidenceLink] = []
        for evidence in claim.evidence:
            if evidence.contract_version is None:
                continue
            contract = decision_contracts.get(evidence.contract_version)
            provenance = evidence.provenance
            if (
                contract is None
                or provenance is None
                or not provenance.tracked
                or provenance.generated_iteration is None
                or provenance.generated_iteration <= contract.registered_iteration
                or provenance.action
                not in {
                    "run_python",
                    "run_capability",
                    "author_and_run_capability",
                }
                or provenance.execution_stage == "workbench"
            ):
                continue
            attempts.append(evidence)
        return tuple(attempts)

    @staticmethod
    def _evaluate_validation_checks(
        checks: tuple[ClaimEvidenceValidationCheck, ...],
        *,
        evidence_document: Any | None,
        evidence_document_error: str | None,
    ) -> tuple[bool | None, tuple[ClaimEvidenceValidationResult, ...]]:
        if not checks:
            return None, ()
        results: list[ClaimEvidenceValidationResult] = []
        for check in checks:
            actual: Any = evidence_document
            error = evidence_document_error
            if error is None:
                try:
                    actual = evidence_value(actual, check.json_path)
                except (KeyError, ValueError):
                    error = f"JSON path is missing: {check.json_path}"
                    actual = None
            if error is None and not isinstance(
                actual,
                (str, int, float, bool, type(None)),
            ):
                error = f"JSON path is not a scalar: {check.json_path}"
                actual = None
            passed = error is None and _validation_scalars_equal(actual, check.expected_value)
            results.append(
                ClaimEvidenceValidationResult(
                    aspect=check.aspect,
                    json_path=check.json_path,
                    expected_value=check.expected_value,
                    actual_value=actual,
                    passed=passed,
                    error=error,
                )
            )
        frozen = tuple(results)
        return all(result.passed for result in frozen), frozen

    @staticmethod
    def _qualifying_contract_evidence(
        claim: MVPClaim,
        *,
        contract_version: int,
    ) -> tuple[ClaimEvidenceLink, ...]:
        contracts = {contract.version: contract for contract in claim.evidence_contracts}
        selected_contract = contracts.get(contract_version)
        if selected_contract is None:
            raise ValueError(
                f"claim {claim.id} has no evidence contract version {contract_version}"
            )
        qualifying: list[ClaimEvidenceLink] = []
        for evidence in claim.evidence:
            provenance = evidence.provenance
            if (
                evidence.contract_version != contract_version
                or evidence.observation_sufficient is not True
                or provenance is None
                or not provenance.tracked
                or not provenance.evidence_eligible
                or provenance.generated_iteration is None
                or provenance.generated_iteration < selected_contract.registered_iteration
            ):
                continue
            if (
                provenance.action
                in {
                    "run_python",
                    "run_capability",
                    "author_and_run_capability",
                }
                and provenance.execution_succeeded is not True
            ):
                continue
            if selected_contract.validation_checks and evidence.validation_passed is not True:
                continue
            qualifying.append(evidence)
        return tuple(qualifying)

    def _validate_commissioning_claim(
        self,
        *,
        scientific_claim: MVPClaim,
        commissioning_claim_id: str | None,
        scientific_provenance: ClaimEvidenceProvenance,
    ) -> str:
        if commissioning_claim_id is None:
            raise ValueError(
                f"capability evidence for scientific claim {scientific_claim.id} "
                "requires commissioning_claim_id"
            )
        commissioning_claim_id = commissioning_claim_id.strip().casefold()
        claims = self._ledger.by_id()
        if commissioning_claim_id not in claims:
            raise ValueError(f"unknown commissioning_claim_id: {commissioning_claim_id}")
        commissioning = claims[commissioning_claim_id]
        if (
            commissioning.kind != ClaimKind.INSTRUMENT
            or commissioning.relation != ClaimRelation.INSTRUMENT_OF
            or commissioning.parent_id != scientific_claim.id
        ):
            raise ValueError(
                "commissioning claim must be kind=instrument, relation=instrument_of, "
                f"and parent_id={scientific_claim.id}; for a repaired or child "
                "scientific claim, register and commission a separate successor "
                "instrument claim parented to that claim instead of reusing a "
                "root-claim analyzer"
            )
        if commissioning.status != ClaimDisposition.SUPPORTED:
            raise ValueError(f"commissioning claim {commissioning_claim_id} is not supported")
        if not commissioning.evidence_contracts or not any(
            contract.validation_checks for contract in commissioning.evidence_contracts
        ):
            raise ValueError(
                f"commissioning claim {commissioning_claim_id} requires prospective "
                "machine-checkable validation_checks"
            )
        if scientific_provenance.program_sha256 is None:
            raise ValueError(
                "scientific capability evidence requires a stable workspace program "
                "whose source hash can be matched to commissioning"
            )
        generated_iteration = scientific_provenance.generated_iteration
        if generated_iteration is None or commissioning.updated_iteration >= generated_iteration:
            raise ValueError(
                f"commissioning claim {commissioning_claim_id} must be supported before "
                "the scientific artifact is generated"
            )
        contracts = {contract.version: contract for contract in commissioning.evidence_contracts}
        qualifying: list[ClaimEvidenceLink] = []
        observed_aspects: set[CommissioningAspect] = set()
        complete_same_capability = False
        complete_same_source = False
        complete_binding_present = False
        decisive_version = (
            commissioning.decisive_contract_version or commissioning.evidence_contracts[-1].version
        )
        for evidence in self._qualifying_contract_evidence(
            commissioning,
            contract_version=decisive_version,
        ):
            contract = contracts.get(evidence.contract_version)
            if (
                contract is None
                or not contract.validation_checks
                or evidence.validation_passed is not True
            ):
                continue
            if scientific_provenance.capability is not None and (
                evidence.provenance is None
                or evidence.provenance.capability != scientific_provenance.capability
            ):
                continue
            contract_aspects = {
                check.aspect for check in contract.validation_checks if check.aspect is not None
            }
            observed_aspects.update(contract_aspects)
            if contract_aspects >= REQUIRED_SCIENTIFIC_COMMISSIONING_ASPECTS:
                complete_same_capability = True
                if (
                    evidence.provenance is not None
                    and evidence.provenance.program_sha256 == scientific_provenance.program_sha256
                ):
                    complete_same_source = True
                    binding = contract.execution_binding
                    if binding is None or not binding.allowed_scientific_argv:
                        continue
                    complete_binding_present = True
                    if (
                        scientific_provenance.capability != binding.capability
                        or scientific_provenance.program_path != binding.program_path
                        or (
                            binding.program_sha256 is not None
                            and scientific_provenance.program_sha256 != binding.program_sha256
                        )
                        or scientific_provenance.command_argv not in binding.allowed_scientific_argv
                    ):
                        continue
                    qualifying.append(evidence)
        if not qualifying:
            missing_aspects = sorted(
                aspect.value
                for aspect in REQUIRED_SCIENTIFIC_COMMISSIONING_ASPECTS - observed_aspects
            )
            if missing_aspects:
                raise ValueError(
                    f"commissioning claim {commissioning_claim_id} is missing required "
                    f"machine-checked aspects {missing_aspects}; one qualifying evidence "
                    "contract must cover representation, physics_controls, boundaries, "
                    "diagnostics, and numerical_regime"
                )
            if complete_same_capability:
                if not complete_same_source:
                    raise ValueError(
                        f"commissioning claim {commissioning_claim_id} has complete "
                        "machine-checked evidence for the capability but not for the "
                        "same program source; parameterize and reuse the commissioned "
                        "program or recommission the changed source"
                    )
                if not complete_binding_present:
                    raise ValueError(
                        f"commissioning claim {commissioning_claim_id} requires a "
                        "prospective execution_binding with at least one exact "
                        "allowed_scientific_argv command"
                    )
                raise ValueError(
                    f"scientific command {list(scientific_provenance.command_argv)!r} "
                    f"is outside commissioning claim {commissioning_claim_id}'s "
                    "prospectively allowed scientific argv"
                )
            raise ValueError(
                f"commissioning claim {commissioning_claim_id} has no qualifying "
                "complete machine-checked evidence from the scientific capability"
            )
        return commissioning_claim_id

    @staticmethod
    def _matching_execution_binding(
        contract: ClaimEvidenceContract,
        *,
        capability: str | None,
        program_path: str | None,
        program_sha256: str | None,
        argv: tuple[str, ...],
        instrument: bool,
    ) -> tuple[int, ClaimExecutionBinding] | None:
        """Resolve one exact command within a prospectively declared pipeline."""

        for index, binding in enumerate(contract.all_execution_bindings()):
            if (
                capability == binding.capability
                and program_path == binding.program_path
                and binding.allows_evidence_argv(argv, instrument=instrument)
                and (binding.program_sha256 is None or binding.program_sha256 == program_sha256)
            ):
                return index, binding
        return None

    def _seal_scientific_execution_binding(
        self,
        *,
        claim: MVPClaim,
        binding_index: int,
        program_sha256: str,
        iteration: int,
    ) -> MVPClaim:
        """Persist the first runner-attested hash for one scientific pipeline stage."""

        contract = claim.evidence_contracts[-1]
        bindings = list(contract.all_execution_bindings())
        binding = bindings[binding_index]
        if binding.program_sha256 is not None:
            return claim
        bindings[binding_index] = binding.model_copy(update={"program_sha256": program_sha256})
        updated_contract = contract.model_copy(
            update={
                "execution_binding": bindings[0],
                "additional_execution_bindings": tuple(bindings[1:]),
            }
        )
        updated_claim = claim.model_copy(
            update={
                "evidence_contracts": (
                    *claim.evidence_contracts[:-1],
                    updated_contract,
                ),
                "updated_iteration": iteration,
            }
        )
        self._replace_claim(updated_claim)
        return updated_claim

    def validate_capability_execution(
        self,
        *,
        claim_id: str,
        capability: str,
        argv: tuple[str, ...],
        program_sha256: str | None,
        iteration: int,
    ) -> str | None:
        """Validate stage ordering before a capability can create side effects."""
        claim_id = claim_id.strip().casefold()
        claims = self._ledger.by_id()
        if claim_id not in claims:
            raise ValueError(f"unknown active_claim_id: {claim_id}")
        claim = claims[claim_id]
        if claim.status != ClaimDisposition.OPEN:
            raise ValueError(f"active_claim_id {claim_id} is not open ({claim.status.value})")
        if not claim.evidence_contracts:
            raise ValueError(
                f"cannot execute capability {capability!r} for claim {claim_id}: "
                "register a prospective evidence contract on the active claim before "
                "capability execution"
            )
        if claim.evidence_contracts[-1].registered_iteration >= iteration:
            raise ValueError(
                f"cannot execute capability {capability!r} for claim {claim_id}: "
                "the active evidence contract must be registered in an earlier turn"
            )
        active_contract = claim.evidence_contracts[-1]
        active_binding = active_contract.execution_binding
        if (
            claim.kind == ClaimKind.INSTRUMENT
            and active_binding is not None
            and (
                active_binding.capability != capability or active_binding.commissioning_argv != argv
            )
        ):
            raise ValueError(
                f"capability execution for bound instrument claim {claim_id} "
                "must exactly match execution_binding.capability and "
                "commissioning_argv; use a separate prospective interface claim "
                "for scouting probes"
            )
        pending_instrument_claim: MVPClaim | None = None
        if claim.kind == ClaimKind.INSTRUMENT and active_binding is not None:
            if program_sha256 is None:
                raise ValueError(
                    f"capability execution for bound instrument claim {claim_id} "
                    "requires a stable workspace program source"
                )
            if active_binding.program_sha256 is None:
                active_binding = active_binding.model_copy(
                    update={"program_sha256": program_sha256}
                )
                active_contract = claim.evidence_contracts[-1].model_copy(
                    update={"execution_binding": active_binding}
                )
                pending_instrument_claim = claim.model_copy(
                    update={
                        "evidence_contracts": (
                            *claim.evidence_contracts[:-1],
                            active_contract,
                        ),
                        "updated_iteration": iteration,
                    }
                )
            elif active_binding.program_sha256 != program_sha256:
                raise ValueError(
                    f"capability execution for bound instrument claim {claim_id} "
                    "does not match its sealed program source; register a new "
                    "prospective contract and recommission the changed source"
                )
        if claim.kind == ClaimKind.INSTRUMENT and claim.relation == ClaimRelation.INSTRUMENT_OF:
            prior_interface_claims: list[str] = []
            for sibling in claims.values():
                if (
                    sibling.id == claim.id
                    or sibling.kind != ClaimKind.INSTRUMENT
                    or sibling.relation != ClaimRelation.INSTRUMENT_OF
                    or sibling.parent_id != claim.parent_id
                    or sibling.status != ClaimDisposition.SUPPORTED
                ):
                    continue
                contracts = {contract.version: contract for contract in sibling.evidence_contracts}
                decisive_version = (
                    sibling.decisive_contract_version or sibling.evidence_contracts[-1].version
                )
                for evidence in self._qualifying_contract_evidence(
                    sibling,
                    contract_version=decisive_version,
                ):
                    contract = contracts.get(evidence.contract_version)
                    provenance = evidence.provenance
                    if contract is None or provenance is None:
                        continue
                    aspects = {
                        check.aspect
                        for check in contract.validation_checks
                        if check.aspect is not None
                    }
                    if (
                        provenance.capability == capability
                        and aspects
                        and aspects <= {CommissioningAspect.INTERFACE}
                    ):
                        prior_interface_claims.append(sibling.id)
                        break
            active_aspects = {
                check.aspect
                for check in claim.evidence_contracts[-1].validation_checks
                if check.aspect is not None
            }
            if (
                prior_interface_claims
                and not active_aspects >= REQUIRED_SCIENTIFIC_COMMISSIONING_ASPECTS
            ):
                raise ValueError(
                    f"cannot execute another incomplete instrument_of stage for "
                    f"capability {capability!r} and parent {claim.parent_id}: supported "
                    f"interface discovery already exists in {sorted(prior_interface_claims)}; "
                    "the active contract must now cover representation, "
                    "physics_controls, boundaries, diagnostics, and "
                    "numerical_regime together"
                )
        if claim.kind != ClaimKind.SCIENTIFIC:
            if pending_instrument_claim is not None:
                self._replace_claim(pending_instrument_claim)
            return None
        if program_sha256 is None:
            raise ValueError(
                f"cannot execute capability {capability!r} for scientific claim "
                f"{claim_id}: use a stable workspace program that can be matched to "
                "commissioning"
            )
        matched_binding = self._matching_execution_binding(
            active_contract,
            capability=capability,
            program_path=argv[0],
            program_sha256=program_sha256,
            argv=argv,
            instrument=False,
        )
        if active_contract.all_execution_bindings() and matched_binding is None:
            allowed_command_count = sum(
                1
                for binding in active_contract.all_execution_bindings()
                if binding.capability == capability and binding.program_path == argv[0]
                for _command in binding.allowed_scientific_argv
            )
            raise ValueError(
                f"capability execution for scientific claim {claim_id} does not "
                f"match an allowed_scientific_argv command in active contract "
                f"v{active_contract.version}; this exact command is not in the "
                "prospective pipeline. Do not retry it unchanged. If a supported "
                "instrument claim has a newer binding, register a new prospective "
                "claim-decision contract on this still-open scientific claim with "
                "the exact fresh command/output path (and recommission any new "
                "instrument binding) before executing. Matching capability/source "
                "alone is insufficient. Existing same-program pipeline entries "
                f"count={allowed_command_count}."
            )
        pending_scientific_binding_index: int | None = None
        if matched_binding is not None:
            binding_index, binding = matched_binding
            if binding.program_sha256 is None:
                pending_scientific_binding_index = binding_index

        synthetic_provenance = ClaimEvidenceProvenance(
            sha256="0" * 64,
            bytes=0,
            tracked=True,
            generated_iteration=iteration,
            action="capability_execution_preflight",
            command_argv=argv,
            capability=capability,
            program_path=argv[0],
            program_sha256=program_sha256,
        )
        candidates = sorted(
            child.id
            for child in claims.values()
            if child.kind == ClaimKind.INSTRUMENT
            and child.relation == ClaimRelation.INSTRUMENT_OF
            and child.parent_id == claim_id
            and child.status == ClaimDisposition.SUPPORTED
        )
        for candidate in candidates:
            try:
                validated_id = self._validate_commissioning_claim(
                    scientific_claim=claim,
                    commissioning_claim_id=candidate,
                    scientific_provenance=synthetic_provenance,
                )
            except ValueError:
                continue
            if pending_scientific_binding_index is not None:
                self._seal_scientific_execution_binding(
                    claim=claim,
                    binding_index=pending_scientific_binding_index,
                    program_sha256=program_sha256,
                    iteration=iteration,
                )
            return validated_id
        raise ValueError(
            f"cannot execute capability {capability!r} for scientific claim {claim_id}: "
            "require a supported machine-checked instrument_of claim from the same "
            "capability, closed before this execution, with one contract covering "
            "representation, physics_controls, boundaries, diagnostics, and "
            "numerical_regime for the "
            "same program source and a prospective execution_binding that allows "
            "this exact scientific argv; bind scouting and commissioning runs to "
            "an instrument claim. If a supported instrument exists but its binding "
            "does not allow this exact command, register a successor instrument "
            "claim with a fresh commissioning contract and exact allowed scientific "
            "argv; do not retry the rejected command or relink an older run."
        )

    def link_evidence(
        self,
        *,
        claim_id: str,
        path: str,
        note: str,
        observation_sufficient: bool,
        observation_note: str,
        provenance: ClaimEvidenceProvenance,
        commissioning_claim_id: str | None = None,
        evidence_document: Any | None = None,
        evidence_document_error: str | None = None,
        iteration: int,
    ) -> dict[str, Any]:
        claim_id = claim_id.strip().casefold()
        existing = self._ledger.by_id()
        if claim_id not in existing:
            raise ValueError(f"unknown claim_id: {claim_id}")
        claim = existing[claim_id]
        if claim.status != ClaimDisposition.OPEN:
            raise ValueError(f"claim is already closed: {claim_id}")
        contract = claim.evidence_contracts[-1] if claim.evidence_contracts else None
        contract_version = contract.version if contract is not None else None
        validation_passed, validation_results = self._evaluate_validation_checks(
            contract.validation_checks if contract is not None else (),
            evidence_document=evidence_document,
            evidence_document_error=evidence_document_error,
        )
        if observation_sufficient:
            if contract is None:
                raise ValueError(
                    f"cannot mark evidence sufficient for {claim_id} without a "
                    "prospective evidence contract"
                )
            if (
                provenance.action
                in {
                    "run_python",
                    "run_capability",
                    "author_and_run_capability",
                }
                and provenance.execution_succeeded is not True
            ):
                execution_label = (
                    "capability execution" if provenance.capability is not None else "execution"
                )
                raise ValueError(
                    "cannot mark execution-generated evidence sufficient unless "
                    f"the runner witnessed a successful {execution_label} "
                    "(return code zero, "
                    "no timeout, and no workspace-limit termination)"
                )
            if not provenance.evidence_eligible:
                raise ValueError(
                    "cannot mark a workbench artifact or a derived artifact sufficient "
                    "when it or one of its declared inputs is not evidence eligible; "
                    "freeze and promote the program through prospective commissioning, "
                    "then generate a fresh evidence-stage artifact. For a derived "
                    "analyzer, declare every file beneath each argv input directory "
                    "(including sidecars) or stage a provenance-tracked flat input; "
                    "for a child claim, use an instrument_of analyzer claim parented "
                    "to that child"
                )
            if (
                not provenance.tracked
                or provenance.generated_iteration is None
                or provenance.generated_iteration <= contract.registered_iteration
            ):
                raise ValueError(
                    "cannot mark evidence sufficient unless it is provenance-tracked "
                    "and generated after the active contract"
                )
            if contract.validation_checks and validation_passed is not True:
                failures = [result.json_path for result in validation_results if not result.passed]
                raise ValueError(
                    "cannot mark evidence sufficient: machine-checkable validation "
                    f"failed for {failures}"
                )
            bindings = contract.all_execution_bindings()
            if (
                bindings
                and self._matching_execution_binding(
                    contract,
                    capability=provenance.capability,
                    program_path=provenance.program_path,
                    program_sha256=provenance.program_sha256,
                    argv=provenance.command_argv,
                    instrument=claim.kind == ClaimKind.INSTRUMENT,
                )
                is None
            ):
                raise ValueError(
                    "cannot mark evidence sufficient: artifact provenance does not "
                    "match a prospectively authorized evidence command in the "
                    "execution_binding pipeline"
                )
            if (
                claim.kind == ClaimKind.INSTRUMENT
                and claim.relation == ClaimRelation.INSTRUMENT_OF
                and provenance.capability is not None
                and provenance.execution_succeeded is not True
            ):
                raise ValueError(
                    "cannot mark commissioning evidence sufficient unless the "
                    "runner witnessed a successful capability execution (return code "
                    "zero, no timeout, and no workspace-limit termination)"
                )
            if claim.kind == ClaimKind.SCIENTIFIC and provenance.capability is not None:
                commissioning_claim_id = self._validate_commissioning_claim(
                    scientific_claim=claim,
                    commissioning_claim_id=commissioning_claim_id,
                    scientific_provenance=provenance,
                )
        link = ClaimEvidenceLink(
            path=path,
            note=note,
            iteration=iteration,
            contract_version=contract_version,
            observation_sufficient=observation_sufficient,
            observation_note=observation_note,
            validation_passed=validation_passed,
            validation_results=validation_results,
            commissioning_claim_id=commissioning_claim_id,
            provenance=provenance,
        )
        updated = MVPClaim(
            id=claim.id,
            statement=claim.statement,
            kind=claim.kind,
            relation=claim.relation,
            parent_id=claim.parent_id,
            status=claim.status,
            rationale=claim.rationale,
            repair=claim.repair,
            evidence_contracts=claim.evidence_contracts,
            evidence=claim.evidence + (link,),
            closed_reason=claim.closed_reason,
            decisive_contract_version=claim.decisive_contract_version,
            created_iteration=claim.created_iteration,
            updated_iteration=iteration,
        )
        ledger = self._replace_claim(updated)
        return {
            "updated": updated.model_dump(mode="json"),
            "artifact_exists": True,
            "artifact_provenance": provenance.model_dump(mode="json"),
            "claim_ledger": ledger.compact_summary(),
        }

    def validate_evidentiary_disposition(
        self,
        *,
        claim_id: str,
        status: ClaimDisposition,
        contract_version: int | None = None,
    ) -> int:
        """Validate a contract-backed closure without mutating the claim ledger."""

        claim_id = claim_id.strip().casefold()
        decision_dispositions = {
            ClaimDisposition.SUPPORTED,
            ClaimDisposition.FALSIFIED,
        }
        terminal_dispositions = {
            ClaimDisposition.INSTRUMENT_LIMITED,
            ClaimDisposition.UNRESOLVED,
        }
        if status not in decision_dispositions | terminal_dispositions:
            raise ValueError(
                "contract-backed validation requires supported, falsified, "
                "instrument_limited, or unresolved"
            )
        existing = self._ledger.by_id()
        if claim_id not in existing:
            raise ValueError(f"unknown claim_id: {claim_id}")
        claim = existing[claim_id]
        if claim.status != ClaimDisposition.OPEN:
            raise ValueError(f"claim is already closed: {claim_id}")
        if not claim.evidence_contracts:
            raise ValueError(
                f"cannot close {claim_id} as {status.value} without a registered evidence contract"
            )
        selected_contract_version = (
            claim.evidence_contracts[-1].version if contract_version is None else contract_version
        )
        contracts_by_version = {contract.version: contract for contract in claim.evidence_contracts}
        active_contract = contracts_by_version.get(selected_contract_version)
        if active_contract is None:
            raise ValueError(
                f"claim {claim_id} has no evidence contract version {selected_contract_version}"
            )
        required_purpose = (
            EvidencePurpose.CLAIM_DECISION
            if status in decision_dispositions
            else EvidencePurpose.TERMINAL_RECORD
        )
        if active_contract.evidence_purpose != required_purpose:
            if active_contract.evidence_purpose == EvidencePurpose.TERMINAL_RECORD:
                raise ValueError(
                    f"cannot close {claim_id} as {status.value} under terminal_record "
                    "contract; terminal records cannot support or falsify a claim"
                )
            raise ValueError(
                f"cannot close {claim_id} as {status.value} under claim_decision "
                "contract; use a terminal_record contract for a contract-backed "
                "unresolved or instrument-limited disposition"
            )
        if (
            status == ClaimDisposition.SUPPORTED
            and claim.kind == ClaimKind.INSTRUMENT
            and claim.relation == ClaimRelation.INSTRUMENT_OF
            and active_contract.execution_binding is not None
            and active_contract.execution_binding.allowed_scientific_argv
        ):
            active_aspects = {
                check.aspect
                for check in active_contract.validation_checks
                if check.aspect is not None
            }
            missing_aspects = sorted(
                aspect.value
                for aspect in (REQUIRED_SCIENTIFIC_COMMISSIONING_ASPECTS - active_aspects)
            )
            if missing_aspects:
                raise ValueError(
                    f"cannot close capability-bound instrument claim {claim_id} "
                    "as supported: its active contract is intended to authorize "
                    "scientific execution but is missing required machine-checked "
                    f"aspects {missing_aspects}; one contract must cover "
                    "representation, physics_controls, boundaries, diagnostics, "
                    "and numerical_regime"
                )
        qualifying_evidence = self._contract_satisfying_evidence(
            claim,
            contract_version=selected_contract_version,
        )
        if not qualifying_evidence:
            raise ValueError(
                f"cannot close {claim_id} as {status.value}: require linked, "
                "provenance-tracked evidence generated under selected contract "
                f"version {selected_contract_version} "
                "and marked observation_sufficient=true; capability-generated "
                "scientific evidence also requires prior machine-checked commissioning"
            )
        return selected_contract_version

    def _contract_satisfying_evidence(
        self,
        claim: MVPClaim,
        *,
        contract_version: int,
    ) -> tuple[ClaimEvidenceLink, ...]:
        """Apply the common prospective, provenance, and commissioning gates."""

        qualifying_evidence = self._qualifying_contract_evidence(
            claim,
            contract_version=contract_version,
        )
        if claim.kind != ClaimKind.SCIENTIFIC:
            return qualifying_evidence
        commissioned: list[ClaimEvidenceLink] = []
        for evidence in qualifying_evidence:
            provenance = evidence.provenance
            assert provenance is not None
            if provenance.capability is None:
                commissioned.append(evidence)
                continue
            try:
                self._validate_commissioning_claim(
                    scientific_claim=claim,
                    commissioning_claim_id=evidence.commissioning_claim_id,
                    scientific_provenance=provenance,
                )
            except ValueError:
                continue
            commissioned.append(evidence)
        return tuple(commissioned)

    def close(
        self,
        *,
        claim_id: str,
        status: ClaimDisposition,
        reason: str,
        contract_version: int | None = None,
        iteration: int,
    ) -> dict[str, Any]:
        claim_id = claim_id.strip().casefold()
        if status == ClaimDisposition.OPEN:
            raise ValueError("close_claim requires a non-open disposition")
        existing = self._ledger.by_id()
        if claim_id not in existing:
            raise ValueError(f"unknown claim_id: {claim_id}")
        claim = existing[claim_id]
        if claim.status != ClaimDisposition.OPEN:
            raise ValueError(f"claim is already closed: {claim_id}")
        contract_backed_statuses = {
            ClaimDisposition.SUPPORTED,
            ClaimDisposition.FALSIFIED,
            ClaimDisposition.INSTRUMENT_LIMITED,
            ClaimDisposition.UNRESOLVED,
        }
        selected_contract_version: int | None = None
        if status in {ClaimDisposition.SUPPORTED, ClaimDisposition.FALSIFIED} or (
            status in {ClaimDisposition.INSTRUMENT_LIMITED, ClaimDisposition.UNRESOLVED}
            and contract_version is not None
        ):
            selected_contract_version = self.validate_evidentiary_disposition(
                claim_id=claim_id,
                status=status,
                contract_version=contract_version,
            )
        elif contract_version is not None:
            raise ValueError(
                f"contract_version is not valid for status={status.value}; "
                "contract-backed closure is limited to supported, falsified, "
                "instrument_limited, or unresolved"
            )
        updated = MVPClaim(
            id=claim.id,
            statement=claim.statement,
            kind=claim.kind,
            relation=claim.relation,
            parent_id=claim.parent_id,
            status=status,
            rationale=claim.rationale,
            repair=claim.repair,
            evidence_contracts=claim.evidence_contracts,
            evidence=claim.evidence,
            closed_reason=reason,
            decisive_contract_version=selected_contract_version,
            created_iteration=claim.created_iteration,
            updated_iteration=iteration,
        )
        ledger = self._replace_claim(updated)
        result: dict[str, Any] = {
            "closed": updated.model_dump(mode="json"),
            "claim_ledger": ledger.compact_summary(),
        }
        if status in contract_backed_statuses and selected_contract_version is not None:
            result["decisive_contract_version"] = selected_contract_version
        # Non-evidentiary dispositions remain available so a bounded campaign can
        # finish honestly even when no decisive artifact was produced.
        if not claim.evidence and claim_id != ROOT_CLAIM_ID:
            result["evidence_warning"] = (
                f"closed {claim_id} with status={status.value} and no linked evidence; "
                "prefer link_claim_evidence before close_claim when workspace "
                "artifacts exist"
            )
        return result

    def list_claims(self) -> dict[str, Any]:
        return {
            "claim_ledger": self._ledger.compact_summary(max_claims=200),
            "claims": [claim.model_dump(mode="json") for claim in self._ledger.claims],
        }

    def snapshot(self) -> dict[str, Any]:
        return json.loads(self._ledger.model_dump_json())
