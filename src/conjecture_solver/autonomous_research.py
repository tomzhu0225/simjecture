"""Domain-neutral, verifier-governed autonomous research loop.

The model owns the scientific path.  Infrastructure owns immutable history,
tool admission, preregistration, budgets, evidence eligibility, and stopping.
"""

from __future__ import annotations

from typing import Any

from .adapters.base import CostEstimate
from .autonomous_research_models import (
    CandidateResult,
    NoveltyStatus,
    ObservablePrediction,
    ProposedToolCall,
    ResearchBudget,
    ResearchCampaignReport,
    ResearchConclusion,
    ResearchDecision,
    ResearchDecisionKind,
    ResearchDisposition,
    ResearchEvidencePolicy,
    ResearchEvidenceStage,
    ResearchHypothesis,
    ResearchObservation,
    ResearchProblemContract,
    ResearchPropositionClass,
    ResearchRelation,
    ResearchRelationKind,
    ResearchResultClass,
    ResearchToolKind,
    ResearchToolManifest,
    ResearchToolResult,
    _canonical_hash,
)
from .autonomous_research_state import (
    InjectedResearchCrash,
    ResearchCrashPoint,
    ResearchDecisionRejected,
    ResearchProjection,
    ResearchTool,
    ResearchToolRegistry,
    admit_decision,
    build_campaign_report,
    build_observation,
    decision_messages,
    prediction_checks,
    prompt_state,
    remaining_budget,
)
from .control import CampaignControl
from .ledger import SQLiteEventLedger
from .llm import ModelRoute
from .outbox import ExternalOperation, ExternalOutbox, create_intent

__all__ = [
    "CandidateResult",
    "InjectedResearchCrash",
    "NoveltyStatus",
    "ObservablePrediction",
    "ProposedToolCall",
    "ResearchBudget",
    "ResearchCampaignReport",
    "ResearchConclusion",
    "ResearchCrashPoint",
    "ResearchDecision",
    "ResearchDecisionKind",
    "ResearchDecisionRejected",
    "ResearchDisposition",
    "ResearchEvidencePolicy",
    "ResearchEvidenceStage",
    "ResearchHypothesis",
    "ResearchObservation",
    "ResearchProblemContract",
    "ResearchProjection",
    "ResearchPropositionClass",
    "ResearchRelation",
    "ResearchRelationKind",
    "ResearchResultClass",
    "ResearchTool",
    "ResearchToolKind",
    "ResearchToolManifest",
    "ResearchToolRegistry",
    "ResearchToolResult",
    "UniversalResearchRunner",
    "_canonical_hash",
]


class UniversalResearchRunner:
    """Restart-safe open-ended loop controlled by model decisions and hard verifiers."""

    def __init__(
        self,
        *,
        campaign_id: str,
        ledger: SQLiteEventLedger,
        contract: ResearchProblemContract,
        completion_client: Any,
        tools: ResearchToolRegistry,
        control: CampaignControl | None = None,
        route: ModelRoute = ModelRoute.DEFAULT,
        escalation_reason: str | None = None,
        crash_at: ResearchCrashPoint | None = None,
    ) -> None:
        self.campaign_id = campaign_id
        self.ledger = ledger
        self.contract = contract
        self.completion_client = completion_client
        self.tools = tools
        self.control = control
        self.route = route
        self.escalation_reason = escalation_reason
        self.crash_at = crash_at
        installed = {item.name for item in tools.manifests}
        missing = set(contract.allowed_tools) - installed
        if missing:
            raise ValueError(f"problem contract names unavailable tools: {sorted(missing)}")

    def _crash(self, point: ResearchCrashPoint) -> None:
        if self.crash_at is point:
            raise InjectedResearchCrash(point)

    def _state(self) -> ResearchProjection:
        return ResearchProjection.replay(self.ledger.load(self.campaign_id))

    def _append(
        self,
        event_type: str,
        aggregate_type: str,
        aggregate_id: str,
        payload: dict[str, Any],
        suffix: str,
    ) -> None:
        self.ledger.append(
            campaign_id=self.campaign_id,
            event_type=event_type,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            payload=payload,
            idempotency_key=f"{self.campaign_id}:research:{suffix}",
        )

    def _register_contract(self) -> None:
        state = self._state()
        if state.contract is not None:
            if state.contract != self.contract:
                raise ValueError("campaign already has a different research contract")
            return
        self._append(
            "research_contract_registered",
            "research_contract",
            self.contract.id,
            {"contract": self.contract.model_dump(mode="json")},
            "contract",
        )
        self._crash(ResearchCrashPoint.AFTER_CONTRACT_REGISTERED)

    def _prompt_state(self, state: ResearchProjection, iteration: int) -> dict[str, Any]:
        return prompt_state(self.contract, self.tools, state, iteration)

    def _messages(
        self,
        state: ResearchProjection,
        iteration: int,
        rejected: list[tuple[str, str]],
    ) -> list[dict[str, str]]:
        return decision_messages(self.contract, self.tools, state, iteration, rejected)

    def _remaining_budget(self, state: ResearchProjection) -> CostEstimate:
        return remaining_budget(self.contract, state)

    def _admit_decision(
        self,
        decision: ResearchDecision,
        state: ResearchProjection,
        iteration: int,
    ) -> CostEstimate | None:
        return admit_decision(self.contract, self.tools, decision, state, iteration)


    def _generate_decision(
        self,
        state: ResearchProjection,
        iteration: int,
    ) -> tuple[ResearchDecision, CostEstimate | None]:
        rejected: list[tuple[str, str]] = []
        for _attempt in range(self.contract.maximum_invalid_decisions_per_iteration):
            result = self.completion_client.complete(
                self._messages(state, iteration, rejected),
                route=self.route,
                escalation_reason=self.escalation_reason,
                max_tokens=None,
                temperature=0.2,
            )
            if result.finish_reason != "stop":
                rejected.append(
                    (result.content, f"incomplete completion: {result.finish_reason}")
                )
                continue
            try:
                decision = ResearchDecision.model_validate_json(result.content)
                estimate = self._admit_decision(decision, state, iteration)
                return decision, estimate
            except (ValueError, ResearchDecisionRejected) as error:
                rejected.append((result.content, str(error)))
        raise ResearchDecisionRejected(
            "model exhausted structural decision repairs: "
            + (rejected[-1][1] if rejected else "no decision")
        )

    @staticmethod
    def _prediction_checks(
        predictions: tuple[ObservablePrediction, ...],
        result: ResearchToolResult,
    ) -> dict[str, bool]:
        return prediction_checks(predictions, result)

    def _tool_result(
        self,
        decision: ResearchDecision,
        estimate: CostEstimate,
    ) -> ResearchToolResult:
        call = decision.tool_call
        assert call is not None
        tool = self.tools.get(call.tool_name)
        payload = {
            "tool": tool.manifest.model_dump(mode="json"),
            "arguments": call.arguments,
            "estimated_cost": estimate.model_dump(mode="json"),
            "decision_id": decision.id,
        }
        intent = create_intent(
            campaign_id=self.campaign_id,
            operation=ExternalOperation.RESEARCH_TOOL,
            logical_action_id=decision.id,
            idempotency_key=f"research-tool:{self.campaign_id}:{decision.id}",
            payload=payload,
            external_idempotency_supported=True,
        )
        outbox = ExternalOutbox(campaign_id=self.campaign_id, ledger=self.ledger)
        state = outbox.register(intent)
        if state.receipt is not None:
            return ResearchToolResult.model_validate(state.receipt.response["result"])
        if state.active_attempt is not None:
            outbox.interrupt_active(
                intent.id,
                "controller restarted; idempotent research tool will reattach or replay",
            )
        outbox.begin(intent.id)
        try:
            result = tool.execute(call.arguments, idempotency_key=intent.idempotency_key)
        except Exception as error:
            outbox.fail(intent.id, f"{type(error).__name__}: {error}")
            raise
        outbox.succeed(
            intent.id,
            response={"result": result.model_dump(mode="json")},
            external_id=intent.idempotency_key,
        )
        self._crash(ResearchCrashPoint.AFTER_TOOL_RECEIPT)
        return result


    def _commit_observation(
        self,
        decision: ResearchDecision,
        result: ResearchToolResult,
        estimate: CostEstimate,
    ) -> ResearchObservation:
        observation = build_observation(decision, result, estimate)
        self._append(
            "research_observation_committed",
            "research_observation",
            observation.id,
            {"observation": observation.model_dump(mode="json")},
            f"iteration:{decision.iteration}:observation",
        )
        self._crash(ResearchCrashPoint.AFTER_OBSERVATION_COMMITTED)
        return observation

    def _budget_conclusion(self, reason: str) -> ResearchConclusion:
        return ResearchConclusion(
            disposition=ResearchDisposition.BUDGET_EXHAUSTED,
            reason=reason,
        )

    def _build_report(
        self,
        state: ResearchProjection,
        conclusion: ResearchConclusion,
    ) -> ResearchCampaignReport:
        events = self.ledger.load(self.campaign_id)
        return build_campaign_report(self.campaign_id, self.contract, state, conclusion, events)

    def _complete(
        self,
        state: ResearchProjection,
        conclusion: ResearchConclusion,
    ) -> ResearchCampaignReport:
        report = self._build_report(state, conclusion)
        self._append(
            "research_campaign_completed",
            "research_campaign",
            self.campaign_id,
            {"report": report.model_dump(mode="json")},
            "completed",
        )
        self._crash(ResearchCrashPoint.AFTER_REPORT_COMMITTED)
        committed = self._state().report
        assert committed is not None
        return committed

    def run(self) -> ResearchCampaignReport:
        self._register_contract()
        while True:
            state = self._state()
            if state.report is not None:
                return state.report
            concluding = next(
                (
                    item
                    for item in reversed(state.ordered_decisions)
                    if item.kind is ResearchDecisionKind.CONCLUDE
                ),
                None,
            )
            if concluding is not None:
                conclusion = concluding.conclusion
                assert conclusion is not None
                return self._complete(state, conclusion)
            pending = next(
                (
                    item
                    for item in state.ordered_decisions
                    if item.kind is ResearchDecisionKind.USE_TOOL
                    and item.iteration not in state.observations
                ),
                None,
            )
            iteration = pending.iteration if pending is not None else len(state.decisions)
            if iteration >= self.contract.budget.maximum_iterations:
                return self._complete(
                    state,
                    self._budget_conclusion("maximum autonomous iterations exhausted"),
                )
            if self.control is not None:
                self.control.require_processing_authority()
            decision = pending
            estimate: CostEstimate | None = None
            if decision is None:
                decision, estimate = self._generate_decision(state, iteration)
                self._append(
                    "research_decision_committed",
                    "research_decision",
                    decision.id,
                    {"decision": decision.model_dump(mode="json")},
                    f"iteration:{iteration}:decision",
                )
                self._crash(ResearchCrashPoint.AFTER_DECISION_COMMITTED)
                state = self._state()
            else:
                call = decision.tool_call
                assert call is not None
                estimate = self.tools.get(call.tool_name).estimate_cost(call.arguments)

            if decision.kind is ResearchDecisionKind.CONCLUDE:
                conclusion = decision.conclusion
                assert conclusion is not None
                return self._complete(self._state(), conclusion)

            state = self._state()
            if iteration not in state.observations:
                if estimate is None:
                    estimate = self._admit_decision(decision, state, iteration)
                assert estimate is not None
                result = self._tool_result(decision, estimate)
                self._commit_observation(decision, result, estimate)
