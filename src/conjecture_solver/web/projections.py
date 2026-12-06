"""Campaign snapshot, claim-graph, engine, execution, and artifact projections."""

from __future__ import annotations

import inspect
import json
import sys
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any, cast

from ..mvp_launch import (
    load_supervisor_record,
    output_lock_is_held,
    process_identity_matches,
)
from ..mvp_monitor import (
    MVPRunMonitor,
    MVPRunSnapshot,
    RunPhase,
    TokenUsageSummary,
    contained_path,
    format_age,
    format_bytes,
    format_duration,
    list_contained_artifacts,
    load_json_object,
)
from ..presentation import build_hypothesis_tree, build_validation_tree
from .errors import (
    API_SCHEMA_VERSION,
    IMAGE_SUFFIXES,
    MAX_ENGINE_ACTIVITY_BYTES,
    MAX_ENGINE_ACTIVITY_EVENTS,
    TEXT_SUFFIXES,
    VISIBLE_RECORDS,
)
from .revisions import campaign_display_name, compute_revision, display_path


def _application_symbol(name: str, fallback: Any) -> Any:
    facade = sys.modules.get("conjecture_solver.web.application")
    if facade is not None:
        candidate = getattr(facade, name, None)
        if candidate is not None:
            return candidate
    return fallback


def _accepts_status_param(fn: Callable[..., Any]) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    return "status" in sig.parameters or any(
        param.kind is inspect.Parameter.VAR_KEYWORD for param in sig.parameters.values()
    )


def call_with_optional_status(
    fn: Callable[..., Any],
    *args: Any,
    status: dict[str, Any] | None = None,
    **kwargs: Any,
) -> Any:
    """Pass ``status=status`` only when ``fn`` accepts it (safe for monkeypatches)."""
    if status is not None and _accepts_status_param(fn):
        return fn(*args, status=status, **kwargs)
    return fn(*args, **kwargs)


def is_live(root: Path) -> bool:
    identity = load_supervisor_record(root)
    if identity and process_identity_matches(identity):
        return True
    # Direct ``simjecture mvp`` runs do not have a web/TUI supervisor record,
    # but they hold the same verified output lock for their entire lifetime.
    return output_lock_is_held(root)


def load_monitor_snapshot(
    monitor: MVPRunMonitor,
    root: Path,
    *,
    status: dict[str, Any] | None = None,
) -> MVPRunSnapshot:
    """Obtain an ``MVPRunSnapshot`` reusing precomputed ``study_status`` when supported."""
    if status is not None and _accepts_status_param(monitor.snapshot):
        return cast(MVPRunSnapshot, call_with_optional_status(monitor.snapshot, status=status))
    if (
        status is not None
        and (root / "research.json").is_file()
        and type(monitor).snapshot is MVPRunMonitor.snapshot
        and "snapshot" not in monitor.__dict__
    ):
        from ..study_status import minimal_snapshot

        if _accepts_status_param(minimal_snapshot):
            return cast(
                MVPRunSnapshot,
                call_with_optional_status(minimal_snapshot, root, status=status),
            )
    return monitor.snapshot()


def execution_label(action_name: str, capability: str | None) -> str:
    if capability:
        return capability
    if action_name == "run_python":
        return "Python calculation"
    if action_name == "author_and_run_capability":
        return "Authored capability run"
    return "Capability run"


def control_capabilities(root: Path, *, phase: RunPhase, live: bool) -> dict[str, Any]:
    terminal = phase in {RunPhase.COMPLETED, RunPhase.CANCELLED, RunPhase.BUDGET_EXHAUSTED}
    launch = (root / "study-launch.json").is_file() and (root / "research.json").is_file()
    return {
        "can_pause": live and phase is not RunPhase.PAUSED,
        "can_resume": not live and not terminal and launch,
        "can_cancel": live,
        "can_assess_report": live
        and (root / "research.json").is_file()
        and (root / "research/RESULTS.md").is_file(),
        "read_only_reason": None,
    }


def execution_status(phase: RunPhase, live: bool) -> str:
    if live:
        return "running"
    if phase is RunPhase.PAUSED:
        return "paused"
    if phase in {
        RunPhase.COMPLETED,
        RunPhase.CANCELLED,
        RunPhase.PROVIDER_FAILED,
        RunPhase.BUDGET_EXHAUSTED,
    }:
        return "terminal"
    return "inactive"


def raw_claims(
    root: Path,
    *,
    status: dict[str, Any] | None = None,
    snapshot: Any | None = None,
) -> list[dict[str, Any]]:
    if (root / "research.json").exists():
        from ..study_status import minimal_snapshot, read, study_status

        resolved_status: dict[str, Any] = (
            status if status is not None else cast(dict[str, Any], study_status(root))
        )
        raw_exps = resolved_status.get("raw_experiments", resolved_status.get("experiments"))
        experiments: dict[str, dict[str, Any]] = {
            str(entry["id"]): entry
            for entry in (raw_exps if isinstance(raw_exps, list) else [])
            if isinstance(entry, dict) and "id" in entry
        }
        claims_iterable = (
            snapshot.claims
            if snapshot is not None and hasattr(snapshot, "claims")
            else call_with_optional_status(
                minimal_snapshot, root, status=resolved_status
            ).claims
        )
        reviews_raw = resolved_status.get("reviews")
        reviews = (
            [entry for entry in reviews_raw if isinstance(entry, dict)]
            if isinstance(reviews_raw, list)
            else []
        )
        rows: list[dict[str, Any]] = []
        for claim in claims_iterable:
            row = claim.model_dump(mode="json")
            if claim.id != "root":
                commitment = read(root / "commitments" / (claim.id + ".json"))
                row["rationale"] = (
                    commitment.get("rationale") if isinstance(commitment, dict) else None
                )
            evidence_rows: list[dict[str, Any]] = []
            for review in reviews:
                if review.get("claim") != claim.id:
                    continue
                verdict_raw = review.get("verdict")
                verdict = verdict_raw if isinstance(verdict_raw, dict) else {}
                exp_ids = review.get("experiments")
                for identifier in exp_ids if isinstance(exp_ids, list) else []:
                    experiment = experiments.get(str(identifier), {})
                    outputs = experiment.get("outputs")
                    for output in outputs if isinstance(outputs, list) else []:
                        evidence_rows.append(
                            dict(
                                path=f"experiments/{identifier}/workspace/{output}",
                                note=review.get("conclusion"),
                                observation_sufficient=(verdict.get("decision") == "approved"),
                            )
                        )
            row["evidence"] = evidence_rows
            rows.append(row)
        return rows
    ledger = load_json_object(root / "hypothesis_ledger.json")
    if ledger and isinstance(ledger.get("claims"), list):
        return [item for item in ledger["claims"] if isinstance(item, dict)]
    report = load_json_object(root / "mvp_report.json")
    if report and isinstance(report.get("claim_ledger"), dict):
        claims = report["claim_ledger"].get("claims")
        if isinstance(claims, list):
            return [item for item in claims if isinstance(item, dict)]
    return []


def claim_details(raw_claims_list: list[dict[str, Any]], *, root: Path) -> dict[str, Any]:
    details: dict[str, Any] = {}
    for raw in raw_claims_list:
        claim_id = raw.get("id")
        if not isinstance(claim_id, str) or not claim_id:
            continue
        evidence = []
        for entry in raw.get("evidence") or []:
            if not isinstance(entry, dict):
                continue
            enriched = dict(entry)
            path = entry.get("path")
            if isinstance(path, str):
                enriched["artifact_path"] = _resolve_evidence_path(root, path)
            evidence.append(enriched)
        details[claim_id] = {
            "id": claim_id,
            "statement": str(raw.get("statement") or ""),
            "kind": raw.get("kind"),
            "relation": raw.get("relation"),
            "parent_id": raw.get("parent_id"),
            "status": str(raw.get("status") or "open"),
            "rationale": raw.get("rationale"),
            "closed_reason": raw.get("closed_reason"),
            "created_iteration": raw.get("created_iteration"),
            "updated_iteration": raw.get("updated_iteration"),
            "evidence_contracts": [
                item for item in raw.get("evidence_contracts") or [] if isinstance(item, dict)
            ],
            "evidence": evidence,
        }
    return details


def guided_commissioning_projection(root: Path) -> dict[str, Any]:
    payload = load_json_object(root / "guided_commissioning.json")
    if not payload:
        return {"available": False}
    limitations = payload.get("limitations")
    return {
        "available": bool(payload.get("available", True)),
        "name": payload.get("name"),
        "description": payload.get("description"),
        "policy": payload.get("policy"),
        "capability": payload.get("capability"),
        "program_path": payload.get("program_path"),
        "protocol_path": payload.get("protocol_path"),
        "operator_validation": payload.get("operator_validation"),
        "limitations": (
            [str(item) for item in limitations if isinstance(item, str)]
            if isinstance(limitations, list)
            else []
        ),
        "package_sha256": payload.get("package_sha256"),
    }


def commissioning_projection(
    claim_nodes: list[dict[str, Any]],
    *,
    claim_details_map: dict[str, Any],
    guided: dict[str, Any],
) -> dict[str, Any]:
    """Project capability commissioning without inventing a fifth claim kind."""

    scientific = [node for node in claim_nodes if node.get("kind") == "scientific"]
    instrument_by_parent: dict[str, list[dict[str, Any]]] = {}
    for node in claim_nodes:
        if node.get("kind") == "instrument" and node.get("relation") == "instrument_of":
            parent_id = node.get("parent_id")
            if isinstance(parent_id, str):
                instrument_by_parent.setdefault(parent_id, []).append(node)

    candidates: list[tuple[dict[str, Any], list[dict[str, Any]], int]] = []
    for node in scientific:
        details = claim_details_map.get(str(node.get("id")), {})
        binding_count = _execution_binding_count(details.get("evidence_contracts"))
        instruments = instrument_by_parent.get(str(node.get("id")), [])
        if instruments or binding_count:
            candidates.append((node, instruments, binding_count))

    if guided.get("available") and not candidates and scientific:
        root_node = next(
            (node for node in scientific if node.get("id") == "claim_root"), scientific[0]
        )
        candidates.append((root_node, [], 0))

    guided_owner = next(
        (str(node.get("id")) for node, instruments, _count in candidates if instruments),
        str(candidates[0][0].get("id")) if candidates else None,
    )
    stages = []
    for node, instruments, binding_count in candidates:
        scientific_id = str(node.get("id"))
        statuses = [str(item.get("status") or "open") for item in instruments]
        stages.append(
            {
                "id": f"stage_commissioning_{scientific_id}",
                "node_type": "stage",
                "stage": "commissioning",
                "kind": "stage",
                "scientific_claim_id": scientific_id,
                "owner_id": scientific_id,
                "claim_ids": [str(item["id"]) for item in instruments],
                "binding_count": binding_count,
                "guided_available": bool(guided.get("available")) and scientific_id == guided_owner,
                "status": _commissioning_status(statuses, binding_count=binding_count),
            }
        )
    return {"guided": guided, "stages": stages}


def _execution_binding_count(contracts: Any) -> int:
    if not isinstance(contracts, list):
        return 0
    identities: set[tuple[str, str]] = set()
    for contract in contracts:
        if not isinstance(contract, dict):
            continue
        bindings = [contract.get("execution_binding")]
        additional = contract.get("additional_execution_bindings")
        if isinstance(additional, list):
            bindings.extend(additional)
        for binding in bindings:
            if not isinstance(binding, dict):
                continue
            capability = binding.get("capability")
            program = binding.get("program_path")
            if isinstance(capability, str) and isinstance(program, str):
                identities.add((capability, program))
    return len(identities)


def _commissioning_status(statuses: list[str], *, binding_count: int) -> str:
    if any(status == "open" for status in statuses):
        return "open"
    if statuses and all(status == "supported" for status in statuses):
        return "supported"
    for status in ("instrument_limited", "unresolved", "weakened", "falsified"):
        if status in statuses:
            return status
    return "open" if binding_count else "available"


def _study_engine_projection(status: dict[str, Any]) -> dict[str, Any]:
    return dict(
        name=status["backend"],
        mode=status["mode"],
        model=status["model"],
        status=status["status"],
        activity=[],
        token_usage=_empty_engine_usage(),
        usage_available=status["usage_available"],
        execution_backend=status["execution_backend"],
        provider_retry_count=status["provider_retry_count"],
        provider_wait_seconds=status["provider_wait_seconds"],
        failed_provider_turn_seconds=status["failed_provider_turn_seconds"],
        provider_error_category=status["provider_error_category"],
        provider_attention=status["provider_attention"],
        usage_details=status["usage_details"],
        instrument_requirement=status["instrument_requirement"],
        receipt_progress=status.get("receipt_progress", []),
        finalization=status.get("finalization", {}),
        budget_control=status.get("budget_control", {}),
        report_assessments=status.get("report_assessments", []),
        worker_wait=status.get("worker_wait", {}),
        swarm=status.get("swarm", {}),
        swarm_policy=status.get("swarm_policy", {}),
        director_policy=status.get("director_policy", {}),
        director_route=status.get("director_route", {}),
        background_review=status.get("background_review"),
        director_decisions=status.get("director_decisions", []),
        resource_limits=status.get("resource_limits", {}),
        resource_policy=status.get("resource_policy", {}),
        registration=status.get("registration", {}),
        solver_development=status.get("solver_development", {}),
        director_next_review_at=status.get("director_next_review_at"),
        director_deferred_count=status.get("director_deferred_count", 0),
        live_experiments=status.get("live_experiments", []),
        execution_costs=status.get("execution_costs", []),
        diagnostic_errors=status.get("diagnostic_errors", {}),
        recorded_error=status.get("recorded_error"),
        recorded_status=status.get("recorded_status"),
        stopped_with_remaining_seconds=status.get("stopped_with_remaining_seconds"),
        remaining_seconds=status["remaining"],
        current_activity=status["activity"],
    )


def engine_projection(
    root: Path,
    *,
    token_usage: TokenUsageSummary | None = None,
    status: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if (root / "study-launch.json").exists() or (root / "research.json").exists():
        if status is None:
            from ..study_status import study_status

            resolved_status: dict[str, Any] = cast(dict[str, Any], study_status(root))
        else:
            resolved_status = status
        return _study_engine_projection(resolved_status)
    is_live_fn = _application_symbol("_is_live", is_live)
    launch = _safe_operator_json(root, "launch.json")
    name = str(launch.get("engine") or "native")
    if name != "dsh":
        return {
            "name": "native",
            "status": "running" if is_live_fn(root) else "idle",
            "session_id": None,
            "activity": [],
            "token_usage": _empty_engine_usage(),
        }
    state = _safe_operator_json(root, "dsh_state.json")
    activity = _read_engine_activity(root)
    return {
        "name": "dsh",
        "status": str(state.get("status") or ("running" if is_live_fn(root) else "idle")),
        "session_id": launch.get("dsh_session_id"),
        "provider": state.get("provider"),
        "model": state.get("model"),
        "resumed": state.get("resumed") is True,
        "recovered_fresh": state.get("recovered_fresh") is True,
        "turn_reason": state.get("turn_reason"),
        "activity": activity,
        "token_usage": (
            _engine_usage_from_snapshot(token_usage)
            if token_usage is not None
            else _engine_token_usage(activity)
        ),
    }


def _safe_operator_json(root: Path, name: str) -> dict[str, Any]:
    path = root / "operator_input" / name
    if path.is_symlink():
        return {}
    try:
        resolved = path.resolve(strict=True)
    except (OSError, FileNotFoundError):
        return {}
    if not resolved.is_relative_to(root) or not resolved.is_file():
        return {}
    return load_json_object(resolved) or {}


def _read_engine_activity(root: Path) -> list[dict[str, Any]]:
    path = root / "operator_input" / "dsh_activity.jsonl"
    if path.is_symlink():
        return []
    try:
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(root) or not resolved.is_file():
            return []
        size = resolved.stat().st_size
        with resolved.open("rb") as handle:
            handle.seek(max(0, size - MAX_ENGINE_ACTIVITY_BYTES))
            raw = handle.read(MAX_ENGINE_ACTIVITY_BYTES)
    except OSError:
        return []
    if size > MAX_ENGINE_ACTIVITY_BYTES:
        _, _, raw = raw.partition(b"\n")
    events: list[dict[str, Any]] = []
    for line in raw.splitlines():
        try:
            payload = json.loads(line)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if isinstance(payload, dict):
            events.append(payload)
    return events[-MAX_ENGINE_ACTIVITY_EVENTS:]


def _empty_engine_usage() -> dict[str, int]:
    return {
        "input_tokens": 0,
        "output_tokens": 0,
        "reasoning_tokens": 0,
        "cached_tokens": 0,
        "total_tokens": 0,
        "turns": 0,
    }


def _engine_usage_from_snapshot(usage: TokenUsageSummary) -> dict[str, int]:
    return {
        "input_tokens": usage.prompt_tokens,
        "output_tokens": usage.completion_tokens,
        "reasoning_tokens": usage.reasoning_tokens,
        "cached_tokens": usage.cached_tokens,
        "total_tokens": usage.total_tokens,
        "turns": usage.turns,
    }


def _engine_token_usage(activity: list[dict[str, Any]]) -> dict[str, int]:
    result = _empty_engine_usage()
    for event in activity:
        usage = event.get("usage")
        if not isinstance(usage, dict):
            continue
        input_tokens = _nonnegative_int(usage.get("inputTokens"))
        output_tokens = _nonnegative_int(usage.get("outputTokens"))
        cached_tokens = _nonnegative_int(usage.get("cacheReadTokens")) + _nonnegative_int(
            usage.get("cacheWriteTokens")
        )
        reasoning_tokens = _nonnegative_int(usage.get("reasoningTokens"))
        result["input_tokens"] += input_tokens
        result["output_tokens"] += output_tokens
        result["cached_tokens"] += cached_tokens
        result["reasoning_tokens"] += reasoning_tokens
        result["total_tokens"] += input_tokens + output_tokens + cached_tokens
        if event.get("kind") == "model" and event.get("status") == "responded":
            result["turns"] += 1
    return result


def _nonnegative_int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _resolve_evidence_path(root: Path, value: str) -> str | None:
    relative = PurePosixPath(value)
    if relative.is_absolute() or ".." in relative.parts or "\x00" in value:
        return None
    candidates = (relative, PurePosixPath("workspace") / relative)
    for candidate in candidates:
        try:
            path = contained_path(root, candidate)
        except (OSError, ValueError):
            continue
        if path is not None and path.is_file():
            return candidate.as_posix()
    return None


def artifact_index(root: Path, *, raw_claims_list: list[dict[str, Any]]) -> list[dict[str, Any]]:
    claimed_by: dict[str, list[str]] = {}
    for claim in raw_claims_list:
        claim_id = claim.get("id")
        if not isinstance(claim_id, str):
            continue
        for evidence in claim.get("evidence") or []:
            if not isinstance(evidence, dict) or not isinstance(evidence.get("path"), str):
                continue
            path = _resolve_evidence_path(root, evidence["path"])
            if path:
                claimed_by.setdefault(path, []).append(claim_id)
    results: list[dict[str, Any]] = []
    for artifact in list_contained_artifacts(root, max_entries=600):
        relative = artifact.relative_path
        if artifact.kind != "file":
            continue
        if not (
            relative.startswith(
                (
                    "workspace/",
                    "research/",
                    "experiments/",
                    "commitments/",
                    "reviews/",
                    "report_reviews/",
                    "report_requests/",
                    "artifact_indexes/",
                    "swarm_results/",
                )
            )
            or relative in VISIBLE_RECORDS
        ):
            continue
        if "/__pycache__/" in relative or "/." in relative:
            continue
        suffix = Path(relative).suffix.lower()
        if suffix in IMAGE_SUFFIXES:
            preview = "image"
        elif suffix in TEXT_SUFFIXES and artifact.bytes <= 2 * 1024 * 1024:
            preview = "text"
        else:
            preview = "download"
        results.append(
            {
                "path": relative,
                "name": Path(relative).name,
                "bytes": artifact.bytes,
                "size_label": format_bytes(artifact.bytes),
                "preview": preview,
                "category": "workspace" if relative.startswith("workspace/") else "record",
                "claimed_by": sorted(set(claimed_by.get(relative, []))),
            }
        )
    results.sort(
        key=lambda item: (
            0 if item["claimed_by"] else 1,
            0 if item["preview"] == "image" else 1,
            item["path"],
        )
    )
    return results


def execution_projection(snapshot: Any) -> dict[str, Any]:
    """Project bounded compute history as selectable runs, never fake progress."""

    ordered = []
    for execution in snapshot.executions:
        item = execution.model_dump(mode="json")
        console_excerpt = item.pop("console_excerpt")
        item["console_available"] = bool(console_excerpt)
        item["label"] = execution_label(
            execution.action_name,
            execution.capability,
        )
        ordered.append(item)
    status_counts: dict[str, int] = {}
    for item in ordered:
        status = str(item["status"])
        status_counts[status] = status_counts.get(status, 0) + 1
    return {
        "items": ordered,
        "total": snapshot.execution_total,
        "visible": len(ordered),
        "truncated": snapshot.execution_total > len(ordered),
        "status_counts": status_counts,
        "active_id": next(
            (item["id"] for item in ordered if item["status"] == "running"),
            ordered[0]["id"] if ordered else None,
        ),
        "progress_semantics": "state_and_heartbeat",
    }


def build_claim_graph(snapshot: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    scientific_rows = build_hypothesis_tree(snapshot.claims)
    scientific_ids = {row.claim.id for row in scientific_rows}
    scientific_nodes = [
        {
            **row.claim.model_dump(mode="json"),
            "depth": row.depth,
            "orphaned": row.orphaned,
        }
        for row in scientific_rows
    ]
    scientific_edges = [
        {
            "source": row.claim.parent_id,
            "target": row.claim.id,
            "relation": row.claim.relation,
        }
        for row in scientific_rows
        if row.claim.parent_id in scientific_ids
    ]
    supporting_rows_by_owner = {
        claim_id: build_validation_tree(snapshot.claims, claim_id)
        for claim_id in scientific_ids
    }
    claim_graph_nodes = [{**node, "owner_id": node["id"]} for node in scientific_nodes]
    claim_graph_edges = list(scientific_edges)
    for owner_id, rows in supporting_rows_by_owner.items():
        supporting_ids = {row.claim.id for row in rows}
        for row in rows:
            claim_graph_nodes.append(
                {
                    **row.claim.model_dump(mode="json"),
                    "depth": row.depth,
                    "orphaned": row.orphaned,
                    "owner_id": owner_id,
                }
            )
            source = row.claim.parent_id if row.claim.parent_id in supporting_ids else owner_id
            claim_graph_edges.append(
                {
                    "source": source,
                    "target": row.claim.id,
                    "relation": row.claim.relation,
                }
            )
    return claim_graph_nodes, claim_graph_edges


def build_campaign_snapshot(
    *,
    token: str,
    root: Path,
    monitor: MVPRunMonitor,
    allow_mutations: bool,
    workspace_context: Any,
    status: dict[str, Any] | None = None,
) -> dict[str, Any]:
    resolved_status = status
    if resolved_status is None and (
        (root / "research.json").exists() or (root / "study-launch.json").exists()
    ):
        from ..study_status import study_status

        resolved_status = cast(dict[str, Any], study_status(root))

    snapshot = load_monitor_snapshot(monitor, root, status=resolved_status)
    is_live_fn = _application_symbol("_is_live", is_live)
    live = bool(is_live_fn(root))
    claims_raw = raw_claims(root, status=resolved_status, snapshot=snapshot)
    details = claim_details(claims_raw, root=root)
    claim_graph_nodes, claim_graph_edges = build_claim_graph(snapshot)
    commissioning = commissioning_projection(
        claim_graph_nodes,
        claim_details_map=details,
        guided=guided_commissioning_projection(root),
    )
    artifacts = artifact_index(root, raw_claims_list=claims_raw)
    controls = control_capabilities(root, phase=snapshot.phase, live=live)
    if not allow_mutations:
        controls = {
            "can_pause": False,
            "can_resume": False,
            "can_cancel": False,
            "read_only_reason": "this web session is read-only",
        }
    revision = compute_revision(snapshot, root=root, live=live)
    payload = snapshot.model_dump(mode="json")
    payload["identity"]["run_directory"] = display_path(root)
    payload["execution_status"] = execution_status(snapshot.phase, live)
    payload["process_live"] = live
    engine_fn = _application_symbol("_engine_projection", engine_projection)
    engine = call_with_optional_status(
        engine_fn,
        root,
        token_usage=snapshot.token_usage,
        status=resolved_status,
    )
    return {
        "schema_version": API_SCHEMA_VERSION,
        "campaign": token,
        "workspace_context": workspace_context,
        "display_name": campaign_display_name(snapshot, root),
        "revision": revision,
        "snapshot": payload,
        "claim_graph": {"nodes": claim_graph_nodes, "edges": claim_graph_edges},
        "claim_details": details,
        "commissioning": commissioning,
        "engine": engine,
        "executions": execution_projection(snapshot),
        "artifacts": artifacts,
        "controls": controls,
        "formatted": {
            "elapsed": format_duration(snapshot.elapsed_wall_seconds),
            "workspace": format_bytes(snapshot.workspace_bytes),
            "heartbeat_age": (
                format_age(snapshot.latest_heartbeat.age_seconds)
                if snapshot.latest_heartbeat
                else None
            ),
        },
    }


__all__ = [
    "artifact_index",
    "build_campaign_snapshot",
    "build_claim_graph",
    "call_with_optional_status",
    "claim_details",
    "commissioning_projection",
    "control_capabilities",
    "engine_projection",
    "execution_label",
    "execution_projection",
    "execution_status",
    "guided_commissioning_projection",
    "is_live",
    "load_monitor_snapshot",
    "raw_claims",
]
