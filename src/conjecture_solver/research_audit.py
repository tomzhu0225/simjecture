"""Evidence inspection and study report generation."""

from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import uuid
from collections import Counter
from pathlib import Path

from .autonomous_flags import unhobble_core_enabled
from .path_safety import resolve_contained_file

TEXT_SUFFIXES = {".json", ".txt", ".md", ".csv", ".log"}


def strict_json(text):
    def reject(value):
        raise ValueError(f"Non-finite JSON constant: {value}")

    def finite_float(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("Non-finite JSON number")
        return number

    return json.loads(text, parse_constant=reject, parse_float=finite_float)


def output_findings(workspace, outputs):
    workspace = Path(workspace)
    findings = []
    for name in outputs:
        try:
            path = resolve_contained_file(workspace, name)
        except FileNotFoundError:
            continue
        if path.suffix.lower() != ".json" or path.stat().st_size > 262144:
            continue
        try:
            obj = strict_json(path.read_text(encoding="utf-8"))
        except (ValueError, UnicodeError) as error:
            findings.append(dict(path=name, kind="invalid_json", detail=str(error)))
            continue
        if isinstance(obj, dict):
            checks = obj.get("checks", {})
            if obj.get("scientific_evidence_eligible") is False or (
                isinstance(checks, dict) and checks.get("scientific_evidence_eligible") is False
            ):
                findings.append(
                    dict(
                        path=name,
                        kind="eligibility_annotation",
                        detail="Output marked non-evidentiary; verify its recorded stage and "
                        "limitations during review instead of rerunning to clear the flag.",
                    )
                )
            failed = (
                [
                    k
                    for k, v in obj.get("checks", {}).items()
                    if v is False and k != "scientific_evidence_eligible"
                ]
                if isinstance(obj.get("checks"), dict)
                else []
            )
            if failed:
                findings.append(dict(path=name, kind="failed_checks", detail=failed))
    return findings


def review_documents(workspace, record, *, require_document=True, review_root=None):
    """Read compact text only. Raw arrays stay hashed, listed, and explicitly uninspected."""
    workspace = Path(workspace)
    selected = record.get("review_documents")
    if selected is None:
        selected = []
        for p in record["outputs"]:
            if Path(p).suffix.lower() not in TEXT_SUFFIXES:
                continue
            try:
                resolve_contained_file(workspace, p)
            except FileNotFoundError:
                continue
            selected.append(p)
    documents = {}
    for name in selected:
        try:
            path = resolve_contained_file(workspace, name)
        except FileNotFoundError as error:
            raise ValueError(
                "Review documents must exist; fetch compact remote documents with lab.fetch_remote"
            ) from error
        remote_metadata = record.get("remote_artifacts", {}).get(name)
        local_metadata = record.get("artifacts", {}).get(name)
        if record.get("remote_job") and remote_metadata is None:
            raise ValueError("Remote review document is absent from the recorded artifact index")
        expected_meta = remote_metadata or local_metadata
        expected_sha256 = (
            expected_meta.get("sha256") if isinstance(expected_meta, dict) else None
        )
        if path.stat().st_size > 32768:
            from .review_assets import freeze_file

            reference = freeze_file(
                review_root or workspace,
                path,
                expected_sha256=expected_sha256,
                source_root=workspace,
            )
            if remote_metadata and reference["bytes"] != remote_metadata["bytes"]:
                raise ValueError("Remote review document changed from its recorded size")
            if (
                not remote_metadata
                and isinstance(local_metadata, dict)
                and "bytes" in local_metadata
                and reference["bytes"] != local_metadata["bytes"]
            ):
                raise ValueError("Review document changed from its recorded size")
            documents[name] = dict(
                reference=reference,
                inspected=False,
                note="Retrieve relevant ranges; not inspected inline",
            )
            continue
        try:
            data = path.read_bytes()
            if remote_metadata and (
                len(data) != remote_metadata["bytes"]
                or hashlib.sha256(data).hexdigest() != remote_metadata["sha256"]
            ):
                raise ValueError("Remote review document changed from its recorded identity")
            if (
                not remote_metadata
                and expected_sha256 is not None
                and hashlib.sha256(data).hexdigest() != expected_sha256
            ):
                raise ValueError("Review document changed from its recorded identity")
            documents[name] = data.decode("utf-8")
        except UnicodeError as error:
            raise ValueError(
                "Review documents must be UTF-8 text; retain binary outputs separately"
            ) from error
    if require_document and not documents:
        raise ValueError(
            "Supply a compact text/JSON result document alongside raw outputs; "
            "fetch remote review documents with lab.fetch_remote first"
        )
    raw = {}
    for name in record["outputs"]:
        if name in documents:
            continue
        metadata = record.get("artifacts", {}).get(name)
        if metadata is None and name in record.get("remote_artifacts", {}):
            metadata = record["remote_artifacts"][name] | {
                "location": "worker",
                "machine": record.get("machine"),
                "job": record.get("remote_job"),
                "path": name,
                "inspected": False,
            }
        raw[name] = metadata
    return documents, raw, output_findings(workspace, record["outputs"])


def study_findings(snapshot, manifest):
    experiments = snapshot["experiments"]
    coverage = []
    for c in snapshot["commitments"]:
        runs = [e for e in experiments if e.get("commitment") == c["id"]]
        missing = [
            b["args"]
            for b in c["bindings"]
            if not any(e["binding"] == b and e["status"] == "succeeded" for e in runs)
        ]
        coverage.append(
            dict(
                commitment=c["id"],
                planned=len(c["bindings"]),
                missing=len(missing),
                missing_cases=missing,
            )
        )
    durations = []
    for e in experiments:
        if e["status"] != "succeeded":
            continue
        execution = e.get("execution")
        wall = execution.get("wall_seconds") if isinstance(execution, dict) else None
        if isinstance(wall, (int, float)) and not isinstance(wall, bool) and math.isfinite(wall):
            durations.append(float(wall))
        else:
            durations.append(0.0)
    estimate = (sum(durations) / len(durations)) if durations else None
    outstanding = sum(c["missing"] for c in coverage)
    estimate_total = estimate * outstanding if estimate else None
    review_reserve = manifest.get("finalization_policy", {}).get(
        "reserve_seconds", min(300, max(0, manifest["deadline"] - manifest["created_at"]) * 0.05)
    )
    budget_warning = None
    if not unhobble_core_enabled(manifest):
        if snapshot["remaining_seconds"] < review_reserve + (estimate_total or 0):
            budget_warning = (
                "Remaining budget may not cover outstanding committed cases plus analysis and "
                "review. Prioritize required validation and independent review."
            )
        if any(r.get("exceeds_remaining_budget") for r in snapshot.get("progress", [])):
            budget_warning = (
                "A scientific target exceeds remaining time at current throughput. "
                "Adjust the experiment strategy or report partial coverage."
            )
    return dict(
        recommended_review_reserve_seconds=review_reserve,
        budget_warning=budget_warning,
        execution_counts=dict(Counter(e["status"] for e in experiments)),
        scientific_status="accepted"
        if snapshot.get("scientific_completed", snapshot["completed"])
        else "unresolved",
        coverage=coverage,
        estimated_serial_validation_seconds=estimate_total,
        estimate_note="Estimate from completed runs; excludes analysis and review.",
        flagged_experiments=[
            dict(id=e["id"], findings=e["output_findings"])
            for e in experiments
            if e.get("output_findings")
        ],
        no_independent_review=not bool(snapshot["reviews"]),
    )


def write_report(service, state):
    from .research_journal import sync_journal
    from .research_storage import dispatch_put as put

    snapshot = service.status(compact=True)
    errors = []
    try:
        sync_journal(service)
    except (OSError, ValueError, KeyError, TypeError) as error:
        errors.append(dict(component="journal", error=f"{type(error).__name__}: {error}"[:500]))
    try:
        brief = service.write_brief()
    except (OSError, ValueError, KeyError, TypeError) as error:
        errors.append(dict(component="brief", error=f"{type(error).__name__}: {error}"[:500]))
        brief = service.recovery_brief()
    report = dict(
        status=state["status"],
        **snapshot,
        research_brief=brief,
        diagnostic_errors=errors,
        supervision={
            k: state.get(k)
            for k in (
                "round",
                "no_progress_streak",
                "session_recoveries",
                "oversight_count",
                "oversight_feedback",
                "usage_by_thread",
                "usage_roles_by_thread",
                "usage_unreported_threads",
                "usage_unidentified_calls",
                "usage_incomplete_turns",
                "provider_retry_count",
                "journal_summary_count",
                "journal_summary_seconds",
                "journal_summary_error",
            )
        },
    )
    put(service.root / "research_report.json", report)
    try:
        _write_navigation(service, state, snapshot)
    except (OSError, ValueError, KeyError, TypeError) as error:
        errors.append(dict(component="navigation", error=f"{type(error).__name__}: {error}"[:500]))
        put(service.root / "research_report.json", report)
    return report


def _atomic_write_text(path: Path, text: str) -> None:
    path = Path(path)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _md_cell(value: object, default: str = "") -> str:
    text = default if value is None else str(value)
    return text.replace("\r", " ").replace("\n", " ").replace("|", "\\|").strip() or default


def _md_label(value: object) -> str:
    return (
        str(value)
        .replace("\r", " ")
        .replace("\n", " ")
        .replace("[", "\\[")
        .replace("]", "\\]")
    )


def _write_navigation(service, state, snapshot):
    # A readable navigation layer; immutable receipt paths remain unchanged.
    from urllib.parse import quote

    index = [
        "# Study results",
        "",
        service.manifest["hypothesis"],
        "",
        f"Execution: {state['status'].replace('_', ' ')}. "
        f"Scientific status: {snapshot['audit']['scientific_status'].replace('_', ' ')}.",
        "",
        "- [Scientific narrative](research/RESULTS.md)",
        "- [Evidence ledger](STUDY_LEDGER.md)",
        "- [Machine-readable report](research_report.json)",
        "",
    ]
    finishing = snapshot.get("finalization", {})
    if snapshot.get("campaign_closeout"):
        closeout = snapshot["campaign_closeout"]
        index += [
            f"Investigation finished: {closeout['reason']}",
            "",
            f"- [Accepted frozen report]({quote(closeout['report'])})",
            "",
        ]
    if finishing:
        report_state = finishing.get("report_status", "not_started").replace("_", " ")
        index += [f"Report assessment: {report_state}.", ""]
        if finishing.get("report"):
            index += [f"- [Frozen report]({quote(finishing['report'])})", ""]
    for number, experiment in enumerate(
        sorted(snapshot["experiments"], key=lambda e: e["created_at"]), 1
    ):
        label = _md_cell(experiment.get("key") or experiment.get("source") or "Simulation")
        index += [f"## {number:03d} · {label}", "", f"Execution: {experiment['status']}.", ""]
        base = f"experiments/{experiment['id']}"
        index.append(f"- [Input snapshot and working files]({base}/workspace/)")
        for output in experiment.get("outputs", []):
            index.append(f"- [{_md_label(output)}]({base}/workspace/{quote(output)})")
        index += [f"- [Receipt]({base}.json)", ""]
    _atomic_write_text(service.root / "RESULTS_INDEX.md", "\n".join(index))
    rows = [
        "# Evidence ledger",
        "",
        f"Execution status: {state['status'].replace('_', ' ')}. "
        f"Scientific status: {snapshot['audit']['scientific_status'].replace('_', ' ')}.",
        "",
        "| Experiment | Purpose | Parent | Stage | Execution | Method |",
        "|---|---|---|---|---|---|",
    ]
    for e in sorted(snapshot["experiments"], key=lambda e: e["created_at"]):
        rows.append(
            f"| {_md_cell(e['id'])} | {_md_cell(e.get('purpose'), 'unspecified')} | "
            f"{_md_cell(e.get('parent_experiment'), '—')} | "
            f"{_md_cell(e.get('stage', 'evidence'))} | "
            f"{_md_cell(e['status'])} | {_md_cell(e.get('method'), 'unreviewed')} |"
        )
    rows += ["", "## Outstanding planned cases", ""]
    for c in snapshot["audit"]["coverage"]:
        rows.append(
            f"- {c['commitment']}: {c['missing']} of {c['planned']} cases lack successful receipts."
        )
    rows += [
        "",
        f"Independent claim reviews: {len(snapshot['reviews'])}.",
        f"Methods reviews: {len(snapshot['methods'])}.",
        "",
        "Full receipts and review outcomes are in research_report.json.",
    ]
    _atomic_write_text(service.root / "STUDY_LEDGER.md", "\n".join(rows) + "\n")
    # Small machine-readable ledger for comparison scripts; failed attempts stay visible.
    table = service.root / "experiments.tsv"
    temp = table.with_name(f".{table.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temp.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream, delimiter="\t")
            writer.writerow(
                [
                    "id",
                    "purpose",
                    "parent",
                    "plan",
                    "stage",
                    "execution",
                    "capability",
                    "source_sha256",
                    "wall_seconds",
                    "args",
                ]
            )
            for e in sorted(snapshot["experiments"], key=lambda e: e["created_at"]):
                b = e["binding"]
                writer.writerow(
                    [
                        e["id"],
                        e.get("purpose"),
                        e.get("parent_experiment"),
                        e.get("plan"),
                        e.get("stage", "evidence"),
                        e["status"],
                        b.get("capability"),
                        b.get("inputs", {}).get(b.get("source")),
                        (e.get("execution") or {}).get("wall_seconds"),
                        json.dumps(b.get("args", [])),
                    ]
                )
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, table)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise
