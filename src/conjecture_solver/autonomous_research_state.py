"""Tool registry, event-sourced projection, and admission rules for autonomous research."""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from .adapters.base import CostEstimate, ValidationReport
from .autonomous_research_models import (
    NoveltyStatus,
    ObservablePrediction,
    ResearchCampaignReport,
    ResearchConclusion,
    ResearchDecision,
    ResearchDecisionKind,
    ResearchDisposition,
    ResearchEvidenceStage,
    ResearchHypothesis,
    ResearchObservation,
    ResearchProblemContract,
    ResearchRelation,
    ResearchToolKind,
    ResearchToolManifest,
    ResearchToolResult,
    _canonical_hash,
)
from .ledger import StoredEvent
from .models import utc_now


@runtime_checkable
class ResearchTool(Protocol):
    manifest: ResearchToolManifest

    def validate(self, arguments: dict[str, Any]) -> ValidationReport: ...

    def estimate_cost(self, arguments: dict[str, Any]) -> CostEstimate: ...

    def execute(
        self,
        arguments: dict[str, Any],
        *,
        idempotency_key: str,
    ) -> ResearchToolResult: ...


@dataclass(frozen=True)
class ResearchToolRegistry:
    tools: tuple[ResearchTool, ...]

    def __post_init__(self) -> None:
        names = [tool.manifest.name for tool in self.tools]
        if len(names) != len(set(names)):
            raise ValueError("research tool names must be unique")

    def get(self, name: str) -> ResearchTool:
        for tool in self.tools:
            if tool.manifest.name == name:
                return tool
        raise ValueError(f"unknown research tool {name!r}")

    @property
    def manifests(self) -> tuple[ResearchToolManifest, ...]:
        return tuple(sorted((tool.manifest for tool in self.tools), key=lambda item: item.name))


class ResearchDecisionRejected(ValueError):
    pass


class ResearchCrashPoint(StrEnum):
    AFTER_CONTRACT_REGISTERED = "after_contract_registered"
    AFTER_DECISION_COMMITTED = "after_decision_committed"
    AFTER_TOOL_RECEIPT = "after_tool_receipt"
    AFTER_OBSERVATION_COMMITTED = "after_observation_committed"
    AFTER_REPORT_COMMITTED = "after_report_committed"


class InjectedResearchCrash(RuntimeError):
    def __init__(self, point: ResearchCrashPoint) -> None:
        super().__init__(f"injected universal research crash at {point.value}")
        self.point = point


class ResearchProjection:
    def __init__(self) -> None:
        self.contract: ResearchProblemContract | None = None
        self.decisions: dict[int, ResearchDecision] = {}
        self.observations: dict[int, ResearchObservation] = {}
        self.report: ResearchCampaignReport | None = None

    @classmethod
    def replay(cls, events: tuple[StoredEvent, ...]) -> ResearchProjection:
        state = cls()
        for event in events:
            if event.event_type == "research_contract_registered":
                state.contract = ResearchProblemContract.model_validate(event.payload["contract"])
            elif event.event_type == "research_decision_committed":
                decision = ResearchDecision.model_validate(event.payload["decision"])
                state.decisions[decision.iteration] = decision
            elif event.event_type == "research_observation_committed":
                observation = ResearchObservation.model_validate(event.payload["observation"])
                state.observations[observation.iteration] = observation
            elif event.event_type == "research_campaign_completed":
                state.report = ResearchCampaignReport.model_validate(event.payload["report"])
        return state

    def hypotheses(self) -> tuple[ResearchHypothesis, ...]:
        if self.contract is None:
            return ()
        result = {item.id: item for item in self.contract.root_hypotheses}
        for decision in self.ordered_decisions:
            result.update({item.id: item for item in decision.new_hypotheses})
        return tuple(result.values())

    def relations(self) -> tuple[ResearchRelation, ...]:
        return tuple(
            relation
            for decision in self.ordered_decisions
            for relation in decision.new_relations
        )

    @property
    def ordered_decisions(self) -> tuple[ResearchDecision, ...]:
        return tuple(self.decisions[key] for key in sorted(self.decisions))

    @property
    def ordered_observations(self) -> tuple[ResearchObservation, ...]:
        return tuple(self.observations[key] for key in sorted(self.observations))

    @property
    def consumed_tool_calls(self) -> int:
        return len(self.observations)

    @property
    def consumed_cost(self) -> CostEstimate:
        return CostEstimate(
            compute_units=sum(
                item.result.cost.compute_units for item in self.observations.values()
            ),
            wall_seconds=sum(item.result.cost.wall_seconds for item in self.observations.values()),
            storage_bytes=sum(
                item.result.cost.storage_bytes for item in self.observations.values()
            ),
        )


def remaining_budget(
    contract: ResearchProblemContract,
    state: ResearchProjection,
) -> CostEstimate:
    used = state.consumed_cost
    budget = contract.budget
    return CostEstimate(
        compute_units=max(0.0, budget.maximum_compute_units - used.compute_units),
        wall_seconds=max(0.0, budget.maximum_wall_seconds - used.wall_seconds),
        storage_bytes=max(0, budget.maximum_storage_bytes - used.storage_bytes),
    )


def prompt_state(
    contract: ResearchProblemContract,
    tools: ResearchToolRegistry,
    state: ResearchProjection,
    iteration: int,
) -> dict[str, Any]:
    cost = state.consumed_cost
    return {
        "iteration": iteration,
        "contract": contract.model_dump(mode="json"),
        "available_tools": [item.model_dump(mode="json") for item in tools.manifests],
        "hypotheses": [item.model_dump(mode="json") for item in state.hypotheses()],
        "relations": [item.model_dump(mode="json") for item in state.relations()],
        "observations": [item.model_dump(mode="json") for item in state.ordered_observations],
        "budget_used": {
            "iterations": len(state.decisions),
            "tool_calls": state.consumed_tool_calls,
            "compute_units": cost.compute_units,
            "wall_seconds": cost.wall_seconds,
            "storage_bytes": cost.storage_bytes,
        },
    }


def decision_messages(
    contract: ResearchProblemContract,
    tools: ResearchToolRegistry,
    state: ResearchProjection,
    iteration: int,
    rejected: list[tuple[str, str]],
) -> list[dict[str, str]]:
    system = (
        "You are the scientific decision-maker inside a universal computational "
        "conjecture solver. You own hypothesis formation, coordinates, experiment "
        "selection, analysis, falsification, and stopping. Infrastructure owns tool "
        "admission, immutable evidence, preregistration, and budgets. Return exactly "
        "one JSON object matching the supplied ResearchDecision schema, with no code "
        "fence. Never invent a tool or evidence ID. A tool decision must preregister "
        "numeric intervals or exact predictions before execution. Register a new "
        "hypothesis before using a tool to test it. Prefer destructive tests. Do not "
        "claim scientific novelty unless literature-search evidence verifies it. A "
        "bounded null or insufficient-evidence conclusion is valid. When an allowed "
        "literature-search tool is installed, the first research action must attempt "
        "reconnaissance. No useful hit is required; the recorded attempt is enough "
        "to continue."
    )
    payload = {
        "research_state": prompt_state(contract, tools, state, iteration),
        "decision_schema": ResearchDecision.model_json_schema(),
    }
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(payload, sort_keys=True)},
    ]
    for content, error in rejected:
        messages.extend(
            (
                {"role": "assistant", "content": content},
                {
                    "role": "user",
                    "content": (
                        "The deterministic admission gate rejected that decision: "
                        f"{error}. Return one corrected complete JSON object only."
                    ),
                },
            )
        )
    return messages


def _admit_tool_call(
    contract: ResearchProblemContract,
    tools: ResearchToolRegistry,
    decision: ResearchDecision,
    state: ResearchProjection,
    all_hypotheses: set[str],
) -> CostEstimate:
    call = decision.tool_call
    assert call is not None
    if call.tool_name not in contract.allowed_tools:
        raise ResearchDecisionRejected("decision selected a tool outside the contract")
    if state.consumed_tool_calls >= contract.budget.maximum_tool_calls:
        raise ResearchDecisionRejected("tool-call budget is exhausted")
    tool = tools.get(call.tool_name)
    if not {item.hypothesis_id for item in call.predictions} <= all_hypotheses:
        raise ResearchDecisionRejected("prediction names an unknown hypothesis")
    if any(
        item.observable not in tool.manifest.supported_observables
        for item in call.predictions
    ):
        raise ResearchDecisionRejected("prediction requests an unsupported observable")
    report = tool.validate(call.arguments)
    if not report.valid:
        raise ResearchDecisionRejected(
            "tool rejected arguments: " + "; ".join(report.errors)
        )
    estimate = tool.estimate_cost(call.arguments)
    remaining = remaining_budget(contract, state)
    if (
        estimate.compute_units > remaining.compute_units + 1e-12
        or estimate.wall_seconds > remaining.wall_seconds + 1e-12
        or estimate.storage_bytes > remaining.storage_bytes
    ):
        raise ResearchDecisionRejected("tool estimate exceeds remaining campaign budget")
    if call.evidence_stage in {
        ResearchEvidenceStage.CONFIRMATION,
        ResearchEvidenceStage.FALSIFICATION,
    }:
        prior_groups = {item.independence_group for item in state.ordered_observations}
        if call.independence_group in prior_groups:
            raise ResearchDecisionRejected(
                "confirmation or falsification must use a fresh independence group"
            )
    return estimate


def _admit_conclusion(
    contract: ResearchProblemContract,
    decision: ResearchDecision,
    state: ResearchProjection,
    all_hypotheses: set[str],
    evidence_ids: set[str],
    literature_tools: set[str],
) -> None:
    conclusion = decision.conclusion
    assert conclusion is not None
    if not set(conclusion.evidence_ids) <= evidence_ids:
        raise ResearchDecisionRejected("conclusion names unknown evidence")
    if conclusion.disposition is ResearchDisposition.BOUNDED_NULL:
        if not contract.evidence_policy.allow_bounded_null:
            raise ResearchDecisionRejected("contract does not allow a bounded null")
        return
    if conclusion.disposition is not ResearchDisposition.VALIDATED_WITHIN_TOOLS:
        return
    candidate = conclusion.candidate
    assert candidate is not None
    if candidate.hypothesis_id not in all_hypotheses:
        raise ResearchDecisionRejected("candidate result names an unknown hypothesis")
    if candidate.result_class not in contract.allowed_result_classes:
        raise ResearchDecisionRejected("candidate result class is outside the contract")
    if set(candidate.supporting_evidence_ids) != set(conclusion.evidence_ids):
        raise ResearchDecisionRejected("candidate and conclusion evidence sets differ")
    if not set(candidate.contradicting_evidence_ids) <= evidence_ids:
        raise ResearchDecisionRejected("candidate names unknown contradicting evidence")
    by_id = {item.id: item for item in state.ordered_observations}
    support = [by_id[item] for item in conclusion.evidence_ids]
    if not support or any(not item.evidence_eligible for item in support):
        raise ResearchDecisionRejected("validated result requires eligible evidence")
    confirmation = [
        item
        for item in support
        if item.evidence_stage
        in {ResearchEvidenceStage.CONFIRMATION, ResearchEvidenceStage.FALSIFICATION}
    ]
    groups = {item.independence_group for item in confirmation}
    if len(groups) < contract.evidence_policy.minimum_independent_confirmations:
        raise ResearchDecisionRejected("validated result lacks independent confirmation")
    if any(not all(item.prediction_checks.values()) for item in confirmation):
        raise ResearchDecisionRejected("confirmation violated a preregistered prediction")
    if any(candidate.hypothesis_id not in item.hypothesis_ids for item in confirmation):
        raise ResearchDecisionRejected(
            "candidate hypothesis was not preregistered in its confirmation"
        )
    if contract.evidence_policy.require_deliberate_falsification and not any(
        item.evidence_stage is ResearchEvidenceStage.FALSIFICATION for item in support
    ):
        raise ResearchDecisionRejected("validated result lacks a deliberate falsification test")
    if candidate.novelty_status is NoveltyStatus.VERIFIED_NEW and not any(
        item.tool_name in literature_tools for item in support
    ):
        raise ResearchDecisionRejected("verified-new status requires literature-search evidence")


def admit_decision(
    contract: ResearchProblemContract,
    tools: ResearchToolRegistry,
    decision: ResearchDecision,
    state: ResearchProjection,
    iteration: int,
) -> CostEstimate | None:
    if decision.iteration != iteration:
        raise ResearchDecisionRejected("decision iteration does not match campaign state")
    known = {item.id for item in state.hypotheses()}
    new = {item.id for item in decision.new_hypotheses}
    if known & new:
        raise ResearchDecisionRejected("new hypothesis ID already exists")
    all_hypotheses = known | new
    evidence_ids = {item.id for item in state.ordered_observations}
    literature_tools = {
        item.name
        for item in tools.manifests
        if item.kind is ResearchToolKind.LITERATURE_SEARCH
        and item.name in contract.allowed_tools
    }
    literature_attempted = any(
        item.tool_name in literature_tools for item in state.ordered_observations
    )
    if (
        literature_tools
        and not literature_attempted
        and (
            decision.kind is not ResearchDecisionKind.USE_TOOL
            or decision.tool_call is None
            or decision.tool_call.tool_name not in literature_tools
        )
    ):
        raise ResearchDecisionRejected(
            "an allowed literature-search tool is available; attempt it before "
            "simulation or conclusion. A completed no-hit or unavailable result "
            "satisfies this startup requirement"
        )
    for hypothesis in decision.new_hypotheses:
        if hypothesis.model_family not in contract.allowed_model_families:
            raise ResearchDecisionRejected("new hypothesis uses a forbidden model family")
        if not set(hypothesis.parent_ids) <= all_hypotheses:
            raise ResearchDecisionRejected("new hypothesis names an unknown parent")
        if not set(hypothesis.motivating_evidence_ids) <= evidence_ids:
            raise ResearchDecisionRejected("new hypothesis names unknown motivating evidence")
    for relation in decision.new_relations:
        if not {
            relation.source_hypothesis_id,
            relation.target_hypothesis_id,
        } <= all_hypotheses:
            raise ResearchDecisionRejected("new relation names an unknown hypothesis")
    if decision.kind is ResearchDecisionKind.USE_TOOL:
        return _admit_tool_call(contract, tools, decision, state, all_hypotheses)
    _admit_conclusion(contract, decision, state, all_hypotheses, evidence_ids, literature_tools)
    return None


def prediction_checks(
    predictions: tuple[ObservablePrediction, ...],
    result: ResearchToolResult,
) -> dict[str, bool]:
    checks: dict[str, bool] = {}
    for index, prediction in enumerate(predictions):
        key = f"{index}:{prediction.hypothesis_id}:{prediction.observable}"
        observed = result.observables.get(prediction.observable)
        if prediction.exact is not None:
            checks[key] = observed == prediction.exact
            continue
        if not isinstance(observed, (int, float)) or isinstance(observed, bool):
            checks[key] = False
            continue
        checks[key] = (
            (prediction.minimum is None or observed >= prediction.minimum)
            and (prediction.maximum is None or observed <= prediction.maximum)
        )
    return checks


def build_observation(
    decision: ResearchDecision,
    result: ResearchToolResult,
    estimate: CostEstimate,
) -> ResearchObservation:
    call = decision.tool_call
    assert call is not None
    if (
        result.cost.compute_units > estimate.compute_units + 1e-12
        or result.cost.wall_seconds > estimate.wall_seconds + 1e-12
        or result.cost.storage_bytes > estimate.storage_bytes
    ):
        result = result.model_copy(
            update={
                "validity_checks": {
                    **result.validity_checks,
                    "preauthorized_cost_not_exceeded": False,
                }
            }
        )
    checks = prediction_checks(call.predictions, result)
    return ResearchObservation(
        id=f"observation_{_canonical_hash(decision.id)[:20]}",
        iteration=decision.iteration,
        decision_id=decision.id,
        tool_name=call.tool_name,
        evidence_stage=call.evidence_stage,
        evidence_role=call.evidence_role,
        independence_group=call.independence_group,
        hypothesis_ids=tuple(sorted({item.hypothesis_id for item in call.predictions})),
        preregistered_predictions=call.predictions,
        prediction_checks=checks,
        result=result,
        evidence_eligible=(
            result.completed
            and bool(result.validity_checks)
            and all(result.validity_checks.values())
        ),
    )


def build_campaign_report(
    campaign_id: str,
    contract: ResearchProblemContract,
    state: ResearchProjection,
    conclusion: ResearchConclusion,
    events: tuple[StoredEvent, ...],
) -> ResearchCampaignReport:
    cost = state.consumed_cost
    return ResearchCampaignReport.create(
        campaign_id=campaign_id,
        contract=contract,
        hypotheses=state.hypotheses(),
        relations=state.relations(),
        decisions=state.ordered_decisions,
        observations=state.ordered_observations,
        conclusion=conclusion,
        consumed_tool_calls=state.consumed_tool_calls,
        consumed_compute_units=cost.compute_units,
        consumed_wall_seconds=cost.wall_seconds,
        consumed_storage_bytes=cost.storage_bytes,
        budget_overrun=(
            state.consumed_tool_calls > contract.budget.maximum_tool_calls
            or cost.compute_units > contract.budget.maximum_compute_units + 1e-12
            or cost.wall_seconds > contract.budget.maximum_wall_seconds + 1e-12
            or cost.storage_bytes > contract.budget.maximum_storage_bytes
        ),
        provenance_event_hashes=tuple(event.event_hash for event in events),
        generated_at=utc_now(),
    )
