"""Candidate validation, AI strategy admission, and baseline samplers."""

from __future__ import annotations

import functools
import hashlib
import itertools
import json
from datetime import UTC, datetime
from typing import Any

import numpy as np
from pydantic import ValidationError
from scipy.stats import qmc

from .benchmarks.kinetic_sufficiency import DistributionMoments, moments
from .llm import CompletionResult, ModelRoute
from .search_models import (
    AIStrategyDraft,
    BlindedSearchRequest,
    CandidateProposal,
    CandidateSuggestion,
    SearchCompletionClient,
    SearchMethod,
    SearchModelCallProvenance,
    SearchStrategy,
    SearchStrategyRejected,
    SymmetricMixtureCandidate,
)


def _moments_deviations(
    actual: DistributionMoments,
    target: DistributionMoments,
    tolerance: float,
) -> tuple[str, ...]:
    pairs = (
        ("density", actual.density, target.density),
        ("mean_velocity", actual.mean_velocity, target.mean_velocity),
        ("variance", actual.variance, target.variance),
    )
    return tuple(
        name for name, observed, expected in pairs if abs(observed - expected) > tolerance
    )


def _canonical_candidate(
    inner_pair_weight: float,
    first_drift: float,
    second_drift: float,
) -> SymmetricMixtureCandidate:
    if first_drift <= second_drift:
        return SymmetricMixtureCandidate(
            inner_pair_weight=inner_pair_weight,
            inner_drift=first_drift,
            outer_drift=second_drift,
        )
    return SymmetricMixtureCandidate(
        inner_pair_weight=1.0 - inner_pair_weight,
        inner_drift=second_drift,
        outer_drift=first_drift,
    )


def validate_candidate(
    request: BlindedSearchRequest,
    candidate: SymmetricMixtureCandidate,
) -> tuple[str, ...]:
    space = request.candidate_space
    errors: list[str] = []
    checks = (
        ("inner_pair_weight", candidate.inner_pair_weight, space.inner_pair_weight),
        ("inner_drift", candidate.inner_drift, space.inner_drift),
        ("outer_drift", candidate.outer_drift, space.outer_drift),
    )
    for name, value, interval in checks:
        if value < interval.minimum - 1e-12 or value > interval.maximum + 1e-12:
            errors.append(f"{name} is outside the approved interval")
    candidate_moments = moments(candidate.distribution())
    for name in _moments_deviations(
        candidate_moments, request.target_moments, request.moment_tolerance
    ):
        errors.append(f"candidate does not satisfy target {name}")
    return tuple(errors)


def _proposal(
    request: BlindedSearchRequest,
    method: SearchMethod,
    ordinal: int,
    candidate: SymmetricMixtureCandidate,
    rationale: str,
) -> CandidateProposal:
    errors = validate_candidate(request, candidate)
    if errors:
        raise ValueError("; ".join(errors))
    identity = hashlib.sha256(
        f"{request.id}:{method.value}:{ordinal}:{candidate.distribution_hash()}".encode()
    ).hexdigest()[:16]
    return CandidateProposal(
        id=f"candidate_{method.value}_{identity}",
        ordinal=ordinal,
        parameters=candidate,
        rationale=rationale,
    )


def validate_strategy(
    request: BlindedSearchRequest,
    strategy: SearchStrategy,
) -> tuple[str, ...]:
    errors: list[str] = []
    if strategy.request_id != request.id:
        errors.append("strategy targets a different request")
    if strategy.method not in request.comparison_methods:
        errors.append("strategy method is outside the comparison contract")
    if len(strategy.proposals) != request.evaluations_per_method:
        errors.append("strategy does not use the exact evaluation budget")
    distribution_hashes: set[str] = set()
    for proposal in strategy.proposals:
        errors.extend(validate_candidate(request, proposal.parameters))
        fingerprint = proposal.parameters.distribution_hash()
        if fingerprint in distribution_hashes:
            errors.append("strategy contains a duplicate physical distribution")
        distribution_hashes.add(fingerprint)
    return tuple(dict.fromkeys(errors))


def admit_ai_strategy_draft(
    request: BlindedSearchRequest,
    draft: AIStrategyDraft,
    model_calls: tuple[SearchModelCallProvenance, ...],
    *,
    generator: str = "openai_compatible_model",
) -> SearchStrategy:
    proposals = tuple(
        _proposal(
            request,
            SearchMethod.AI,
            ordinal,
            suggestion.parameters,
            suggestion.rationale,
        )
        for ordinal, suggestion in enumerate(draft.candidates, start=1)
    )
    strategy = SearchStrategy(
        request_id=request.id,
        method=SearchMethod.AI,
        generator=generator,
        proposals=proposals,
        model_calls=model_calls,
    )
    errors = validate_strategy(request, strategy)
    if errors:
        raise ValueError("; ".join(errors))
    return strategy


def _build_offline_fixture_strategy(
    request: BlindedSearchRequest,
    *,
    values: tuple[tuple[float, float, float], ...],
    budget_error: str,
    rationale: str,
    search_rationale: str,
    request_id: str,
    model: str,
    generator: str,
) -> SearchStrategy:
    if request.evaluations_per_method != len(values):
        raise ValueError(budget_error)
    draft = AIStrategyDraft(
        candidates=tuple(
            CandidateSuggestion(
                parameters=SymmetricMixtureCandidate(
                    inner_pair_weight=weight,
                    inner_drift=inner,
                    outer_drift=outer,
                ),
                rationale=rationale,
            )
            for weight, inner, outer in values
        ),
        search_rationale=search_rationale,
    )
    provenance = SearchModelCallProvenance(
        request_id=request_id,
        model=model,
        route=ModelRoute.DEFAULT,
        route_reason="deterministic CI fixture; no model was called",
        finish_reason="stop",
        prompt_hash="0" * 64,
        output_schema_hash="0" * 64,
        response_hash=hashlib.sha256(draft.model_dump_json().encode()).hexdigest(),
        usage={"total_tokens": 0},
        attempt_number=1,
        created_at=datetime(2026, 8, 9, tzinfo=UTC),
    )
    return admit_ai_strategy_draft(
        request,
        draft,
        (provenance,),
        generator=generator,
    )


def offline_ai_fixture_strategy(request: BlindedSearchRequest) -> SearchStrategy:
    """Deterministic CI fixture; this is not evidence of a live model call."""

    return _build_offline_fixture_strategy(
        request,
        values=(
            (0.50, 0.85, 0.95),
            (0.50, 0.70, 0.90),
            (0.20, 0.10, 0.92),
            (0.80, 0.60, 0.94),
            (0.40, 0.30, 0.80),
            (0.60, 0.50, 0.85),
            (0.30, 0.20, 0.70),
            (0.70, 0.10, 0.60),
        ),
        budget_error="offline AI fixture is defined only for an eight-evaluation budget",
        rationale="offline physics-guided CI fixture",
        search_rationale="exercise the blinded-search boundary without a network dependency",
        request_id="offline_fixture_no_provider_request",
        model="offline-physics-heuristic-fixture",
        generator="offline_fixture_not_a_live_model",
    )


def offline_qualified_warpx_fixture_strategy(
    request: BlindedSearchRequest,
) -> SearchStrategy:
    """CI-only batch whose expected winner exactly matches the qualified WarpX scope."""

    return _build_offline_fixture_strategy(
        request,
        values=(
            (0.50, 0.95, 0.95),
            (0.10, 0.00, 0.95),
            (0.10, 0.45, 0.95),
            (0.50, 0.80, 0.80),
            (0.50, 0.50, 0.95),
            (0.50, 0.60, 0.80),
            (0.90, 0.00, 0.70),
            (0.90, 0.20, 0.60),
        ),
        budget_error="qualified WarpX fixture requires an eight-evaluation budget",
        rationale="offline qualified-WarpX integration fixture",
        search_rationale=(
            "exercise the qualified campaign boundary without claiming a live model call"
        ),
        request_id="offline_qualified_warpx_fixture_no_provider_request",
        model="offline-qualified-warpx-fixture",
        generator="offline_qualified_warpx_fixture_not_a_live_model",
    )


@functools.cache
def _strategy_output_schema() -> tuple[dict[str, Any], str]:
    schema = AIStrategyDraft.model_json_schema()
    encoded = json.dumps(schema, sort_keys=True, separators=(",", ":"))
    return schema, hashlib.sha256(encoded.encode()).hexdigest()


class AISearchStrategyGenerator:
    def __init__(self, client: SearchCompletionClient, *, max_attempts: int = 2) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be positive")
        self.client = client
        self.max_attempts = max_attempts

    @staticmethod
    def _messages(request: BlindedSearchRequest) -> list[dict[str, str]]:
        schema, _ = _strategy_output_schema()
        return [
            {
                "role": "system",
                "content": (
                    "You are selecting a bounded batch of candidate distributions for a "
                    "computational-physics search. Return exactly one JSON object matching "
                    "the supplied schema, with no Markdown. Use exactly the stated candidate "
                    "budget and order candidates intentionally. You have no evaluation "
                    "results, hidden benchmark parameters, or permission to change the "
                    "grammar. You propose candidates only; deterministic tools evaluate them."
                ),
            },
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "request": request.model_dump(mode="json"),
                        "output_schema": schema,
                    },
                    sort_keys=True,
                ),
            },
        ]

    @staticmethod
    def _provenance(
        result: CompletionResult,
        messages: list[dict[str, str]],
        attempt_number: int,
    ) -> SearchModelCallProvenance:
        prompt = json.dumps(messages, sort_keys=True, separators=(",", ":"))
        _, schema_hash = _strategy_output_schema()
        return SearchModelCallProvenance(
            request_id=result.request_id,
            model=result.model,
            route=result.route,
            route_reason=result.route_reason,
            finish_reason=result.finish_reason,
            prompt_hash=hashlib.sha256(prompt.encode()).hexdigest(),
            output_schema_hash=schema_hash,
            response_hash=hashlib.sha256(result.content.encode()).hexdigest(),
            usage=result.usage,
            attempt_number=attempt_number,
        )

    def generate(
        self,
        request: BlindedSearchRequest,
        *,
        route: ModelRoute = ModelRoute.DEFAULT,
        escalation_reason: str | None = None,
        max_tokens: int = 16384,
    ) -> SearchStrategy:
        messages = self._messages(request)
        calls: list[SearchModelCallProvenance] = []
        last_errors: tuple[str, ...] = ("model returned no strategy",)
        attempt_limit = 1 if route is ModelRoute.ESCALATION else self.max_attempts
        for attempt_number in range(1, attempt_limit + 1):
            result = self.client.complete(
                messages,
                route=route,
                escalation_reason=escalation_reason,
                max_tokens=max_tokens,
                temperature=0.0,
            )
            calls.append(self._provenance(result, messages, attempt_number))
            draft: AIStrategyDraft | None = None
            if result.finish_reason != "stop":
                last_errors = (f"incomplete completion: {result.finish_reason}",)
            else:
                try:
                    draft = AIStrategyDraft.model_validate_json(result.content)
                except ValidationError as error:
                    last_errors = (f"invalid strategy document: {error}",)
            if draft is not None:
                try:
                    strategy = admit_ai_strategy_draft(request, draft, tuple(calls))
                except (ValueError, ValidationError) as error:
                    last_errors = (f"invalid admitted strategy: {error}",)
                else:
                    return strategy
            calls[-1] = calls[-1].model_copy(update={"admission_errors": last_errors})
            messages.extend(
                (
                    {"role": "assistant", "content": result.content},
                    {
                        "role": "user",
                        "content": (
                            "The deterministic admission gate rejected the strategy for: "
                            + "; ".join(last_errors)
                            + ". Return a complete corrected JSON object only."
                        ),
                    },
                )
            )
        raise SearchStrategyRejected(last_errors, tuple(calls))


def _strategy_from_candidates(
    request: BlindedSearchRequest,
    method: SearchMethod,
    candidates: list[SymmetricMixtureCandidate],
    generator: str,
) -> SearchStrategy:
    proposals = tuple(
        _proposal(
            request,
            method,
            ordinal,
            candidate,
            f"preregistered {method.value} baseline candidate {ordinal}",
        )
        for ordinal, candidate in enumerate(candidates, start=1)
    )
    strategy = SearchStrategy(
        request_id=request.id,
        method=method,
        generator=generator,
        proposals=proposals,
    )
    errors = validate_strategy(request, strategy)
    if errors:
        raise RuntimeError("invalid deterministic baseline: " + "; ".join(errors))
    return strategy


def grid_strategy(request: BlindedSearchRequest) -> SearchStrategy:
    """Traverse a growing Cartesian lattice in declared coordinate order."""

    space = request.candidate_space
    candidates: list[SymmetricMixtureCandidate] = []
    seen: set[str] = set()
    resolution = 2
    while len(candidates) < request.evaluations_per_method:
        levels = np.linspace(0.0, 1.0, resolution)
        for weight_u, first_u, second_u in itertools.product(levels, repeat=3):
            candidate = _canonical_candidate(
                space.inner_pair_weight.map_unit(float(weight_u)),
                space.inner_drift.map_unit(float(first_u)),
                space.outer_drift.map_unit(float(second_u)),
            )
            fingerprint = candidate.distribution_hash()
            if fingerprint in seen:
                continue
            seen.add(fingerprint)
            candidates.append(candidate)
            if len(candidates) == request.evaluations_per_method:
                break
        resolution += 1
    return _strategy_from_candidates(
        request,
        SearchMethod.GRID,
        candidates,
        "deterministic_cartesian_lattice",
    )


def random_strategy(request: BlindedSearchRequest) -> SearchStrategy:
    rng = np.random.default_rng(request.baseline_seed)
    space = request.candidate_space
    candidates: list[SymmetricMixtureCandidate] = []
    seen: set[str] = set()
    while len(candidates) < request.evaluations_per_method:
        unit = rng.random(3)
        candidate = _canonical_candidate(
            space.inner_pair_weight.map_unit(float(unit[0])),
            space.inner_drift.map_unit(float(unit[1])),
            space.outer_drift.map_unit(float(unit[2])),
        )
        fingerprint = candidate.distribution_hash()
        if fingerprint not in seen:
            seen.add(fingerprint)
            candidates.append(candidate)
    return _strategy_from_candidates(
        request,
        SearchMethod.RANDOM,
        candidates,
        f"numpy_pcg64_seed_{request.baseline_seed}",
    )


def _latin_hypercube_sampler(dimensions: int, seed: int) -> qmc.LatinHypercube:
    lhs_factory: Any = qmc.LatinHypercube
    return lhs_factory(d=dimensions, seed=seed)


def latin_hypercube_strategy(request: BlindedSearchRequest) -> SearchStrategy:
    sampler = _latin_hypercube_sampler(3, request.baseline_seed)
    samples = sampler.random(request.evaluations_per_method)
    space = request.candidate_space
    candidates = [
        _canonical_candidate(
            space.inner_pair_weight.map_unit(float(unit[0])),
            space.inner_drift.map_unit(float(unit[1])),
            space.outer_drift.map_unit(float(unit[2])),
        )
        for unit in samples
    ]
    return _strategy_from_candidates(
        request,
        SearchMethod.LATIN_HYPERCUBE,
        candidates,
        f"scipy_latin_hypercube_seed_{request.baseline_seed}",
    )


def baseline_strategies(request: BlindedSearchRequest) -> tuple[SearchStrategy, ...]:
    factories = {
        SearchMethod.GRID: grid_strategy,
        SearchMethod.RANDOM: random_strategy,
        SearchMethod.LATIN_HYPERCUBE: latin_hypercube_strategy,
    }
    return tuple(
        factories[method](request)
        for method in request.comparison_methods
        if method is not SearchMethod.AI
    )


__all__ = [
    "AISearchStrategyGenerator",
    "_canonical_candidate",
    "_proposal",
    "_strategy_from_candidates",
    "admit_ai_strategy_draft",
    "baseline_strategies",
    "grid_strategy",
    "latin_hypercube_strategy",
    "offline_ai_fixture_strategy",
    "offline_qualified_warpx_fixture_strategy",
    "random_strategy",
    "validate_candidate",
    "validate_strategy",
]
