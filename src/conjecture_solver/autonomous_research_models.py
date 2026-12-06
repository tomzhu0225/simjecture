"""Domain-neutral Pydantic models and enums for autonomous research."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, model_validator

from .adapters.base import CostEstimate
from .models import EvidenceRole, HypothesisOrigin, StrictModel


def _canonical_hash(value: object) -> str:
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


class ResearchResultClass(StrEnum):
    COUNTEREXAMPLE = "counterexample"
    SCALING_LAW = "scaling_law"
    PHASE_BOUNDARY = "phase_boundary"
    CLOSURE = "closure"
    IMPOSSIBILITY = "impossibility"
    BOUNDED_NULL = "bounded_null"


class ResearchPropositionClass(StrEnum):
    CONTRIBUTION = "contribution"
    SUFFICIENCY = "sufficiency"
    INVARIANCE = "invariance"
    THRESHOLD = "threshold"
    PATH_DEPENDENCE = "path_dependence"
    SCALING_LAW = "scaling_law"
    PHASE_BOUNDARY = "phase_boundary"
    CLOSURE = "closure"
    AUXILIARY_VALIDITY = "auxiliary_validity"


class ResearchRelationKind(StrEnum):
    SPECIALIZES = "specializes"
    PREDICTED_BY = "predicted_by"
    TESTS = "tests"
    ALTERNATIVE_TO = "alternative_to"
    REPAIRS = "repairs"
    AUXILIARY_TO = "auxiliary_to"
    REQUIRES = "requires"
    INCOMPATIBLE_WITH = "incompatible_with"


class ResearchToolKind(StrEnum):
    SIMULATOR = "simulator"
    ANALYSIS = "analysis"
    VERIFIER = "verifier"
    LITERATURE_SEARCH = "literature_search"


class ResearchEvidenceStage(StrEnum):
    EXPLORATION = "exploration"
    QUALIFICATION = "qualification"
    CONFIRMATION = "confirmation"
    FALSIFICATION = "falsification"


class ResearchDecisionKind(StrEnum):
    USE_TOOL = "use_tool"
    CONCLUDE = "conclude"


class ResearchDisposition(StrEnum):
    VALIDATED_WITHIN_TOOLS = "validated_within_tools"
    BOUNDED_NULL = "bounded_null"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    BUDGET_EXHAUSTED = "budget_exhausted"


class NoveltyStatus(StrEnum):
    UNASSESSED = "unassessed"
    KNOWN_RESULT = "known_result"
    CANDIDATE_NEW = "candidate_new"
    VERIFIED_NEW = "verified_new"


class ResearchHypothesis(StrictModel):
    """Open scientific proposition whose details are authored during the run."""

    schema_version: Literal["0.1.0"] = "0.1.0"
    id: str = Field(min_length=1)
    statement: str = Field(min_length=1)
    machine_predicate: str = Field(min_length=1)
    formal_specification: dict[str, Any]
    proposition_class: ResearchPropositionClass
    model_family: str = Field(min_length=1)
    scope: str = Field(min_length=1)
    coordinates: tuple[str, ...] = Field(min_length=1)
    observables: tuple[str, ...] = Field(min_length=1)
    assumptions: tuple[str, ...] = ()
    origin: HypothesisOrigin
    parent_ids: tuple[str, ...] = ()
    motivating_evidence_ids: tuple[str, ...] = ()

    @model_validator(mode="after")
    def declarative_and_unique(self) -> ResearchHypothesis:
        if self.statement.endswith("?"):
            raise ValueError("a research hypothesis must be declarative")
        if len(self.coordinates) != len(set(self.coordinates)):
            raise ValueError("hypothesis coordinates must be unique")
        if len(self.observables) != len(set(self.observables)):
            raise ValueError("hypothesis observables must be unique")
        return self


class ResearchRelation(StrictModel):
    source_hypothesis_id: str
    target_hypothesis_id: str
    kind: ResearchRelationKind
    evidence_rule: str = Field(min_length=1)
    justification: str = Field(min_length=1)

    @model_validator(mode="after")
    def distinct_nodes(self) -> ResearchRelation:
        if self.source_hypothesis_id == self.target_hypothesis_id:
            raise ValueError("a hypothesis relation must connect distinct nodes")
        return self


class ResearchBudget(StrictModel):
    maximum_iterations: int = Field(ge=1)
    maximum_tool_calls: int = Field(ge=0)
    maximum_compute_units: float = Field(gt=0)
    maximum_wall_seconds: float = Field(gt=0)
    maximum_storage_bytes: int = Field(gt=0)


class ResearchEvidencePolicy(StrictModel):
    preregistration_required: Literal[True] = True
    require_numerical_validity: Literal[True] = True
    minimum_independent_confirmations: int = Field(default=1, ge=1)
    require_deliberate_falsification: bool = True
    allow_bounded_null: bool = True


class ResearchProblemContract(StrictModel):
    """Human direction and constitution, without a prescribed research path."""

    schema_version: Literal["0.1.0"] = "0.1.0"
    id: str = Field(min_length=1)
    question: str = Field(min_length=1)
    significance: str = Field(min_length=1)
    root_hypotheses: tuple[ResearchHypothesis, ...] = Field(min_length=1)
    allowed_result_classes: tuple[ResearchResultClass, ...] = Field(min_length=1)
    allowed_model_families: tuple[str, ...] = Field(min_length=1)
    allowed_tools: tuple[str, ...] = Field(min_length=1)
    forbidden_shortcuts: tuple[str, ...] = ()
    scientific_constraints: tuple[str, ...] = ()
    budget: ResearchBudget
    evidence_policy: ResearchEvidencePolicy = Field(default_factory=ResearchEvidencePolicy)
    maximum_invalid_decisions_per_iteration: int = Field(default=3, ge=1, le=10)

    @model_validator(mode="after")
    def coherent_contract(self) -> ResearchProblemContract:
        ids = [item.id for item in self.root_hypotheses]
        if len(ids) != len(set(ids)):
            raise ValueError("root hypothesis IDs must be unique")
        if len(self.allowed_tools) != len(set(self.allowed_tools)):
            raise ValueError("allowed tools must be unique")
        if any(
            item.model_family not in self.allowed_model_families
            for item in self.root_hypotheses
        ):
            raise ValueError("every root hypothesis must use an allowed model family")
        return self

    @property
    def contract_hash(self) -> str:
        return _canonical_hash(self.model_dump(mode="json"))


class ResearchToolManifest(StrictModel):
    name: str = Field(pattern=r"^[a-z][a-z0-9_.-]*$")
    version: str = Field(min_length=1)
    description: str = Field(min_length=1)
    kind: ResearchToolKind
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]
    supported_model_families: tuple[str, ...] = Field(min_length=1)
    supported_coordinates: tuple[str, ...] = ()
    supported_observables: tuple[str, ...] = ()
    idempotent: Literal[True] = True


class ObservablePrediction(StrictModel):
    hypothesis_id: str = Field(min_length=1)
    observable: str = Field(min_length=1)
    condition: str = Field(min_length=1)
    minimum: float | None = None
    maximum: float | None = None
    exact: bool | str | None = None

    @model_validator(mode="after")
    def one_testable_predicate(self) -> ObservablePrediction:
        has_interval = self.minimum is not None or self.maximum is not None
        if has_interval == (self.exact is not None):
            raise ValueError("prediction requires either a numeric interval or exact value")
        if (
            self.minimum is not None
            and self.maximum is not None
            and self.minimum > self.maximum
        ):
            raise ValueError("prediction minimum cannot exceed maximum")
        return self


class ProposedToolCall(StrictModel):
    tool_name: str = Field(min_length=1)
    arguments: dict[str, Any]
    purpose: str = Field(min_length=1)
    evidence_stage: ResearchEvidenceStage
    evidence_role: EvidenceRole
    independence_group: str = Field(min_length=1)
    predictions: tuple[ObservablePrediction, ...] = Field(min_length=1)
    falsification_condition: str = Field(min_length=1)


class CandidateResult(StrictModel):
    id: str = Field(min_length=1)
    hypothesis_id: str = Field(min_length=1)
    result_class: ResearchResultClass
    statement: str = Field(min_length=1)
    formal_specification: dict[str, Any]
    scope: str = Field(min_length=1)
    supporting_evidence_ids: tuple[str, ...] = Field(min_length=1)
    contradicting_evidence_ids: tuple[str, ...] = ()
    limitations: tuple[str, ...] = Field(min_length=1)
    novelty_status: NoveltyStatus = NoveltyStatus.UNASSESSED


class ResearchConclusion(StrictModel):
    disposition: ResearchDisposition
    reason: str = Field(min_length=1)
    evidence_ids: tuple[str, ...] = ()
    candidate: CandidateResult | None = None

    @model_validator(mode="after")
    def candidate_matches_disposition(self) -> ResearchConclusion:
        if self.disposition is ResearchDisposition.VALIDATED_WITHIN_TOOLS:
            if self.candidate is None:
                raise ValueError("a validated result requires a candidate")
        elif self.candidate is not None:
            raise ValueError("only a validated result may carry a candidate")
        return self


class ResearchDecision(StrictModel):
    """One model-authored transition, committed before any tool execution."""

    schema_version: Literal["0.1.0"] = "0.1.0"
    id: str = Field(min_length=1)
    iteration: int = Field(ge=0)
    kind: ResearchDecisionKind
    rationale: str = Field(min_length=1)
    new_hypotheses: tuple[ResearchHypothesis, ...] = ()
    new_relations: tuple[ResearchRelation, ...] = ()
    tool_call: ProposedToolCall | None = None
    conclusion: ResearchConclusion | None = None

    @model_validator(mode="after")
    def exactly_one_transition(self) -> ResearchDecision:
        if self.kind is ResearchDecisionKind.USE_TOOL:
            if self.tool_call is None or self.conclusion is not None:
                raise ValueError("use_tool decision requires only a tool call")
        elif self.conclusion is None or self.tool_call is not None:
            raise ValueError("conclude decision requires only a conclusion")
        ids = [item.id for item in self.new_hypotheses]
        if len(ids) != len(set(ids)):
            raise ValueError("new hypothesis IDs must be unique within a decision")
        return self


class ResearchToolResult(StrictModel):
    completed: bool
    observables: dict[str, float | bool | str] = Field(default_factory=dict)
    diagnostics: dict[str, Any] = Field(default_factory=dict)
    validity_checks: dict[str, bool] = Field(default_factory=dict)
    artifact_hashes: tuple[str, ...] = ()
    cost: CostEstimate
    scientific_scope: str = Field(min_length=1)
    failure_detail: str | None = None

    @model_validator(mode="after")
    def coherent_completion(self) -> ResearchToolResult:
        if self.completed and self.failure_detail is not None:
            raise ValueError("completed tool result cannot carry a failure")
        if not self.completed and not self.failure_detail:
            raise ValueError("incomplete tool result requires a failure detail")
        return self


class ResearchObservation(StrictModel):
    schema_version: Literal["0.1.0"] = "0.1.0"
    id: str = Field(min_length=1)
    iteration: int = Field(ge=0)
    decision_id: str
    tool_name: str
    evidence_stage: ResearchEvidenceStage
    evidence_role: EvidenceRole
    independence_group: str
    hypothesis_ids: tuple[str, ...] = Field(min_length=1)
    preregistered_predictions: tuple[ObservablePrediction, ...] = Field(min_length=1)
    prediction_checks: dict[str, bool]
    result: ResearchToolResult
    evidence_eligible: bool

    @model_validator(mode="after")
    def eligibility_is_derived(self) -> ResearchObservation:
        expected = (
            self.result.completed
            and bool(self.result.validity_checks)
            and all(self.result.validity_checks.values())
        )
        if self.evidence_eligible != expected:
            raise ValueError("observation eligibility must follow tool validity checks")
        return self


class ResearchCampaignReport(StrictModel):
    schema_version: Literal["0.1.0"] = "0.1.0"
    package_kind: Literal["universal_research_campaign"] = "universal_research_campaign"
    campaign_id: str
    contract: ResearchProblemContract
    hypotheses: tuple[ResearchHypothesis, ...]
    relations: tuple[ResearchRelation, ...]
    decisions: tuple[ResearchDecision, ...]
    observations: tuple[ResearchObservation, ...]
    conclusion: ResearchConclusion
    consumed_tool_calls: int = Field(ge=0)
    consumed_compute_units: float = Field(ge=0)
    consumed_wall_seconds: float = Field(ge=0)
    consumed_storage_bytes: int = Field(ge=0)
    budget_overrun: bool
    provenance_event_hashes: tuple[str, ...] = Field(min_length=1)
    generated_at: datetime
    package_hash: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def hash_and_budget_are_valid(self) -> ResearchCampaignReport:
        if self.package_hash != self.calculated_hash():
            raise ValueError("research campaign package hash does not match its content")
        budget = self.contract.budget
        expected_overrun = (
            self.consumed_tool_calls > budget.maximum_tool_calls
            or self.consumed_compute_units > budget.maximum_compute_units + 1e-12
            or self.consumed_wall_seconds > budget.maximum_wall_seconds + 1e-12
            or self.consumed_storage_bytes > budget.maximum_storage_bytes
        )
        if self.budget_overrun != expected_overrun:
            raise ValueError("research report budget-overrun flag is not derived")
        return self

    def calculated_hash(self) -> str:
        return _canonical_hash(self.model_dump(mode="json", exclude={"package_hash"}))

    @classmethod
    def create(cls, **values: Any) -> ResearchCampaignReport:
        provisional = cls.model_construct(_fields_set=None, package_hash="0" * 64, **values)
        return cls.model_validate(
            {
                **provisional.model_dump(mode="json", exclude={"package_hash"}),
                "package_hash": provisional.calculated_hash(),
            }
        )

    def write(self, output_directory: str | Path) -> Path:
        output = Path(output_directory)
        output.mkdir(parents=True, exist_ok=True)
        path = output / "research_campaign_report.json"
        temporary = output / ".research_campaign_report.json.tmp"
        temporary.write_text(self.model_dump_json(indent=2) + "\n")
        os.replace(temporary, path)
        return path

    @classmethod
    def read_verified(cls, path: str | Path) -> ResearchCampaignReport:
        report = cls.model_validate_json(Path(path).read_text())
        if report.package_hash != report.calculated_hash():
            raise ValueError("research campaign package failed hash verification")
        return report
