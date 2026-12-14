"""Pure commissioning verification, capability preflight, and evidentiary closure checks."""

from __future__ import annotations

from .mvp_claims_models import (
    REQUIRED_SCIENTIFIC_COMMISSIONING_ASPECTS,
    ClaimDisposition,
    ClaimEvidenceLink,
    ClaimEvidenceProvenance,
    ClaimKind,
    ClaimRelation,
    CommissioningAspect,
    EvidencePurpose,
    MVPClaim,
)
from .mvp_claims_validation import (
    matching_execution_binding,
    qualifying_contract_evidence,
)


def validate_commissioning_claim(
    claims: dict[str, MVPClaim],
    *,
    scientific_claim: MVPClaim,
    commissioning_claim_id: str | None,
    scientific_provenance: ClaimEvidenceProvenance,
) -> str:
    if commissioning_claim_id is None:
        raise ValueError(
            f"capability evidence for scientific claim {scientific_claim.id} "
            "requires commissioning_claim_id"
        )
    normalized_id = commissioning_claim_id.strip().casefold()
    if normalized_id not in claims:
        raise ValueError(f"unknown commissioning_claim_id: {normalized_id}")
    commissioning = claims[normalized_id]
    if (
        commissioning.kind != ClaimKind.INSTRUMENT
        or commissioning.relation != ClaimRelation.INSTRUMENT_OF
        or commissioning.parent_id != scientific_claim.id
    ):
        raise ValueError(
            "commissioning claim must be kind=instrument, relation=instrument_of, "
            f"and parent_id={scientific_claim.id}; for a repaired or child "
            "scientific claim, register and commission a separate successor "
            "instrument claim parented to that claim instead of reusing a "
            "root-claim analyzer"
        )
    if commissioning.status != ClaimDisposition.SUPPORTED:
        raise ValueError(f"commissioning claim {normalized_id} is not supported")
    if not commissioning.evidence_contracts or not any(
        contract.validation_checks for contract in commissioning.evidence_contracts
    ):
        raise ValueError(
            f"commissioning claim {normalized_id} requires prospective "
            "machine-checkable validation_checks"
        )
    if scientific_provenance.program_sha256 is None:
        raise ValueError(
            "scientific capability evidence requires a stable workspace program "
            "whose source hash can be matched to commissioning"
        )
    generated_iteration = scientific_provenance.generated_iteration
    if generated_iteration is None or commissioning.updated_iteration >= generated_iteration:
        raise ValueError(
            f"commissioning claim {normalized_id} must be supported before "
            "the scientific artifact is generated"
        )
    return _match_commissioning_evidence(
        commissioning=commissioning,
        commissioning_claim_id=normalized_id,
        scientific_provenance=scientific_provenance,
    )


def _match_commissioning_evidence(
    *,
    commissioning: MVPClaim,
    commissioning_claim_id: str,
    scientific_provenance: ClaimEvidenceProvenance,
) -> str:
    contracts = {contract.version: contract for contract in commissioning.evidence_contracts}
    qualifying: list[ClaimEvidenceLink] = []
    observed_aspects: set[CommissioningAspect] = set()
    complete_same_capability = False
    complete_same_source = False
    complete_binding_present = False
    decisive_version = (
        commissioning.decisive_contract_version or commissioning.evidence_contracts[-1].version
    )
    for evidence in qualifying_contract_evidence(
        commissioning,
        contract_version=decisive_version,
    ):
        if evidence.contract_version is None:
            continue
        contract = contracts.get(evidence.contract_version)
        if (
            contract is None
            or not contract.validation_checks
            or evidence.validation_passed is not True
        ):
            continue
        if scientific_provenance.capability is not None and (
            evidence.provenance is None
            or evidence.provenance.capability != scientific_provenance.capability
        ):
            continue
        contract_aspects = {
            check.aspect for check in contract.validation_checks if check.aspect is not None
        }
        observed_aspects.update(contract_aspects)
        if contract_aspects >= REQUIRED_SCIENTIFIC_COMMISSIONING_ASPECTS:
            complete_same_capability = True
            if (
                evidence.provenance is not None
                and evidence.provenance.program_sha256 == scientific_provenance.program_sha256
            ):
                complete_same_source = True
                binding = contract.execution_binding
                if binding is None or not binding.allowed_scientific_argv:
                    continue
                complete_binding_present = True
                if (
                    scientific_provenance.capability != binding.capability
                    or scientific_provenance.program_path != binding.program_path
                    or (
                        binding.program_sha256 is not None
                        and scientific_provenance.program_sha256 != binding.program_sha256
                    )
                    or scientific_provenance.command_argv not in binding.allowed_scientific_argv
                ):
                    continue
                qualifying.append(evidence)
    if not qualifying:
        _raise_commissioning_mismatch(
            commissioning_claim_id=commissioning_claim_id,
            observed_aspects=observed_aspects,
            complete_same_capability=complete_same_capability,
            complete_same_source=complete_same_source,
            complete_binding_present=complete_binding_present,
            command_argv=scientific_provenance.command_argv,
        )
    return commissioning_claim_id


def _raise_commissioning_mismatch(
    *,
    commissioning_claim_id: str,
    observed_aspects: set[CommissioningAspect],
    complete_same_capability: bool,
    complete_same_source: bool,
    complete_binding_present: bool,
    command_argv: tuple[str, ...],
) -> None:
    missing_aspects = sorted(
        aspect.value for aspect in REQUIRED_SCIENTIFIC_COMMISSIONING_ASPECTS - observed_aspects
    )
    if missing_aspects:
        raise ValueError(
            f"commissioning claim {commissioning_claim_id} is missing required "
            f"machine-checked aspects {missing_aspects}; one qualifying evidence "
            "contract must cover representation, physics_controls, boundaries, "
            "diagnostics, and numerical_regime"
        )
    if complete_same_capability:
        if not complete_same_source:
            raise ValueError(
                f"commissioning claim {commissioning_claim_id} has complete "
                "machine-checked evidence for the capability but not for the "
                "same program source; parameterize and reuse the commissioned "
                "program or recommission the changed source"
            )
        if not complete_binding_present:
            raise ValueError(
                f"commissioning claim {commissioning_claim_id} requires a "
                "prospective execution_binding with at least one exact "
                "allowed_scientific_argv command"
            )
        raise ValueError(
            f"scientific command {list(command_argv)!r} "
            f"is outside commissioning claim {commissioning_claim_id}'s "
            "prospectively allowed scientific argv"
        )
    raise ValueError(
        f"commissioning claim {commissioning_claim_id} has no qualifying "
        "complete machine-checked evidence from the scientific capability"
    )


def build_sealed_scientific_claim(
    *,
    claim: MVPClaim,
    binding_index: int,
    program_sha256: str,
    iteration: int,
) -> MVPClaim:
    """Return an updated claim sealing the first runner-attested hash for one stage."""

    contract = claim.evidence_contracts[-1]
    bindings = list(contract.all_execution_bindings())
    binding = bindings[binding_index]
    if binding.program_sha256 is not None:
        return claim
    bindings[binding_index] = binding.model_copy(update={"program_sha256": program_sha256})
    updated_contract = contract.model_copy(
        update={
            "execution_binding": bindings[0],
            "additional_execution_bindings": tuple(bindings[1:]),
        }
    )
    return claim.model_copy(
        update={
            "evidence_contracts": (
                *claim.evidence_contracts[:-1],
                updated_contract,
            ),
            "updated_iteration": iteration,
        }
    )


def _check_prior_interface_stage(
    claims: dict[str, MVPClaim],
    *,
    claim: MVPClaim,
    capability: str,
) -> None:
    prior_interface_claims: list[str] = []
    for sibling in claims.values():
        if (
            sibling.id == claim.id
            or sibling.kind != ClaimKind.INSTRUMENT
            or sibling.relation != ClaimRelation.INSTRUMENT_OF
            or sibling.parent_id != claim.parent_id
            or sibling.status != ClaimDisposition.SUPPORTED
        ):
            continue
        if not sibling.evidence_contracts:
            continue
        contracts = {contract.version: contract for contract in sibling.evidence_contracts}
        decisive_version = (
            sibling.decisive_contract_version or sibling.evidence_contracts[-1].version
        )
        for evidence in qualifying_contract_evidence(
            sibling,
            contract_version=decisive_version,
        ):
            if evidence.contract_version is None:
                continue
            contract = contracts.get(evidence.contract_version)
            provenance = evidence.provenance
            if contract is None or provenance is None:
                continue
            aspects = {
                check.aspect
                for check in contract.validation_checks
                if check.aspect is not None
            }
            if (
                provenance.capability == capability
                and aspects
                and aspects <= {CommissioningAspect.INTERFACE}
            ):
                prior_interface_claims.append(sibling.id)
                break
    active_aspects = {
        check.aspect
        for check in claim.evidence_contracts[-1].validation_checks
        if check.aspect is not None
    }
    if (
        prior_interface_claims
        and not active_aspects >= REQUIRED_SCIENTIFIC_COMMISSIONING_ASPECTS
    ):
        raise ValueError(
            f"cannot execute another incomplete instrument_of stage for "
            f"capability {capability!r} and parent {claim.parent_id}: supported "
            f"interface discovery already exists in {sorted(prior_interface_claims)}; "
            "the active contract must now cover representation, "
            "physics_controls, boundaries, diagnostics, and "
            "numerical_regime together"
        )


def preflight_capability_execution(
    claims: dict[str, MVPClaim],
    *,
    claim_id: str,
    capability: str,
    argv: tuple[str, ...],
    program_sha256: str | None,
    iteration: int,
) -> tuple[str | None, MVPClaim | None]:
    """Pure preflight check returning ``(commissioning_claim_id, pending_sealed_claim)``."""

    normalized_id = claim_id.strip().casefold()
    if normalized_id not in claims:
        raise ValueError(f"unknown active_claim_id: {normalized_id}")
    claim = claims[normalized_id]
    if claim.status != ClaimDisposition.OPEN:
        raise ValueError(f"active_claim_id {normalized_id} is not open ({claim.status.value})")
    if not claim.evidence_contracts:
        raise ValueError(
            f"cannot execute capability {capability!r} for claim {normalized_id}: "
            "register a prospective evidence contract on the active claim before "
            "capability execution"
        )
    if claim.evidence_contracts[-1].registered_iteration >= iteration:
        raise ValueError(
            f"cannot execute capability {capability!r} for claim {normalized_id}: "
            "the active evidence contract must be registered in an earlier turn"
        )
    active_contract = claim.evidence_contracts[-1]
    active_binding = active_contract.execution_binding
    if (
        claim.kind == ClaimKind.INSTRUMENT
        and active_binding is not None
        and (
            active_binding.capability != capability or active_binding.commissioning_argv != argv
        )
    ):
        raise ValueError(
            f"capability execution for bound instrument claim {normalized_id} "
            "must exactly match execution_binding.capability and "
            "commissioning_argv; use a separate prospective interface claim "
            "for scouting probes"
        )
    pending_instrument_claim: MVPClaim | None = None
    if claim.kind == ClaimKind.INSTRUMENT and active_binding is not None:
        if program_sha256 is None:
            raise ValueError(
                f"capability execution for bound instrument claim {normalized_id} "
                "requires a stable workspace program source"
            )
        if active_binding.program_sha256 is None:
            sealed_binding = active_binding.model_copy(update={"program_sha256": program_sha256})
            sealed_contract = claim.evidence_contracts[-1].model_copy(
                update={"execution_binding": sealed_binding}
            )
            pending_instrument_claim = claim.model_copy(
                update={
                    "evidence_contracts": (*claim.evidence_contracts[:-1], sealed_contract),
                    "updated_iteration": iteration,
                }
            )
        elif active_binding.program_sha256 != program_sha256:
            raise ValueError(
                f"capability execution for bound instrument claim {normalized_id} "
                "does not match its sealed program source; register a new "
                "prospective contract and recommission the changed source"
            )
    if claim.kind == ClaimKind.INSTRUMENT and claim.relation == ClaimRelation.INSTRUMENT_OF:
        _check_prior_interface_stage(claims, claim=claim, capability=capability)
    if claim.kind != ClaimKind.SCIENTIFIC:
        return None, pending_instrument_claim
    return _preflight_scientific_execution(
        claims,
        claim=claim,
        claim_id=normalized_id,
        capability=capability,
        argv=argv,
        program_sha256=program_sha256,
        iteration=iteration,
    )


def _preflight_scientific_execution(
    claims: dict[str, MVPClaim],
    *,
    claim: MVPClaim,
    claim_id: str,
    capability: str,
    argv: tuple[str, ...],
    program_sha256: str | None,
    iteration: int,
) -> tuple[str, MVPClaim | None]:
    if program_sha256 is None:
        raise ValueError(
            f"cannot execute capability {capability!r} for scientific claim "
            f"{claim_id}: use a stable workspace program that can be matched to "
            "commissioning"
        )
    active_contract = claim.evidence_contracts[-1]
    matched_binding = matching_execution_binding(
        active_contract,
        capability=capability,
        program_path=argv[0],
        program_sha256=program_sha256,
        argv=argv,
        instrument=False,
    )
    if active_contract.all_execution_bindings() and matched_binding is None:
        allowed_command_count = sum(
            1
            for binding in active_contract.all_execution_bindings()
            if binding.capability == capability and binding.program_path == argv[0]
            for _command in binding.allowed_scientific_argv
        )
        raise ValueError(
            f"capability execution for scientific claim {claim_id} does not "
            f"match an allowed_scientific_argv command in active contract "
            f"v{active_contract.version}; this exact command is not in the "
            "prospective pipeline. Do not retry it unchanged. If a supported "
            "instrument claim has a newer binding, register a new prospective "
            "claim-decision contract on this still-open scientific claim with "
            "the exact fresh command/output path (and recommission any new "
            "instrument binding) before executing. Matching capability/source "
            "alone is insufficient. Existing same-program pipeline entries "
            f"count={allowed_command_count}."
        )
    pending_index: int | None = None
    if matched_binding is not None:
        binding_index, binding = matched_binding
        if binding.program_sha256 is None:
            pending_index = binding_index
    synthetic_provenance = ClaimEvidenceProvenance(
        sha256="0" * 64,
        bytes=0,
        tracked=True,
        generated_iteration=iteration,
        action="capability_execution_preflight",
        command_argv=argv,
        capability=capability,
        program_path=argv[0],
        program_sha256=program_sha256,
    )
    candidates = sorted(
        child.id
        for child in claims.values()
        if child.kind == ClaimKind.INSTRUMENT
        and child.relation == ClaimRelation.INSTRUMENT_OF
        and child.parent_id == claim_id
        and child.status == ClaimDisposition.SUPPORTED
    )
    for candidate in candidates:
        try:
            validated_id = validate_commissioning_claim(
                claims,
                scientific_claim=claim,
                commissioning_claim_id=candidate,
                scientific_provenance=synthetic_provenance,
            )
        except ValueError:
            continue
        pending_claim = (
            build_sealed_scientific_claim(
                claim=claim,
                binding_index=pending_index,
                program_sha256=program_sha256,
                iteration=iteration,
            )
            if pending_index is not None
            else None
        )
        return validated_id, pending_claim
    raise ValueError(
        f"cannot execute capability {capability!r} for scientific claim {claim_id}: "
        "require a supported machine-checked instrument_of claim from the same "
        "capability, closed before this execution, with one contract covering "
        "representation, physics_controls, boundaries, diagnostics, and "
        "numerical_regime for the "
        "same program source and a prospective execution_binding that allows "
        "this exact scientific argv; bind scouting and commissioning runs to "
        "an instrument claim. If a supported instrument exists but its binding "
        "does not allow this exact command, register a successor instrument "
        "claim with a fresh commissioning contract and exact allowed scientific "
        "argv; do not retry the rejected command or relink an older run."
    )


def contract_satisfying_evidence(
    claims: dict[str, MVPClaim],
    claim: MVPClaim,
    *,
    contract_version: int,
) -> tuple[ClaimEvidenceLink, ...]:
    """Apply the common prospective, provenance, and commissioning gates."""

    qualifying_evidence = qualifying_contract_evidence(
        claim,
        contract_version=contract_version,
    )
    if claim.kind != ClaimKind.SCIENTIFIC:
        return qualifying_evidence
    commissioned: list[ClaimEvidenceLink] = []
    for evidence in qualifying_evidence:
        provenance = evidence.provenance
        assert provenance is not None
        if provenance.capability is None:
            commissioned.append(evidence)
            continue
        try:
            validate_commissioning_claim(
                claims,
                scientific_claim=claim,
                commissioning_claim_id=evidence.commissioning_claim_id,
                scientific_provenance=provenance,
            )
        except ValueError:
            continue
        commissioned.append(evidence)
    return tuple(commissioned)


def validate_evidentiary_disposition(
    claims: dict[str, MVPClaim],
    *,
    claim_id: str,
    status: ClaimDisposition,
    contract_version: int | None = None,
) -> int:
    """Validate a contract-backed closure without mutating the claim ledger."""

    normalized_id = claim_id.strip().casefold()
    decision_dispositions = {ClaimDisposition.SUPPORTED, ClaimDisposition.FALSIFIED}
    terminal_dispositions = {ClaimDisposition.INSTRUMENT_LIMITED, ClaimDisposition.UNRESOLVED}
    if status not in decision_dispositions | terminal_dispositions:
        raise ValueError(
            "contract-backed validation requires supported, falsified, "
            "instrument_limited, or unresolved"
        )
    if normalized_id not in claims:
        raise ValueError(f"unknown claim_id: {normalized_id}")
    claim = claims[normalized_id]
    if claim.status != ClaimDisposition.OPEN:
        raise ValueError(f"claim is already closed: {normalized_id}")
    if not claim.evidence_contracts:
        raise ValueError(
            f"cannot close {normalized_id} as {status.value} without a registered evidence contract"
        )
    selected_contract_version = (
        claim.evidence_contracts[-1].version if contract_version is None else contract_version
    )
    contracts_by_version = {contract.version: contract for contract in claim.evidence_contracts}
    active_contract = contracts_by_version.get(selected_contract_version)
    if active_contract is None:
        raise ValueError(
            f"claim {normalized_id} has no evidence contract version {selected_contract_version}"
        )
    required_purpose = (
        EvidencePurpose.CLAIM_DECISION
        if status in decision_dispositions
        else EvidencePurpose.TERMINAL_RECORD
    )
    if active_contract.evidence_purpose != required_purpose:
        if active_contract.evidence_purpose == EvidencePurpose.TERMINAL_RECORD:
            raise ValueError(
                f"cannot close {normalized_id} as {status.value} under terminal_record "
                "contract; terminal records cannot support or falsify a claim"
            )
        raise ValueError(
            f"cannot close {normalized_id} as {status.value} under claim_decision "
            "contract; use a terminal_record contract for a contract-backed "
            "unresolved or instrument-limited disposition"
        )
    if (
        status == ClaimDisposition.SUPPORTED
        and claim.kind == ClaimKind.INSTRUMENT
        and claim.relation == ClaimRelation.INSTRUMENT_OF
        and active_contract.execution_binding is not None
        and active_contract.execution_binding.allowed_scientific_argv
    ):
        active_aspects = {
            check.aspect
            for check in active_contract.validation_checks
            if check.aspect is not None
        }
        missing_aspects = sorted(
            aspect.value for aspect in (REQUIRED_SCIENTIFIC_COMMISSIONING_ASPECTS - active_aspects)
        )
        if missing_aspects:
            raise ValueError(
                f"cannot close capability-bound instrument claim {normalized_id} "
                "as supported: its active contract is intended to authorize "
                "scientific execution but is missing required machine-checked "
                f"aspects {missing_aspects}; one contract must cover "
                "representation, physics_controls, boundaries, diagnostics, "
                "and numerical_regime"
            )
    qualifying_evidence = contract_satisfying_evidence(
        claims,
        claim,
        contract_version=selected_contract_version,
    )
    if not qualifying_evidence:
        raise ValueError(
            f"cannot close {normalized_id} as {status.value}: require linked, "
            "provenance-tracked evidence generated under selected contract "
            f"version {selected_contract_version} "
            "and marked observation_sufficient=true; capability-generated "
            "scientific evidence also requires prior machine-checked commissioning"
        )
    return selected_contract_version
