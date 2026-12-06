"""Pydantic verdict models and typing protocols for the research director."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .research_helpers import HelperAssignment, HelpReply
from .research_limits import OperatingLimits
from .research_registration import RegistrationTuning
from .research_resources import StorageIncrease

if TYPE_CHECKING:
    from concurrent.futures import ThreadPoolExecutor

    from .research_protocols import ResearchSupervisorHost

    class DirectorBaseHost(ResearchSupervisorHost, Protocol):
        _finalizing: bool
        _next_live_director_check: float
        _director_pending: dict[str, Any] | None
        _director_executor: ThreadPoolExecutor | None
        _worker_turn_active: bool
        launch_deadline: float | None

    class DirectorHostProtocol(DirectorBaseHost, Protocol):
        def _director_swarm_snapshot(self) -> dict[str, Any]: ...
        def director_strategy_signature(self, packet: dict[str, Any]) -> str: ...
        def collect_director_usage(self, pending: dict[str, Any]) -> None: ...
        def _post_director_swarm_notice(
            self,
            packet: dict[str, Any],
            message: str,
            *,
            worker_ids: list[str] | None = None,
        ) -> None: ...
        def director_error(self, error: Exception) -> bool: ...


class TimeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hours: float = Field(gt=0, allow_inf_nan=False)
    reason: str = Field(min_length=16, max_length=2400)


class DirectorVerdict(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["continue", "replan", "finish"]
    rationale: str = Field(min_length=16, max_length=3000)
    scientific_feasibility: Literal["adequate", "limited", "unknown"]
    budget_feasibility: Literal["feasible", "at_risk", "infeasible", "unknown"]
    stop_experiments: list[str] = Field(default_factory=list, max_length=8)
    stop_swarm_workers: list[str] = Field(
        default_factory=list,
        description="Active swarm worker IDs to stop immediately.",
    )
    stop_swarm: bool = Field(
        default=False,
        description="Stop all active/queued swarm workers immediately.",
    )
    wake_worker: bool = Field(
        default=False,
        description=(
            "Resume an idle worker for concrete work that can proceed while experiments run, "
            "without stopping those experiments or requiring a strategy change."
        ),
    )
    park_worker: bool = Field(
        default=False,
        description="Wait without inference until work, review or operator feedback arrives.",
    )
    report_assessment: str | None = Field(
        default=None,
        max_length=512,
        description="Report path to queue for independent report review.",
    )
    closeout_report: str | None = Field(
        default=None,
        max_length=128,
        description="Accepted report request ID for decision=finish.",
    )
    next_action: str = Field(min_length=16, max_length=2400)
    storage_increase: StorageIncrease | None = Field(
        default=None,
        description="Request larger storage allowances when delegated by the operator.",
    )
    registration_tuning: RegistrationTuning | None = Field(
        default=None,
        description="Tune remote registration probe timeout and retries when delegated.",
    )
    time_request: TimeRequest | None = Field(
        default=None, description="Request additional study hours from the operator."
    )
    operating_limits: OperatingLimits | None = Field(
        default=None,
        description="Adjust worker action/checkpoint, reviewer, and helper/swarm limits; "
        "null removes a local ceiling.",
    )
    helper_tasks: list[HelperAssignment] = Field(default_factory=list, max_length=8)
    help_replies: list[HelpReply] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def coherent(self) -> DirectorVerdict:
        if self.decision == "finish":
            if not self.closeout_report or any(
                (
                    self.stop_experiments,
                    self.stop_swarm_workers,
                    self.stop_swarm,
                    self.wake_worker,
                    self.park_worker,
                    self.report_assessment,
                    self.storage_increase,
                    self.registration_tuning,
                    self.time_request,
                    self.operating_limits,
                    self.helper_tasks,
                    self.help_replies,
                )
            ):
                raise ValueError(
                    "Finish requires an accepted report ID and no other control action"
                )
        elif self.closeout_report is not None:
            raise ValueError("A closeout report requires decision=finish")
        if self.decision == "continue" and self.stop_experiments:
            raise ValueError("Stopping an experiment requires decision=replan")
        if len(set(self.stop_experiments)) != len(self.stop_experiments):
            raise ValueError("Stop IDs must be distinct")
        if len(set(self.stop_swarm_workers)) != len(self.stop_swarm_workers):
            raise ValueError("Stop swarm worker IDs must be distinct")
        if self.park_worker and (self.wake_worker or self.decision == "replan"):
            raise ValueError("Parking cannot also wake the worker or require a replan response")
        return self
