"""Protected report time, separate from scientific claim acceptance."""

from __future__ import annotations

import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .autonomous_flags import consolidated_eval_enabled
from .report_state import (
    ReportAssessment,
    ReportSnapshotChanged,
    _read,
    _sha,
    build_diagnostic_followup_prompt,
    build_finalization_draft_prompt,
    build_report_review_prompt,
    build_report_revision_prompt,
    default_report_reserve,
    execution_deadline,
    report_status,
    working_report,
)
from .research_storage import dispatch_put

__all__ = [
    "ReportAssessment",
    "ReportSnapshotChanged",
    "ResearchFinalization",
    "default_report_reserve",
    "execution_deadline",
    "report_status",
    "working_report",
]

if TYPE_CHECKING:
    from .research_protocols import ResearchSupervisorHost

    class _FinalizationBase(ResearchSupervisorHost):
        launch_deadline: float | None
        _worker_replan_at_launch: str | None
        _worker_turn_active: bool
        _finalizing: bool

        def launch(
            self,
            directory: Path,
            prompt: str,
            *,
            judge: bool = False,
            director: bool = False,
        ) -> Any:
            return None
else:
    _FinalizationBase = object


_CONSOLIDATED_JUDGE_RESERVE_SECONDS = 75.0


class ResearchFinalization(_FinalizationBase):
    def _effective_finalization_cutoff(self) -> float | None:
        policy = self.service.manifest.get("finalization_policy")
        if not policy:
            return None
        cutoff = float(policy["compute_deadline"])
        if consolidated_eval_enabled(self.service.manifest):
            reserve = float(policy.get("reserve_seconds", 0.0) or 0.0)
            existing = working_report(self.root)
            has_report = existing is not None and existing.stat().st_size > 0
            if not has_report and reserve <= 180.0:
                deadline = float(self.state["deadline"])
                cutoff = max(cutoff, deadline - _CONSOLIDATED_JUDGE_RESERVE_SECONDS)
        return cutoff

    def finalization_due(self) -> bool:
        cutoff = self._effective_finalization_cutoff()
        return bool(cutoff is not None and time.time() >= cutoff)

    def launch(
        self,
        directory: Path,
        prompt: str,
        *,
        judge: bool = False,
        director: bool = False,
    ) -> Any:
        # Native workers have an inactivity timeout, so use an additional absolute
        # per-call boundary for both workers and supervisory reviewers.
        previous = getattr(self, "launch_deadline", None)
        previous_turn = getattr(self.args, "turn_seconds", None)
        previous_replan = getattr(self, "_worker_replan_at_launch", None)
        previous_worker_active = getattr(self, "_worker_turn_active", False)
        from .research_limits import operating_limits

        limits = operating_limits(self.root)
        if not judge:
            self.worker_slice_seconds = limits["worker_checkpoint_seconds"]
            # The incoming turn must get time to answer its supplied directive.
            # A different directive arriving during this turn still needs a handoff.
            pending = self.service.pending_director_replan()
            self._worker_replan_at_launch = pending["id"] if pending else None
        elif not directory.name.startswith("journal-summary-") and limits["review_seconds"]:
            self.args.turn_seconds = limits["review_seconds"]
        cutoff = self._effective_finalization_cutoff()
        if cutoff is not None and not getattr(self, "_finalizing", False):
            self.launch_deadline = min(previous or self.state["deadline"], cutoff)
        if not judge:
            self._worker_turn_active = True
        try:
            return super().launch(directory, prompt, judge=judge, director=director)
        finally:
            self._worker_turn_active = previous_worker_active
            self.launch_deadline = previous
            self._worker_replan_at_launch = previous_replan
            if previous_turn is not None:
                self.args.turn_seconds = previous_turn
            elif hasattr(self.args, "turn_seconds"):
                delattr(self.args, "turn_seconds")

    def _finish_state(self, **updates: Any) -> dict[str, Any]:
        path = self.root / "finalization.json"
        state: dict[str, Any] = _read(path) | updates | {"updated_at": time.time()}
        dispatch_put(path, state)
        phase = str(state.get("phase", "preparing"))
        phase_label = {
            "writing report": "writing",
            "independent report review": "reviewing",
            "revising report": "revising",
        }.get(phase, phase)
        self.state["activity"] = "Final report · " + phase_label
        self.state.pop("waiting_for", None)
        self.save()
        self.report()
        return state

    def _finish_call(
        self, label: str, prompt: str, seconds: float, *, judge: bool = False
    ) -> tuple[Path, Any]:
        count = self.state.get("finalization_calls", 0) + 1
        self.state["finalization_calls"] = count
        self.save()
        directory = self.directory / f"{'judge' if judge else 'turn'}-report-{count:03d}-{label}"
        directory.mkdir()
        dispatch_put(
            directory / "purpose.json",
            {"role": "report_reviewer" if judge else "report_writer"},
        )
        previous = getattr(self, "launch_deadline", None)
        self.launch_deadline = min(self.state["deadline"] - 3, time.time() + max(0, seconds))
        try:
            return directory, self.launch(directory, prompt, judge=judge)
        finally:
            self.launch_deadline = previous

    def _report_packet(self) -> tuple[Path, dict[str, Any]]:
        report = "RESULTS.md"
        if (
            not (self.service.work / report).is_file()
            and (self.service.work / "research/RESULTS.md").is_file()
        ):
            report = "research/RESULTS.md"
        return self.service.freeze_report(report)

    def _draft_report(self, prompt: str, seconds: float) -> None:
        """Harvest asynchronous analysis and wake its author within one draft allowance."""
        until = min(self.state["deadline"] - 5, time.time() + seconds)
        for attempt in range(3):
            if self.boundary() or until - time.time() < 5.0:
                break
            previous = self.service._all("experiments")
            before = {r["id"] for r in previous}
            pending = {r["id"] for r in previous if r["status"] in {"queued", "running"}}
            self._finish_call(
                "draft" if not attempt else "analysis-followup", prompt, until - time.time()
            )
            analyses = [
                r
                for r in self.service._all("experiments")
                if r.get("purpose") == "diagnostic"
                and r.get("stage") == "exploration"
                and (
                    r["id"] not in before
                    or r["id"] in pending
                    or r["status"] in {"queued", "running"}
                )
            ]
            if not analyses:
                break
            identifiers = {r["id"] for r in analyses}
            while time.time() < until and not self.boundary():
                active = [
                    r
                    for r in self.service.status()["experiments"]
                    if r["id"] in identifiers and r["status"] in {"queued", "running"}
                ]
                if not active:
                    break
                time.sleep(min(1, max(0, until - time.time())))
            prompt = build_diagnostic_followup_prompt(identifiers)

    def _report_review_prompt(self, frozen: Path, seconds: float) -> str:
        return build_report_review_prompt(
            self.root, frozen, seconds, backend=self.review_backend()
        )

    def _assess_report(self, seconds: float) -> ReportAssessment:
        from .agent_supervisor import parse_judge_stream

        self._finish_state(phase="independent report review")
        frozen, packet = self._report_packet()
        packet_sha256 = _sha(frozen / "packet.json")
        prompt = self._report_review_prompt(frozen, seconds)
        directory, rc = self._finish_call("review", prompt, seconds, judge=True)
        if rc:
            raise ValueError(f"Report review failed (exit code {rc}).")
        verdict = ReportAssessment.model_validate(
            parse_judge_stream(
                directory / "response.json", self.review_backend(), allow_readonly_tools=True
            )
        )
        if _sha(frozen / "RESULTS.md") != packet["report_sha256"]:
            raise ReportSnapshotChanged("Report changed during assessment")
        if _sha(frozen / "packet.json") != packet_sha256:
            raise ReportSnapshotChanged("Report packet changed during assessment")
        dispatch_put(frozen / "assessment.json", verdict.model_dump(mode="json"))
        # A worker may queue this same frozen report while drafting or right before
        # claim approval. The final assessor fulfils that request (even if packet_sha256
        # advanced when claim reviews settled); do not leave a false pending review.
        for request in self.service._all("report_requests"):
            if (
                request["status"] in {"queued", "running", "failed", "deferred"}
                and request["report_sha256"] == packet["report_sha256"]
            ):
                if request.get("error"):
                    request.setdefault("previous_errors", []).append(request.pop("error"))
                request.update(
                    status="resolved",
                    assessment=verdict.model_dump(mode="json"),
                    resolved_at=time.time(),
                    reviewed_during_finalization=True,
                )
                dispatch_put(self.root / "report_requests" / (request["id"] + ".json"), request)
        prior_revision = int(_read(self.root / "finalization.json").get("assessment_revision") or 0)
        self._finish_state(
            report_status="reviewed" if verdict.decision == "accepted" else "needs_revision",
            assessment=verdict.model_dump(mode="json"),
            assessment_revision=prior_revision + 1,
            error=None,
            report=str((frozen / "RESULTS.md").relative_to(self.root)),
            packet=str((frozen / "packet.json").relative_to(self.root)),
            report_sha256=packet["report_sha256"],
            packet_sha256=packet_sha256,
        )
        return verdict

    def process_report_requests(self) -> None:
        """Process explicit assessments during research without closing the claim."""
        from .agent_supervisor import parse_judge_stream
        from .provider_retry import ProviderFailure

        requests = sorted(self.service._all("report_requests"), key=lambda r: r["created_at"])
        for request in requests:
            if request["status"] not in {"queued", "running"} or self.boundary():
                continue
            cutoff = self.service.manifest.get("finalization_policy", {}).get(
                "compute_deadline", self.state["deadline"]
            )
            seconds = min(180, cutoff - time.time() - 3)
            if seconds < 5:
                return
            record_path = self.root / "report_requests" / (request["id"] + ".json")
            try:
                request = self.service.report_assessment_status(request["id"])
                request.update(status="running", attempts=request.get("attempts", 0) + 1)
                dispatch_put(record_path, request)
                directory = (
                    self.directory / f"judge-report-request-{request['id']}-{request['attempts']}"
                )
                directory.mkdir()
                frozen = (self.root / request["packet"]).parent
                previous = getattr(self, "launch_deadline", None)
                self.launch_deadline = min(cutoff, time.time() + seconds)
                try:
                    rc = self.launch(
                        directory, self._report_review_prompt(frozen, seconds), judge=True
                    )
                finally:
                    self.launch_deadline = previous
                boundary = self.boundary()
                if boundary:
                    reason = {
                        "paused": "study pause",
                        "cancelled": "study cancellation",
                        "budget_exhausted": "budget limit",
                    }.get(boundary, boundary.replace("_", " "))
                    request.update(
                        status="queued" if boundary == "paused" else "deferred",
                        error=f"Report review interrupted by {reason}.",
                    )
                    dispatch_put(record_path, request)
                    return
                if rc:
                    raise ValueError(f"Report review failed (exit code {rc}).")
                verdict = ReportAssessment.model_validate(
                    parse_judge_stream(
                        directory / "response.json",
                        self.review_backend(),
                        allow_readonly_tools=True,
                    )
                )
                self.service.report_assessment_status(request["id"])
                request.update(
                    status="resolved",
                    assessment=verdict.model_dump(mode="json"),
                    resolved_at=time.time(),
                )
                dispatch_put(frozen / "assessment.json", verdict.model_dump(mode="json"))
                self.event(
                    "report_assessment", id=request["id"], verdict=verdict.model_dump(mode="json")
                )
            except ProviderFailure:
                request["status"] = "queued"
                dispatch_put(record_path, request)
                raise
            except (OSError, ValueError, RuntimeError) as error:
                request.update(status="failed", error=str(error)[:1000], resolved_at=time.time())
                self.event("report_assessment_failed", id=request["id"], error=str(error))
            dispatch_put(record_path, request)

    def finalize_report(self) -> None:
        """Run a single draft, review, and revision cycle within the study deadline."""
        if not self.service.manifest.get("finalization_policy"):
            return
        revision = len(self.service.manifest.get("budget_extensions", []))
        prior = _read(self.root / "finalization.json")
        if prior.get("finished_at") and prior.get("budget_revision", 0) == revision:
            return
        self.stop_background_director()
        if hasattr(self, "stop_swarms"):
            self.stop_swarms("Protected report time")
        if hasattr(self, "stop_helpers"):
            self.stop_helpers()
        self._finalizing = True
        remaining = max(0, self.state["deadline"] - time.time() - 5)
        budget = min(remaining, self.service.manifest["finalization_policy"]["reserve_seconds"])
        # A mid-report extension must not donate hours of new research time to this review.
        finish_deadline = min(self.state["deadline"] - 5, time.time() + budget)
        self.service.cancel_active(preserve_diagnostics=True)
        self._finish_state(
            phase="writing report",
            report_status="drafting",
            budget_revision=revision,
            finished_at=None,
            error=None,
        )
        paused = False
        try:
            if consolidated_eval_enabled(self.service.manifest):
                from .consolidated_evaluator import (
                    MIN_EVAL_BUDGET_SECONDS,
                    run_consolidated_evaluation,
                )

                if not self.service.status(compact=True).get("completed"):
                    left_total = max(0.0, finish_deadline - time.time())
                    if left_total < MIN_EVAL_BUDGET_SECONDS:
                        self.event(
                            "finalization_skipped_low_budget",
                            remaining_seconds=round(left_total, 2),
                            min_required_seconds=MIN_EVAL_BUDGET_SECONDS,
                        )
                        return
                    existing_report = working_report(self.root)
                    if existing_report is None or existing_report.stat().st_size == 0:
                        if left_total >= 150.0:
                            draft_window = min(
                                left_total - _CONSOLIDATED_JUDGE_RESERVE_SECONDS,
                                max(90.0, left_total * 0.60),
                            )
                        else:
                            draft_window = max(0.0, left_total - MIN_EVAL_BUDGET_SECONDS)
                        if draft_window >= 20.0:
                            prompt = build_finalization_draft_prompt(self.prompt(), left_total)
                            self._draft_report(prompt, draft_window)
                            self.service.cancel_active()
                            boundary = self.boundary()
                            if boundary:
                                paused = boundary == "paused"
                                return
                    report_after = working_report(self.root)
                    has_report = report_after is not None and report_after.stat().st_size > 0
                    has_submission = (self.root / "submissions").is_dir() and any(
                        (self.root / "submissions").glob("*.json")
                    )
                    if not has_report and not has_submission:
                        self.event(
                            "consolidated_eval_skipped_no_report",
                            remaining_seconds=round(max(0.0, finish_deadline - time.time()), 2),
                        )
                        return
                    left = max(0.0, finish_deadline - time.time())
                    if left < MIN_EVAL_BUDGET_SECONDS:
                        self.event(
                            "finalization_skipped_low_budget",
                            remaining_seconds=round(left, 2),
                            min_required_seconds=MIN_EVAL_BUDGET_SECONDS,
                        )
                        return
                    prev_dl = getattr(self, "launch_deadline", None)
                    self.launch_deadline = min(self.state["deadline"] - 3, time.time() + left)
                    try:
                        run_consolidated_evaluation(self)
                    finally:
                        self.launch_deadline = prev_dl
                return
            # 1. Settle any already-queued unblocked claim reviews FIRST so the final report
            # reflects actual adjudicated claim verdicts rather than "pending review".
            if any(
                r["status"] == "queued" and not self.service.review_blockers(r)
                for r in self.service._all("reviews")
            ):
                previous = getattr(self, "launch_deadline", None)
                review_cap = max(120.0, budget * 0.45)
                self.launch_deadline = min(
                    finish_deadline - min(90.0, budget * 0.3), time.time() + review_cap
                )
                try:
                    self.process_reviews()
                except (ValueError, RuntimeError) as error:
                    self.event("final_claim_review_deferred", error=str(error))
                finally:
                    self.launch_deadline = previous
            boundary = self.boundary()
            if boundary:
                paused = boundary == "paused"
                return

            # 2. If scientific claims are already completed and a non-empty RESULTS.md already
            # exists, skip redundant drafting (saving a full cold-cache resume turn); if an
            # identical accepted report assessment already exists, reuse it directly.
            existing_report = working_report(self.root)
            completed_now = bool(self.service.status().get("completed"))
            reused_verdict = None
            accepted_reqs = [
                req
                for req in self.service._all("report_requests")
                if req.get("status") == "resolved"
                and (req.get("assessment") or {}).get("decision") == "accepted"
            ]
            if (
                completed_now
                and accepted_reqs
                and existing_report is not None
                and existing_report.stat().st_size > 0
            ):
                frozen_check, packet_check = self._report_packet()
                pkt_sha = _sha(frozen_check / "packet.json")
                for req in accepted_reqs:
                    if (
                        req.get("report_sha256") == packet_check["report_sha256"]
                        and req.get("packet_sha256") == pkt_sha
                    ):
                        reused_verdict = ReportAssessment.model_validate(req["assessment"])
                        dispatch_put(
                            frozen_check / "assessment.json",
                            reused_verdict.model_dump(mode="json"),
                        )
                        prior_fin = _read(self.root / "finalization.json")
                        prior_rev = int(prior_fin.get("assessment_revision") or 0)
                        self._finish_state(
                            report_status="reviewed",
                            assessment=reused_verdict.model_dump(mode="json"),
                            assessment_revision=prior_rev + 1,
                            error=None,
                            report=str((frozen_check / "RESULTS.md").relative_to(self.root)),
                            packet=str((frozen_check / "packet.json").relative_to(self.root)),
                            report_sha256=packet_check["report_sha256"],
                            packet_sha256=pkt_sha,
                        )
                        break
            if reused_verdict is not None:
                return
            has_existing_report = (
                completed_now
                and existing_report is not None
                and existing_report.stat().st_size > 0
            )
            if not has_existing_report:
                prompt = build_finalization_draft_prompt(self.prompt(), budget)
                self._draft_report(prompt, budget * 0.4)
                self.service.cancel_active()
                boundary = self.boundary()
                if boundary:
                    paused = boundary == "paused"
                    return
                # Drafting may legitimately queue an independent claim review. Give it
                # adequate bounded time without letting it consume the separate report review.
                if any(r["status"] == "queued" for r in self.service._all("reviews")):
                    previous = getattr(self, "launch_deadline", None)
                    self.launch_deadline = min(
                        finish_deadline - min(75.0, budget * 0.35),
                        time.time() + max(120.0, budget * 0.35),
                    )
                    try:
                        self.process_reviews()
                    except (ValueError, RuntimeError) as error:
                        self.event("final_claim_review_deferred", error=str(error))
                    finally:
                        self.launch_deadline = previous
                boundary = self.boundary()
                if boundary:
                    paused = boundary == "paused"
                    return
            # Donate unused drafting time to review rather than losing it to a
            # fixed fraction. A transport timeout gets one remaining-budget retry.
            left = max(0.0, finish_deadline - time.time())
            try:
                verdict = self._assess_report(left * 0.65)
            except ReportSnapshotChanged:
                raise
            except ValueError as error:
                boundary = self.boundary()
                if boundary == "paused":
                    paused = True
                    return
                left = finish_deadline - time.time()
                if left < 20 or boundary:
                    raise
                self.event("report_review_retry", error=str(error), remaining_seconds=left)
                verdict = self._assess_report(left)
            if verdict.decision == "needs_revision":
                if self.boundary() == "paused":
                    paused = True
                    return
                if finish_deadline - time.time() > 30:
                    left = finish_deadline - time.time()
                    self._finish_state(phase="revising report")
                    self._finish_call(
                        "revision",
                        build_report_revision_prompt(verdict),
                        left * 0.4,
                    )
                    boundary = self.boundary()
                    if boundary == "paused":
                        paused = True
                        return
                    remaining_review = finish_deadline - time.time()
                    if boundary or remaining_review < 10:
                        raise ValueError(
                            "Final report revision finished without enough time or after a "
                            "boundary for re-assessment."
                        )
                    self._assess_report(remaining_review)
        except (OSError, ValueError, RuntimeError) as error:
            if self.boundary() == "paused":
                paused = True
            else:
                prior_state = _read(self.root / "finalization.json")
                updates: dict[str, Any] = dict(
                    report_status="unreviewed",
                    assessment=None,
                    error=str(error)[:1000],
                )
                if prior_state.get("assessment") is not None:
                    updates["previous_assessment"] = prior_state["assessment"]
                    updates["assessment_revision"] = (
                        int(prior_state.get("assessment_revision") or 0) + 1
                    )
                self._finish_state(**updates)
                self.event("report_finalization_incomplete", error=str(error))
        finally:
            self.service.cancel_active()
            if paused:
                self._finish_state(phase="paused", finished_at=None)
            else:
                for request in self.service._all("report_requests"):
                    if request["status"] in {"queued", "running"}:
                        request.update(
                            status="deferred",
                            error="Finalization ended before this report could be reviewed.",
                            resolved_at=time.time(),
                        )
                        dispatch_put(
                            self.root / "report_requests" / (request["id"] + ".json"), request
                        )
                self._finish_state(phase="finished", finished_at=time.time())
            self._finalizing = False
