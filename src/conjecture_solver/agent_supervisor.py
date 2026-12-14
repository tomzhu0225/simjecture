"""Persistent CLI campaign supervisor; model turns and handoffs are checkpoints.

Scientific decisions stay in CampaignKernel. This process owns a durable wall
clock and restarts workers; it never turns prose or process exit into support.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import time
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .provider_retry import ProviderFailure, provider_failure, provider_recovered, wait_for_provider
from .supervisor_io import (
    GROK_JUDGE_DISABLED_TOOLS,
    assign_worker,
    atomic_json,
    call_oneshot,
    check_boundary,
    inspect_campaign,
    next_assignment,
    parse_judge_stream,
)
from .supervisor_launch import launch_process
from .supervisor_prompts import build_researcher_prompt, build_worker_files
from .supervisor_reviews import (
    drain_pending_reviews,
    enqueue_turn_reviews,
    process_turn_review,
    run_judge_case,
)

__all__ = [
    "AgentSupervisor",
    "GROK_JUDGE_DISABLED_TOOLS",
    "atomic_json",
    "main",
    "next_assignment",
    "parse_judge_stream",
]


class AgentSupervisor:
    handoff_grace_seconds: float = 2.0
    launch_poll_seconds: float = 1.0
    launch_deadline: float | None = None
    record_review_identity: bool = False
    _acp_worker_transport: Any = None
    _acp_worker_key: Any = None

    def __init__(self, args: argparse.Namespace) -> None:
        self.args: argparse.Namespace = args
        if getattr(args, "handoff_grace_seconds", None) is not None:
            self.handoff_grace_seconds = float(args.handoff_grace_seconds)
        if getattr(args, "launch_poll_seconds", None) is not None:
            self.launch_poll_seconds = float(args.launch_poll_seconds)
        self.root: Path = args.campaign.resolve(strict=True)
        self.directory: Path = args.state_dir.resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path: Path = self.directory / "state.json"
        self.cancelled: bool = False
        self.workflow: str = getattr(args, "workflow", "structured")
        self.state: dict[str, Any]
        if self.path.exists():
            self.state = json.loads(self.path.read_text())
            if self.state.get("workflow", "structured") != self.workflow:
                raise ValueError("Supervisor workflow is immutable within a run")
            if self.state["campaign"] != str(self.root):
                raise ValueError("Supervisor state belongs to another campaign")
        else:
            self.state = dict(
                campaign=str(self.root),
                workflow=self.workflow,
                run_id=uuid.uuid4().hex[:12],
                started_at=time.time(),
                deadline=None
                if getattr(args, "unbounded_interactive", False)
                else time.time() + args.wall_seconds,
                round=0,
                status="running",
                assignment_id=None,
                next_test=None,
            )
            self.save()
        self.state.setdefault("run_id", uuid.uuid4().hex[:12])
        if "usage_unreported_threads" not in self.state:
            self.state["usage_legacy_unmeasured_calls"] = self.state.get(
                "usage_incomplete_turns", 0
            )
            self.state["usage_unreported_threads"] = {}
            self.state["usage_coverage_since"] = time.time()
        self.state.update(
            backend=getattr(args, "backend", "agy"), model=getattr(args, "model", "unknown")
        )

    def save(self) -> None:
        self.state["updated_at"] = time.time()
        atomic_json(self.path, self.state)

    def event(self, kind: str, **fields: Any) -> None:
        with (self.directory / "events.jsonl").open("a") as stream:
            stream.write(json.dumps(dict(time=time.time(), kind=kind, **fields)) + "\n")

    def review_backend(self) -> str:
        return getattr(self.args, "judge_backend", None) or getattr(self.args, "backend", "agy")

    def inspect(self) -> tuple[str | None, list[dict[str, Any]], dict[str, Any]]:
        return inspect_campaign(self.root)

    def call(
        self,
        tool: str | None,
        arguments: dict[str, Any] | None = None,
        *,
        flags: Sequence[str] = (),
    ) -> Any:
        return call_oneshot(self.root, self.directory, tool, arguments, flags=flags)

    def boundary(self) -> str | None:
        return check_boundary(self)

    def launch(
        self, directory: Path, prompt: str, *, judge: bool = False, director: bool = False
    ) -> int:
        return launch_process(self, directory, prompt, judge=judge, director=director)

    def assign(self, claims: list[dict[str, Any]]) -> dict[str, Any]:
        return assign_worker(self, claims)

    def worker_files(self, directory: Path, record: dict[str, Any]) -> str:
        return build_worker_files(self, directory, record)

    def researcher_prompt(self, directory: Path, spec: dict[str, Any], script: Path) -> str:
        return build_researcher_prompt(self, directory, spec, script)

    def judge_case(
        self, directory: Path, packet: Any, schema: dict[str, Any], purpose: str
    ) -> tuple[dict[str, Any], Path]:
        return run_judge_case(self, directory, packet, schema, purpose)

    def review(self, directory: Path, record: dict[str, Any]) -> None:
        process_turn_review(self, directory, record)

    def enqueue_reviews(self, research: Path, record: dict[str, Any]) -> None:
        enqueue_turn_reviews(self, research, record)

    def pending_reviews(self) -> None:
        drain_pending_reviews(self)

    def run(self) -> int:
        lock_directory = self.root / "operator_input"
        lock_directory.mkdir(exist_ok=True)
        lock = (lock_directory / "agent_supervisor.lock").open("a")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        failures = 0
        try:
            self.state["status"] = "running"
            self.save()
            while not self.boundary():
                try:
                    if self.workflow == "frontier":
                        self.pending_reviews()
                        if self.boundary():
                            break
                    gate, claims, snapshot = self.inspect()
                    if gate is None:
                        result = self.call(
                            "finalize_campaign",
                            dict(
                                operation_id="persistent-finalize",
                                final_answer=(
                                    "Campaign completed with accepted evidence. "
                                    "See the claim ledger and evidence contracts for "
                                    "full results and scope."
                                ),
                            ),
                        )
                        self.state["status"] = "completed"
                        self.event("scientific_completion", report=result)
                        self.save()
                        return 0
                    # Let detached jobs finish before launching a new worker/judge.
                    if self.workflow == "structured" and any(
                        j["status"] in {"queued", "running", "starting", "cancelling"}
                        for j in snapshot.get("jobs", [])
                    ):
                        time.sleep(min(1.0, max(0.0, float(self.launch_poll_seconds))))
                        continue
                    self.state["round"] = int(self.state.get("round", 0) or 0) + 1
                    self.save()
                    record = self.assign(claims)
                    directory = self.directory / f"turn-{self.state['round']:05d}"
                    directory.mkdir()
                    research = (
                        directory if self.workflow == "structured" else self.directory / "research"
                    )
                    research.mkdir(exist_ok=True)
                    prompt = self.worker_files(research, record)
                    rc = self.launch(directory, prompt)
                    response_path = directory / "response.json"
                    if rc == 0 and response_path.exists():
                        try:
                            response = json.loads(response_path.read_text())
                            if response.get("status") not in {None, "SUCCESS"} or response.get(
                                "is_error", False
                            ):
                                rc = 1
                        except json.JSONDecodeError:
                            # A truncated/empty timeout is a resumable checkpoint.
                            pass
                    self.event("worker_exit_checkpoint", returncode=rc)
                    if self.workflow == "frontier":
                        self.enqueue_reviews(research, record)
                        if not self.boundary():
                            self.pending_reviews()
                    elif not self.boundary():
                        try:
                            self.review(research, record)
                        except ProviderFailure:
                            raise
                        except Exception as error:
                            self.state["next_test"] = f"Review rejected; resolve: {error}"
                            self.event("review_rejected", error=str(error))
                    # Exit 0 and handoffs never imply campaign completion.
                    if rc not in {0, 124}:
                        raise provider_failure(directory, rc) or ProviderFailure(returncode=rc)
                    failures = 0
                    provider_recovered(self)
                except ProviderFailure as error:
                    if not wait_for_provider(self, error):
                        return 1
                except Exception as error:
                    failures += 1
                    self.event("supervisor_error", error=str(error))
                    self.state["last_error"] = str(error)
                    self.save()
                    if failures >= 3:
                        self.state["status"] = "paused_external_error"
                        self.save()
                        return 1
                    deadline = self.state.get("deadline")
                    sleep_seconds = (
                        5.0
                        if deadline is None
                        else min(5.0, max(0.0, float(deadline) - time.time()))
                    )
                    time.sleep(sleep_seconds)
            self.state["status"] = self.boundary()
            # No new detached computations may survive a host budget/cancel boundary.
            if self.state["status"] in {"cancelled", "budget_exhausted"}:
                try:
                    from .campaign_kernel import CampaignKernel

                    kernel = CampaignKernel.open_existing(root=self.root)
                    cleanup = kernel.cancel_active_jobs()
                    self.state["cancellation"] = cleanup
                    self.event("cancellation", **cleanup)
                except Exception as error:
                    self.state["cancellation"] = {"verified": False, "error": str(error)}
                    self.event("cancellation_error", error=str(error))
            self.save()
            return 124 if self.state["status"] == "budget_exhausted" else 0
        finally:
            lock.close()


def main(argv: list[str] | None = None) -> int:
    from .study import main as study_main

    return study_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
