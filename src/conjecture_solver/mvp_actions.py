"""Action execution handlers and claim-binding helpers for MVP campaigns."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from .mvp_claims import ClaimDisposition, ClaimKind
from .mvp_schemas import (
    MVPActionKind,
    MVPAgentAction,
    MVPAuthorAndRunCapabilityAction,
    MVPCapabilityExecutionStage,
    MVPCloseClaimAction,
    MVPLinkClaimEvidenceAction,
    MVPListClaimsAction,
    MVPListFilesAction,
    MVPListSkillsAction,
    MVPMaterializeSkillResourceAction,
    MVPReadFileAction,
    MVPReadSkillAction,
    MVPRegisterClaimAction,
    MVPRegisterEvidenceContractAction,
    MVPRequestAdjudicationAction,
    MVPRunCapabilityAction,
    MVPRunPythonAction,
    MVPSearchLiteratureAction,
    MVPWriteFileAction,
)

if TYPE_CHECKING:
    from .mvp_schemas import MVPRunnerProtocol


def with_claim_ledger(runner: MVPRunnerProtocol, result: dict[str, Any]) -> dict[str, Any]:
    enriched = dict(result)
    enriched["claim_ledger"] = runner.claim_store.ledger.compact_summary()
    return enriched


def unevidenced_open_claim_ids(runner: MVPRunnerProtocol) -> list[str]:
    return [
        claim.id
        for claim in runner.claim_store.ledger.open_claims()
        if claim.id != "claim_root" and not claim.evidence
    ]


def attach_evidence_gap_reminder(
    runner: MVPRunnerProtocol, result: dict[str, Any]
) -> dict[str, Any]:
    """Soft mid-campaign reminder when open claims still have no evidence links."""
    gaps = runner._unevidenced_open_claim_ids()
    if not gaps:
        return result
    enriched = dict(result)
    enriched["evidence_reminder"] = (
        "Open non-root claims still have zero evidence links: "
        f"{gaps}. After decisive workspace artifacts exist, call "
        "link_claim_evidence before further long runs or close_claim."
    )
    return enriched


def validate_active_claim(runner: MVPRunnerProtocol, active_claim_id: str | None) -> str | None:
    """Resolve an execution binding before any sandbox side effect occurs."""
    if active_claim_id is None:
        return None
    canonical = active_claim_id.strip().casefold()
    claims = runner.claim_store.ledger.by_id()
    if canonical not in claims:
        raise ValueError(f"unknown active_claim_id: {canonical}")
    claim = claims[canonical]
    if claim.status != ClaimDisposition.OPEN:
        raise ValueError(f"active_claim_id {canonical} is not open ({claim.status.value})")
    return canonical


def validate_capability_claim(
    runner: MVPRunnerProtocol,
    *,
    active_claim_id: str,
    capability: str,
    argv: tuple[str, ...],
    program_sha256: str | None,
    iteration: int,
) -> tuple[str, str | None]:
    """Require claim binding and commissioning before capability side effects."""
    canonical = runner._validate_active_claim(active_claim_id)
    assert canonical is not None
    commissioning_claim_id = runner.claim_store.validate_capability_execution(
        claim_id=canonical,
        capability=capability,
        argv=argv,
        program_sha256=program_sha256,
        iteration=iteration,
    )
    return canonical, commissioning_claim_id


def preserve_inline_python(
    runner: MVPRunnerProtocol,
    action: MVPRunPythonAction,
    *,
    iteration: int,
) -> str | None:
    if len(action.argv) < 2 or action.argv[0] != "-c":
        return None
    relative = f".acs/evidence_programs/iteration_{iteration:06d}.py"
    runner.sandbox.write_file(relative, action.argv[1])
    return relative


def bind_active_claim(
    runner: MVPRunnerProtocol,
    result: dict[str, Any],
    *,
    active_claim_id: str | None,
) -> dict[str, Any]:
    """Soft-bind an execution result to an open claim when the model cites one."""
    enriched = runner._attach_evidence_gap_reminder(runner._with_claim_ledger(result))
    if active_claim_id is None:
        open_children = [
            claim.id
            for claim in runner.claim_store.ledger.open_claims()
            if claim.id != "claim_root"
        ]
        if open_children:
            enriched["claim_binding"] = {
                "active_claim_id": None,
                "reminder": (
                    "This execution did not cite active_claim_id. Open non-root "
                    f"claims: {open_children}. Prefer citing one, then "
                    "link_claim_evidence for decisive artifacts."
                ),
            }
        return enriched
    canonical = runner._validate_active_claim(active_claim_id)
    assert canonical is not None
    claims = runner.claim_store.ledger.by_id()
    claim = claims[canonical]
    reminder = (
        "After inspecting outputs, use link_claim_evidence and close_claim "
        "when this calculation resolves the claim."
    )
    if not claim.evidence_contracts:
        reminder = (
            f"Claim {canonical} has no evidence contract. Evidence generated "
            "by this execution cannot justify supported/falsified closure unless a "
            "contract was registered prospectively."
        )
    elif not claim.evidence:
        reminder = (
            f"Claim {canonical} still has no evidence links. "
            "Prefer link_claim_evidence for decisive artifacts from this run, "
            "then close_claim when the claim is resolved."
        )
    enriched["claim_binding"] = {
        "active_claim_id": canonical,
        "status": claim.status.value,
        "statement": claim.statement,
        "reminder": reminder,
    }
    return enriched


def _perform_search_literature(
    runner: MVPRunnerProtocol, action: MVPSearchLiteratureAction
) -> dict[str, Any]:
    if runner.literature_search is None:
        raise ValueError("literature search is not installed for this campaign")
    record = runner.literature_search.search(
        hypothesis=runner.hypothesis,
        query=action.query,
        purpose=action.purpose,
        max_results=action.max_results,
    )
    runner._literature_searches.append(record)
    runner._persist_literature_searches()
    return runner._with_claim_ledger(
        {
            "search": record.model_dump(mode="json"),
            "search_diagnostics": record.diagnostics(),
            "startup_attempt_satisfied": True,
            "finding_applicable_sources_required": False,
            "scientific_evidence_eligible": False,
            "guidance": (
                "Use relevant sources to ground benchmark selection, expected "
                "observables, and applicability limits. Record no applicable "
                "reference when appropriate; do not treat search metadata as "
                "evidence for the active hypothesis. A zero-hit or partially "
                "unavailable search is limited coverage and cannot support an "
                "absence-of-prior-work or novelty claim."
            ),
        }
    )


def _perform_run_python(
    runner: MVPRunnerProtocol,
    action: MVPRunPythonAction,
    *,
    iteration: int,
    timeout_seconds: float,
    progress_callback: Callable[[dict[str, Any]], None] | None,
) -> dict[str, Any]:
    active_claim_id = runner._validate_active_claim(action.active_claim_id)
    input_artifacts, input_lineage_eligible, input_lineage_issues = runner._resolve_input_artifacts(
        action
    )
    program_path, program_sha256 = runner._program_metadata(
        action.argv[0] if not action.argv[0].startswith("-") else None
    )
    before = runner.sandbox.artifact_inventory()
    preserved_program = runner._preserve_inline_python(action, iteration=iteration)
    result = runner.sandbox.run_python(
        action.argv,
        input_artifacts=action.input_artifacts,
        program_path=program_path,
        program_sha256=program_sha256,
        timeout_seconds=timeout_seconds,
        progress_callback=progress_callback,
    ).model_dump(mode="json")
    result["artifact_changes"] = runner._record_artifact_changes(
        action=action,
        iteration=iteration,
        before=before,
        active_claim_id=active_claim_id,
        preserved_program=preserved_program,
        execution_result=result,
        input_artifacts=input_artifacts,
        input_lineage_eligible=input_lineage_eligible,
        input_lineage_issues=input_lineage_issues,
        authored_paths=(
            frozenset({preserved_program}) if preserved_program is not None else frozenset()
        ),
    )
    if preserved_program is not None:
        result["preserved_program"] = preserved_program
    result["input_artifacts_declared"] = action.input_artifacts is not None
    result["input_artifact_count"] = len(input_artifacts)
    result["input_lineage_eligible"] = input_lineage_eligible
    result["input_lineage_issues"] = list(input_lineage_issues)
    return runner._bind_active_claim(result, active_claim_id=active_claim_id)


def _perform_run_capability(
    runner: MVPRunnerProtocol,
    action: MVPRunCapabilityAction,
    *,
    iteration: int,
    timeout_seconds: float,
    progress_callback: Callable[[dict[str, Any]], None] | None,
) -> dict[str, Any]:
    program_path, program_sha256 = runner._program_metadata(action.argv[0])
    active_claim_id = runner._validate_active_claim(action.active_claim_id)
    input_artifacts, input_lineage_eligible, input_lineage_issues = runner._resolve_input_artifacts(
        action
    )
    commissioning_claim_id: str | None = None
    if action.stage == MVPCapabilityExecutionStage.EVIDENCE:
        assert action.active_claim_id is not None
        active_claim_id, commissioning_claim_id = runner._validate_capability_claim(
            active_claim_id=action.active_claim_id,
            capability=action.capability,
            argv=action.argv,
            program_sha256=program_sha256,
            iteration=iteration,
        )
    preflight = runner._ensure_capability_preflight(
        action.capability,
        timeout_seconds=timeout_seconds,
        progress_callback=progress_callback,
    )
    before = runner.sandbox.artifact_inventory()
    result = runner.sandbox.run_capability(
        action.capability,
        action.argv,
        input_artifacts=action.input_artifacts,
        program_path=program_path,
        program_sha256=program_sha256,
        timeout_seconds=timeout_seconds,
        progress_callback=progress_callback,
    ).model_dump(mode="json")
    result["artifact_changes"] = runner._record_artifact_changes(
        action=action,
        iteration=iteration,
        before=before,
        active_claim_id=active_claim_id,
        execution_result=result,
        execution_stage=action.stage,
        input_artifacts=input_artifacts,
        input_lineage_eligible=input_lineage_eligible,
        input_lineage_issues=input_lineage_issues,
    )
    result["execution_stage"] = action.stage.value
    result["scientific_evidence_eligible"] = (
        action.stage == MVPCapabilityExecutionStage.EVIDENCE
        and input_lineage_eligible
        and result.get("returncode") == 0
        and result.get("timed_out") is not True
        and result.get("workspace_exceeded") is not True
    )
    result["input_artifacts_declared"] = action.input_artifacts is not None
    result["input_artifact_count"] = len(input_artifacts)
    result["input_lineage_eligible"] = input_lineage_eligible
    result["input_lineage_issues"] = list(input_lineage_issues)
    result["capability_preflight"] = preflight
    if commissioning_claim_id is not None:
        result["execution_commissioning_claim_id"] = commissioning_claim_id
    return runner._bind_active_claim(result, active_claim_id=active_claim_id)


def _perform_author_and_run_capability(
    runner: MVPRunnerProtocol,
    action: MVPAuthorAndRunCapabilityAction,
    *,
    iteration: int,
    timeout_seconds: float,
    progress_callback: Callable[[dict[str, Any]], None] | None,
) -> dict[str, Any]:
    program_sha256 = hashlib.sha256(action.content.encode()).hexdigest()
    active_claim_id = runner._validate_active_claim(action.active_claim_id)
    input_artifacts, input_lineage_eligible, input_lineage_issues = runner._resolve_input_artifacts(
        action
    )
    commissioning_claim_id: str | None = None
    if action.stage == MVPCapabilityExecutionStage.EVIDENCE:
        assert action.active_claim_id is not None
        active_claim_id, commissioning_claim_id = runner._validate_capability_claim(
            active_claim_id=action.active_claim_id,
            capability=action.capability,
            argv=action.argv,
            program_sha256=program_sha256,
            iteration=iteration,
        )
    preflight = runner._ensure_capability_preflight(
        action.capability,
        timeout_seconds=timeout_seconds,
        progress_callback=progress_callback,
    )
    before = runner.sandbox.artifact_inventory()
    installed = runner.capabilities.get(action.capability)
    installed.assert_runtime_identity()
    write_result = runner.sandbox.write_file(action.path, action.content)
    authored_rel = (
        runner.sandbox._path(action.path, allow_root=False)
        .relative_to(runner.sandbox.root)
        .as_posix()
    )
    execution_result = runner.sandbox.run_capability(
        action.capability,
        action.argv,
        input_artifacts=action.input_artifacts,
        program_path=action.path,
        program_sha256=program_sha256,
        timeout_seconds=timeout_seconds,
        progress_callback=progress_callback,
    ).model_dump(mode="json")
    artifact_changes = runner._record_artifact_changes(
        action=action,
        iteration=iteration,
        before=before,
        active_claim_id=active_claim_id,
        execution_result=execution_result,
        execution_stage=action.stage,
        input_artifacts=input_artifacts,
        input_lineage_eligible=input_lineage_eligible,
        input_lineage_issues=input_lineage_issues,
        authored_paths=frozenset({authored_rel}),
    )
    result: dict[str, Any] = {
        "write_result": write_result,
        "execution_result": execution_result,
        "artifact_changes": artifact_changes,
        "execution_stage": action.stage.value,
        "scientific_evidence_eligible": (
            action.stage == MVPCapabilityExecutionStage.EVIDENCE
            and input_lineage_eligible
            and execution_result.get("returncode") == 0
            and execution_result.get("timed_out") is not True
            and execution_result.get("workspace_exceeded") is not True
        ),
        "input_artifacts_declared": action.input_artifacts is not None,
        "input_artifact_count": len(input_artifacts),
        "input_lineage_eligible": input_lineage_eligible,
        "input_lineage_issues": list(input_lineage_issues),
        "capability_preflight": preflight,
    }
    if commissioning_claim_id is not None:
        result["execution_commissioning_claim_id"] = commissioning_claim_id
    return runner._bind_active_claim(result, active_claim_id=active_claim_id)


def _perform_claim_action(
    runner: MVPRunnerProtocol,
    action: MVPAgentAction,
    *,
    iteration: int,
) -> dict[str, Any] | None:
    if isinstance(action, MVPRegisterClaimAction):
        return runner.claim_store.register(
            claim_id=action.claim_id,
            statement=action.statement,
            kind=action.kind,
            relation=action.relation,
            parent_id=action.parent_id,
            rationale=action.rationale,
            repair=action.repair,
            iteration=iteration,
        )
    if isinstance(action, MVPRegisterEvidenceContractAction):
        bindings = (
            ()
            if action.execution_binding is None
            else (action.execution_binding, *action.additional_execution_bindings)
        )
        unavailable = sorted(
            {b.capability for b in bindings if b.capability not in runner.capabilities}
        )
        if unavailable:
            available = sorted(runner.capabilities.hashes)
            raise ValueError(
                "evidence contract references unknown or unavailable "
                f"capabilities {unavailable}; choose exact names from "
                f"available_capabilities {available}. Plain run_python is not a "
                "capability-bound evidence stage"
            )
        return runner.claim_store.register_evidence_contract(
            claim_id=action.claim_id,
            evidence_purpose=action.evidence_purpose,
            observable=action.observable,
            expected_outcomes=action.expected_outcomes,
            decision_rule=action.decision_rule,
            required_observation=action.required_observation,
            uncertainty_criterion=action.uncertainty_criterion,
            inconclusive_conditions=action.inconclusive_conditions,
            validation_checks=action.validation_checks,
            execution_binding=action.execution_binding,
            additional_execution_bindings=action.additional_execution_bindings,
            iteration=iteration,
        )
    if isinstance(action, MVPLinkClaimEvidenceAction):
        return _perform_link_claim_evidence(runner, action, iteration=iteration)
    if isinstance(action, MVPCloseClaimAction):
        return _perform_close_claim(runner, action, iteration=iteration)
    if isinstance(action, MVPRequestAdjudicationAction):
        return runner._request_adjudication(action, iteration=iteration)
    if isinstance(action, MVPListClaimsAction):
        return runner.claim_store.list_claims()
    return None


def _perform_link_claim_evidence(
    runner: MVPRunnerProtocol,
    action: MVPLinkClaimEvidenceAction,
    *,
    iteration: int,
) -> dict[str, Any]:
    metadata = runner.sandbox.artifact_metadata(action.path)
    provenance = runner._evidence_provenance(metadata)
    if (
        action.observation_sufficient
        and provenance.action == MVPActionKind.MATERIALIZE_SKILL_RESOURCE.value
    ):
        raise ValueError(
            "a materialized skill resource is guidance, not a generated "
            "scientific observation; execute it and link an artifact produced "
            "by that execution"
        )
    evidence_document: Any | None = None
    evidence_document_error: str | None = None
    claim = runner.claim_store.ledger.by_id().get(action.claim_id.strip().casefold())
    contract = (
        claim.evidence_contracts[-1] if claim is not None and claim.evidence_contracts else None
    )
    if contract is not None and contract.validation_checks:
        try:
            evidence_document = runner.sandbox.read_json_artifact(metadata["path"])
        except ValueError as error:
            evidence_document_error = str(error)
    return runner.claim_store.link_evidence(
        claim_id=action.claim_id,
        path=metadata["path"],
        note=action.note,
        observation_sufficient=action.observation_sufficient,
        observation_note=action.observation_note,
        provenance=provenance,
        commissioning_claim_id=action.commissioning_claim_id,
        evidence_document=evidence_document,
        evidence_document_error=evidence_document_error,
        iteration=iteration,
    )


def _perform_close_claim(
    runner: MVPRunnerProtocol,
    action: MVPCloseClaimAction,
    *,
    iteration: int,
) -> dict[str, Any]:
    claim = runner.claim_store.ledger.by_id().get(action.claim_id.strip().casefold())
    if (
        runner.config.enforce_repair_loop
        and action.status
        in {
            ClaimDisposition.SUPPORTED,
            ClaimDisposition.INSTRUMENT_LIMITED,
            ClaimDisposition.UNRESOLVED,
        }
        and claim is not None
        and claim.kind == ClaimKind.SCIENTIFIC
    ):
        raise ValueError(
            "scientific support, instrument limitation, and unresolved terminal "
            "closure require request_adjudication; an accepted independent "
            "judge assigns the disposition through the matching evidence gate"
        )
    return runner.claim_store.close(
        claim_id=action.claim_id,
        status=action.status,
        reason=action.reason,
        contract_version=action.contract_version,
        iteration=iteration,
    )


def perform_compat(
    runner: MVPRunnerProtocol,
    action: MVPAgentAction,
    *,
    iteration: int,
    timeout_seconds: float,
    progress_callback: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    runner._enforce_literature_startup(action)
    if isinstance(action, MVPSearchLiteratureAction):
        return _perform_search_literature(runner, action)
    if isinstance(action, MVPWriteFileAction):
        before = runner.sandbox.artifact_inventory()
        result = runner.sandbox.write_file(action.path, action.content)
        result["artifact_changes"] = runner._record_artifact_changes(
            action=action, iteration=iteration, before=before
        )
        return runner._attach_evidence_gap_reminder(runner._with_claim_ledger(result))
    if isinstance(action, MVPReadFileAction):
        return runner._with_claim_ledger(
            runner.sandbox.read_file(
                action.path, start_line=action.start_line, line_count=action.line_count
            )
        )
    if isinstance(action, MVPListFilesAction):
        return runner._with_claim_ledger(runner.sandbox.list_files(action.path))
    if isinstance(action, MVPRunPythonAction):
        return _perform_run_python(
            runner,
            action,
            iteration=iteration,
            timeout_seconds=timeout_seconds,
            progress_callback=progress_callback,
        )
    if isinstance(action, MVPListSkillsAction):
        return runner._with_claim_ledger(
            {
                "skills": runner.skills.descriptors(),
                "capabilities": runner.capabilities.descriptors(),
            }
        )
    if isinstance(action, MVPReadSkillAction):
        result = runner.skills.read(
            action.skill, action.path, max_chars=runner.config.max_tool_output_chars
        )
        exact_reuse = runner._exact_skill_reuse_hint(result)
        if exact_reuse is not None:
            result["exact_reuse"] = exact_reuse
        return runner._with_claim_ledger(result)
    if isinstance(action, MVPMaterializeSkillResourceAction):
        resource, content = runner.skills.read_bytes(
            action.skill, action.source_path, max_bytes=runner.config.max_file_bytes
        )
        source = {
            k: str(resource[k])
            for k in ("skill", "version", "path", "skill_sha256", "content_sha256")
        }
        before = runner.sandbox.artifact_inventory()
        result = runner.sandbox.write_bytes(action.destination_path, content)
        result["source_skill_resource"] = source
        result["scientific_evidence_eligible"] = False
        result["artifact_changes"] = runner._record_artifact_changes(
            action=action, iteration=iteration, before=before, skill_resource=source
        )
        return runner._attach_evidence_gap_reminder(runner._with_claim_ledger(result))
    if isinstance(action, MVPRunCapabilityAction):
        return _perform_run_capability(
            runner,
            action,
            iteration=iteration,
            timeout_seconds=timeout_seconds,
            progress_callback=progress_callback,
        )
    if isinstance(action, MVPAuthorAndRunCapabilityAction):
        return _perform_author_and_run_capability(
            runner,
            action,
            iteration=iteration,
            timeout_seconds=timeout_seconds,
            progress_callback=progress_callback,
        )
    claim_result = _perform_claim_action(runner, action, iteration=iteration)
    if claim_result is not None:
        return claim_result
    raise ValueError("finish is handled without a tool call")
