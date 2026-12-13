"""Durable claim ledger store backed by atomic JSON persistence."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .fs_atomic import atomic_write_text
from .mvp_claims_commissioning import (
    build_sealed_scientific_claim,
    contract_satisfying_evidence,
    preflight_capability_execution,
    validate_commissioning_claim,
    validate_evidentiary_disposition,
)
from .mvp_claims_models import (
    ROOT_CLAIM_ID,
    ClaimDisposition,
    ClaimEvidenceContract,
    ClaimEvidenceLink,
    ClaimEvidenceProvenance,
    ClaimEvidenceValidationCheck,
    ClaimEvidenceValidationResult,
    ClaimExecutionBinding,
    ClaimKind,
    ClaimRelation,
    ClaimRepairContext,
    EvidencePurpose,
    MVPClaim,
    MVPClaimLedger,
)
from .mvp_claims_validation import (
    claim_decision_attempt_evidence,
    evaluate_validation_checks,
    matching_execution_binding,
    qualifying_contract_evidence,
    validate_register_claim,
    validate_register_contract,
)


class MVPClaimLedgerStore:
    """Durable claim ledger beside the MVP report and transcript."""

    def __init__(self, path: str | Path, *, root_hypothesis: str) -> None:
        self.path = Path(path).resolve()
        self.root_hypothesis = root_hypothesis.strip()
        if not self.root_hypothesis:
            raise ValueError("root hypothesis cannot be empty")
        self._ledger = self._load_or_create()

    @property
    def ledger(self) -> MVPClaimLedger:
        return self._ledger

    def _load_or_create(self) -> MVPClaimLedger:
        if self.path.exists():
            ledger = MVPClaimLedger.model_validate_json(self.path.read_text(encoding="utf-8"))
            if ledger.root_hypothesis != self.root_hypothesis:
                raise ValueError("claim ledger belongs to a different root hypothesis")
            return ledger
        root = MVPClaim(
            id=ROOT_CLAIM_ID,
            statement=self.root_hypothesis,
            kind=ClaimKind.SCIENTIFIC,
            relation=ClaimRelation.ROOT,
            parent_id=None,
            status=ClaimDisposition.OPEN,
            rationale="Immutable root hypothesis supplied by the campaign operator.",
            repair=None,
            evidence_contracts=(),
            evidence=(),
            closed_reason=None,
            decisive_contract_version=None,
            created_iteration=0,
            updated_iteration=0,
        )
        ledger = MVPClaimLedger(root_hypothesis=self.root_hypothesis, claims=(root,))
        self._persist(ledger)
        return ledger

    def _persist(self, ledger: MVPClaimLedger) -> None:
        atomic_write_text(self.path, ledger.model_dump_json(indent=2) + "\n", fsync=False)

    def _replace_claim(self, claim: MVPClaim) -> MVPClaimLedger:
        claims = [existing for existing in self._ledger.claims if existing.id != claim.id]
        claims.append(claim)
        claims.sort(key=lambda item: (item.created_iteration, item.id))
        self._ledger = MVPClaimLedger(
            root_hypothesis=self.root_hypothesis,
            claims=tuple(claims),
        )
        self._persist(self._ledger)
        return self._ledger

    def register(
        self,
        *,
        claim_id: str,
        statement: str,
        kind: ClaimKind,
        relation: ClaimRelation,
        parent_id: str,
        rationale: str,
        repair: ClaimRepairContext | None = None,
        iteration: int,
    ) -> dict[str, Any]:
        normalized_id, normalized_parent = validate_register_claim(
            self._ledger.by_id(),
            claim_id=claim_id,
            statement=statement,
            kind=kind,
            relation=relation,
            parent_id=parent_id,
            repair=repair,
        )
        claim = MVPClaim(
            id=normalized_id,
            statement=statement,
            kind=kind,
            relation=relation,
            parent_id=normalized_parent,
            status=ClaimDisposition.OPEN,
            rationale=rationale,
            repair=repair,
            evidence_contracts=(),
            evidence=(),
            closed_reason=None,
            decisive_contract_version=None,
            created_iteration=iteration,
            updated_iteration=iteration,
        )
        ledger = self._replace_claim(claim)
        return {
            "registered": claim.model_dump(mode="json"),
            "claim_ledger": ledger.compact_summary(),
        }

    def register_evidence_contract(
        self,
        *,
        claim_id: str,
        observable: str,
        expected_outcomes: str,
        decision_rule: str,
        required_observation: str,
        uncertainty_criterion: str,
        inconclusive_conditions: str,
        evidence_purpose: EvidencePurpose = EvidencePurpose.CLAIM_DECISION,
        validation_checks: tuple[ClaimEvidenceValidationCheck, ...] = (),
        execution_binding: ClaimExecutionBinding | None = None,
        additional_execution_bindings: tuple[ClaimExecutionBinding, ...] = (),
        iteration: int,
    ) -> dict[str, Any]:
        normalized_id = claim_id.strip().casefold()
        existing = self._ledger.by_id()
        if normalized_id not in existing:
            raise ValueError(f"unknown claim_id: {normalized_id}")
        claim = existing[normalized_id]
        validate_register_contract(
            claim,
            evidence_purpose=evidence_purpose,
            validation_checks=validation_checks,
            execution_binding=execution_binding,
            additional_execution_bindings=additional_execution_bindings,
        )
        contract = ClaimEvidenceContract(
            version=len(claim.evidence_contracts) + 1,
            evidence_purpose=evidence_purpose,
            observable=observable,
            expected_outcomes=expected_outcomes,
            decision_rule=decision_rule,
            required_observation=required_observation,
            uncertainty_criterion=uncertainty_criterion,
            inconclusive_conditions=inconclusive_conditions,
            validation_checks=validation_checks,
            execution_binding=execution_binding,
            additional_execution_bindings=additional_execution_bindings,
            registered_iteration=iteration,
        )
        updated = claim.model_copy(
            update={
                "evidence_contracts": claim.evidence_contracts + (contract,),
                "updated_iteration": iteration,
            }
        )
        ledger = self._replace_claim(updated)
        result: dict[str, Any] = {
            "registered_evidence_contract": contract.model_dump(mode="json"),
            "claim_ledger": ledger.compact_summary(),
        }
        if claim.evidence:
            allowed_dispositions = (
                "supported or falsified"
                if evidence_purpose == EvidencePurpose.CLAIM_DECISION
                else "contract-backed unresolved or instrument-limited"
            )
            result["adaptive_contract_warning"] = (
                "This contract was registered after evidence was already linked. "
                "Only evidence generated under this contract can justify a new "
                f"{allowed_dispositions} disposition."
            )
        return result

    @staticmethod
    def _claim_decision_attempt_evidence(claim: MVPClaim) -> tuple[ClaimEvidenceLink, ...]:
        return claim_decision_attempt_evidence(claim)

    @staticmethod
    def _evaluate_validation_checks(
        checks: tuple[ClaimEvidenceValidationCheck, ...],
        *,
        evidence_document: Any | None,
        evidence_document_error: str | None,
    ) -> tuple[bool | None, tuple[ClaimEvidenceValidationResult, ...]]:
        return evaluate_validation_checks(
            checks,
            evidence_document=evidence_document,
            evidence_document_error=evidence_document_error,
        )

    @staticmethod
    def _qualifying_contract_evidence(
        claim: MVPClaim,
        *,
        contract_version: int,
    ) -> tuple[ClaimEvidenceLink, ...]:
        return qualifying_contract_evidence(claim, contract_version=contract_version)

    def _validate_commissioning_claim(
        self,
        *,
        scientific_claim: MVPClaim,
        commissioning_claim_id: str | None,
        scientific_provenance: ClaimEvidenceProvenance,
    ) -> str:
        return validate_commissioning_claim(
            self._ledger.by_id(),
            scientific_claim=scientific_claim,
            commissioning_claim_id=commissioning_claim_id,
            scientific_provenance=scientific_provenance,
        )

    @staticmethod
    def _matching_execution_binding(
        contract: ClaimEvidenceContract,
        *,
        capability: str | None,
        program_path: str | None,
        program_sha256: str | None,
        argv: tuple[str, ...],
        instrument: bool,
    ) -> tuple[int, ClaimExecutionBinding] | None:
        return matching_execution_binding(
            contract,
            capability=capability,
            program_path=program_path,
            program_sha256=program_sha256,
            argv=argv,
            instrument=instrument,
        )

    def _seal_scientific_execution_binding(
        self,
        *,
        claim: MVPClaim,
        binding_index: int,
        program_sha256: str,
        iteration: int,
    ) -> MVPClaim:
        updated = build_sealed_scientific_claim(
            claim=claim,
            binding_index=binding_index,
            program_sha256=program_sha256,
            iteration=iteration,
        )
        if updated is not claim:
            self._replace_claim(updated)
        return updated

    def validate_capability_execution(
        self,
        *,
        claim_id: str,
        capability: str,
        argv: tuple[str, ...],
        program_sha256: str | None,
        iteration: int,
    ) -> str | None:
        """Validate stage ordering before a capability can create side effects."""
        validated_id, pending_claim = preflight_capability_execution(
            self._ledger.by_id(),
            claim_id=claim_id,
            capability=capability,
            argv=argv,
            program_sha256=program_sha256,
            iteration=iteration,
        )
        if pending_claim is not None:
            self._replace_claim(pending_claim)
        return validated_id

    def link_evidence(
        self,
        *,
        claim_id: str,
        path: str,
        note: str,
        observation_sufficient: bool,
        observation_note: str,
        provenance: ClaimEvidenceProvenance,
        commissioning_claim_id: str | None = None,
        evidence_document: Any | None = None,
        evidence_document_error: str | None = None,
        iteration: int,
    ) -> dict[str, Any]:
        normalized_id = claim_id.strip().casefold()
        existing = self._ledger.by_id()
        if normalized_id not in existing:
            raise ValueError(f"unknown claim_id: {normalized_id}")
        claim = existing[normalized_id]
        if claim.status != ClaimDisposition.OPEN:
            raise ValueError(f"claim is already closed: {normalized_id}")
        contract = claim.evidence_contracts[-1] if claim.evidence_contracts else None
        contract_version = contract.version if contract is not None else None
        validation_passed, validation_results = self._evaluate_validation_checks(
            contract.validation_checks if contract is not None else (),
            evidence_document=evidence_document,
            evidence_document_error=evidence_document_error,
        )
        if observation_sufficient:
            commissioning_claim_id = self._validate_sufficient_evidence(
                claim=claim,
                claim_id=normalized_id,
                contract=contract,
                provenance=provenance,
                validation_passed=validation_passed,
                validation_results=validation_results,
                commissioning_claim_id=commissioning_claim_id,
            )
        link = ClaimEvidenceLink(
            path=path,
            note=note,
            iteration=iteration,
            contract_version=contract_version,
            observation_sufficient=observation_sufficient,
            observation_note=observation_note,
            validation_passed=validation_passed,
            validation_results=validation_results,
            commissioning_claim_id=commissioning_claim_id,
            provenance=provenance,
        )
        updated = claim.model_copy(
            update={
                "evidence": claim.evidence + (link,),
                "updated_iteration": iteration,
            }
        )
        ledger = self._replace_claim(updated)
        return {
            "updated": updated.model_dump(mode="json"),
            "artifact_exists": True,
            "artifact_provenance": provenance.model_dump(mode="json"),
            "claim_ledger": ledger.compact_summary(),
        }

    def _validate_sufficient_evidence(
        self,
        *,
        claim: MVPClaim,
        claim_id: str,
        contract: ClaimEvidenceContract | None,
        provenance: ClaimEvidenceProvenance,
        validation_passed: bool | None,
        validation_results: tuple[ClaimEvidenceValidationResult, ...],
        commissioning_claim_id: str | None,
    ) -> str | None:
        if contract is None:
            raise ValueError(
                f"cannot mark evidence sufficient for {claim_id} without a "
                "prospective evidence contract"
            )
        if (
            provenance.action in {"run_python", "run_capability", "author_and_run_capability"}
            and provenance.execution_succeeded is not True
        ):
            label = "capability execution" if provenance.capability is not None else "execution"
            raise ValueError(
                "cannot mark execution-generated evidence sufficient unless "
                f"the runner witnessed a successful {label} "
                "(return code zero, no timeout, and no workspace-limit termination)"
            )
        if not provenance.evidence_eligible:
            raise ValueError(
                "cannot mark a workbench artifact or a derived artifact sufficient "
                "when it or one of its declared inputs is not evidence eligible; "
                "freeze and promote the program through prospective commissioning, "
                "then generate a fresh evidence-stage artifact. For a derived "
                "analyzer, declare every file beneath each argv input directory "
                "(including sidecars) or stage a provenance-tracked flat input; "
                "for a child claim, use an instrument_of analyzer claim parented "
                "to that child"
            )
        if (
            not provenance.tracked
            or provenance.generated_iteration is None
            or provenance.generated_iteration <= contract.registered_iteration
        ):
            raise ValueError(
                "cannot mark evidence sufficient unless it is provenance-tracked "
                "and generated after the active contract"
            )
        if contract.validation_checks and validation_passed is not True:
            failures = [result.json_path for result in validation_results if not result.passed]
            raise ValueError(
                "cannot mark evidence sufficient: machine-checkable validation "
                f"failed for {failures}"
            )
        if (
            contract.all_execution_bindings()
            and self._matching_execution_binding(
                contract,
                capability=provenance.capability,
                program_path=provenance.program_path,
                program_sha256=provenance.program_sha256,
                argv=provenance.command_argv,
                instrument=claim.kind == ClaimKind.INSTRUMENT,
            )
            is None
        ):
            raise ValueError(
                "cannot mark evidence sufficient: artifact provenance does not "
                "match a prospectively authorized evidence command in the "
                "execution_binding pipeline"
            )
        if (
            claim.kind == ClaimKind.INSTRUMENT
            and claim.relation == ClaimRelation.INSTRUMENT_OF
            and provenance.capability is not None
            and provenance.execution_succeeded is not True
        ):
            raise ValueError(
                "cannot mark commissioning evidence sufficient unless the "
                "runner witnessed a successful capability execution (return code "
                "zero, no timeout, and no workspace-limit termination)"
            )
        if claim.kind == ClaimKind.SCIENTIFIC and provenance.capability is not None:
            return self._validate_commissioning_claim(
                scientific_claim=claim,
                commissioning_claim_id=commissioning_claim_id,
                scientific_provenance=provenance,
            )
        return commissioning_claim_id

    def validate_evidentiary_disposition(
        self,
        *,
        claim_id: str,
        status: ClaimDisposition,
        contract_version: int | None = None,
    ) -> int:
        """Validate a contract-backed closure without mutating the claim ledger."""

        return validate_evidentiary_disposition(
            self._ledger.by_id(),
            claim_id=claim_id,
            status=status,
            contract_version=contract_version,
        )

    def _contract_satisfying_evidence(
        self,
        claim: MVPClaim,
        *,
        contract_version: int,
    ) -> tuple[ClaimEvidenceLink, ...]:
        return contract_satisfying_evidence(
            self._ledger.by_id(),
            claim,
            contract_version=contract_version,
        )

    def close(
        self,
        *,
        claim_id: str,
        status: ClaimDisposition,
        reason: str,
        contract_version: int | None = None,
        iteration: int,
    ) -> dict[str, Any]:
        normalized_id = claim_id.strip().casefold()
        if status == ClaimDisposition.OPEN:
            raise ValueError("close_claim requires a non-open disposition")
        existing = self._ledger.by_id()
        if normalized_id not in existing:
            raise ValueError(f"unknown claim_id: {normalized_id}")
        claim = existing[normalized_id]
        if claim.status != ClaimDisposition.OPEN:
            raise ValueError(f"claim is already closed: {normalized_id}")
        contract_backed_statuses = {
            ClaimDisposition.SUPPORTED,
            ClaimDisposition.FALSIFIED,
            ClaimDisposition.INSTRUMENT_LIMITED,
            ClaimDisposition.UNRESOLVED,
        }
        selected_contract_version: int | None = None
        if status in {ClaimDisposition.SUPPORTED, ClaimDisposition.FALSIFIED} or (
            status in {ClaimDisposition.INSTRUMENT_LIMITED, ClaimDisposition.UNRESOLVED}
            and contract_version is not None
        ):
            selected_contract_version = self.validate_evidentiary_disposition(
                claim_id=normalized_id,
                status=status,
                contract_version=contract_version,
            )
        elif contract_version is not None:
            raise ValueError(
                f"contract_version is not valid for status={status.value}; "
                "contract-backed closure is limited to supported, falsified, "
                "instrument_limited, or unresolved"
            )
        updated = MVPClaim(
            id=claim.id,
            statement=claim.statement,
            kind=claim.kind,
            relation=claim.relation,
            parent_id=claim.parent_id,
            status=status,
            rationale=claim.rationale,
            repair=claim.repair,
            evidence_contracts=claim.evidence_contracts,
            evidence=claim.evidence,
            closed_reason=reason,
            decisive_contract_version=selected_contract_version,
            created_iteration=claim.created_iteration,
            updated_iteration=iteration,
        )
        ledger = self._replace_claim(updated)
        result: dict[str, Any] = {
            "closed": updated.model_dump(mode="json"),
            "claim_ledger": ledger.compact_summary(),
        }
        if status in contract_backed_statuses and selected_contract_version is not None:
            result["decisive_contract_version"] = selected_contract_version
        if not claim.evidence and normalized_id != ROOT_CLAIM_ID:
            result["evidence_warning"] = (
                f"closed {normalized_id} with status={status.value} and no linked evidence; "
                "prefer link_claim_evidence before close_claim when workspace "
                "artifacts exist"
            )
        return result

    def list_claims(self) -> dict[str, Any]:
        return {
            "claim_ledger": self._ledger.compact_summary(max_claims=200),
            "claims": [claim.model_dump(mode="json") for claim in self._ledger.claims],
        }

    def snapshot(self) -> dict[str, Any]:
        return json.loads(self._ledger.model_dump_json())
