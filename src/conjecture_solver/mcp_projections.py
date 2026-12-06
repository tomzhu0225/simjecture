"""Bounded snapshot and claim projections for the Simjecture MCP bridge."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from typing import Any

from .mcp_types import (
    DEFAULT_CLAIM_PAGE_SIZE,
    MAX_CLAIM_PAGE_SIZE,
    MAX_CLAIM_SUMMARY_STATEMENT_CHARS,
    MAX_FULL_CLAIMS,
    MAX_RESULT_STRING_CHARS,
    MAX_ROLE_CLAIMS,
    MAX_ROLE_CONTRACTS,
    MAX_ROLE_EVIDENCE,
    MAX_ROLE_NOTE_CHARS,
    MAX_ROLE_VALIDATION_RESULTS,
    MAX_SNAPSHOT_ARTIFACTS,
    MAX_SNAPSHOT_CLAIM_STATEMENT_CHARS,
    MAX_SNAPSHOT_HYPOTHESIS_CHARS,
    MAX_SNAPSHOT_INSTRUCTION_CHARS,
    MAX_SNAPSHOT_JOBS,
    MAX_SNAPSHOT_LITERATURE_SOURCES,
    MAX_SNAPSHOT_REPAIR_TEXT_CHARS,
    MCPBridgeError,
    MCPInputError,
    _dumps_json,
    _jsonable,
)


def _clip_text(value: Any, maximum: int) -> tuple[str, bool, str]:
    text = "" if value is None else str(value)
    truncated = len(text) > maximum
    return (
        text[:maximum] + "..." if truncated else text,
        truncated,
        hashlib.sha256(text.encode()).hexdigest(),
    )


def _snapshot_repair(repair: Any) -> dict[str, Any] | None:
    if not isinstance(repair, Mapping):
        return None
    raw_paths = repair.get("counterexample_paths")
    projected: dict[str, Any] = {
        "counterexample_paths": list(raw_paths)[-8:] if isinstance(raw_paths, list) else [],
    }
    for key in ("accommodation", "semantic_change", "falsification_condition"):
        text, truncated, digest = _clip_text(
            repair.get(key),
            MAX_SNAPSHOT_REPAIR_TEXT_CHARS,
        )
        projected[key] = text
        projected[f"{key}_truncated"] = truncated
        projected[f"{key}_sha256"] = digest
    return projected


def _snapshot_claim_ledger(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    raw_claims = value.get("claims")
    claims = raw_claims if isinstance(raw_claims, list) else []
    projected = []
    for claim in claims:
        if not isinstance(claim, Mapping):
            continue
        statement, truncated, digest = _clip_text(
            claim.get("statement"),
            MAX_SNAPSHOT_CLAIM_STATEMENT_CHARS,
        )
        projected.append(
            {
                "id": claim.get("id"),
                "kind": claim.get("kind"),
                "relation": claim.get("relation"),
                "parent_id": claim.get("parent_id"),
                "status": claim.get("status"),
                "statement": statement,
                "statement_truncated": truncated,
                "statement_sha256": digest,
                "repair": _snapshot_repair(claim.get("repair")),
                "evidence_contract_count": claim.get("evidence_contract_count", 0),
                "evidence_count": claim.get("evidence_count", 0),
                "decisive_contract_version": claim.get("decisive_contract_version"),
            }
        )
    return {
        "schema_version": value.get("schema_version"),
        "claim_count": value.get("claim_count", len(projected)),
        "open_count": value.get("open_count"),
        "claims": projected,
    }


def _snapshot_guided_commissioning(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    description, description_truncated, description_sha256 = _clip_text(
        value.get("description"),
        512,
    )
    validation, validation_truncated, validation_sha256 = _clip_text(
        value.get("operator_validation"),
        512,
    )
    files = value.get("files")
    return {
        "available": value.get("available"),
        "schema_version": value.get("schema_version"),
        "name": value.get("name"),
        "description": description,
        "description_truncated": description_truncated,
        "description_sha256": description_sha256,
        "capability": value.get("capability"),
        "program_path": value.get("program_path"),
        "validation_summary_path": value.get("validation_summary_path"),
        "operator_validation": validation,
        "operator_validation_truncated": validation_truncated,
        "operator_validation_sha256": validation_sha256,
        "file_count": len(files) if isinstance(files, list) else 0,
        "files": [
            {
                "path": item.get("path"),
                "bytes": item.get("bytes"),
                "sha256": item.get("sha256"),
            }
            for item in (files or [])
            if isinstance(item, Mapping)
        ],
        "package_sha256": value.get("package_sha256"),
    }


def _snapshot_artifacts(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    raw_artifacts = value.get("artifacts")
    items = list(raw_artifacts.items()) if isinstance(raw_artifacts, Mapping) else []
    selected = items[-MAX_SNAPSHOT_ARTIFACTS:]
    return {
        "schema_version": value.get("schema_version"),
        "artifact_count": value.get("artifact_count", len(items)),
        "artifacts_truncated": value.get("artifacts_truncated") is True
        or len(items) > len(selected),
        "artifacts": {
            str(path): {
                "bytes": record.get("bytes"),
                "active_claim_id": record.get("active_claim_id"),
                "evidence_candidate": record.get("evidence_candidate"),
                "evidence_eligible": record.get("evidence_eligible"),
                "execution_succeeded": record.get("execution_succeeded"),
                "execution_stage": record.get("execution_stage"),
                "capability": record.get("capability"),
                "program_path": record.get("program_path"),
                "program_sha256": record.get("program_sha256"),
                "operation_id": record.get("operation_id"),
                "job_id": record.get("job_id"),
                "job_status": record.get("job_status"),
                "input_artifacts_declared": record.get("input_artifacts_declared"),
                "input_artifact_count": len(record.get("input_artifacts") or ()),
                "input_lineage_eligible": record.get("input_lineage_eligible"),
                "input_lineage_issues": list(record.get("input_lineage_issues") or ())[:5],
                "argv_input_coverage_eligible": record.get("argv_input_coverage_eligible"),
                "argv_input_coverage_issues": list(record.get("argv_input_coverage_issues") or ())[
                    :5
                ],
            }
            for path, record in selected
            if isinstance(record, Mapping)
        },
    }


def _snapshot_literature_search(search: Any) -> dict[str, Any] | None:
    if not isinstance(search, Mapping):
        return None
    query, query_truncated, query_sha256 = _clip_text(search.get("query"), 256)
    purpose, purpose_truncated, purpose_sha256 = _clip_text(search.get("purpose"), 384)
    raw_sources = search.get("sources")
    sources = raw_sources if isinstance(raw_sources, list) else []
    selected_sources = sources[:MAX_SNAPSHOT_LITERATURE_SOURCES]
    return {
        "id": search.get("id"),
        "query": query,
        "query_truncated": query_truncated,
        "query_sha256": query_sha256,
        "purpose": purpose,
        "purpose_truncated": purpose_truncated,
        "purpose_sha256": purpose_sha256,
        "status": search.get("status"),
        "provider_status": search.get("provider_status"),
        "errors": search.get("errors"),
        "searched_at": search.get("searched_at"),
        "scientific_evidence_eligible": search.get("scientific_evidence_eligible"),
        "source_count": search.get("source_count", len(sources)),
        "sources_truncated": len(sources) > len(selected_sources),
        "sources": [
            {
                "id": source.get("id"),
                "kind": source.get("kind"),
                "provider": source.get("provider"),
                "title": _clip_text(source.get("title"), 160)[0],
                "publication_year": source.get("publication_year"),
                "doi": source.get("doi"),
                "url": source.get("url"),
            }
            for source in selected_sources
            if isinstance(source, Mapping)
        ],
    }


def _snapshot_jobs(value: Any) -> tuple[list[dict[str, Any]], bool]:
    jobs = value if isinstance(value, list) else []
    active_statuses = {"queued", "running", "cancel_requested", "outcome_unknown"}
    active = [
        job for job in jobs if isinstance(job, Mapping) and job.get("status") in active_statuses
    ]
    terminal_slots = max(0, MAX_SNAPSHOT_JOBS - len(active))
    terminal = [job for job in jobs if isinstance(job, Mapping) and job not in active]
    selected = active + (terminal[-terminal_slots:] if terminal_slots else [])
    return (
        [
            {
                "job_id": job.get("job_id"),
                "operation_id": job.get("operation_id"),
                "status": job.get("status"),
                "created_at": job.get("created_at"),
                "updated_at": job.get("updated_at"),
                "cancellation_requested_at": job.get("cancellation_requested_at"),
            }
            for job in selected
        ],
        len(jobs) > len(selected),
    )


def _project_snapshot(value: Any, query: Mapping[str, Any]) -> Any:
    """Return a stable campaign overview without duplicating bulky receipts."""

    if not isinstance(value, Mapping):
        raise MCPBridgeError("CampaignKernel returned an invalid snapshot")
    view = query.get("view", "summary")
    if view == "full" or "hypothesis" not in value:
        return value
    raw_manifest = value.get("manifest")
    manifest: Mapping[str, Any] = raw_manifest if isinstance(raw_manifest, Mapping) else {}
    instruction = manifest.get("campaign_instruction")
    if view == "instruction":
        text, truncated, digest = _clip_text(instruction, MAX_RESULT_STRING_CHARS)
        return {
            "view": "instruction",
            "campaign_instruction": text,
            "campaign_instruction_truncated": truncated,
            "campaign_instruction_sha256": digest,
        }

    hypothesis, hypothesis_truncated, hypothesis_sha256 = _clip_text(
        value.get("hypothesis"),
        MAX_SNAPSHOT_HYPOTHESIS_CHARS,
    )
    instruction_text, instruction_truncated, instruction_sha256 = _clip_text(
        instruction,
        MAX_SNAPSHOT_INSTRUCTION_CHARS,
    )
    raw_searches = value.get("literature_searches")
    searches = raw_searches if isinstance(raw_searches, list) else []
    projected_searches = [
        projected
        for search in searches
        if (projected := _snapshot_literature_search(search)) is not None
    ]
    jobs, jobs_projected_truncated = _snapshot_jobs(value.get("jobs"))
    return {
        "view": "summary",
        "hypothesis": hypothesis,
        "hypothesis_truncated": hypothesis_truncated,
        "hypothesis_sha256": hypothesis_sha256,
        "manifest": {
            "schema_version": manifest.get("schema_version"),
            "campaign_instruction": instruction_text,
            "campaign_instruction_truncated": instruction_truncated,
            "campaign_instruction_sha256": instruction_sha256,
            "config": manifest.get("config"),
            "guided_commissioning": _snapshot_guided_commissioning(
                manifest.get("guided_commissioning")
            ),
            "claim_ledger_schema_version": manifest.get("claim_ledger_schema_version"),
            "literature_search": manifest.get("literature_search"),
            "system_prompt_profile": manifest.get("system_prompt_profile"),
            "system_prompt_sha256": manifest.get("system_prompt_sha256"),
        },
        "claim_ledger": _snapshot_claim_ledger(value.get("claim_ledger")),
        "skill_hashes": value.get("skill_hashes"),
        "capability_hashes": value.get("capability_hashes"),
        "artifact_provenance": _snapshot_artifacts(value.get("artifact_provenance")),
        "literature_search_count": value.get("literature_search_count", len(searches)),
        "literature_searches_truncated": value.get("literature_searches_truncated") is True,
        "literature_searches": projected_searches,
        "job_count": value.get("job_count"),
        "jobs_truncated": value.get("jobs_truncated") is True or jobs_projected_truncated,
        "jobs": jobs,
        "budget": value.get("budget"),
    }


def _claim_summary(claim: Mapping[str, Any]) -> dict[str, Any]:
    contracts = claim.get("evidence_contracts")
    evidence = claim.get("evidence")
    statement = str(claim.get("statement", ""))
    statement_truncated = len(statement) > MAX_CLAIM_SUMMARY_STATEMENT_CHARS
    return {
        "id": claim.get("id"),
        "statement": (
            statement[:MAX_CLAIM_SUMMARY_STATEMENT_CHARS] + "..."
            if statement_truncated
            else statement
        ),
        "statement_truncated": statement_truncated,
        "statement_sha256": hashlib.sha256(statement.encode()).hexdigest(),
        "kind": claim.get("kind"),
        "relation": claim.get("relation"),
        "parent_id": claim.get("parent_id"),
        "status": claim.get("status"),
        "evidence_contract_count": len(contracts) if isinstance(contracts, list) else 0,
        "evidence_count": len(evidence) if isinstance(evidence, list) else 0,
        "decisive_contract_version": claim.get("decisive_contract_version"),
        "updated_iteration": claim.get("updated_iteration"),
    }


def _tail_with_decisive_contract(
    contracts: list[Any],
    decisive_version: Any,
    *,
    maximum: int = MAX_ROLE_CONTRACTS,
) -> tuple[list[Any], bool]:
    """Keep the active contract tail and any older decisive contract."""

    if len(contracts) <= maximum:
        return contracts, False
    selected = list(contracts[-maximum:])
    if isinstance(decisive_version, int) and not isinstance(decisive_version, bool):
        decisive = next(
            (
                contract
                for contract in contracts
                if isinstance(contract, Mapping) and contract.get("version") == decisive_version
            ),
            None,
        )
        if decisive is not None and decisive not in selected:
            selected[0] = decisive
    return selected, True


def _clip_role_text(value: Any, maximum: int = MAX_ROLE_NOTE_CHARS) -> str | None:
    if value is None:
        return None
    text = str(value)
    if len(text) <= maximum:
        return text
    return text[:maximum] + "..."


def _evidence_execution_failed(evidence: Mapping[str, Any]) -> bool:
    raw_provenance = evidence.get("provenance")
    provenance: Mapping[str, Any] = raw_provenance if isinstance(raw_provenance, Mapping) else {}
    return bool(
        evidence.get("validation_passed") is False
        or provenance.get("execution_succeeded") is False
        or provenance.get("execution_timed_out") is True
        or provenance.get("execution_workspace_exceeded") is True
        or provenance.get("job_status") in {"failed", "cancelled", "outcome_unknown"}
    )


def _select_role_evidence(
    evidence: list[Mapping[str, Any]],
    *,
    decisive_contract_version: Any,
    maximum: int = MAX_ROLE_EVIDENCE,
) -> tuple[list[Mapping[str, Any]], dict[str, int]]:
    """Select a bounded, chronologically ordered and outcome-balanced view."""

    categories = {
        "decisive": [
            index
            for index, item in enumerate(evidence)
            if decisive_contract_version is not None
            and item.get("contract_version") == decisive_contract_version
            and item.get("observation_sufficient") is True
        ],
        "sufficient": [
            index
            for index, item in enumerate(evidence)
            if item.get("observation_sufficient") is True
        ],
        "non_sufficient": [
            index
            for index, item in enumerate(evidence)
            if item.get("observation_sufficient") is not True
        ],
        "failed": [
            index for index, item in enumerate(evidence) if _evidence_execution_failed(item)
        ],
    }
    selected: set[int] = set()
    # Preserve the newest representative of every semantically important
    # category before filling the remaining budget from the chronological tail.
    for name in ("decisive", "sufficient", "failed", "non_sufficient"):
        if len(selected) >= maximum:
            break
        if categories[name]:
            selected.add(categories[name][-1])
    if evidence and len(selected) < maximum:
        selected.add(len(evidence) - 1)
    for index in range(len(evidence) - 1, -1, -1):
        if len(selected) >= maximum:
            break
        selected.add(index)

    selected_indices = sorted(selected)
    selected_evidence = [evidence[index] for index in selected_indices]
    counts: dict[str, int] = {
        "selected": len(selected_indices),
        "omitted": len(evidence) - len(selected_indices),
    }
    for name, indices in categories.items():
        retained = sum(index in selected for index in indices)
        counts[f"{name}_omitted"] = len(indices) - retained
    return selected_evidence, counts


def _extract_validation_results(value: Any) -> list[Mapping[str, Any]]:
    return [item for item in value if isinstance(item, Mapping)] if isinstance(value, list) else []


def _validation_results_sha256(raw: list[Mapping[str, Any]]) -> str:
    canonical = json.dumps(raw, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _compact_validation_results(
    value: Any,
    *,
    maximum: int = MAX_ROLE_VALIDATION_RESULTS,
    precomputed_sha256: str | None = None,
) -> dict[str, Any]:
    raw = _extract_validation_results(value)
    failed = [index for index, item in enumerate(raw) if item.get("passed") is False]
    selected: set[int] = set(failed[-maximum:]) if maximum else set()
    for index in range(len(raw) - 1, -1, -1):
        if len(selected) >= maximum:
            break
        selected.add(index)
    projected = []
    for index in sorted(selected):
        item = raw[index]
        projected.append(
            {
                key: (_clip_role_text(item.get(key)) if key == "error" else item.get(key))
                for key in (
                    "aspect",
                    "json_path",
                    "expected_value",
                    "actual_value",
                    "passed",
                    "error",
                )
                if key in item
            }
        )
    digest = (
        precomputed_sha256 if precomputed_sha256 is not None else _validation_results_sha256(raw)
    )
    return {
        "validation_results": projected,
        "validation_result_count": len(raw),
        "validation_results_omitted_count": len(raw) - len(projected),
        "validation_results_sha256": digest,
    }


def _clamped_validation_limits(max_validation_count: int) -> tuple[int, ...]:
    """Clamp and deduplicate candidate validation limits against actual size."""

    seen: set[int] = set()
    ordered: list[int] = []
    for limit in (MAX_ROLE_VALIDATION_RESULTS, 4, 2, 1, 0):
        effective = min(limit, max_validation_count)
        if effective not in seen:
            seen.add(effective)
            ordered.append(effective)
    return tuple(ordered)


def _role_evidence(
    evidence: Mapping[str, Any],
    *,
    maximum_validation_results: int = MAX_ROLE_VALIDATION_RESULTS,
    validation_results_sha256: str | None = None,
) -> dict[str, Any]:
    raw_provenance = evidence.get("provenance")
    provenance: dict[str, Any] | None
    if isinstance(raw_provenance, Mapping):
        input_artifacts = raw_provenance.get("input_artifacts")
        provenance = {
            key: raw_provenance.get(key)
            for key in (
                "sha256",
                "bytes",
                "tracked",
                "evidence_eligible",
                "execution_succeeded",
                "execution_returncode",
                "execution_timed_out",
                "execution_workspace_exceeded",
                "execution_stage",
                "capability",
                "command_argv",
                "program_path",
                "program_sha256",
                "operation_id",
                "job_id",
                "job_status",
                "generated_iteration",
                "input_artifacts_declared",
                "input_lineage_eligible",
                "input_lineage_issues",
                "argv_input_coverage_eligible",
                "argv_input_coverage_issues",
            )
            if key in raw_provenance
        }
        provenance["input_artifact_count"] = (
            len(input_artifacts) if isinstance(input_artifacts, list) else 0
        )
        lineage_issues = provenance.get("input_lineage_issues")
        if isinstance(lineage_issues, list):
            provenance["input_lineage_issues"] = lineage_issues[:5]
        coverage_issues = provenance.get("argv_input_coverage_issues")
        if isinstance(coverage_issues, list):
            provenance["argv_input_coverage_issues"] = coverage_issues[:5]
    else:
        provenance = None
    projected: dict[str, Any] = {
        "path": evidence.get("path"),
        "note": _clip_role_text(evidence.get("note")),
        "contract_version": evidence.get("contract_version"),
        "observation_sufficient": evidence.get("observation_sufficient"),
        "observation_note": _clip_role_text(evidence.get("observation_note")),
        "commissioning_claim_id": evidence.get("commissioning_claim_id"),
        "validation_passed": evidence.get("validation_passed"),
        "iteration": evidence.get("iteration"),
        "provenance": provenance,
    }
    projected.update(
        _compact_validation_results(
            evidence.get("validation_results"),
            maximum=maximum_validation_results,
            precomputed_sha256=validation_results_sha256,
        )
    )
    return projected


def _build_role_claim(
    claim: Mapping[str, Any],
    *,
    total_contracts: int,
    selected_contracts: list[Any],
    contracts_truncated: bool,
    total_evidence: int,
    selected_evidence: list[Mapping[str, Any]],
    evidence_selection: Mapping[str, int],
    maximum_validation_results: int,
    validation_sha256_cache: Mapping[int, str] | None = None,
) -> dict[str, Any]:
    return {
        "id": claim.get("id"),
        "statement": claim.get("statement"),
        "kind": claim.get("kind"),
        "relation": claim.get("relation"),
        "parent_id": claim.get("parent_id"),
        "status": claim.get("status"),
        "rationale": claim.get("rationale"),
        "repair": claim.get("repair"),
        "closed_reason": claim.get("closed_reason"),
        "decisive_contract_version": claim.get("decisive_contract_version"),
        "created_iteration": claim.get("created_iteration"),
        "updated_iteration": claim.get("updated_iteration"),
        "evidence_contract_count": total_contracts,
        "evidence_contracts_truncated": contracts_truncated,
        "evidence_contracts": selected_contracts,
        "evidence_count": total_evidence,
        "evidence_truncated": evidence_selection["omitted"] > 0,
        "evidence_omitted_count": evidence_selection["omitted"],
        "evidence_selection_omissions": {
            key.removesuffix("_omitted"): value
            for key, value in evidence_selection.items()
            if key.endswith("_omitted") and key != "omitted"
        },
        "evidence": [
            _role_evidence(
                item,
                maximum_validation_results=maximum_validation_results,
                validation_results_sha256=(
                    validation_sha256_cache.get(id(item))
                    if validation_sha256_cache is not None
                    else None
                ),
            )
            for item in selected_evidence
            if isinstance(item, Mapping)
        ],
    }


def _claim_role_view(
    claim: Mapping[str, Any],
    *,
    maximum_contracts: int = MAX_ROLE_CONTRACTS,
    maximum_evidence: int = MAX_ROLE_EVIDENCE,
    maximum_validation_results: int = MAX_ROLE_VALIDATION_RESULTS,
    validation_sha256_cache: Mapping[int, str] | None = None,
) -> dict[str, Any]:
    raw_contracts = claim.get("evidence_contracts")
    contracts = list(raw_contracts) if isinstance(raw_contracts, list) else []
    selected_contracts, contracts_truncated = _tail_with_decisive_contract(
        contracts,
        claim.get("decisive_contract_version"),
        maximum=maximum_contracts,
    )
    raw_evidence = claim.get("evidence")
    evidence = (
        [item for item in raw_evidence if isinstance(item, Mapping)]
        if isinstance(raw_evidence, list)
        else []
    )
    selected_evidence, evidence_selection = _select_role_evidence(
        evidence,
        decisive_contract_version=claim.get("decisive_contract_version"),
        maximum=maximum_evidence,
    )
    return _build_role_claim(
        claim,
        total_contracts=len(contracts),
        selected_contracts=selected_contracts,
        contracts_truncated=contracts_truncated,
        total_evidence=len(evidence),
        selected_evidence=selected_evidence,
        evidence_selection=evidence_selection,
        maximum_validation_results=maximum_validation_results,
        validation_sha256_cache=validation_sha256_cache,
    )


def _project_role_claims(
    page: list[Mapping[str, Any]],
    result_with: Callable[[list[Any]], dict[str, Any]],
    *,
    maximum_output_chars: int | None,
) -> dict[str, Any]:
    """Fit role claim views into the wire budget without redundant work."""

    if not page:
        empty = result_with([])
        return _jsonable(empty) if maximum_output_chars is not None else empty

    prepared: list[tuple[Mapping[str, Any], int, list[Any], bool, list[Mapping[str, Any]]]] = []
    max_evidence_count = 0
    for claim in page:
        raw_contracts = claim.get("evidence_contracts")
        contracts = list(raw_contracts) if isinstance(raw_contracts, list) else []
        selected_contracts, contracts_truncated = _tail_with_decisive_contract(
            contracts,
            claim.get("decisive_contract_version"),
            maximum=MAX_ROLE_CONTRACTS,
        )
        raw_evidence = claim.get("evidence")
        evidence = (
            [item for item in raw_evidence if isinstance(item, Mapping)]
            if isinstance(raw_evidence, list)
            else []
        )
        max_evidence_count = max(max_evidence_count, len(evidence))
        prepared.append((claim, len(contracts), selected_contracts, contracts_truncated, evidence))

    if max_evidence_count == 0:
        projected = [
            _build_role_claim(
                claim,
                total_contracts=total_contracts,
                selected_contracts=selected_contracts,
                contracts_truncated=contracts_truncated,
                total_evidence=0,
                selected_evidence=[],
                evidence_selection=_select_role_evidence(
                    [],
                    decisive_contract_version=claim.get("decisive_contract_version"),
                    maximum=0,
                )[1],
                maximum_validation_results=0,
            )
            for claim, total_contracts, selected_contracts, contracts_truncated, _ev in prepared
        ]
        candidate = result_with(projected)
        return _jsonable(candidate) if maximum_output_chars is not None else candidate

    start_evidence_limit = min(MAX_ROLE_EVIDENCE, max_evidence_count)
    initial_selections = [
        _select_role_evidence(
            evidence,
            decisive_contract_version=claim.get("decisive_contract_version"),
            maximum=start_evidence_limit,
        )
        for claim, _tc, _sc, _ct, evidence in prepared
    ]
    validation_sha256_cache: dict[int, str] = {}
    validation_counts: dict[int, int] = {}
    for selected_ev, _selection in initial_selections:
        for item in selected_ev:
            item_id = id(item)
            if item_id not in validation_sha256_cache:
                raw_results = _extract_validation_results(item.get("validation_results"))
                validation_counts[item_id] = len(raw_results)
                validation_sha256_cache[item_id] = _validation_results_sha256(raw_results)

    last_result: dict[str, Any] | None = None
    for evidence_limit in range(start_evidence_limit, 0, -1):
        selections = (
            initial_selections
            if evidence_limit == start_evidence_limit
            else [
                _select_role_evidence(
                    evidence,
                    decisive_contract_version=claim.get("decisive_contract_version"),
                    maximum=evidence_limit,
                )
                for claim, _tc, _sc, _ct, evidence in prepared
            ]
        )
        max_validation_count = max(
            (
                validation_counts.get(id(item), 0)
                for selected_ev, _selection in selections
                for item in selected_ev
            ),
            default=0,
        )
        for validation_limit in _clamped_validation_limits(max_validation_count):
            projected_claims = [
                _build_role_claim(
                    claim,
                    total_contracts=total_contracts,
                    selected_contracts=selected_contracts,
                    contracts_truncated=contracts_truncated,
                    total_evidence=len(evidence),
                    selected_evidence=selected_ev,
                    evidence_selection=evidence_selection,
                    maximum_validation_results=validation_limit,
                    validation_sha256_cache=validation_sha256_cache,
                )
                for (
                    claim,
                    total_contracts,
                    selected_contracts,
                    contracts_truncated,
                    evidence,
                ), (selected_ev, evidence_selection) in zip(prepared, selections, strict=True)
            ]
            candidate = result_with(projected_claims)
            if maximum_output_chars is None:
                return candidate
            converted = _jsonable(candidate)
            last_result = converted
            if len(_dumps_json(converted)) <= maximum_output_chars:
                return converted
    return last_result if last_result is not None else result_with([])


def _project_claims(
    value: Any,
    query: Mapping[str, Any],
    *,
    maximum_output_chars: int | None = None,
) -> dict[str, Any]:
    """Project a growing ledger before it crosses the bounded MCP surface."""

    if not isinstance(value, Mapping) or not isinstance(value.get("claims"), list):
        raise MCPBridgeError("CampaignKernel returned an invalid claim ledger")
    raw_claims = [item for item in value["claims"] if isinstance(item, Mapping)]
    view = query.get("view", "summary")
    claim_ids = query.get("claim_ids")
    parent_id = query.get("parent_id")
    offset = query.get("offset", 0)
    default_limit = (
        MAX_ROLE_CLAIMS
        if view == "role"
        else MAX_FULL_CLAIMS
        if view == "full"
        else DEFAULT_CLAIM_PAGE_SIZE
    )
    limit = query.get("limit", default_limit)

    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise MCPInputError("claims.offset must be a non-negative integer")
    if (
        not isinstance(limit, int)
        or isinstance(limit, bool)
        or limit < 1
        or limit > MAX_CLAIM_PAGE_SIZE
    ):
        raise MCPInputError(f"claims.limit must lie in [1, {MAX_CLAIM_PAGE_SIZE}]")
    if view in {"role", "full"}:
        if not isinstance(claim_ids, list) or not claim_ids:
            raise MCPInputError(f"claims view={view} requires explicit claim_ids")
        maximum_ids = MAX_ROLE_CLAIMS if view == "role" else MAX_FULL_CLAIMS
        if len(claim_ids) > maximum_ids:
            raise MCPInputError(f"claims view={view} accepts at most {maximum_ids} claim_ids")
    if isinstance(claim_ids, list) and len(claim_ids) > MAX_CLAIM_PAGE_SIZE:
        raise MCPInputError(f"claims accepts at most {MAX_CLAIM_PAGE_SIZE} claim_ids per request")

    requested_ids: list[str] | None = None
    if isinstance(claim_ids, list):
        requested_ids = []
        for claim_id in claim_ids:
            folded = str(claim_id).casefold()
            if folded and folded not in requested_ids:
                requested_ids.append(folded)
    folded_parent = parent_id.casefold() if isinstance(parent_id, str) else None
    matching = [
        claim
        for claim in raw_claims
        if (requested_ids is None or str(claim.get("id", "")).casefold() in requested_ids)
        and (folded_parent is None or str(claim.get("parent_id", "")).casefold() == folded_parent)
    ]
    page = matching[offset : offset + limit]
    available_ids = {str(claim.get("id", "")).casefold() for claim in raw_claims}
    raw_ledger = value.get("claim_ledger")
    ledger: Mapping[str, Any] = raw_ledger if isinstance(raw_ledger, Mapping) else {}

    def result_with(projected: list[Any]) -> dict[str, Any]:
        return {
            "view": view,
            "claim_ledger": {
                "schema_version": ledger.get("schema_version"),
                "claim_count": len(raw_claims),
                "open_count": sum(claim.get("status") == "open" for claim in raw_claims),
            },
            "matching_claim_count": len(matching),
            "offset": offset,
            "limit": limit,
            "has_more": offset + len(page) < len(matching),
            "missing_claim_ids": (
                []
                if requested_ids is None
                else [claim_id for claim_id in requested_ids if claim_id not in available_ids]
            ),
            "claims": projected,
        }

    if view == "summary":
        return result_with([_claim_summary(claim) for claim in page])
    if view != "role":
        return result_with(list(page))
    return _project_role_claims(page, result_with, maximum_output_chars=maximum_output_chars)
