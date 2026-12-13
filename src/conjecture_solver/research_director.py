"""Bounded research strategy decisions with host-executed experiment stops."""

from __future__ import annotations

import copy
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, cast

from .agent_supervisor import AgentSupervisor, parse_judge_stream
from .research_director_actions import (
    apply_director_verdict,
    collect_director_usage_state,
    post_director_swarm_notice,
    recover_background_director_run,
)
from .research_director_models import DirectorVerdict, TimeRequest
from .research_director_packet import (
    build_director_packet,
    build_director_prompt,
    compute_director_strategy_signature,
    compute_review_allowance,
    director_swarm_snapshot,
    should_defer_unchanged_director,
)
from .research_storage import dispatch_put as put
from .research_storage import fingerprint

__all__ = [
    "AgentSupervisor",
    "DirectorVerdict",
    "ResearchDirector",
    "TimeRequest",
    "fingerprint",
    "parse_judge_stream",
    "put",
]

if TYPE_CHECKING:
    from .research_director_models import DirectorBaseHost

    class _DirectorRunner(Protocol):
        state: dict[str, Any]
        cancelled: bool
        record_review_identity: bool
        launch_deadline: float | None

        def launch(
            self,
            directory: Path,
            prompt: str,
            *,
            judge: bool = False,
            director: bool = False,
        ) -> Any: ...

    _DirectorBase = DirectorBaseHost
else:
    _DirectorBase = object


class ResearchDirector(_DirectorBase):
    def _director_swarm_snapshot(self) -> dict[str, Any]:
        return director_swarm_snapshot(self.root, self.service)

    def director_packet(self) -> dict[str, Any]:
        return build_director_packet(self)

    def director_prompt(self, packet: dict[str, Any]) -> str:
        return build_director_prompt(self.root, packet)

    def director_strategy_signature(self, packet: dict[str, Any]) -> str:
        return compute_director_strategy_signature(packet)

    def defer_unchanged_director(
        self, packet: dict[str, Any], signature: str, now: float, last: float
    ) -> bool:
        return should_defer_unchanged_director(self, packet, signature, now, last)

    def review_allowance(self) -> float | int:
        return compute_review_allowance(self)

    def supervise_worker(self, directory: Path) -> None:
        # Only the main supervisor thread applies decisions and writes its state.
        # The background transport has its own state, process identity and log files.
        from .research_oversight import trace_summary

        if getattr(self, "_finalizing", False):
            return
        getattr(self, "attention_tick", lambda directory: None)(directory)
        getattr(self, "process_helpers", lambda: None)()
        getattr(self, "process_swarms", lambda: None)()

        if time.time() >= getattr(self, "_next_live_director_check", 0):
            self._next_live_director_check = time.time() + 10
            pending = getattr(self, "_director_pending", None)
            if pending is None:
                policy = self.service.manifest.get("director_policy", {})
                now = time.time()
                last = self.state.get("last_director_at", self.state.get("started_at", 0))
                base_interval = float(policy.get("interval_seconds", 300))
                unchanged_cap = float(policy.get("unchanged_review_seconds", base_interval))
                trace = trace_summary(directory / "response.json")
                has_failures = any(
                    r.get("status") == "failed" for r in self.service._all("experiments")
                )
                healthy_active = (
                    not self.service.pending_help()
                    and not self.service.pending_director_replan()
                    and not self.state.get("attention_notice")
                    and int(self.state.get("no_progress_streak", 0) or 0) == 0
                    and not has_failures
                    and bool(trace.get("actions"))
                )
                if healthy_active:
                    if not self.state.get("last_director_at"):
                        effective_interval = min(unchanged_cap, max(base_interval, 600.0))
                    elif (
                        self.state.get("director_feedback", {}).get("decision") == "continue"
                        and self.state.get("director_feedback", {}).get("budget_feasibility")
                        == "feasible"
                    ):
                        effective_interval = max(base_interval, unchanged_cap)
                    else:
                        effective_interval = base_interval
                else:
                    effective_interval = base_interval
                if not policy.get("enabled") or (
                    now - last < effective_interval and not self.service.pending_help()
                ):
                    return
                self.state["last_turn_trace"] = trace
            self.run_director(background=True)

    def stop_background_director(self) -> None:
        pending = getattr(self, "_director_pending", None)
        if pending:
            pending["runner"].cancelled = True
        executor = getattr(self, "_director_executor", None)
        if executor:
            executor.shutdown(wait=True, cancel_futures=True)
        self._director_executor = None
        if pending:
            self.collect_director_usage(pending)
        self._director_pending = None
        self.state.pop("background_review", None)

    def recover_background_director(self) -> None:
        """Called only after acquiring the campaign lock; never signal an unverified PID."""
        recover_background_director_run(self)

    def collect_director_usage(self, pending: dict[str, Any]) -> None:
        collect_director_usage_state(self, pending)

    def run_director(self, *, force: bool = False, background: bool = False) -> bool:
        pending = getattr(self, "_director_pending", None)
        if pending:
            if not pending["future"].done():
                return False
            self._director_pending = None
            self.state.pop("background_review", None)
            try:
                try:
                    rc = pending["future"].result()
                except (OSError, ValueError, RuntimeError) as error:
                    self.collect_director_usage(pending)
                    return self.director_error(error)
                self.collect_director_usage(pending)
                return self.finish_director(
                    pending["directory"], pending["packet"], pending["signature"], rc
                )
            finally:
                # The request belonged to this single attempt, including failures.
                # Do not remove an independently created, newer attention notice.
                notice = pending["packet"].get("attention_request")
                if notice is not None and self.state.get("attention_notice") == notice:
                    self.state.pop("attention_notice", None)
                    self.save()
        policy = self.service.manifest.get("director_policy", {})
        if not policy.get("enabled") or self.boundary():
            return False
        now = time.time()
        force = force or bool(self.service.pending_help())
        last = self.state.get("last_director_at", self.state.get("started_at", now))
        if not force and now - last < policy.get("interval_seconds", 300):
            return False
        if (
            not background
            and not force
            and not self.service._all("experiments")
            and not self.service._all("swarm_workers")
            and self.state.get("round", 0) < 2
            and not self.service._all("registration_attempts")
            and not (self.service.work / "RESULTS.md").is_file()
        ):
            return False
        if now < self.state.get("director_retry_after", 0) or self.state["deadline"] - now < 60:
            return False
        if not force and now < self.state.get("director_next_check_at", 0):
            return False
        packet = self.director_packet()
        signature = self.director_strategy_signature(packet)
        if not force and self.defer_unchanged_director(packet, signature, now, last):
            self.state["director_deferred_count"] = self.state.get("director_deferred_count", 0) + 1
            self.state["director_next_review_at"] = last + policy["unchanged_review_seconds"]
            self.state["director_next_check_at"] = min(
                now + 60, self.state["director_next_review_at"]
            )
            self.save()
            return False
        self.state.pop("director_next_review_at", None)
        self.state.pop("director_next_check_at", None)
        self.state["director_count"] = self.state.get("director_count", 0) + 1
        d = self.directory / f"director-{self.state['director_count']:05d}"
        d.mkdir(exist_ok=True)
        put(d / "packet.json", packet)
        self.save()
        if background:
            args = copy.copy(self.args)
            args.state_dir = d
            args.turn_seconds = self.review_allowance()
            runner = cast("_DirectorRunner", AgentSupervisor(args))
            runner.record_review_identity = True
            runner.state["deadline"] = min(
                self.state["deadline"],
                time.time() + args.turn_seconds,
                getattr(self, "launch_deadline", None) or self.state["deadline"],
            )
            runner.launch_deadline = runner.state["deadline"]
            executor = getattr(self, "_director_executor", None)
            if executor is None:
                executor = self._director_executor = ThreadPoolExecutor(max_workers=1)
            future = executor.submit(
                runner.launch, d, self.director_prompt(packet), judge=True, director=True
            )
            self._director_pending = dict(
                future=future, runner=runner, directory=d, packet=packet, signature=signature
            )
            self.state["background_review"] = dict(
                role="director", started_at=time.time(), directory=str(d), status="running"
            )
            self.event("director_started", directory=str(d), concurrent_with_worker=True)
            self.save()
            return False
        try:
            original_allowance = getattr(self.args, "turn_seconds", None)
            self.args.turn_seconds = self.review_allowance()
            try:
                rc = self.launch(d, self.director_prompt(packet), judge=True, director=True)
            finally:
                if original_allowance is None:
                    delattr(self.args, "turn_seconds")
                else:
                    self.args.turn_seconds = original_allowance
        except (OSError, ValueError, RuntimeError) as error:
            return self.director_error(error)
        return self.finish_director(d, packet, signature, rc)

    def finish_director(
        self, d: Path, packet: dict[str, Any], signature: str, rc: int
    ) -> bool:
        return apply_director_verdict(self, d, packet, signature, rc)

    def _post_director_swarm_notice(
        self,
        packet: dict[str, Any],
        message: str,
        *,
        worker_ids: list[str] | None = None,
    ) -> None:
        post_director_swarm_notice(self.service, packet, message, worker_ids=worker_ids)

    def director_error(self, error: Exception) -> bool:
        self.state.update(
            last_director_error=str(error)[:500], director_retry_after=time.time() + 120
        )
        self.event("director_invalid", error=str(error))
        self.save()
        return False
