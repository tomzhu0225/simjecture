"""Agent-owned research with a small, independently reviewed evidence service."""

from __future__ import annotations

import argparse
import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from .agent_supervisor import AgentSupervisor, parse_judge_stream
from .research_audit import write_report
from .research_director import ResearchDirector
from .research_finalization import ResearchFinalization
from .research_helper_supervisor import HelperSupervision, SwarmSupervision
from .research_journal import AutomaticJournal, sync_journal
from .research_oversight import ResearchOversight, durable_signature
from .research_prompts import (
    build_full_research_prompt,
    build_turn_prompt,
    generate_lab_client_source,
    research_review_prompt,
)
from .research_review_runner import (
    is_worker_checkpoint_requested,
    run_pending_reviews,
    run_research_loop,
)
from .research_service import ResearchService, put

__all__ = [
    "ResearchSupervisor",
    "durable_signature",
    "main",
    "parse_judge_stream",
    "research_review_prompt",
    "time",
    "write_report",
]

_T = TypeVar("_T")


class ResearchSupervisor(
    SwarmSupervision,
    HelperSupervision,
    ResearchFinalization,
    AutomaticJournal,
    ResearchOversight,
    ResearchDirector,
    AgentSupervisor,
):
    args: argparse.Namespace
    root: Path
    directory: Path
    state: dict[str, Any]
    _supervisor_boot_id: str
    _attention: Any
    _delivered_swarm_cursors: dict[str, int]

    def save(self) -> None:
        AgentSupervisor.save(self)

    def event(self, kind: str, **fields: Any) -> None:
        AgentSupervisor.event(self, kind, **fields)

    def review_backend(self) -> str:
        return AgentSupervisor.review_backend(self)

    def boundary(self) -> str | None:
        if hasattr(self, "service"):
            manifest = self.service.manifest
            revision = len(manifest.get("budget_extensions", []))
            if revision != self.state.get("budget_revision", 0):
                self.state.update(
                    deadline=manifest["deadline"], budget_revision=revision, last_director_at=0
                )
                for name in ("director_next_check_at", "director_next_review_at", "waiting_for"):
                    self.state.pop(name, None)
                self.service.wake_worker("Operator extended the campaign budget; refresh the plan")
                self.event("budget_updated", revision=revision, deadline=manifest["deadline"])
                self.save()
        return AgentSupervisor.boundary(self)

    def __init__(self, args: argparse.Namespace) -> None:
        args.workflow = "frontier"  # Reuse native session resumption and inactivity watchdog.
        super().__init__(args)
        service = ResearchService(self.root)
        self.service = service
        service.freeze_protocol(args.instructions_file.read_text())
        if getattr(args, "director_registration_tuning", None) is not None:
            service.configure_registration_policy(
                director_can_tune=args.director_registration_tuning,
                reason="Operator selected director registration tuning at campaign launch.",
            )
        if getattr(args, "director_storage_increases", None) is not None:
            service.configure_resource_policy(
                director_can_increase=args.director_storage_increases,
                reason="Operator enabled director storage increases at campaign launch.",
            )
        self.state["deadline"] = service.manifest["deadline"]
        policy = {
            "enabled": bool(getattr(args, "director_enabled", False)),
            "interval_seconds": 300,
            "review_seconds": None,
            "unchanged_review_seconds": 900,
        }
        with self.service.lock():
            manifest = json.loads((self.root / "research.json").read_text())
            manifest_changed = False
            if "director_policy" not in manifest:
                manifest["director_policy"] = policy
                manifest_changed = True
            elif manifest["director_policy"]["enabled"] != policy["enabled"]:
                raise ValueError("Research director policy is immutable on resume")
            for opt_key in ("periodic_oversight_enabled", "journal_synthesis_enabled"):
                opt_val = getattr(args, opt_key, None)
                if opt_val is not None and opt_key not in manifest:
                    manifest[opt_key] = bool(opt_val)
                    manifest_changed = True
            profile = getattr(args, "profile", None)
            if profile in {"frontier", "legacy"} and "harness_profile" not in manifest:
                manifest["harness_profile"] = profile
                manifest_changed = True
            if manifest_changed:
                put(self.root / "research.json", manifest)
            self.service.manifest = manifest
        # A scheduling interval is not permission to interrupt a model request.
        # Director reviews run concurrently; an explicit operator timeout remains available.
        from .research_limits import operating_limits

        self.worker_slice_seconds = operating_limits(self.root)["worker_checkpoint_seconds"]
        self.state["mode"] = "minimal"  # workflow=frontier selects native transport reuse.
        reviewer_effort = getattr(args, "judge_reasoning_effort", None) or getattr(
            args, "reasoning_effort", None
        )
        self.state["reviewer_route"] = {
            "backend": self.review_backend(),
            "model": args.judge_model,
            "reasoning_effort": reviewer_effort,
        }
        self.state["director_route"] = {
            "backend": self.review_backend(),
            "model": getattr(args, "director_model", None) or args.judge_model,
            "reasoning_effort": getattr(args, "director_reasoning_effort", None)
            or reviewer_effort,
        }
        self.save()
        directory = self.directory / "research"
        if not directory.exists():
            directory.symlink_to(self.service.work, target_is_directory=True)
        self.service.work.joinpath("lab.py").write_text(generate_lab_client_source(self.root))
        self._full_prompt()  # Durable instructions also exist when resuming older sessions.
        self.housekeeping("journal", lambda: sync_journal(self.service))
        self.housekeeping("brief", self.service.write_brief)
        from .research_attention import configure as configure_attention

        self._attention = configure_attention(self)
        self._delivered_swarm_cursors = {}

    def attention_tick(self, directory: Path | None = None) -> None:
        observer = getattr(self, "_attention", None)
        if observer is not None:
            self.housekeeping("attention", lambda: observer.tick(directory))

    def diagnostic_error(self, component: str, error: Any) -> None:
        errors: dict[str, Any] = self.state.setdefault("diagnostic_errors", {})
        previous = errors.get(component, {})
        message = str(error)[:500]
        errors[component] = dict(
            error=message, observed_at=time.time(), count=previous.get("count", 0) + 1
        )
        if previous.get("error") != message:
            self.event("research_diagnostic_error", component=component, error=message)
        self.save()

    def clear_diagnostic(self, component: str) -> None:
        errors: dict[str, Any] = self.state.get("diagnostic_errors") or {}
        if errors.pop(component, None) is not None:
            self.event("research_diagnostic_recovered", component=component)
            self.save()

    def housekeeping(self, component: str, operation: Callable[[], _T]) -> _T | None:
        try:
            result = operation()
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.diagnostic_error(component, error)
            return None
        self.clear_diagnostic(component)
        return result

    def context_brief(self, *, max_bytes: int = 16000) -> dict[str, Any]:
        body: dict[str, Any] = self.service.recovery_brief(max_bytes=max_bytes)
        warning = body.get("context_warning")
        if warning:
            self.diagnostic_error("brief", warning["error"])
        else:
            self.clear_diagnostic("brief")
        return body

    def report(self) -> dict[str, Any] | None:
        report = self.housekeeping("report", lambda: write_report(self.service, self.state))
        warnings = (report or {}).get("diagnostic_errors", [])
        for warning in warnings:
            self.diagnostic_error(warning["component"], warning["error"])
        if report is not None:
            for component in {"journal", "brief", "navigation"} - {
                w["component"] for w in warnings
            }:
                self.clear_diagnostic(component)
        return report

    def prompt(self) -> str:
        return build_turn_prompt(self)

    def _full_prompt(self) -> str:
        return build_full_research_prompt(self)

    def worker_checkpoint_requested(self) -> bool:
        return is_worker_checkpoint_requested(self)

    def process_reviews(self) -> None:
        run_pending_reviews(self)

    def run(self) -> int:
        return run_research_loop(self)


def main(argv: list[str] | None = None) -> int:
    from .study import main as study_main

    return study_main(argv)


if __name__ == "__main__":
    raise SystemExit(main())
