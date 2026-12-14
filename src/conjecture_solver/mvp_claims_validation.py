"""Pure validation rules for working claims, contracts, and JSON assertions."""

from __future__ import annotations

import math
from typing import Any

from .evidence_paths import evidence_value
from .mvp_claims_models import (
    CLAIM_ID_PATTERN,
    REQUIRED_SCIENTIFIC_COMMISSIONING_ASPECTS,
    ROOT_CLAIM_ID,
    ClaimDisposition,
    ClaimEvidenceContract,
    ClaimEvidenceLink,
    ClaimEvidenceValidationCheck,
    ClaimEvidenceValidationResult,
    ClaimExecutionBinding,
    ClaimKind,
    ClaimRelation,
    ClaimRepairContext,
    CommissioningAspect,
    EvidencePurpose,
    MVPClaim,
)


def _validation_scalars_equal(actual: Any, expected: Any) -> bool:
    """Compare JSON scalars without treating booleans as numeric values."""

    if isinstance(actual, bool) or isinstance(expected, bool):
        return type(actual) is type(expected) and actual == expected
    if isinstance(actual, (int, float)) and isinstance(expected, (int, float)):
        return math.isfinite(actual) and math.isfinite(expected) and actual == expected
    return type(actual) is type(expected) and actual == expected


def evaluate_validation_checks(
    checks: tuple[ClaimEvidenceValidationCheck, ...],
    *,
    evidence_document: Any | None,
    evidence_document_error: str | None,
) -> tuple[bool | None, tuple[ClaimEvidenceValidationResult, ...]]:
    if not checks:
        return None, ()
    results: list[ClaimEvidenceValidationResult] = []
    for check in checks:
        actual: Any = evidence_document
        error = evidence_document_error
        if error is None:
            try:
                actual = evidence_value(actual, check.json_path)
            except (KeyError, ValueError):
                error = f"JSON path is missing: {check.json_path}"
                actual = None
        if error is None and not isinstance(actual, (str, int, float, bool, type(None))):
            error = f"JSON path is not a scalar: {check.json_path}"
            actual = None
        if error is None and isinstance(actual, float) and not math.isfinite(actual):
            error = f"JSON path is not a finite scalar: {check.json_path}"
            actual = None
        passed = error is None and _validation_scalars_equal(actual, check.expected_value)
        results.append(
            ClaimEvidenceValidationResult(
                aspect=check.aspect,
                json_path=check.json_path,
                expected_value=check.expected_value,
                actual_value=actual,
                passed=passed,
                error=error,
            )
        )
    frozen = tuple(results)
    return all(result.passed for result in frozen), frozen


def claim_decision_attempt_evidence(claim: MVPClaim) -> tuple[ClaimEvidenceLink, ...]:
    """Return prospective, tracked attempts made under decision contracts."""

    decision_contracts = {
        contract.version: contract
        for contract in claim.evidence_contracts
        if contract.evidence_purpose == EvidencePurpose.CLAIM_DECISION
    }
    attempts: list[ClaimEvidenceLink] = []
    for evidence in claim.evidence:
        if evidence.contract_version is None:
            continue
        contract = decision_contracts.get(evidence.contract_version)
        provenance = evidence.provenance
        if (
            contract is None
            or provenance is None
            or not provenance.tracked
            or provenance.generated_iteration is None
            or provenance.generated_iteration <= contract.registered_iteration
            or provenance.action
            not in {
                "run_python",
                "run_capability",
                "author_and_run_capability",
            }
            or provenance.execution_stage == "workbench"
        ):
            continue
        attempts.append(evidence)
    return tuple(attempts)


def qualifying_contract_evidence(
    claim: MVPClaim,
    *,
    contract_version: int,
) -> tuple[ClaimEvidenceLink, ...]:
    contracts = {contract.version: contract for contract in claim.evidence_contracts}
    selected_contract = contracts.get(contract_version)
    if selected_contract is None:
        raise ValueError(
            f"claim {claim.id} has no evidence contract version {contract_version}"
        )
    qualifying: list[ClaimEvidenceLink] = []
    for evidence in claim.evidence:
        provenance = evidence.provenance
        if (
            evidence.contract_version != contract_version
            or evidence.observation_sufficient is not True
            or provenance is None
            or not provenance.tracked
            or not provenance.evidence_eligible
            or provenance.generated_iteration is None
            or provenance.generated_iteration < selected_contract.registered_iteration
        ):
            continue
        if (
            provenance.action
            in {
                "run_python",
                "run_capability",
                "author_and_run_capability",
            }
            and provenance.execution_succeeded is not True
        ):
            continue
        if selected_contract.validation_checks and evidence.validation_passed is not True:
            continue
        qualifying.append(evidence)
    return tuple(qualifying)


def matching_execution_binding(
    contract: ClaimEvidenceContract,
    *,
    capability: str | None,
    program_path: str | None,
    program_sha256: str | None,
    argv: tuple[str, ...],
    instrument: bool,
) -> tuple[int, ClaimExecutionBinding] | None:
    """Resolve one exact command within a prospectively declared pipeline."""

    for index, binding in enumerate(contract.all_execution_bindings()):
        if (
            capability == binding.capability
            and program_path == binding.program_path
            and binding.allows_evidence_argv(argv, instrument=instrument)
            and (binding.program_sha256 is None or binding.program_sha256 == program_sha256)
        ):
            return index, binding
    return None


def validate_register_claim(
    existing: dict[str, MVPClaim],
    *,
    claim_id: str,
    statement: str,
    kind: ClaimKind,
    relation: ClaimRelation,
    parent_id: str,
    repair: ClaimRepairContext | None,
) -> tuple[str, str]:
    normalized_id = claim_id.strip().casefold()
    normalized_parent = parent_id.strip().casefold()
    if relation == ClaimRelation.ROOT:
        raise ValueError("cannot re-register the root claim")
    if normalized_id == ROOT_CLAIM_ID:
        raise ValueError("claim_root is reserved")
    if not CLAIM_ID_PATTERN.match(normalized_id):
        raise ValueError("claim_id must match claim_[a-z0-9_]+")
    if normalized_id in existing:
        raise ValueError(f"claim_id already exists: {normalized_id}")
    if normalized_parent not in existing:
        raise ValueError(f"unknown parent_id: {normalized_parent}")
    parent = existing[normalized_parent]
    relation_kinds = {
        ClaimRelation.INSTRUMENT_OF: ClaimKind.INSTRUMENT,
        ClaimRelation.DIAGNOSTIC_OF: ClaimKind.DIAGNOSTIC,
        ClaimRelation.CONTROL_FOR: ClaimKind.CONTROL,
    }
    expected_kind = relation_kinds.get(relation)
    if expected_kind is not None:
        if kind != expected_kind or parent.kind != ClaimKind.SCIENTIFIC:
            if relation == ClaimRelation.CONTROL_FOR:
                raise ValueError(
                    f"relation={relation.value} requires a "
                    f"{expected_kind.value} claim whose parent is scientific "
                    f"(got kind={kind.value}, parent_kind={parent.kind.value}); "
                    "for non-scientific exact-reuse smokes use control_for "
                    "with parent_id of a scientific claim such as claim_root, "
                    "not an instrument claim"
                )
            raise ValueError(
                f"relation={relation.value} requires a {expected_kind.value} "
                "claim whose parent is scientific"
            )
    elif relation in {
        ClaimRelation.REPAIRS,
        ClaimRelation.REFINES,
        ClaimRelation.ALTERNATE,
    }:
        if kind != ClaimKind.SCIENTIFIC or parent.kind != ClaimKind.SCIENTIFIC:
            raise ValueError(f"relation={relation.value} requires scientific child and parent")
        if relation == ClaimRelation.REPAIRS:
            _validate_repair_parent(parent, statement=statement, repair=repair)
    elif repair is not None:
        raise ValueError("repair context requires relation=repairs")
    elif relation == ClaimRelation.SUCCEEDS:
        if kind != parent.kind:
            raise ValueError(
                "relation=succeeds requires child and predecessor to have the same claim kind"
            )
        if parent.status == ClaimDisposition.OPEN:
            raise ValueError("relation=succeeds requires a closed predecessor claim")
    return normalized_id, normalized_parent


def _validate_repair_parent(
    parent: MVPClaim,
    *,
    statement: str,
    repair: ClaimRepairContext | None,
) -> None:
    if parent.status != ClaimDisposition.FALSIFIED:
        raise ValueError("relation=repairs requires a falsified scientific parent")
    if repair is None:
        raise ValueError(
            "relation=repairs requires counterexample accommodation, "
            "semantic change, and a falsification condition"
        )
    if " ".join(statement.casefold().split()) == " ".join(parent.statement.casefold().split()):
        raise ValueError("a repair cannot repeat the falsified parent statement unchanged")
    parent_paths = {evidence.path for evidence in parent.evidence}
    unknown_paths = sorted(set(repair.counterexample_paths) - parent_paths)
    if unknown_paths:
        raise ValueError(
            "repair cites evidence not linked to its parent: " + ", ".join(unknown_paths)
        )
    if parent.decisive_contract_version is not None:
        decisive_paths = {
            evidence.path
            for evidence in qualifying_contract_evidence(
                parent,
                contract_version=parent.decisive_contract_version,
            )
        }
        ineligible_paths = sorted(set(repair.counterexample_paths) - decisive_paths)
        if ineligible_paths:
            raise ValueError(
                "repair counterexamples were not decisive evidence for the "
                "falsified parent: " + ", ".join(ineligible_paths)
            )


def validate_register_contract(
    claim: MVPClaim,
    *,
    evidence_purpose: EvidencePurpose,
    validation_checks: tuple[ClaimEvidenceValidationCheck, ...],
    execution_binding: ClaimExecutionBinding | None,
    additional_execution_bindings: tuple[ClaimExecutionBinding, ...],
) -> None:
    if claim.status != ClaimDisposition.OPEN:
        raise ValueError(f"claim is already closed: {claim.id}")
    if evidence_purpose == EvidencePurpose.TERMINAL_RECORD:
        if claim.kind != ClaimKind.SCIENTIFIC:
            raise ValueError("terminal_record contracts are valid only for scientific claims")
        if not claim_decision_attempt_evidence(claim):
            raise ValueError(
                "a terminal_record contract on a scientific claim requires at "
                "least one provenance-tracked attempt linked under an earlier "
                "claim_decision contract"
            )
    bindings = tuple(
        binding
        for binding in (execution_binding, *additional_execution_bindings)
        if binding is not None
    )
    if any(binding.commissioning_argv in binding.allowed_scientific_argv for binding in bindings):
        raise ValueError(
            "commissioning_argv is reserved for instrument qualification and "
            "cannot also appear in allowed_scientific_argv"
        )
    declared_aspects = {check.aspect for check in validation_checks if check.aspect is not None}
    is_bound_instrument_contract = (
        claim.kind == ClaimKind.INSTRUMENT
        and claim.relation == ClaimRelation.INSTRUMENT_OF
        and execution_binding is not None
    )
    is_interface_discovery = declared_aspects == {CommissioningAspect.INTERFACE}
    if (
        is_bound_instrument_contract
        and not is_interface_discovery
        and not REQUIRED_SCIENTIFIC_COMMISSIONING_ASPECTS.issubset(declared_aspects)
    ):
        missing = sorted(
            aspect.value
            for aspect in (REQUIRED_SCIENTIFIC_COMMISSIONING_ASPECTS - declared_aspects)
        )
        raise ValueError(
            "a bound instrument_of contract must be either interface-only "
            "discovery or complete scientific commissioning; missing required "
            f"aspects {missing}"
        )
    is_complete_instrument_contract = (
        claim.kind == ClaimKind.INSTRUMENT
        and claim.relation == ClaimRelation.INSTRUMENT_OF
        and REQUIRED_SCIENTIFIC_COMMISSIONING_ASPECTS.issubset(declared_aspects)
    )
    if is_complete_instrument_contract and (
        execution_binding is None or not execution_binding.allowed_scientific_argv
    ):
        raise ValueError(
            "complete instrument commissioning requires a prospective "
            "execution_binding with at least one exact allowed_scientific_argv "
            "command"
        )
    if claim.kind == ClaimKind.INSTRUMENT and additional_execution_bindings:
        raise ValueError(
            "instrument claims bind one program; register a separate instrument_of "
            "claim for each additional evidence-pipeline program"
        )
