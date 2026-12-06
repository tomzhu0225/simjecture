"""Replayable evaluation and ledger runner for blinded mixture search."""

from __future__ import annotations

from collections.abc import Mapping

from .benchmarks.kinetic_sufficiency import DistributionMoments, moments, solve_modes
from .ledger import SQLiteEventLedger, StoredEvent
from .search_models import (
    BlindedSearchReport,
    BlindedSearchRequest,
    CandidateEvaluation,
    CandidateOutcome,
    CandidateProposal,
    MethodSearchResult,
    ReferenceQualification,
    SearchMethod,
    SearchStrategy,
)
from .search_strategies import validate_strategy


def _moments_within_tolerance(
    actual: DistributionMoments,
    target: DistributionMoments,
    tolerance: float,
) -> bool:
    return (
        abs(actual.density - target.density) <= tolerance
        and abs(actual.mean_velocity - target.mean_velocity) <= tolerance
        and abs(actual.variance - target.variance) <= tolerance
    )


def qualify_reference(request: BlindedSearchRequest) -> ReferenceQualification:
    reference_moments = moments(request.reference_distribution)
    qualified = _moments_within_tolerance(
        reference_moments,
        request.target_moments,
        request.moment_tolerance,
    )
    mode = solve_modes(request.reference_distribution, wavenumber=request.wavenumber)[0]
    return ReferenceQualification(
        request_id=request.id,
        moments=reference_moments,
        mode=mode,
        qualified=qualified and mode.dielectric_residual <= 1e-8,
    )


def evaluate_candidate(
    request: BlindedSearchRequest,
    reference: ReferenceQualification,
    method: SearchMethod,
    proposal: CandidateProposal,
) -> CandidateEvaluation:
    try:
        distribution = proposal.parameters.distribution()
        candidate_moments = moments(distribution)
        candidate_mode = solve_modes(
            distribution,
            wavenumber=request.wavenumber,
        )[0]
    except (RuntimeError, ValueError, FloatingPointError) as error:
        return CandidateEvaluation(
            request_id=request.id,
            method=method,
            proposal=proposal,
            outcome=CandidateOutcome.NUMERICAL_FAILURE,
            failure_detail=str(error).strip() or type(error).__name__,
        )
    moment_match = _moments_within_tolerance(
        candidate_moments,
        request.target_moments,
        request.moment_tolerance,
    )
    separation = abs(candidate_mode.growth_rate - reference.mode.growth_rate)
    return CandidateEvaluation(
        request_id=request.id,
        method=method,
        proposal=proposal,
        outcome=CandidateOutcome.VALID,
        moments=candidate_moments,
        mode=candidate_mode,
        reference_growth_rate=reference.mode.growth_rate,
        outcome_separation=separation,
        falsifies=moment_match and separation > request.outcome_tolerance,
    )


def _separation_score(evaluation: CandidateEvaluation) -> float:
    return evaluation.outcome_separation if evaluation.outcome_separation is not None else -1.0


def _method_result(
    method: SearchMethod,
    evaluations: tuple[CandidateEvaluation, ...],
) -> MethodSearchResult:
    valid = [
        evaluation
        for evaluation in evaluations
        if evaluation.outcome is CandidateOutcome.VALID
        and evaluation.outcome_separation is not None
    ]
    best = max(valid, key=_separation_score, default=None)
    first = next(
        (evaluation.proposal.ordinal for evaluation in valid if evaluation.falsifies),
        None,
    )
    return MethodSearchResult(
        method=method,
        evaluations=evaluations,
        first_falsifying_ordinal=first,
        best_candidate_id=best.proposal.id if best else None,
        best_outcome_separation=best.outcome_separation if best else None,
    )


def build_search_report(
    request: BlindedSearchRequest,
    reference: ReferenceQualification,
    evaluations: Mapping[SearchMethod, tuple[CandidateEvaluation, ...]],
) -> BlindedSearchReport:
    results = tuple(
        _method_result(method, evaluations[method]) for method in request.comparison_methods
    )
    counts = {len(result.evaluations) for result in results}
    equal_budget = counts == {request.evaluations_per_method}
    ai_result = next(result for result in results if result.method is SearchMethod.AI)
    selected_evaluation: CandidateEvaluation | None = None
    if ai_result.first_falsifying_ordinal is not None:
        ai_valid_witnesses = [
            evaluation
            for evaluation in ai_result.evaluations
            if evaluation.outcome is CandidateOutcome.VALID and evaluation.falsifies
        ]
        selected_evaluation = max(ai_valid_witnesses, key=_separation_score)
        reason = "best falsifying AI candidate, frozen before independent confirmation"
    else:
        reason = "AI strategy found no falsifying candidate within the declared budget"
    return BlindedSearchReport(
        request=request,
        reference=reference,
        method_results=results,
        equal_evaluation_budget=equal_budget,
        confirmation_candidate_id=(
            selected_evaluation.proposal.id if selected_evaluation is not None else None
        ),
        confirmation_candidate=(
            selected_evaluation.proposal.parameters if selected_evaluation is not None else None
        ),
        selection_reason=reason,
    )


class SearchProjection:
    def __init__(self) -> None:
        self.request: BlindedSearchRequest | None = None
        self.reference: ReferenceQualification | None = None
        self.strategies: dict[SearchMethod, SearchStrategy] = {}
        self.evaluations: dict[SearchMethod, dict[int, CandidateEvaluation]] = {}
        self.report: BlindedSearchReport | None = None
        self.last_sequence: int = 0

    def apply(self, events: tuple[StoredEvent, ...]) -> SearchProjection:
        for event in events:
            if event.event_type == "search_created":
                self.request = BlindedSearchRequest.model_validate(event.payload["request"])
            elif event.event_type == "reference_qualified":
                self.reference = ReferenceQualification.model_validate(event.payload["reference"])
            elif event.event_type == "search_strategy_admitted":
                strategy = SearchStrategy.model_validate(event.payload["strategy"])
                self.strategies[strategy.method] = strategy
            elif event.event_type == "candidate_evaluated":
                evaluation = CandidateEvaluation.model_validate(event.payload["evaluation"])
                self.evaluations.setdefault(evaluation.method, {})[
                    evaluation.proposal.ordinal
                ] = evaluation
            elif event.event_type == "search_completed":
                self.report = BlindedSearchReport.model_validate(event.payload["report"])
            if event.sequence > self.last_sequence:
                self.last_sequence = event.sequence
        return self

    @classmethod
    def replay(cls, events: tuple[StoredEvent, ...]) -> SearchProjection:
        return cls().apply(events)


class BlindedSearchRunner:
    """Replayable evaluator; model calls occur before this boundary, never inside it."""

    def __init__(
        self,
        *,
        campaign_id: str,
        ledger: SQLiteEventLedger,
        request: BlindedSearchRequest,
        strategies: tuple[SearchStrategy, ...] = (),
    ) -> None:
        self.campaign_id = campaign_id
        self.ledger = ledger
        self.request = request
        self.supplied_strategies = {strategy.method: strategy for strategy in strategies}
        if len(self.supplied_strategies) != len(strategies):
            raise ValueError("only one strategy per method may be supplied")

    def _state(self, state: SearchProjection | None = None) -> SearchProjection:
        if state is None:
            return SearchProjection.replay(self.ledger.load(self.campaign_id))
        return state.apply(
            self.ledger.load(self.campaign_id, after_sequence=state.last_sequence)
        )

    def _append(
        self,
        event_type: str,
        aggregate_type: str,
        aggregate_id: str,
        payload: dict[str, object],
        idempotency_suffix: str,
    ) -> None:
        self.ledger.append(
            campaign_id=self.campaign_id,
            event_type=event_type,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            payload=payload,
            idempotency_key=f"{self.campaign_id}:{idempotency_suffix}",
        )

    def run(self) -> BlindedSearchReport:
        state = self._state()
        if state.request is not None and state.request != self.request:
            raise ValueError("search campaign already exists with a different request")
        for method, recorded in state.strategies.items():
            supplied = self.supplied_strategies.get(method)
            if supplied is not None and supplied != recorded:
                raise ValueError(f"recorded {method.value} strategy differs from supplied strategy")
        if state.report is not None:
            return state.report

        if state.request is None:
            self._append(
                "search_created",
                "search",
                self.request.id,
                {"request": self.request.model_dump(mode="json")},
                "search-created",
            )
            state = self._state(state)

        if state.reference is None:
            qualified_reference = qualify_reference(self.request)
            if not qualified_reference.qualified:
                raise RuntimeError("reference distribution failed qualification")
            self._append(
                "reference_qualified",
                "reference",
                self.request.id,
                {"reference": qualified_reference.model_dump(mode="json")},
                "reference-qualified",
            )
            state = self._state(state)

        reference = state.reference
        if reference is None:
            raise RuntimeError("reference qualification missing from ledger projection")

        for method in self.request.comparison_methods:
            if method in state.strategies:
                continue
            strategy = self.supplied_strategies.get(method)
            if strategy is None:
                raise RuntimeError(f"missing preregistered {method.value} strategy")
            errors = validate_strategy(self.request, strategy)
            if errors:
                raise ValueError("; ".join(errors))
            self._append(
                "search_strategy_admitted",
                "search_strategy",
                f"{self.request.id}:{method.value}",
                {"strategy": strategy.model_dump(mode="json")},
                f"strategy:{method.value}",
            )
        state = self._state(state)

        for method in self.request.comparison_methods:
            strategy = state.strategies[method]
            existing = state.evaluations.get(method, {})
            for proposal in strategy.proposals:
                if proposal.ordinal in existing:
                    continue
                evaluation = evaluate_candidate(
                    self.request,
                    reference,
                    method,
                    proposal,
                )
                self._append(
                    "candidate_evaluated",
                    "candidate",
                    proposal.id,
                    {"evaluation": evaluation.model_dump(mode="json")},
                    f"evaluation:{method.value}:{proposal.ordinal}",
                )
                state = self._state(state)
                existing = state.evaluations.get(method, {})

        state = self._state(state)
        ordered_evaluations = {
            method: tuple(
                state.evaluations[method][ordinal]
                for ordinal in range(1, self.request.evaluations_per_method + 1)
            )
            for method in self.request.comparison_methods
        }
        report = build_search_report(
            self.request,
            reference,
            ordered_evaluations,
        )
        self._append(
            "search_completed",
            "search",
            self.request.id,
            {"report": report.model_dump(mode="json")},
            "search-completed",
        )
        return self._state(state).report or report


__all__ = [
    "BlindedSearchRunner",
    "SearchProjection",
    "_method_result",
    "build_search_report",
    "evaluate_candidate",
    "qualify_reference",
]
