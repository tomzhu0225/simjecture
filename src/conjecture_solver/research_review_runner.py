"""Review execution and main supervision loop for ResearchSupervisor."""

from __future__ import annotations

import fcntl
import sys
import time
from contextlib import suppress
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, Any, Protocol

from .agent_supervisor import parse_judge_stream
from .autonomous_flags import consolidated_eval_enabled, unhobble_core_safe_enabled
from .provider_retry import (
    ProviderFailure,
    clear_provider_cooldown,
    provider_failure,
    provider_recovered,
    wait_for_provider,
)
from .research_audit import write_report
from .research_oversight import durable_signature
from .research_prompts import research_review_prompt
from .research_service import ResearchVerdict, fingerprint, put

if TYPE_CHECKING:
    from .research_service import ResearchService

    class ResearchRunnerHost(Protocol):
        root: Path
        directory: Path
        state: dict[str, Any]
        launch_deadline: float | None
        _finalizing: bool
        _worker_replan_at_launch: Any
        _delivered_swarm_cursors: dict[str, int]
        _attention: Any

        @property
        def service(self) -> ResearchService: ...
        def save(self) -> None: ...
        def event(self, kind: str, **fields: Any) -> None: ...
        def boundary(self) -> str | None: ...
        def review_backend(self) -> str: ...
        def launch(
            self,
            directory: Path,
            prompt: str,
            *,
            judge: bool = False,
            director: bool = False,
        ) -> Any: ...
        def housekeeping(self, component: str, operation: Any) -> Any: ...
        def report(self) -> Any: ...
        def prompt(self) -> str: ...
        def process_reviews(self) -> Any: ...
        def stop_background_director(self) -> None: ...
        def stop_helpers(self) -> None: ...
        def stop_swarms(
            self,
            reason: str = "Research supervisor stopped",
            *,
            wait_seconds: float = 8.0,
        ) -> None: ...
        def finalization_due(self) -> bool: ...
        def finalize_report(self) -> Any: ...
        def process_report_requests(self) -> Any: ...
        def process_methods(self) -> Any: ...
        def process_helpers(self, *, dispatch: bool = True) -> Any: ...
        def process_swarms(self, *, dispatch: bool = True) -> Any: ...
        def recover_background_director(self) -> Any: ...
        def recover_swarms(self) -> Any: ...
        def run_director(self, *, force: bool = False, background: bool = False) -> Any: ...
        def run_oversight(self) -> Any: ...
        def recovery_wait(self) -> Any: ...
        def observe_turn(self, directory: Path, before: Any) -> Any: ...
        def maintain_journal(self) -> Any: ...
        def attention_tick(self, directory: Path | None = None) -> None: ...


def _facade_module() -> ModuleType | None:
    return sys.modules.get("conjecture_solver.research_supervisor")


def _research_time() -> Any:
    facade = _facade_module()
    return getattr(facade, "time", time) if facade is not None else time


def _write_report(service: Any, state: dict[str, Any]) -> Any:
    facade = _facade_module()
    fn = getattr(facade, "write_report", write_report) if facade is not None else write_report
    return fn(service, state)


def _durable_signature(service: Any) -> Any:
    facade = _facade_module()
    fn = (
        getattr(facade, "durable_signature", durable_signature)
        if facade is not None
        else durable_signature
    )
    return fn(service)


def _parse_judge_stream(
    path: Path, backend: str = "agy", *, allow_readonly_tools: bool = False
) -> dict[str, Any]:
    facade = _facade_module()
    fn = (
        getattr(facade, "parse_judge_stream", parse_judge_stream)
        if facade is not None
        else parse_judge_stream
    )
    return fn(path, backend, allow_readonly_tools=allow_readonly_tools)


def _research_review_prompt(packet: dict[str, Any], *, backend: str | None = None) -> str:
    facade = _facade_module()
    fn = (
        getattr(facade, "research_review_prompt", research_review_prompt)
        if facade is not None
        else research_review_prompt
    )
    if backend is not None and fn is research_review_prompt:
        return fn(packet, backend=backend)
    return fn(packet)


def _consolidated_review_wait_ready(
    supervisor: ResearchRunnerHost, worker_wait: dict[str, Any]
) -> bool:
    """True when a parked worker is waiting solely on reviews/reports handled by D2 eval."""
    if worker_wait.get("status") != "waiting" or worker_wait.get("for_operator"):
        return False
    subjects = worker_wait.get("subjects")
    if not isinstance(subjects, dict) or not subjects:
        return False
    if not (subjects.get("reviews") or subjects.get("report_requests")):
        return False
    for kind, identifiers in subjects.items():
        if kind in {"reviews", "report_requests"} or not isinstance(identifiers, list):
            continue
        for identifier in identifiers:
            try:
                record = supervisor.service._read(kind, identifier)
            except (FileNotFoundError, ValueError):
                continue
            if record.get("status") in {"queued", "running", "waiting_deps"}:
                return False
    return True


def _consolidated_non_interrupting_wait(
    supervisor: ResearchRunnerHost, worker_wait: dict[str, Any]
) -> bool:
    """True when D2 should let the worker exit cleanly instead of SIGTERMing on wait."""
    if _consolidated_review_wait_ready(supervisor, worker_wait):
        return True
    if worker_wait.get("status") != "waiting" or worker_wait.get("for_operator"):
        return False
    subjects = worker_wait.get("subjects")
    return isinstance(subjects, dict) and bool(subjects.get("swarm_workers"))


def is_worker_checkpoint_requested(supervisor: ResearchRunnerHost) -> bool:
    if getattr(supervisor, "_finalizing", False):
        return False
    if supervisor.finalization_due():
        return True
    pending = supervisor.service.pending_director_replan()
    now = _research_time().time()
    if consolidated_eval_enabled(supervisor.service.manifest):
        # D2: Zero mid-run SIGTERM review/method handoffs while the worker is actively solving.
        worker_wait = supervisor.service.waiting_status()
        non_interrupting = _consolidated_non_interrupting_wait(supervisor, worker_wait)
        require_mid_run_method = bool(
            (supervisor.service.manifest.get("requirements") or {}).get("require_method_review")
        )
        return (
            bool(pending and pending["id"] != getattr(supervisor, "_worker_replan_at_launch", None))
            or (worker_wait.get("status") == "waiting" and not non_interrupting)
            or (
                require_mid_run_method
                and any(
                    m["status"] == "queued" and m.get("retry_after", 0) <= now
                    for m in supervisor.service._all("methods")
                )
            )
        )
    queued_reviews = [
        r
        for r in supervisor.service._all("reviews")
        if r["status"] == "queued" and not supervisor.service.review_blockers(r)
    ]
    repair_policy = supervisor.service.manifest.get("completion_policy", "repair") == "repair"
    has_non_falsify_review = any(
        r.get("disposition") != "falsified" for r in supervisor.service._all("reviews")
        if r["status"] == "queued"
    )
    # Under completion_policy="repair", allow a frontier worker that just queued an
    # ancestor falsification review to immediately commit, validate, and queue its repair
    # in the same warm prompt-cached turn instead of SIGTERMing it mid-repair.
    review_ready = bool(queued_reviews) and (not repair_policy or has_non_falsify_review)
    # A durable review request is sufficient; don't rely on the CLI ending its turn.
    return (
        bool(pending and pending["id"] != getattr(supervisor, "_worker_replan_at_launch", None))
        or review_ready
        or any(r["status"] == "queued" for r in supervisor.service._all("report_requests"))
        or (supervisor.service.waiting_status().get("status") == "waiting")
        or any(
            m["status"] == "queued" and m.get("retry_after", 0) <= now
            for m in supervisor.service._all("methods")
        )
    )


def run_pending_reviews(supervisor: ResearchRunnerHost) -> None:
    status: dict[str, Any] = supervisor.service.status()
    reviews: list[dict[str, Any]] = status["reviews"]
    requests = sorted(
        reviews,
        key=lambda r: (
            len(supervisor.service.lineage(r.get("claim", "root"))),
            r.get("created_at", 0),
            r["id"],
        ),
    )
    clock = _research_time()
    for request in requests:
        launch_deadline: float | None = getattr(supervisor, "launch_deadline", None)
        if (
            request["status"] != "queued"
            or supervisor.boundary()
            or (launch_deadline is not None and clock.time() >= launch_deadline)
        ):
            continue
        # Recheck after each ancestor verdict. A blocked repair must not spend
        # reviewer calls or interrupt the worker fixing its parent's evidence.
        if supervisor.service.review_blockers(request):
            continue
        body = supervisor.service.review_body(request)
        packet = supervisor.service.packet(body)
        for attempt in range(2):
            supervisor.state["review_launch_count"] = (
                int(supervisor.state.get("review_launch_count", 0) or 0) + 1
            )
            supervisor.save()
            directory = supervisor.directory / (
                f"judge-{request['id']}-{supervisor.state['round']}-{attempt}-"
                f"{supervisor.state['review_launch_count']}"
            )
            directory.mkdir()
            put(directory / "packet.json", packet)
            from .review_assets import packet_view

            backend = supervisor.review_backend()
            prompt = _research_review_prompt(
                packet_view(supervisor.root, packet, backend=backend), backend=backend
            )
            rc = supervisor.launch(directory, prompt, judge=True)
            current_deadline: float | None = getattr(supervisor, "launch_deadline", None)
            deadline_hit = current_deadline is not None and (
                clock.time() >= current_deadline
                or (rc == 124 and clock.time() >= current_deadline - 3.0)
            )
            if (
                supervisor.boundary()
                or deadline_hit
                or (supervisor.finalization_due() and not getattr(supervisor, "_finalizing", False))
            ):
                return
            try:
                if rc:
                    raise ValueError(f"Reviewer exited with {rc}")
                verdict = ResearchVerdict.model_validate(
                    _parse_judge_stream(
                        directory / "response.json",
                        supervisor.review_backend(),
                        allow_readonly_tools=True,
                    )
                )
                supervisor.service.record_verdict(
                    request["id"],
                    verdict.model_dump(mode="json"),
                    packet_sha256=fingerprint(packet),
                )
                supervisor.event(
                    "research_review", id=request["id"], verdict=verdict.model_dump(mode="json")
                )
                break
            except (ValueError, KeyError) as error:
                supervisor.event("review_transport_error", error=str(error))
                if attempt:
                    raise RuntimeError(
                        "Independent review failed twice; request remains queued"
                    ) from error


def run_research_loop(supervisor: ResearchRunnerHost) -> int:
    with (supervisor.directory / "supervisor.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        supervisor.recover_background_director()
        supervisor.recover_swarms()
        clear_provider_cooldown(supervisor.root)
        failures = 0
        cancelled_active = False
        supervisor.state["status"] = "running"
        supervisor.save()
        try:
            while not supervisor.boundary():
                clock = _research_time()
                try:
                    supervisor.attention_tick()
                    supervisor.process_helpers()
                    supervisor.process_swarms()
                    if supervisor.finalization_due() and not supervisor.service.campaign_closeout():
                        supervisor.finalize_report()
                        # If finalization already completed earlier and queued claim reviews
                        # still remain with usable wall time, settle them instead of idling.
                        if (
                            not consolidated_eval_enabled(supervisor.service.manifest)
                            and not supervisor.service.status()["completed"]
                            and not supervisor.boundary()
                            and float(supervisor.state["deadline"]) - clock.time() > 30.0
                            and any(
                                r["status"] == "queued"
                                and not supervisor.service.review_blockers(r)
                                for r in supervisor.service._all("reviews")
                            )
                        ):
                            prev_dl = getattr(supervisor, "launch_deadline", None)
                            prev_fin = getattr(supervisor, "_finalizing", False)
                            supervisor._finalizing = True
                            supervisor.launch_deadline = float(supervisor.state["deadline"]) - 5.0
                            try:
                                supervisor.process_reviews()
                            except (ValueError, RuntimeError) as error:
                                supervisor.event("final_claim_review_deferred", error=str(error))
                            finally:
                                supervisor.launch_deadline = prev_dl
                                supervisor._finalizing = prev_fin
                        if supervisor.service.status()["completed"] and not supervisor.boundary():
                            supervisor.stop_swarms("Study completed")
                            supervisor.stop_helpers()
                            _write_report(
                                supervisor.service, supervisor.state | {"status": "completed"}
                            )
                            supervisor.state["status"] = "completed"
                            supervisor.save()
                            return 0
                        clock.sleep(
                            min(1, max(0, float(supervisor.state["deadline"]) - clock.time()))
                        )
                        continue
                    use_consolidated = consolidated_eval_enabled(supervisor.service.manifest)
                    has_unblocked_review = (
                        False
                        if use_consolidated
                        else any(
                            r["status"] == "queued" and not supervisor.service.review_blockers(r)
                            for r in supervisor.service._all("reviews")
                        )
                    )
                    if not use_consolidated and not has_unblocked_review:
                        supervisor.process_report_requests()
                    worker_wait = supervisor.service.waiting_status()
                    if use_consolidated and _consolidated_review_wait_ready(
                        supervisor, worker_wait
                    ):
                        supervisor.service.wake_worker(
                            "Consolidated evaluator handling queued review/report"
                        )
                        worker_wait = supervisor.service.waiting_status()
                    now = clock.time()
                    if (
                        not has_unblocked_review
                        and worker_wait.get("status") == "waiting"
                        and not supervisor.service.pending_help()
                        and not supervisor.service.pending_swarm_work()
                        and not supervisor.service.campaign_closeout()
                        and now - float(supervisor.state.get("parked_housekeeping_at", 0) or 0) < 30
                    ):
                        # Quiet waits do not reread every large numerical receipt
                        # once per second. Reports and operator wake-ups remain immediate.
                        if now - float(supervisor.state.get("heartbeat_at", 0) or 0) >= 5:
                            supervisor.state.update(
                                activity="Waiting for feedback · " + worker_wait["reason"],
                                worker_wait=worker_wait,
                                heartbeat_at=now,
                            )
                            supervisor.save()
                        clock.sleep(1)
                        continue
                    supervisor.state["parked_housekeeping_at"] = now
                    if not use_consolidated or bool(
                        (supervisor.service.manifest.get("requirements") or {}).get(
                            "require_method_review"
                        )
                    ):
                        supervisor.process_methods()
                    if supervisor.finalization_due():
                        continue
                    if not use_consolidated:
                        supervisor.process_reviews()
                    snapshot: dict[str, Any] = supervisor.service.status()
                    supervisor.state.pop("last_error", None)
                    if (
                        not use_consolidated
                        and has_unblocked_review
                        and not snapshot["completed"]
                        and not supervisor.finalization_due()
                    ):
                        supervisor.process_report_requests()
                        snapshot = supervisor.service.status()
                    if snapshot["completed"]:
                        if not snapshot.get("campaign_closeout") and not snapshot.get(
                            "consolidated_approval"
                        ):
                            supervisor.finalize_report()
                        supervisor.stop_swarms("Study completed")
                        supervisor.stop_helpers()
                        supervisor.service.cancel_active()
                        cancelled_active = True
                        snapshot = supervisor.service.status()
                        # Completion is the publication barrier for the final report.
                        # Readers must not observe it alongside the preceding report.
                        _write_report(
                            supervisor.service, supervisor.state | {"status": "completed"}
                        )
                        supervisor.state["status"] = "completed"
                        if snapshot.get("campaign_closeout"):
                            supervisor.state["activity"] = (
                                "Finished · hypothesis " + str(snapshot["original_disposition"])
                            )
                        supervisor.save()
                        return 0
                    if supervisor.boundary():
                        break
                    if supervisor.finalization_due():
                        continue
                    supervisor.run_director()
                    if supervisor.service.campaign_closeout():
                        continue  # Publish completion before another worker launch.
                    if not use_consolidated and any(
                        r["status"] == "queued" for r in supervisor.service._all("report_requests")
                    ):
                        clock.sleep(
                            min(1, max(0, float(supervisor.state["deadline"]) - clock.time()))
                        )
                        continue  # Route the report without an unnecessary worker launch.
                    if supervisor.state.pop("director_wake_worker", False):
                        supervisor.state.pop("waiting_for", None)
                        supervisor.service.wake_worker("Director requested useful work")
                    from .research_continuation import steering

                    if any(not r.get("delivered_at") for r in steering(supervisor.root)):
                        supervisor.state.pop("waiting_for", None)
                        supervisor.service.wake_worker("New operator guidance")
                    worker_wait = supervisor.service.waiting_status()
                    if use_consolidated and _consolidated_review_wait_ready(
                        supervisor, worker_wait
                    ):
                        supervisor.service.wake_worker(
                            "Consolidated evaluator handling queued review/report"
                        )
                        worker_wait = supervisor.service.waiting_status()
                    if worker_wait.get("status") == "waiting":
                        supervisor.state["activity"] = (
                            "Waiting for feedback · " + worker_wait["reason"]
                        )
                        supervisor.state["worker_wait"] = worker_wait
                        supervisor.save()
                        clock.sleep(1)
                        continue
                    supervisor.state.pop("worker_wait", None)
                    waiting = supervisor.state.get("waiting_for", [])
                    experiments: list[dict[str, Any]] = snapshot["experiments"]
                    states = {j["id"]: j["status"] for j in experiments}
                    if waiting and all(states.get(j) in ["queued", "running"] for j in waiting):
                        clock.sleep(1)
                        continue
                    supervisor.state.pop("waiting_for", None)
                    if use_consolidated:
                        from .consolidated_evaluator import (
                            MAX_CONSOLIDATED_REVISION_ROUNDS,
                            ready_for_consolidated_evaluation,
                            run_consolidated_evaluation,
                        )

                        if ready_for_consolidated_evaluation(supervisor):
                            verdict = run_consolidated_evaluation(supervisor)
                            if verdict is not None and verdict.decision == "approved":
                                supervisor.stop_swarms("Study completed")
                                supervisor.stop_helpers()
                                supervisor.service.cancel_active()
                                cancelled_active = True
                                _write_report(
                                    supervisor.service, supervisor.state | {"status": "completed"}
                                )
                                supervisor.state["status"] = "completed"
                                supervisor.state["activity"] = (
                                    "Finished · hypothesis " + str(verdict.original_disposition)
                                )
                                supervisor.save()
                                return 0
                            if (
                                verdict is not None
                                and int(supervisor.state.get("consolidated_eval_rounds", 0) or 0)
                                > MAX_CONSOLIDATED_REVISION_ROUNDS
                            ):
                                supervisor.stop_swarms("Evaluation rounds exhausted")
                                supervisor.stop_helpers()
                                supervisor.service.cancel_active()
                                cancelled_active = True
                                _write_report(
                                    supervisor.service,
                                    supervisor.state | {"status": "needs_revision"},
                                )
                                supervisor.state["status"] = "needs_revision"
                                supervisor.state["activity"] = (
                                    "Finished · revision limit reached"
                                )
                                supervisor.save()
                                return 0
                    supervisor.housekeeping("journal", supervisor.maintain_journal)
                    manifest = supervisor.service.manifest
                    periodic_oversight = bool(manifest.get("periodic_oversight_enabled", False))
                    if periodic_oversight or (
                        not unhobble_core_safe_enabled(manifest)
                        and not manifest.get("director_policy", {}).get("enabled")
                    ):
                        supervisor.run_oversight()
                    supervisor.recovery_wait()
                    if supervisor.boundary():
                        break
                    before = _durable_signature(supervisor.service)
                    supervisor.state["round"] = int(supervisor.state.get("round", 0) or 0) + 1
                    supervisor.save()
                    directory = supervisor.directory / f"turn-{supervisor.state['round']:05d}"
                    directory.mkdir()
                    worker_started_at = clock.time()
                    delivered_help = set(supervisor.state.get("helper_feedback_pending") or [])
                    delivered_swarm = supervisor.state.get("swarm_feedback_pending")
                    delivered_swarm_ids = (
                        set(delivered_swarm) if isinstance(delivered_swarm, list) else None
                    )
                    rc = supervisor.launch(directory, supervisor.prompt())
                    if rc in [0, 124]:
                        supervisor.state["helper_feedback_pending"] = [
                            identifier
                            for identifier in (
                                supervisor.state.get("helper_feedback_pending") or []
                            )
                            if identifier not in delivered_help
                        ]
                        current_swarm = supervisor.state.get("swarm_feedback_pending")
                        if delivered_swarm_ids is not None and isinstance(current_swarm, list):
                            supervisor.state["swarm_feedback_pending"] = [
                                identifier
                                for identifier in current_swarm
                                if identifier not in delivered_swarm_ids
                            ]
                        elif delivered_swarm and current_swarm == delivered_swarm:
                            supervisor.state["swarm_feedback_pending"] = (
                                [] if isinstance(current_swarm, list) else False
                            )
                        delivered_cursors = (
                            getattr(supervisor, "_delivered_swarm_cursors", None) or {}
                        )
                        if delivered_cursors:
                            cursors: dict[str, Any] = supervisor.state.setdefault(
                                "swarm_board_cursor", {}
                            )
                            for sid, seq in delivered_cursors.items():
                                cursors[sid] = max(int(cursors.get(sid, 0)), int(seq))
                    supervisor.event("worker_exit_checkpoint", returncode=rc)
                    if supervisor.boundary():
                        break
                    if rc not in [0, 124]:
                        raise provider_failure(directory, rc) or ProviderFailure(returncode=rc)
                    supervisor.observe_turn(directory, before)
                    if (
                        use_consolidated
                        and rc == 0
                        and not supervisor.boundary()
                    ):
                        post_wait = supervisor.service.waiting_status()
                        if _consolidated_review_wait_ready(supervisor, post_wait):
                            supervisor.service.wake_worker(
                                "Consolidated evaluator handling queued review/report"
                            )
                        from .consolidated_evaluator import (
                            MAX_CONSOLIDATED_REVISION_ROUNDS,
                            ready_for_consolidated_evaluation,
                            run_consolidated_evaluation,
                        )

                        if ready_for_consolidated_evaluation(supervisor, worker_rc=rc):
                            verdict = run_consolidated_evaluation(supervisor)
                            if verdict is not None and verdict.decision == "approved":
                                supervisor.stop_swarms("Study completed")
                                supervisor.stop_helpers()
                                supervisor.service.cancel_active()
                                cancelled_active = True
                                _write_report(
                                    supervisor.service, supervisor.state | {"status": "completed"}
                                )
                                supervisor.state["status"] = "completed"
                                supervisor.state["activity"] = (
                                    "Finished · hypothesis " + str(verdict.original_disposition)
                                )
                                supervisor.save()
                                return 0
                            if (
                                verdict is not None
                                and int(supervisor.state.get("consolidated_eval_rounds", 0) or 0)
                                > MAX_CONSOLIDATED_REVISION_ROUNDS
                            ):
                                supervisor.stop_swarms("Evaluation rounds exhausted")
                                supervisor.stop_helpers()
                                supervisor.service.cancel_active()
                                cancelled_active = True
                                _write_report(
                                    supervisor.service,
                                    supervisor.state | {"status": "needs_revision"},
                                )
                                supervisor.state["status"] = "needs_revision"
                                supervisor.state["activity"] = (
                                    "Finished · revision limit reached"
                                )
                                supervisor.save()
                                return 0
                    after: dict[str, Any] = supervisor.service.status()
                    if unhobble_core_safe_enabled(supervisor.service.manifest):
                        supervisor.state.pop("budget_warning", None)
                    else:
                        supervisor.state["budget_warning"] = after["audit"].get("budget_warning")
                    supervisor.report()
                    wait: dict[str, Any] = supervisor.service.waiting_status()
                    after_reviews: list[dict[str, Any]] = after["reviews"]
                    after_experiments: list[dict[str, Any]] = after["experiments"]
                    if (
                        not any(r["status"] == "queued" for r in after_reviews)
                        and not supervisor.state.get("helper_feedback_pending")
                        and not supervisor.state.get("swarm_feedback_pending")
                        and wait.get("status") != "waiting"
                        and float(wait.get("woken_at", 0) or 0) < worker_started_at
                    ):
                        supervisor.state["waiting_for"] = [
                            j["id"]
                            for j in after_experiments
                            if j["status"] in ["queued", "running"]
                        ]
                        supervisor.save()
                    failures = 0
                    provider_recovered(supervisor)
                    clear_provider_cooldown(supervisor.root)
                except ProviderFailure as error:
                    if not wait_for_provider(supervisor, error):
                        supervisor.service.cancel_active()
                        cancelled_active = True
                        supervisor.report()
                        return 1
                except Exception as error:
                    failures += 1
                    supervisor.state["last_error"] = str(error)[:500]
                    supervisor.event("supervisor_error", error=str(error))
                    if failures >= 3:
                        supervisor.state["status"] = "paused_external_error"
                        supervisor.save()
                        supervisor.service.cancel_active()
                        cancelled_active = True
                        supervisor.report()
                        return 1
                    clock.sleep(min(3, max(0, float(supervisor.state["deadline"]) - clock.time())))
            final_status = supervisor.boundary()
            supervisor.state["status"] = final_status
            supervisor.save()
            status_label = str(final_status or "").replace("_", " ")
            supervisor.stop_swarms(f"Study {status_label}")
            supervisor.stop_helpers()
            if final_status in ["budget_exhausted", "cancelled"]:
                supervisor.service.cancel_active()
                cancelled_active = True
            supervisor.state.pop("waiting_for", None)
            supervisor.state["activity"] = status_label
            supervisor.report()
            return 124 if final_status == "budget_exhausted" else 0
        finally:
            from .supervisor_acp import close_supervisor_acp_transport

            close_supervisor_acp_transport(supervisor)
            attention = getattr(supervisor, "_attention", None)
            if attention is not None:
                attention.close()
            supervisor.stop_background_director()
            supervisor.stop_swarms("Research supervisor stopped")
            supervisor.stop_helpers()
            if not cancelled_active and supervisor.state.get("status") != "paused":
                with suppress(Exception):
                    supervisor.service.cancel_active()
            supervisor.save()
