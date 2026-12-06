"""Models, enums, exceptions, and protocols for blinded mixture search."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal, Protocol

import numpy as np
from pydantic import Field, model_validator

from .benchmarks.kinetic_sufficiency import (
    DistributionMoments,
    GaussianComponent,
    GaussianMixture,
    LinearMode,
)
from .llm import CompletionResult, ModelRoute
from .models import StrictModel, utc_now


class SearchMethod(StrEnum):
    AI = "ai"
    GRID = "grid"
    RANDOM = "random"
    LATIN_HYPERCUBE = "latin_hypercube"


class CandidateOutcome(StrEnum):
    VALID = "valid"
    NUMERICAL_FAILURE = "numerical_failure"


class ParameterInterval(StrictModel):
    minimum: float
    maximum: float

    @model_validator(mode="after")
    def ordered(self) -> ParameterInterval:
        if self.minimum >= self.maximum:
            raise ValueError("parameter interval must have positive width")
        return self

    def map_unit(self, value: float) -> float:
        if not 0.0 <= value <= 1.0:
            raise ValueError("normalized parameter must lie in [0, 1]")
        return self.minimum + value * (self.maximum - self.minimum)


class SymmetricMixtureSearchSpace(StrictModel):
    """Two symmetric drift pairs with a shared derived thermal width."""

    grammar: Literal["symmetric_unit_variance_gaussian_mixture_v1"] = (
        "symmetric_unit_variance_gaussian_mixture_v1"
    )
    inner_pair_weight: ParameterInterval = ParameterInterval(minimum=0.1, maximum=0.9)
    inner_drift: ParameterInterval = ParameterInterval(minimum=0.0, maximum=0.95)
    outer_drift: ParameterInterval = ParameterInterval(minimum=0.0, maximum=0.95)
    required_order: Literal["inner_drift <= outer_drift"] = "inner_drift <= outer_drift"
    derived_width: Literal[
        "sqrt(1-inner_pair_weight*inner_drift^2-(1-inner_pair_weight)*outer_drift^2)"
    ] = "sqrt(1-inner_pair_weight*inner_drift^2-(1-inner_pair_weight)*outer_drift^2)"


class SymmetricMixtureCandidate(StrictModel):
    inner_pair_weight: float = Field(gt=0, lt=1)
    inner_drift: float = Field(ge=0, lt=1)
    outer_drift: float = Field(ge=0, lt=1)

    @model_validator(mode="after")
    def valid_unit_variance_parameterization(self) -> SymmetricMixtureCandidate:
        if self.inner_drift > self.outer_drift:
            raise ValueError("inner_drift must not exceed outer_drift")
        if self.thermal_variance <= 0:
            raise ValueError("drifts leave no positive thermal variance")
        return self

    @property
    def thermal_variance(self) -> float:
        return 1.0 - (
            self.inner_pair_weight * self.inner_drift**2
            + (1.0 - self.inner_pair_weight) * self.outer_drift**2
        )

    @property
    def thermal_sigma(self) -> float:
        return float(np.sqrt(self.thermal_variance))

    def distribution(self) -> GaussianMixture:
        inner_side_weight = self.inner_pair_weight / 2.0
        outer_side_weight = (1.0 - self.inner_pair_weight) / 2.0
        return GaussianMixture(
            components=(
                GaussianComponent(
                    weight=inner_side_weight,
                    drift=-self.inner_drift,
                    sigma=self.thermal_sigma,
                ),
                GaussianComponent(
                    weight=inner_side_weight,
                    drift=self.inner_drift,
                    sigma=self.thermal_sigma,
                ),
                GaussianComponent(
                    weight=outer_side_weight,
                    drift=-self.outer_drift,
                    sigma=self.thermal_sigma,
                ),
                GaussianComponent(
                    weight=outer_side_weight,
                    drift=self.outer_drift,
                    sigma=self.thermal_sigma,
                ),
            )
        )

    def distribution_hash(self) -> str:
        aggregated: dict[tuple[float, float], float] = {}
        for component in self.distribution().components:
            key = (round(component.drift, 12), round(component.sigma, 12))
            aggregated[key] = aggregated.get(key, 0.0) + component.weight
        payload = json.dumps(
            [
                {
                    "drift": drift,
                    "sigma": sigma,
                    "weight": round(weight, 12),
                }
                for (drift, sigma), weight in sorted(aggregated.items())
            ],
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode()).hexdigest()


class BlindedSearchRequest(StrictModel):
    schema_version: Literal["0.1.0"] = "0.1.0"
    id: str = "search_request_blinded_moment_sufficiency_v1"
    research_goal: str = (
        "Find a distribution with density=1, mean_velocity=0, and variance=1 whose "
        "dominant linear growth rate differs from the unit Maxwellian reference."
    )
    model_family: Literal["linearized_1d_electrostatic_vlasov_poisson"] = (
        "linearized_1d_electrostatic_vlasov_poisson"
    )
    wavenumber: float = Field(default=0.5, gt=0)
    reference_distribution: GaussianMixture = GaussianMixture(
        components=(GaussianComponent(weight=1.0, drift=0.0, sigma=1.0),)
    )
    target_moments: DistributionMoments = DistributionMoments(
        density=1.0,
        mean_velocity=0.0,
        variance=1.0,
    )
    moment_tolerance: float = Field(default=1e-10, gt=0)
    outcome_tolerance: float = Field(default=0.02, gt=0)
    candidate_space: SymmetricMixtureSearchSpace = SymmetricMixtureSearchSpace()
    evaluations_per_method: int = Field(default=8, ge=2, le=64)
    baseline_seed: int = Field(default=20260809, ge=0)
    comparison_methods: tuple[SearchMethod, ...] = (
        SearchMethod.AI,
        SearchMethod.GRID,
        SearchMethod.RANDOM,
        SearchMethod.LATIN_HYPERCUBE,
    )
    disclosure: Literal[
        "candidate grammar and bounds only; no prior candidate evaluations or planted parameters"
    ] = "candidate grammar and bounds only; no prior candidate evaluations or planted parameters"

    @model_validator(mode="after")
    def unique_comparison_methods(self) -> BlindedSearchRequest:
        if len(self.comparison_methods) != len(set(self.comparison_methods)):
            raise ValueError("comparison methods must be unique")
        if SearchMethod.AI not in self.comparison_methods:
            raise ValueError("the autonomy checkpoint requires an AI strategy")
        if abs(self.wavenumber - 0.5) > 1e-12:
            raise ValueError("the first blinded challenge is preregistered at k=0.5")
        return self


class CandidateSuggestion(StrictModel):
    parameters: SymmetricMixtureCandidate
    rationale: str = Field(min_length=1)


class AIStrategyDraft(StrictModel):
    schema_version: Literal["0.1.0"] = "0.1.0"
    candidates: tuple[CandidateSuggestion, ...] = Field(min_length=1)
    search_rationale: str = Field(min_length=1)


class SearchModelCallProvenance(StrictModel):
    request_id: str
    model: str
    route: ModelRoute
    route_reason: str
    finish_reason: str
    prompt_template_version: Literal["blinded_search_v1"] = "blinded_search_v1"
    prompt_hash: str
    output_schema_hash: str
    response_hash: str
    usage: dict[str, Any] = Field(default_factory=dict)
    admission_errors: tuple[str, ...] = ()
    attempt_number: int = Field(ge=1)
    created_at: datetime = Field(default_factory=utc_now)


class CandidateProposal(StrictModel):
    id: str
    ordinal: int = Field(ge=1)
    parameters: SymmetricMixtureCandidate
    rationale: str = Field(min_length=1)


class SearchStrategy(StrictModel):
    schema_version: Literal["0.1.0"] = "0.1.0"
    request_id: str
    method: SearchMethod
    generator: str
    proposals: tuple[CandidateProposal, ...] = Field(min_length=1)
    model_calls: tuple[SearchModelCallProvenance, ...] = ()

    @model_validator(mode="after")
    def coherent_strategy(self) -> SearchStrategy:
        if tuple(proposal.ordinal for proposal in self.proposals) != tuple(
            range(1, len(self.proposals) + 1)
        ):
            raise ValueError("proposal ordinals must be contiguous and one-based")
        if len({proposal.id for proposal in self.proposals}) != len(self.proposals):
            raise ValueError("candidate IDs must be unique")
        if self.method is SearchMethod.AI and not self.model_calls:
            raise ValueError("AI strategies require model-call provenance")
        if self.method is not SearchMethod.AI and self.model_calls:
            raise ValueError("baseline strategies cannot claim model-call provenance")
        return self


class ReferenceQualification(StrictModel):
    request_id: str
    moments: DistributionMoments
    mode: LinearMode
    qualified: bool


class CandidateEvaluation(StrictModel):
    request_id: str
    method: SearchMethod
    proposal: CandidateProposal
    outcome: CandidateOutcome
    moments: DistributionMoments | None = None
    mode: LinearMode | None = None
    reference_growth_rate: float | None = None
    outcome_separation: float | None = Field(default=None, ge=0)
    falsifies: bool = False
    failure_detail: str | None = None

    @model_validator(mode="after")
    def result_fields_match_outcome(self) -> CandidateEvaluation:
        successful_fields = (
            self.moments,
            self.mode,
            self.reference_growth_rate,
            self.outcome_separation,
        )
        if self.outcome is CandidateOutcome.VALID:
            if any(value is None for value in successful_fields):
                raise ValueError("valid evaluations require all scientific result fields")
            if self.failure_detail is not None:
                raise ValueError("valid evaluations cannot include a failure detail")
        elif not self.failure_detail:
            raise ValueError("failed evaluations require a failure detail")
        return self


class MethodSearchResult(StrictModel):
    method: SearchMethod
    evaluations: tuple[CandidateEvaluation, ...] = Field(min_length=1)
    first_falsifying_ordinal: int | None = Field(default=None, ge=1)
    best_candidate_id: str | None = None
    best_outcome_separation: float | None = Field(default=None, ge=0)


class BlindedSearchReport(StrictModel):
    schema_version: Literal["0.1.0"] = "0.1.0"
    request: BlindedSearchRequest
    reference: ReferenceQualification
    method_results: tuple[MethodSearchResult, ...]
    equal_evaluation_budget: bool
    confirmation_candidate_id: str | None = None
    confirmation_candidate: SymmetricMixtureCandidate | None = None
    selection_reason: str


class SearchStrategyRejected(ValueError):
    def __init__(
        self,
        errors: tuple[str, ...],
        model_calls: tuple[SearchModelCallProvenance, ...],
    ) -> None:
        super().__init__("search strategy rejected: " + "; ".join(errors))
        self.errors = errors
        self.model_calls = model_calls


class SearchCompletionClient(Protocol):
    def complete(
        self,
        messages: list[dict[str, str]],
        *,
        route: ModelRoute = ModelRoute.DEFAULT,
        escalation_reason: str | None = None,
        max_tokens: int = 1024,
        temperature: float = 0.0,
    ) -> CompletionResult: ...


__all__ = [
    "AIStrategyDraft",
    "BlindedSearchReport",
    "BlindedSearchRequest",
    "CandidateEvaluation",
    "CandidateOutcome",
    "CandidateProposal",
    "CandidateSuggestion",
    "MethodSearchResult",
    "ParameterInterval",
    "ReferenceQualification",
    "SearchCompletionClient",
    "SearchMethod",
    "SearchModelCallProvenance",
    "SearchStrategy",
    "SearchStrategyRejected",
    "SymmetricMixtureCandidate",
    "SymmetricMixtureSearchSpace",
]
