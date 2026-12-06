"""MVP agent loop orchestrator delegating to focused domain submodules."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from . import (
    mvp_actions,
    mvp_adjudication,
    mvp_preflight,
    mvp_prompting,
    mvp_prompts,
    mvp_provenance,
    mvp_reporting,
)
from .fs_atomic import atomic_write_json
from .literature import LiteratureSearchClient, LiteratureSearchRecord
from .llm import CompletionResult, ModelRoute
from .models import utc_now
from .mvp_claims import (
    ClaimDisposition,
    ClaimEvidenceProvenance,
    ClaimInputArtifactProvenance,
    MVPClaimLedgerStore,
)
from .mvp_control import CampaignPaused, begin_or_resume_clock, tick_clock
from .mvp_guidance import MVPGuidedCommissioningPackage
from .mvp_launch import MVPOutputLock
from .mvp_sandbox import BubblewrapSandbox
from .mvp_schemas import (
    ModelCompletionRetriesExhausted,
    MVPAdjudicationRecord,
    MVPAgentAction,
    MVPAgentReport,
    MVPCapabilityExecutionStage,
    MVPFinishAction,
    MVPJudgeVerdict,
    MVPLoopStage,
    MVPLoopState,
    MVPRequestAdjudicationAction,
    MVPResearchRole,
    MVPRunPythonAction,
    _MVPAgentConfigBase,
    parse_mvp_action,
)
from .mvp_skills import MVPCapabilityRegistry, MVPSkillCatalog


class MVPAgentRunner:
    """A small coding-agent loop with no domain-specific scientific workflow."""

    SYSTEM_PROMPT: str = mvp_prompts.SYSTEM_PROMPT
    _CAPABILITY_GUIDANCE_START = mvp_prompts._CAPABILITY_GUIDANCE_START
    _CAPABILITY_GUIDANCE_END = mvp_prompts._CAPABILITY_GUIDANCE_END
    _NO_CAPABILITY_GUIDANCE = mvp_prompts._NO_CAPABILITY_GUIDANCE

    _kernel_operation_id: str | None
    _external_prompt_owner: bool

    def __init__(
        self,
        *,
        hypothesis: str,
        campaign_instruction: str | None = None,
        output_directory: str | Path,
        completion_client: Any,
        sandbox: BubblewrapSandbox,
        config: _MVPAgentConfigBase,
        skills: MVPSkillCatalog | None = None,
        capabilities: MVPCapabilityRegistry | None = None,
        guided_commissioning: MVPGuidedCommissioningPackage | None = None,
        literature_search: LiteratureSearchClient | None = None,
        route: ModelRoute = ModelRoute.DEFAULT,
        escalation_reason: str | None = None,
    ) -> None:
        if not hypothesis.strip():
            raise ValueError("MVP hypothesis cannot be empty")
        self.hypothesis = hypothesis.strip()
        if campaign_instruction is not None and not campaign_instruction.strip():
            raise ValueError("MVP campaign instruction cannot be empty")
        self.campaign_instruction = (
            campaign_instruction.strip() if campaign_instruction is not None else None
        )
        self.output = Path(output_directory).resolve()
        self.output.mkdir(parents=True, exist_ok=True)
        self.completion_client = completion_client
        self.sandbox = sandbox
        self.config = config
        self.skills = skills or MVPSkillCatalog()
        self.capabilities = capabilities or sandbox.capabilities
        self.guided_commissioning = guided_commissioning
        self.guided_commissioning_descriptor = (
            guided_commissioning.descriptor() if guided_commissioning is not None else {}
        )
        self.literature_search = literature_search
        if self.capabilities.hashes != sandbox.capabilities.hashes:
            raise ValueError("runner and sandbox capability registries disagree")
        for descriptor in self.capabilities.descriptors():
            if descriptor["skill"] not in self.skills:
                raise ValueError(
                    f"capability {descriptor['name']!r} references an unavailable skill"
                )
        if (
            guided_commissioning is not None
            and guided_commissioning.spec.capability not in self.capabilities
        ):
            raise ValueError(
                "guided commissioning references an unavailable capability: "
                f"{guided_commissioning.spec.capability!r}"
            )
        self.route = route
        self.escalation_reason = escalation_reason
        self.transcript = self.output / "transcript.jsonl"
        self.report_path = self.output / "mvp_report.json"
        self.manifest_path = self.output / "mvp_manifest.json"
        self.artifact_provenance_path = self.output / "artifact_provenance.json"
        self.claim_ledger_path = self.output / "hypothesis_ledger.json"
        self.adjudications_path = self.output / "adjudications.json"
        self.loop_state_path = self.output / "loop_state.json"
        self.capability_preflights_path = self.output / "capability_preflights.json"
        self.literature_searches_path = self.output / "literature_searches.json"
        self.guided_commissioning_path = self.output / "guided_commissioning.json"
        self.guided_commissioning_snapshot = self.output / "guided_commissioning_input"
        self.capability_preflight_cache = Path(
            os.environ.get(
                "ACS_CAPABILITY_PREFLIGHT_CACHE",
                str(self.output.parent / ".capability_preflights"),
            )
        ).resolve()
        self.claim_store = MVPClaimLedgerStore(
            self.claim_ledger_path,
            root_hypothesis=self.hypothesis,
        )
        self._artifact_provenance = self._load_artifact_provenance()
        self._capability_preflights = self._load_capability_preflights()
        self._literature_searches = self._load_literature_searches()
        self._adjudications = self._load_adjudications()
        self._literature_startup_grandfathered = False
        self._compacted_message_cache: dict[tuple[int, int, str, str], dict[str, str]] = {}
        self._pinned_skill_cache: dict[str, Any] = {}
        from .campaign_kernel import CampaignKernel

        self.kernel = CampaignKernel(self)

    def _load_adjudications(self) -> list[MVPAdjudicationRecord]:
        return mvp_adjudication.load_adjudications(self.adjudications_path)

    def _persist_adjudications(self) -> None:
        mvp_adjudication.persist_adjudications(self.adjudications_path, self._adjudications)

    def _repair_cycle(self) -> int:
        return mvp_adjudication.repair_cycle(self)

    def _read_loop_state(self) -> MVPLoopState | None:
        return mvp_adjudication.read_loop_state(self.loop_state_path)

    def _set_loop_state(
        self,
        *,
        stage: MVPLoopStage,
        role: MVPResearchRole,
        active_claim_id: str | None,
        detail: str,
        iteration: int,
        status: Literal["active", "completed", "stopped"] = "active",
    ) -> MVPLoopState:
        return mvp_adjudication.set_loop_state(
            self,
            stage=stage,
            role=role,
            active_claim_id=active_claim_id,
            detail=detail,
            iteration=iteration,
            status=status,
        )

    def _restore_loop_state(self, state: MVPLoopState | None) -> None:
        mvp_adjudication.restore_loop_state(self.loop_state_path, state)

    @staticmethod
    def _parse_judge_verdict(content: str) -> MVPJudgeVerdict:
        return mvp_adjudication.parse_judge_verdict(content)

    def _adjudication_packet(
        self,
        *,
        claim_id: str,
        contract_version: int,
        case_for_sufficiency: str,
    ) -> dict[str, Any]:
        return mvp_adjudication.adjudication_packet(
            self,
            claim_id=claim_id,
            contract_version=contract_version,
            case_for_sufficiency=case_for_sufficiency,
        )

    def _request_adjudication(
        self,
        action: MVPRequestAdjudicationAction,
        *,
        iteration: int,
    ) -> dict[str, Any]:
        return mvp_adjudication.request_adjudication(self, action, iteration=iteration)

    def _prepare_adjudication_request(
        self,
        *,
        claim_id: str,
        contract_version: int | None,
        case_for_sufficiency: str,
    ) -> tuple[str, int, dict[str, Any]]:
        return mvp_adjudication.prepare_adjudication_request(
            self,
            claim_id=claim_id,
            contract_version=contract_version,
            case_for_sufficiency=case_for_sufficiency,
        )

    def _record_adjudication_verdict(
        self,
        *,
        claim_id: str,
        contract_version: int,
        case_for_sufficiency: str,
        verdict: MVPJudgeVerdict,
        iteration: int,
        model: str,
        route: str,
        request_id: str | None,
        usage: dict[str, Any] | None = None,
        content: str | None = None,
        operation_id: str | None = None,
        case_sha256: str | None = None,
    ) -> dict[str, Any]:
        return mvp_adjudication.record_adjudication_verdict(
            self,
            claim_id=claim_id,
            contract_version=contract_version,
            case_for_sufficiency=case_for_sufficiency,
            verdict=verdict,
            iteration=iteration,
            model=model,
            route=route,
            request_id=request_id,
            usage=usage,
            content=content,
            operation_id=operation_id,
            case_sha256=case_sha256,
        )

    def _start_loop_for_action(self, action: MVPAgentAction, *, iteration: int) -> None:
        mvp_adjudication.start_loop_for_action(self, action, iteration=iteration)

    def _finish_loop_for_action(
        self, action: MVPAgentAction, result: dict[str, Any], *, iteration: int
    ) -> None:
        mvp_adjudication.finish_loop_for_action(self, action, result, iteration=iteration)

    def _adjudication_disposition(self, record: MVPAdjudicationRecord) -> ClaimDisposition | None:
        return mvp_adjudication.adjudication_disposition(self, record)

    def _accepted_adjudications(self) -> set[tuple[str, int, ClaimDisposition]]:
        return mvp_adjudication.accepted_adjudications(self)

    def _adjudication_continues(self, claim_id: str, disposition: Any) -> bool:
        return mvp_adjudication.adjudication_continues(self, claim_id, disposition)

    def _finish_gate_error(self) -> str | None:
        return mvp_adjudication.finish_gate_error(self)

    def _effective_system_prompt(self) -> str:
        return mvp_prompts.effective_system_prompt(
            self.SYSTEM_PROMPT,
            has_capabilities_or_guided=bool(
                self.capabilities.descriptors() or self.guided_commissioning is not None
            ),
            start_marker=self._CAPABILITY_GUIDANCE_START,
            end_marker=self._CAPABILITY_GUIDANCE_END,
            no_capability_guidance=self._NO_CAPABILITY_GUIDANCE,
        )

    def _initial_messages(self) -> list[dict[str, str]]:
        return mvp_prompts.build_initial_messages(self)

    def _manifest(self) -> dict[str, Any]:
        return mvp_prompts.build_manifest(self)

    def _initialize(self) -> None:
        _ = self.claim_store.ledger
        manifest = self._manifest()
        if self.manifest_path.exists():
            existing = json.loads(self.manifest_path.read_text())
            existing.get("config", {}).setdefault("require_independent_contract_review", False)
            if existing == manifest:
                self._install_or_verify_guided_commissioning()
                return
            from .mvp_launch import load_launch_request

            launch = load_launch_request(self.output)
            if (launch is not None and launch.engine == "dsh") or getattr(
                self, "_external_prompt_owner", False
            ):
                comparable_existing = dict(existing)
                comparable_manifest = dict(manifest)
                comparable_existing.pop("system_prompt_sha256", None)
                comparable_manifest.pop("system_prompt_sha256", None)
                if comparable_existing == comparable_manifest:
                    self._install_or_verify_guided_commissioning()
                    return
            if (
                existing.get("schema_version") in {"0.17.0", "0.18.0"}
                and self.guided_commissioning is None
            ):
                compatible = (
                    existing.get("hypothesis") == manifest["hypothesis"]
                    and existing.get("campaign_instruction") == manifest["campaign_instruction"]
                    and existing.get("config") == manifest["config"]
                    and existing.get("skill_hashes") == manifest["skill_hashes"]
                    and existing.get("capability_hashes") == manifest["capability_hashes"]
                    and existing.get("claim_ledger_schema_version")
                    == manifest["claim_ledger_schema_version"]
                )
                if existing.get("schema_version") == "0.18.0":
                    compatible = (
                        compatible
                        and existing.get("literature_search") == manifest["literature_search"]
                    )
                if compatible:
                    if existing.get("schema_version") == "0.17.0":
                        self._literature_startup_grandfathered = True
                    return
            raise ValueError("MVP output directory belongs to a different run contract")
        atomic_write_json(self.manifest_path, manifest, fsync=False)
        self._install_or_verify_guided_commissioning()

    def _install_or_verify_guided_commissioning(self) -> None:
        mvp_provenance.install_or_verify_guided_commissioning(self)

    def _load_artifact_provenance(self) -> dict[str, Any]:
        return mvp_provenance.load_artifact_provenance(self.artifact_provenance_path)

    def _persist_artifact_provenance(self) -> None:
        mvp_provenance.persist_artifact_provenance(
            self.artifact_provenance_path, self._artifact_provenance
        )

    def _finalize_operation_provenance(
        self, operation_id: str, status: str, *, job_id: str | None = None
    ) -> None:
        mvp_provenance.finalize_operation_provenance(self, operation_id, status, job_id=job_id)

    def _load_capability_preflights(self) -> dict[str, dict[str, Any]]:
        return mvp_preflight.load_capability_preflights(self.capability_preflights_path)

    def _persist_capability_preflights(self) -> None:
        mvp_preflight.persist_capability_preflights(
            self.capability_preflights_path, self._capability_preflights
        )

    def _load_literature_searches(self) -> list[LiteratureSearchRecord]:
        return mvp_provenance.load_literature_searches(
            self.literature_searches_path, self.hypothesis
        )

    def _persist_literature_searches(self) -> None:
        mvp_provenance.persist_literature_searches(
            self.literature_searches_path, self._literature_searches
        )

    def _literature_attempt_required(self) -> bool:
        return mvp_provenance.literature_attempt_required(self)

    def _enforce_literature_startup(self, action: MVPAgentAction) -> None:
        mvp_provenance.enforce_literature_startup(self, action)

    @staticmethod
    def _action_sha256(action: MVPAgentAction) -> str:
        return mvp_provenance.action_sha256(action)

    def _program_metadata(self, relative: str | None) -> tuple[str | None, str | None]:
        return mvp_provenance.program_metadata(self, relative)

    def _resolve_input_artifacts(
        self, action: MVPAgentAction
    ) -> tuple[tuple[ClaimInputArtifactProvenance, ...], bool, tuple[str, ...]]:
        return mvp_provenance.resolve_input_artifacts(self, action)

    def _argv_input_coverage(
        self,
        *,
        command_argv: tuple[str, ...],
        artifact_path: str,
        input_artifacts_declared: bool,
        input_artifacts: tuple[ClaimInputArtifactProvenance, ...] | list[dict[str, Any]],
    ) -> tuple[bool, tuple[str, ...]]:
        return mvp_provenance.argv_input_coverage(
            self,
            command_argv=command_argv,
            artifact_path=artifact_path,
            input_artifacts_declared=input_artifacts_declared,
            input_artifacts=input_artifacts,
        )

    def _record_artifact_changes(
        self,
        *,
        action: MVPAgentAction,
        iteration: int,
        before: dict[str, tuple[int, int]],
        active_claim_id: str | None = None,
        preserved_program: str | None = None,
        execution_result: dict[str, Any] | None = None,
        skill_resource: dict[str, str] | None = None,
        execution_stage: MVPCapabilityExecutionStage | None = None,
        input_artifacts: tuple[ClaimInputArtifactProvenance, ...] = (),
        input_lineage_eligible: bool = True,
        input_lineage_issues: tuple[str, ...] = (),
        authored_paths: frozenset[str] = frozenset(),
    ) -> dict[str, Any]:
        return mvp_provenance.record_artifact_changes(
            self,
            action=action,
            iteration=iteration,
            before=before,
            active_claim_id=active_claim_id,
            preserved_program=preserved_program,
            execution_result=execution_result,
            skill_resource=skill_resource,
            execution_stage=execution_stage,
            input_artifacts=input_artifacts,
            input_lineage_eligible=input_lineage_eligible,
            input_lineage_issues=input_lineage_issues,
            authored_paths=authored_paths,
        )

    def _evidence_provenance(self, metadata: dict[str, Any]) -> ClaimEvidenceProvenance:
        return mvp_provenance.evidence_provenance(self, metadata)

    def _with_claim_ledger(self, result: dict[str, Any]) -> dict[str, Any]:
        return mvp_actions.with_claim_ledger(self, result)

    @staticmethod
    def _exact_skill_reuse_hint(result: dict[str, Any]) -> dict[str, Any] | None:
        return mvp_prompts.exact_skill_reuse_hint(result)

    def _unevidenced_open_claim_ids(self) -> list[str]:
        return mvp_actions.unevidenced_open_claim_ids(self)

    def _attach_evidence_gap_reminder(self, result: dict[str, Any]) -> dict[str, Any]:
        return mvp_actions.attach_evidence_gap_reminder(self, result)

    def _validate_active_claim(self, active_claim_id: str | None) -> str | None:
        return mvp_actions.validate_active_claim(self, active_claim_id)

    def _validate_capability_claim(
        self,
        *,
        active_claim_id: str,
        capability: str,
        argv: tuple[str, ...],
        program_sha256: str | None,
        iteration: int,
    ) -> tuple[str, str | None]:
        return mvp_actions.validate_capability_claim(
            self,
            active_claim_id=active_claim_id,
            capability=capability,
            argv=argv,
            program_sha256=program_sha256,
            iteration=iteration,
        )

    def _ensure_capability_preflight(
        self,
        capability: str,
        *,
        timeout_seconds: float,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        return mvp_preflight.ensure_capability_preflight(
            self,
            capability,
            timeout_seconds=timeout_seconds,
            progress_callback=progress_callback,
        )

    def _preserve_inline_python(
        self, action: MVPRunPythonAction, *, iteration: int
    ) -> str | None:
        return mvp_actions.preserve_inline_python(self, action, iteration=iteration)

    def _bind_active_claim(
        self, result: dict[str, Any], *, active_claim_id: str | None
    ) -> dict[str, Any]:
        return mvp_actions.bind_active_claim(self, result, active_claim_id=active_claim_id)

    def _append(self, record: dict[str, Any]) -> None:
        durable = dict(record)
        durable.setdefault("recorded_at", utc_now().isoformat())
        with self.transcript.open("a") as stream:
            stream.write(json.dumps(durable, sort_keys=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

    def _record_tool_progress(self, iteration: int, progress: dict[str, Any]) -> None:
        tick_clock(self.output)
        self._append({"kind": "tool_heartbeat", "iteration": iteration, **progress})

    @staticmethod
    def _compact_tool_payload(content: str) -> str:
        return mvp_prompting.compact_tool_payload(content)

    @staticmethod
    def _compact_assistant_payload(content: str) -> str:
        return mvp_prompting.compact_assistant_payload(content)

    def _messages_for_model(self, messages: list[dict[str, str]]) -> list[dict[str, str]]:
        return mvp_prompting.messages_for_model(self, messages)

    @classmethod
    def _pinned_skill_resources(cls, messages: list[dict[str, str]]) -> list[dict[str, Any]]:
        return mvp_prompting.pinned_skill_resources(messages, parse_action=cls._parse_action)

    def _resume_messages(self) -> tuple[list[dict[str, str]], int]:
        return mvp_prompting.resume_messages(self)

    def _recover_interrupted_action(self) -> None:
        mvp_prompting.recover_interrupted_action(self)

    @staticmethod
    def _retryable_model_error(error: Exception) -> bool:
        return mvp_prompting.retryable_model_error(error)

    def _complete_with_retry(
        self,
        messages: list[dict[str, str]],
        *,
        iterations: int,
        elapsed_seconds: Callable[[], float],
    ) -> CompletionResult | None:
        return mvp_prompting.complete_with_retry(
            self, messages, iterations=iterations, elapsed_seconds=elapsed_seconds
        )

    @staticmethod
    def _parse_action(content: str) -> MVPAgentAction:
        return parse_mvp_action(content)

    def _perform(
        self,
        action: MVPAgentAction,
        *,
        iteration: int,
        timeout_seconds: float,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        return self.kernel.perform(
            action,
            iteration=iteration,
            timeout_seconds=timeout_seconds,
            progress_callback=progress_callback,
        )

    def _perform_compat(
        self,
        action: MVPAgentAction,
        *,
        iteration: int,
        timeout_seconds: float,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        return mvp_actions.perform_compat(
            self,
            action,
            iteration=iteration,
            timeout_seconds=timeout_seconds,
            progress_callback=progress_callback,
        )

    def _finish_claim_notes(
        self,
        *,
        snapshot: dict[str, Any],
        open_ids: tuple[str, ...],
        closed_ids: tuple[str, ...],
        status: Literal["completed", "budget_exhausted", "provider_failed", "cancelled"],
    ) -> tuple[str, ...]:
        return mvp_reporting.finish_claim_notes(
            snapshot=snapshot, open_ids=open_ids, closed_ids=closed_ids, status=status
        )

    def _write_report(
        self,
        *,
        status: Literal["completed", "budget_exhausted", "provider_failed", "cancelled"],
        final_answer: str,
        iterations: int,
        started_at: datetime,
        elapsed: float,
    ) -> MVPAgentReport:
        return mvp_reporting.write_report(
            self,
            status=status,
            final_answer=final_answer,
            iterations=iterations,
            started_at=started_at,
            elapsed=elapsed,
        )

    def _write_claim_summary(self, report: MVPAgentReport) -> None:
        mvp_reporting.write_claim_summary(self, report)

    def _honor_boundary_control(self, *, iterations: int) -> None:
        mvp_reporting.honor_boundary_control(self, iterations=iterations)

    def run(self) -> MVPAgentReport:
        with MVPOutputLock(self.output):
            return self._run_locked()

    def _execute_turn(
        self,
        *,
        result: CompletionResult,
        iterations: int,
        started_at: datetime,
        elapsed_seconds: Callable[[], float],
        prior_loop_state: MVPLoopState | None,
    ) -> tuple[MVPAgentReport | None, dict[str, Any]]:
        loop_transition_started = False
        loop_transition_completed = False
        try:
            if result.finish_reason != "stop":
                raise ValueError(f"model completion ended with {result.finish_reason!r}")
            action = self._parse_action(result.content)
            self._enforce_literature_startup(action)
            self._start_loop_for_action(action, iteration=iterations)
            loop_transition_started = True
            if isinstance(action, MVPFinishAction):
                gate_error = self._finish_gate_error()
                if gate_error is not None:
                    raise ValueError(gate_error)
                loop_transition_completed = True
                report = self._write_report(
                    status="completed",
                    final_answer=action.final_answer,
                    iterations=iterations,
                    started_at=started_at,
                    elapsed=elapsed_seconds(),
                )
                return report, {}
            remaining = self.config.max_wall_seconds - elapsed_seconds()
            if remaining <= 0:
                self._restore_loop_state(prior_loop_state)
                tool_result: dict[str, Any] = {
                    "ok": False,
                    "error": "campaign wall-time budget exhausted before action",
                }
            else:
                performed = self._perform(
                    action,
                    iteration=iterations,
                    timeout_seconds=remaining,
                    progress_callback=(
                        lambda progress, iteration=iterations: self._record_tool_progress(
                            iteration, progress
                        )
                    ),
                )
                self._finish_loop_for_action(action, performed, iteration=iterations)
                loop_transition_completed = True
                tool_result = {"ok": True, "result": performed}
            if self.sandbox.workspace_bytes() > self.config.max_workspace_bytes:
                tool_result = {"ok": False, "error": "sandbox workspace budget exceeded"}
        except Exception as error:
            if loop_transition_started and not loop_transition_completed:
                self._restore_loop_state(prior_loop_state)
            tool_result = {"ok": False, "error": f"{type(error).__name__}: {error}"}
        return None, tool_result

    def _existing_completed_report(self) -> MVPAgentReport | None:
        if not self.report_path.exists():
            return None
        report = MVPAgentReport.model_validate_json(self.report_path.read_text())
        if report.hypothesis != self.hypothesis:
            raise ValueError("completed MVP report has a different hypothesis")
        if report.campaign_instruction != self.campaign_instruction:
            raise ValueError("completed MVP report has a different campaign instruction")
        if report.guided_commissioning != self.guided_commissioning_descriptor:
            raise ValueError("completed MVP report has different guided commissioning")
        return report

    def _run_locked(self) -> MVPAgentReport:
        existing = self._existing_completed_report()
        if existing is not None:
            return existing
        self.kernel.initialize()
        if self._read_loop_state() is None:
            self._set_loop_state(
                stage=MVPLoopStage.FALSIFICATION,
                role=MVPResearchRole.FALSIFIER,
                active_claim_id="claim_root",
                detail="Falsifier is selecting the first prospective challenge.",
                iteration=0,
            )
        self.kernel.recover_interrupted_action()
        clock = begin_or_resume_clock(self.output)
        messages, iterations = self._resume_messages()
        started_at = clock.started_at
        session_started = time.monotonic()
        elapsed_before_session = clock.accumulated_active_seconds

        def elapsed_seconds() -> float:
            return elapsed_before_session + (time.monotonic() - session_started)

        pending_iteration: int | None = None
        try:
            while self.config.max_iterations is None or iterations < self.config.max_iterations:
                if elapsed_seconds() >= self.config.max_wall_seconds:
                    break
                tick_clock(self.output)
                self._honor_boundary_control(iterations=iterations)
                result = self._complete_with_retry(
                    messages, iterations=iterations, elapsed_seconds=elapsed_seconds
                )
                if result is None:
                    break
                iterations += 1
                active_loop_state = self._read_loop_state()
                self._append(
                    {
                        "kind": "assistant",
                        "iteration": iterations,
                        "content": result.content,
                        "model": result.model,
                        "route": result.route.value,
                        "route_reason": result.route_reason,
                        "request_id": result.request_id,
                        "usage": result.usage,
                        "research_role": (
                            active_loop_state.role.value if active_loop_state is not None else None
                        ),
                    }
                )
                pending_iteration = iterations
                messages.append({"role": "assistant", "content": result.content})
                report, tool_result = self._execute_turn(
                    result=result,
                    iterations=iterations,
                    started_at=started_at,
                    elapsed_seconds=elapsed_seconds,
                    prior_loop_state=self._read_loop_state(),
                )
                if report is not None:
                    pending_iteration = None
                    return report
                tool_content = json.dumps({"tool_result": tool_result}, sort_keys=True)
                self._append({"kind": "tool", "iteration": iterations, "content": tool_content})
                pending_iteration = None
                messages.append({"role": "user", "content": tool_content})
                tick_clock(self.output)
                self._honor_boundary_control(iterations=iterations)
        except CampaignPaused:
            raise
        except ModelCompletionRetriesExhausted as error:
            return self._write_report(
                status="provider_failed",
                final_answer=(
                    f"Stopped after repeated model provider failures: {error}. "
                    "Partial state was saved."
                ),
                iterations=iterations,
                started_at=started_at,
                elapsed=elapsed_seconds(),
            )
        except KeyboardInterrupt:
            return self._handle_cancel(
                pending_iteration=pending_iteration,
                iterations=iterations,
                started_at=started_at,
                elapsed=elapsed_seconds(),
            )
        exhausted = (
            "wall-time limit"
            if self.config.max_iterations is None
            else "iteration or wall-time limit"
        )
        return self._write_report(
            status="budget_exhausted",
            final_answer=(
                f"Stopped at the {exhausted} before reaching a conclusion. "
                "Partial work is in transcript.jsonl and workspace/."
            ),
            iterations=iterations,
            started_at=started_at,
            elapsed=elapsed_seconds(),
        )

    def _handle_cancel(
        self,
        *,
        pending_iteration: int | None,
        iterations: int,
        started_at: datetime,
        elapsed: float,
    ) -> MVPAgentReport:
        if pending_iteration is not None:
            tool_content = json.dumps(
                {"tool_result": {"ok": False, "error": "campaign cancelled during action"}},
                sort_keys=True,
            )
            self._append({"kind": "tool", "iteration": pending_iteration, "content": tool_content})
        self._append({"kind": "control", "iteration": iterations, "event": "campaign_cancelled"})
        return self._write_report(
            status="cancelled",
            final_answer="Campaign cancelled. Partial transcripts and workspace files were saved.",
            iterations=iterations,
            started_at=started_at,
            elapsed=elapsed,
        )
