"""Core ``MVPRunMonitor`` incremental snapshot projection."""

from __future__ import annotations

import math
import os
import stat
from datetime import datetime
from pathlib import Path
from typing import Any

from ..mvp_agent import MVPLoopStage, MVPLoopState, MVPResearchRole
from ..mvp_control import (
    ControlCommand,
    RunClock,
    elapsed_from_clock,
    format_token_counts,
    read_clock,
    read_control,
    read_pause_state,
)
from ..path_safety import resolve_contained_file
from .actions import _action_from_assistant, _iteration_of, action_details, humanize_action
from .formatting import phase_label
from .ingest import (
    accumulate_usage,
    build_execution_summary,
    ingest_dsh_activity,
    ingest_transcript,
)
from .io import (
    _as_float,
    _as_int,
    _existing_path,
    _latest_mtime,
    _parse_datetime,
    contained_path,
    directory_bytes,
    load_json_object,
)
from .models import (
    _EXECUTION_ACTION_NAMES,
    _MAX_PROJECTED_EXECUTIONS,
    DEFAULT_RECENT_EVENT_LIMIT,
    OPERATOR_INPUT_DIR,
    ArtifactPaths,
    ClaimSummary,
    ComputeExecutionSummary,
    CurrentAction,
    HeartbeatObservation,
    ModelTokenUsage,
    MVPRunSnapshot,
    RunIdentity,
    RunPhase,
    TerminalReportSummary,
    TokenUsageSummary,
    TranscriptCursor,
    _canonical_claim_id,
    _TranscriptState,
    _UsageState,
    utc_now,
)

_CLOCK_UNSET: Any = object()


class MVPRunMonitor:
    """Incrementally project a run directory into an operator-facing snapshot."""

    def __init__(self, run_directory: str | Path) -> None:
        self.root = Path(run_directory).expanduser().resolve()
        self._cursor = TranscriptCursor()
        self._dsh_cursor = TranscriptCursor()
        self._state = _TranscriptState()
        self._dsh_usage = _UsageState()
        self._dsh_model: str | None = None
        self._dsh_active_jobs: dict[str, dict[str, Any]] = {}
        self._sidecar_cache: dict[
            str, tuple[tuple[int, int, int, int], dict[str, Any] | None]
        ] = {}

    def snapshot(self, *, now: datetime | None = None) -> MVPRunSnapshot:
        if (self.root / "research.json").is_file():
            from ..study_status import minimal_snapshot

            return minimal_snapshot(self.root)
        observed_at = now or utc_now()
        warnings: list[str] = []
        if not self.root.exists():
            raise FileNotFoundError(f"run directory does not exist: {self.root}")
        if not self.root.is_dir():
            raise NotADirectoryError(f"run path is not a directory: {self.root}")
        warnings.extend(self._ingest_transcript(observed_at=observed_at))
        warnings.extend(self._ingest_dsh_activity())
        manifest = self._read_sidecar("mvp_manifest.json")
        report = self._read_sidecar("mvp_report.json")
        ledger = self._read_sidecar("hypothesis_ledger.json")
        loop_payload = self._read_sidecar("loop_state.json")
        launch = self._read_sidecar(f"{OPERATOR_INPUT_DIR}/launch.json")
        dsh_state = self._read_sidecar(f"{OPERATOR_INPUT_DIR}/dsh_state.json")
        if (self.root / "mvp_manifest.json").exists() and manifest is None:
            warnings.append("mvp_manifest.json exists but could not be parsed")
        if (self.root / "mvp_report.json").exists() and report is None:
            warnings.append("mvp_report.json exists but could not be parsed")
        if (self.root / "hypothesis_ledger.json").exists() and ledger is None:
            warnings.append("hypothesis_ledger.json exists but could not be parsed")
        identity = self._identity(manifest, report, ledger, launch)
        clock = read_clock(self.root)
        phase = self._phase(report, dsh_state=dsh_state, clock=clock)
        current = None
        if report is None:
            current = self._current_action() or self._current_dsh_job(loop_payload)
        claims = self._claims(ledger, report, current)
        model_iterations = len(self._state.assistant) or self._dsh_usage.usage_turns
        loop_state = self._loop_state(
            loop_payload,
            phase=phase,
            claims=claims,
            current=current,
            iterations=model_iterations,
            observed_at=observed_at,
        )
        heartbeat = self._heartbeat(observed_at)
        terminal = self._terminal_report(report)
        configured = _as_float(identity.config.get("max_wall_seconds"))
        elapsed, elapsed_is_estimate = self._elapsed(
            report=report,
            configured=configured,
            heartbeat=heartbeat,
            observed_at=observed_at,
            clock=clock,
        )
        workspace_size = (
            heartbeat.workspace_bytes
            if heartbeat is not None and heartbeat.workspace_bytes is not None
            else directory_bytes(self.root / "workspace")
        )
        open_ids = tuple(claim.id for claim in claims if claim.status == "open")
        closed_ids = tuple(claim.id for claim in claims if claim.status != "open")
        if terminal is not None:
            if terminal.open_claim_ids:
                open_ids = terminal.open_claim_ids
            if terminal.closed_claim_ids:
                closed_ids = terminal.closed_claim_ids
        warnings.extend(self._state.parse_warnings[-8:])
        control = read_control(self.root)
        pending = control.command.value if control.command is not ControlCommand.NONE else None
        snapshot = MVPRunSnapshot(
            phase=phase,
            phase_label=phase_label(phase),
            identity=identity,
            configured_wall_seconds=configured,
            elapsed_wall_seconds=elapsed,
            elapsed_is_estimate=elapsed_is_estimate,
            iterations=model_iterations,
            action_counts=dict(self._state.action_counts),
            claims=claims,
            open_claim_ids=open_ids,
            closed_claim_ids=closed_ids,
            current_action=current,
            loop_state=loop_state,
            latest_heartbeat=heartbeat,
            recent_events=tuple(self._state.events[-DEFAULT_RECENT_EVENT_LIMIT:]),
            execution_total=sum(
                self._state.action_counts.get(name, 0) for name in _EXECUTION_ACTION_NAMES
            ),
            executions=self._executions(current=current, heartbeat=heartbeat),
            report=terminal,
            artifacts=self._artifact_paths(),
            workspace_bytes=workspace_size,
            last_model=self._state.last_model or self._dsh_model,
            last_capability=self._state.last_capability,
            token_usage=self._token_usage(),
            pending_control=pending,
            warnings=tuple(dict.fromkeys(warnings)),
            transcript_cursor=self._cursor,
        )
        if (self.root / "study-launch.json").exists():
            from ..study_status import native_snapshot_overlay

            return native_snapshot_overlay(self.root, snapshot)
        return snapshot

    @staticmethod
    def _loop_state(
        payload: dict[str, Any] | None,
        *,
        phase: RunPhase,
        claims: tuple[ClaimSummary, ...],
        current: CurrentAction | None,
        iterations: int,
        observed_at: datetime,
    ) -> MVPLoopState:
        cycle = 1 + sum(claim.relation == "repairs" for claim in claims)
        active_claim_id = (
            _canonical_claim_id(current.active_claim_id) if current is not None else None
        )
        if phase in {
            RunPhase.COMPLETED,
            RunPhase.CANCELLED,
            RunPhase.PROVIDER_FAILED,
            RunPhase.BUDGET_EXHAUSTED,
        }:
            completed = phase is RunPhase.COMPLETED
            if active_claim_id is None:
                open_scientific = [
                    claim
                    for claim in claims
                    if claim.kind == "scientific" and claim.status == "open"
                ]
                if open_scientific:
                    active_claim_id = _canonical_claim_id(open_scientific[-1].id)
            return MVPLoopState(
                stage=(MVPLoopStage.COMPLETE if completed else MVPLoopStage.STOPPED),
                role=MVPResearchRole.JUDGE,
                cycle=cycle,
                active_claim_id=active_claim_id,
                status="completed" if completed else "stopped",
                iteration=iterations,
                detail=(
                    "Campaign completed."
                    if completed
                    else f"Campaign stopped: {phase.value.replace('_', ' ')}."
                ),
                updated_at=observed_at,
            )
        if payload is not None:
            try:
                return MVPLoopState.model_validate(payload)
            except ValueError:
                pass
        if current is not None and current.action_name == "request_adjudication":
            return MVPLoopState(
                stage=MVPLoopStage.ADJUDICATION,
                role=MVPResearchRole.JUDGE,
                cycle=cycle,
                active_claim_id=active_claim_id,
                iteration=iterations,
                detail="Independent judge is reviewing the evidence package.",
                updated_at=observed_at,
            )
        if active_claim_id is not None:
            active = next((claim for claim in claims if claim.id == active_claim_id), None)
            if active is not None and active.kind == "instrument":
                return MVPLoopState(
                    stage=MVPLoopStage.COMMISSIONING,
                    role=MVPResearchRole.FALSIFIER,
                    cycle=cycle,
                    active_claim_id=active_claim_id,
                    iteration=iterations,
                    detail="Commissioning the experimental pipeline.",
                    updated_at=observed_at,
                )
        repair_parents = {claim.parent_id for claim in claims if claim.relation == "repairs"}
        falsified_frontier = [
            claim
            for claim in claims
            if claim.kind == "scientific"
            and claim.status == "falsified"
            and claim.id not in repair_parents
        ]
        if falsified_frontier:
            target = falsified_frontier[-1]
            return MVPLoopState(
                stage=MVPLoopStage.REPAIR,
                role=MVPResearchRole.REPAIR_SCIENTIST,
                cycle=cycle,
                active_claim_id=_canonical_claim_id(target.id),
                iteration=iterations,
                detail="Forming a minimal claim that accommodates the counterexample.",
                updated_at=observed_at,
            )
        open_scientific = [
            claim for claim in claims if claim.kind == "scientific" and claim.status == "open"
        ]
        if open_scientific:
            target = open_scientific[-1]
            return MVPLoopState(
                stage=MVPLoopStage.FALSIFICATION,
                role=MVPResearchRole.FALSIFIER,
                cycle=cycle,
                active_claim_id=_canonical_claim_id(target.id),
                iteration=iterations,
                detail="Searching for a counterexample.",
                updated_at=observed_at,
            )
        return MVPLoopState(
            stage=MVPLoopStage.FALSIFICATION,
            role=MVPResearchRole.FALSIFIER,
            cycle=cycle,
            active_claim_id=active_claim_id or "claim_root",
            iteration=iterations,
            detail="Searching for a counterexample.",
            updated_at=observed_at,
        )

    def _ingest_transcript(self, *, observed_at: datetime) -> list[str]:
        self._cursor, warnings = ingest_transcript(
            self.root, self._cursor, self._state, observed_at=observed_at
        )
        return warnings

    def _ingest_dsh_activity(self) -> list[str]:
        self._dsh_cursor, self._dsh_model, warnings = ingest_dsh_activity(
            self.root,
            self._dsh_cursor,
            self._dsh_usage,
            self._dsh_model,
            self._dsh_active_jobs,
        )
        return warnings

    def _read_sidecar(self, relative: str) -> dict[str, Any] | None:
        try:
            path = resolve_contained_file(self.root, relative)
        except (FileNotFoundError, ValueError, OSError):
            self._sidecar_cache.pop(relative, None)
            return None
        try:
            info = os.lstat(path)
        except OSError:
            self._sidecar_cache.pop(relative, None)
            return None
        if not stat.S_ISREG(info.st_mode):
            self._sidecar_cache.pop(relative, None)
            return None
        cache_key = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
        cached = self._sidecar_cache.get(relative)
        if cached is not None and cached[0] == cache_key:
            return cached[1]
        payload = load_json_object(path, root=self.root)
        self._sidecar_cache[relative] = (cache_key, payload)
        return payload

    def _identity(
        self,
        manifest: dict[str, Any] | None,
        report: dict[str, Any] | None,
        ledger: dict[str, Any] | None,
        launch: dict[str, Any] | None,
    ) -> RunIdentity:
        hypothesis = None
        instruction = None
        config: dict[str, Any] = {}
        schema_version = None
        skill_hashes: dict[str, str] = {}
        capability_hashes: dict[str, str] = {}
        campaign_id = None
        if launch and isinstance(launch.get("campaign_id"), str):
            campaign_id = launch["campaign_id"]
        if campaign_id is None:
            campaign_id = self.root.name
        source = manifest or {}
        if source:
            if isinstance(source.get("hypothesis"), str):
                hypothesis = source["hypothesis"]
            if source.get("campaign_instruction") is None or isinstance(
                source.get("campaign_instruction"), str
            ):
                instruction = source.get("campaign_instruction")
            if isinstance(source.get("schema_version"), str):
                schema_version = source["schema_version"]
            if isinstance(source.get("config"), dict):
                config = source["config"]
            if isinstance(source.get("skill_hashes"), dict):
                skill_hashes = {
                    str(key): str(value) for key, value in source["skill_hashes"].items()
                }
            if isinstance(source.get("capability_hashes"), dict):
                capability_hashes = {
                    str(key): str(value) for key, value in source["capability_hashes"].items()
                }
        if report:
            if hypothesis is None and isinstance(report.get("hypothesis"), str):
                hypothesis = report["hypothesis"]
            if instruction is None and (
                report.get("campaign_instruction") is None
                or isinstance(report.get("campaign_instruction"), str)
            ):
                instruction = report.get("campaign_instruction")
        if ledger and hypothesis is None and isinstance(ledger.get("root_hypothesis"), str):
            hypothesis = ledger["root_hypothesis"]
        if hypothesis is None:
            hypothesis = self._read_operator_hypothesis()
        return RunIdentity(
            run_directory=str(self.root),
            campaign_id=campaign_id,
            hypothesis=hypothesis,
            campaign_instruction=instruction,
            manifest_schema_version=schema_version,
            config=config,
            skill_hashes=skill_hashes,
            capability_hashes=capability_hashes,
        )

    def _read_operator_hypothesis(self) -> str | None:
        try:
            operator_hypothesis = resolve_contained_file(
                self.root,
                Path(OPERATOR_INPUT_DIR) / "hypothesis.txt",
                max_bytes=1024 * 1024,
            )
        except (FileNotFoundError, ValueError, OSError):
            return None
        try:
            flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(operator_hypothesis, flags)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if stat.S_ISREG(info.st_mode):
                    text = stream.read(1024 * 1024).decode("utf-8", errors="replace").strip()
                    return text or None
        except OSError:
            return None
        return None

    def _phase(
        self,
        report: dict[str, Any] | None,
        *,
        dsh_state: dict[str, Any] | None = None,
        clock: RunClock | None | Any = _CLOCK_UNSET,
    ) -> RunPhase:
        if report is not None:
            status = report.get("status")
            if status == "completed":
                return RunPhase.COMPLETED
            if status == "cancelled":
                return RunPhase.CANCELLED
            if status == "provider_failed":
                return RunPhase.PROVIDER_FAILED
            if status == "budget_exhausted":
                return RunPhase.BUDGET_EXHAUSTED
            return RunPhase.INCOMPLETE
        dsh_status = dsh_state.get("status") if dsh_state is not None else None
        if dsh_status == "cancelled":
            return RunPhase.CANCELLED
        if dsh_status == "budget_exhausted":
            return RunPhase.BUDGET_EXHAUSTED
        if dsh_status == "failed":
            return RunPhase.PROVIDER_FAILED
        if dsh_status == "paused":
            return RunPhase.PAUSED
        if dsh_status in {"starting", "running"}:
            return RunPhase.INCOMPLETE
        pause = read_pause_state(self.root)
        resolved_clock: RunClock | None = (
            read_clock(self.root) if clock is _CLOCK_UNSET else clock
        )
        if pause is not None or (resolved_clock is not None and resolved_clock.state == "paused"):
            return RunPhase.PAUSED
        if self._state.assistant or self._state.tools or self._state.events:
            return RunPhase.INCOMPLETE
        transcript = self.root / "transcript.jsonl"
        if transcript.is_file():
            try:
                if transcript.stat().st_size > 0:
                    return RunPhase.INCOMPLETE
            except OSError:
                return RunPhase.INCOMPLETE
        if (self.root / "mvp_manifest.json").is_file():
            return RunPhase.INITIALIZED
        return RunPhase.INCOMPLETE

    def _current_action(self) -> CurrentAction | None:
        pending_iterations = [
            iteration for iteration in self._state.assistant if iteration not in self._state.tools
        ]
        if not pending_iterations:
            return None
        iteration = max(pending_iterations)
        record = self._state.assistant[iteration]
        action = self._state.parsed_actions.get(iteration)
        if action is None and iteration not in self._state.parsed_actions:
            action = _action_from_assistant(record)
            self._state.parsed_actions[iteration] = action
        details = action_details(action) if action is not None else {}
        description = (
            humanize_action(action) if action is not None else "Waiting for tool result"
        )
        argv = details.get("argv") or ()
        return CurrentAction(
            iteration=iteration,
            action_name=details.get("action_name") if action is not None else None,
            description=description,
            pending=True,
            capability=details.get("capability"),
            stage=details.get("stage"),
            active_claim_id=details.get("active_claim_id"),
            path=details.get("path"),
            model=record.get("model") if isinstance(record.get("model"), str) else None,
            route=record.get("route") if isinstance(record.get("route"), str) else None,
            research_note=action.research_note if action is not None else None,
            argv=tuple(str(item) for item in argv),
        )

    def _current_dsh_job(self, loop_payload: dict[str, Any] | None) -> CurrentAction | None:
        if not self._dsh_active_jobs:
            return None
        record = next(reversed(self._dsh_active_jobs.values()))
        job_id = str(record["job_id"])
        request = self._dsh_job_request(job_id)
        metadata = request.get("metadata") if request is not None else None
        details: dict[str, Any] = metadata if isinstance(metadata, dict) else {}
        requested_action = details.get("action")
        if isinstance(requested_action, dict):
            details = {**details, **requested_action}
        tool = str(record.get("tool") or "")
        if tool.endswith("run_evidence_capability"):
            action_name = "run_capability"
            stage: str | None = "evidence"
            description = "Running evidence simulation"
        elif tool.endswith("run_workbench_capability"):
            action_name = "run_capability"
            stage = "workbench"
            description = "Running workbench job"
        elif tool.endswith("run_python"):
            action_name = "run_python"
            stage = None
            description = "Running Python calculation"
        else:
            action_name = tool.rsplit("__", 1)[-1] or None
            stage = None
            description = "Waiting for job"
        active_claim_id = None
        if isinstance(loop_payload, dict):
            active_claim_id = _canonical_claim_id(loop_payload.get("active_claim_id"))
        detail_claim_id = _canonical_claim_id(details.get("active_claim_id"))
        if detail_claim_id is not None:
            active_claim_id = detail_claim_id
        requested_stage = details.get("stage")
        if isinstance(requested_stage, str):
            stage = requested_stage
        requested_argv = details.get("argv")
        argv = (
            tuple(requested_argv)
            if isinstance(requested_argv, list)
            and all(isinstance(item, str) for item in requested_argv)
            else ()
        )
        wait_elapsed = record.get("wait_elapsed_seconds")
        return CurrentAction(
            iteration=max(1, self._dsh_usage.usage_turns),
            action_name=action_name,
            description=description,
            pending=True,
            capability=(
                details["capability"] if isinstance(details.get("capability"), str) else None
            ),
            stage=stage,
            active_claim_id=active_claim_id,
            model=self._dsh_model,
            research_note=(
                details["research_note"] if isinstance(details.get("research_note"), str) else None
            ),
            argv=argv,
            durable_job_id=job_id,
            wait_elapsed_seconds=(
                float(wait_elapsed)
                if isinstance(wait_elapsed, (int, float))
                and not isinstance(wait_elapsed, bool)
                and math.isfinite(float(wait_elapsed))
                else None
            ),
        )

    def _dsh_job_request(self, job_id: str) -> dict[str, Any] | None:
        """Read immutable public job metadata without following paths outside the run."""

        if (
            not isinstance(job_id, str)
            or not job_id
            or "\x00" in job_id
            or Path(job_id).name != job_id
            or job_id in {".", ".."}
        ):
            return None
        request_path = contained_path(
            self.root,
            Path("jobs") / "jobs" / job_id / "request.json",
        )
        if request_path is None:
            return None
        return load_json_object(request_path, root=self.root)

    def _executions(
        self,
        *,
        current: CurrentAction | None,
        heartbeat: HeartbeatObservation | None,
    ) -> tuple[ComputeExecutionSummary, ...]:
        rows: list[ComputeExecutionSummary] = []
        for iteration in sorted(self._state.assistant, reverse=True):
            is_running = current is not None and current.iteration == iteration
            if not is_running:
                cached = self._state.finalized_executions.get(iteration)
                if cached is not None:
                    rows.append(cached)
                    if len(rows) >= _MAX_PROJECTED_EXECUTIONS:
                        break
                    continue
            record = self._state.assistant[iteration]
            if iteration in self._state.parsed_actions:
                action = self._state.parsed_actions[iteration]
            else:
                action = _action_from_assistant(record)
                self._state.parsed_actions[iteration] = action
            if action is None or action.action.value not in _EXECUTION_ACTION_NAMES:
                continue
            tool = (
                self._state.parsed_tools.get(iteration)
                if iteration in self._state.tools
                else None
            )
            summary = build_execution_summary(
                iteration,
                record,
                action,
                tool=tool,
                status_override="running" if is_running else None,
                heartbeat=heartbeat if is_running else None,
            )
            if not is_running and iteration in self._state.tools:
                self._state.finalized_executions[iteration] = summary
            rows.append(summary)
            if len(rows) >= _MAX_PROJECTED_EXECUTIONS:
                break
        return tuple(rows)

    def _claims(
        self,
        ledger: dict[str, Any] | None,
        report: dict[str, Any] | None,
        current: CurrentAction | None,
    ) -> tuple[ClaimSummary, ...]:
        payload = None
        if ledger and isinstance(ledger.get("claims"), list):
            payload = ledger["claims"]
        elif report and isinstance(report.get("claim_ledger"), dict):
            claims = report["claim_ledger"].get("claims")
            if isinstance(claims, list):
                payload = claims
        if not payload:
            return ()
        active_id = current.active_claim_id if current is not None else None
        summaries: list[ClaimSummary] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            claim_id = item.get("id")
            if not isinstance(claim_id, str) or not claim_id:
                continue
            evidence = item.get("evidence") or []
            contracts = item.get("evidence_contracts") or []
            sufficient_evidence_count = (
                sum(
                    isinstance(link, dict) and link.get("observation_sufficient") is True
                    for link in evidence
                )
                if isinstance(evidence, list)
                else 0
            )
            summaries.append(
                ClaimSummary(
                    id=claim_id,
                    status=str(item.get("status") or "open"),
                    kind=str(item["kind"]) if isinstance(item.get("kind"), str) else None,
                    relation=(
                        str(item["relation"]) if isinstance(item.get("relation"), str) else None
                    ),
                    parent_id=(
                        str(item["parent_id"]) if isinstance(item.get("parent_id"), str) else None
                    ),
                    statement=str(item.get("statement") or ""),
                    evidence_count=len(evidence) if isinstance(evidence, list) else 0,
                    sufficient_evidence_count=sufficient_evidence_count,
                    contract_count=len(contracts) if isinstance(contracts, list) else 0,
                    closed_reason=(
                        str(item["closed_reason"])
                        if isinstance(item.get("closed_reason"), str)
                        else None
                    ),
                    active=claim_id == active_id,
                )
            )
        return tuple(summaries)

    def _heartbeat(self, observed_at: datetime) -> HeartbeatObservation | None:
        record = self._state.last_heartbeat
        if not record:
            return None
        iteration = _iteration_of(record)
        if iteration is None:
            return None
        seen_at = self._state.last_heartbeat_observed_at
        age = max(0.0, (observed_at - seen_at).total_seconds()) if seen_at is not None else None
        return HeartbeatObservation(
            iteration=iteration,
            elapsed_wall_seconds=_as_float(record.get("elapsed_wall_seconds")),
            stdout_bytes=_as_int(record.get("stdout_bytes")),
            stderr_bytes=_as_int(record.get("stderr_bytes")),
            workspace_bytes=_as_int(record.get("workspace_bytes")),
            observed_at=seen_at,
            age_seconds=age,
        )

    def _terminal_report(self, report: dict[str, Any] | None) -> TerminalReportSummary | None:
        if not report:
            return None
        status = report.get("status")
        if not isinstance(status, str):
            return None
        artifacts = report.get("workspace_artifacts")
        artifact_count = len(artifacts) if isinstance(artifacts, dict) else 0
        raw_open = report.get("open_claim_ids")
        raw_closed = report.get("closed_claim_ids")
        raw_notes = report.get("finish_claim_notes")
        open_ids = (
            tuple(str(item) for item in raw_open if item) if isinstance(raw_open, list) else ()
        )
        closed_ids = (
            tuple(str(item) for item in raw_closed if item) if isinstance(raw_closed, list) else ()
        )
        notes = (
            tuple(str(item) for item in raw_notes if item) if isinstance(raw_notes, list) else ()
        )
        return TerminalReportSummary(
            status=status,
            final_answer=str(report.get("final_answer") or ""),
            iterations=max(0, _as_int(report.get("iterations")) or 0),
            elapsed_wall_seconds=max(0.0, _as_float(report.get("elapsed_wall_seconds")) or 0.0),
            started_at=_parse_datetime(report.get("started_at")),
            finished_at=_parse_datetime(report.get("finished_at")),
            open_claim_ids=open_ids,
            closed_claim_ids=closed_ids,
            finish_claim_notes=notes,
            workspace_artifact_count=artifact_count,
        )

    def _elapsed(
        self,
        *,
        report: dict[str, Any] | None,
        configured: float | None,
        heartbeat: HeartbeatObservation | None,
        observed_at: datetime,
        clock: RunClock | None | Any = _CLOCK_UNSET,
    ) -> tuple[float | None, bool]:
        resolved_clock: RunClock | None = (
            read_clock(self.root) if clock is _CLOCK_UNSET else clock
        )
        if resolved_clock is not None:
            return elapsed_from_clock(resolved_clock, now=observed_at), False
        if report is not None:
            value = _as_float(report.get("elapsed_wall_seconds"))
            if value is not None:
                return max(0.0, value), False
        started = _parse_datetime(report.get("started_at")) if report is not None else None
        if started is None:
            started = _latest_mtime(self.root)
            if started is None:
                return None, False
            return max(0.0, (observed_at - started).total_seconds()), True
        elapsed = max(0.0, (observed_at - started).total_seconds())
        if configured is not None:
            elapsed = min(elapsed, configured)
        if heartbeat is not None and heartbeat.elapsed_wall_seconds is not None:
            return elapsed, True
        return elapsed, True

    def _accumulate_usage(
        self,
        record: dict[str, Any],
        *,
        target: _UsageState | None = None,
        fallback_model: str | None = None,
        count_turn: bool = True,
    ) -> None:
        accumulate_usage(
            target or self._state.usage,
            record,
            fallback_model=fallback_model,
            count_turn=count_turn,
        )

    def _token_usage(self) -> TokenUsageSummary:
        sources = (self._state.usage, self._dsh_usage)
        model_totals: dict[str, dict[str, int]] = {}
        for source in sources:
            for name, values in source.model_usage.items():
                bucket = model_totals.setdefault(
                    name,
                    {
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "total_tokens": 0,
                        "turns": 0,
                    },
                )
                for key in bucket:
                    bucket[key] += values[key]
        by_model = tuple(
            ModelTokenUsage(
                model=name,
                prompt_tokens=values["prompt_tokens"],
                completion_tokens=values["completion_tokens"],
                total_tokens=values["total_tokens"],
                turns=values["turns"],
            )
            for name, values in sorted(model_totals.items())
        )
        prompt_tokens = sum(source.prompt_tokens for source in sources)
        completion_tokens = sum(source.completion_tokens for source in sources)
        total_tokens = sum(source.total_tokens for source in sources)
        cached_tokens = sum(source.cached_tokens for source in sources)
        reasoning_tokens = sum(source.reasoning_tokens for source in sources)
        turns = sum(source.usage_turns for source in sources)
        missing_turns = sum(source.missing_usage_turns for source in sources)
        return TokenUsageSummary(
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            cached_tokens=cached_tokens,
            reasoning_tokens=reasoning_tokens,
            turns=turns,
            turns_missing_usage=missing_turns,
            by_model=by_model,
            label=format_token_counts(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=total_tokens,
                turns=turns,
                missing_turns=missing_turns,
                cached_tokens=cached_tokens,
            ),
        )

    def _artifact_paths(self) -> ArtifactPaths:
        return ArtifactPaths(
            run_directory=str(self.root),
            manifest=_existing_path(self.root / "mvp_manifest.json"),
            transcript=_existing_path(self.root / "transcript.jsonl"),
            report=_existing_path(self.root / "mvp_report.json"),
            claim_ledger=_existing_path(self.root / "hypothesis_ledger.json"),
            claim_summary=_existing_path(self.root / "claim_summary.md"),
            loop_state=_existing_path(self.root / "loop_state.json"),
            adjudications=_existing_path(self.root / "adjudications.json"),
            artifact_provenance=_existing_path(self.root / "artifact_provenance.json"),
            workspace=_existing_path(self.root / "workspace"),
            controller_log=_existing_path(self.root / "controller.log"),
            operator_input=_existing_path(self.root / OPERATOR_INPUT_DIR),
        )


def load_run_snapshot(
    run_directory: str | Path,
    *,
    now: datetime | None = None,
) -> MVPRunSnapshot:
    return MVPRunMonitor(run_directory).snapshot(now=now)
