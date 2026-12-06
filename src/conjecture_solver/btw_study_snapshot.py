"""Read-only autonomous study context snapshotting and formatting for `/btw` side chats."""

from __future__ import annotations

import json
import math
import re
import time
from pathlib import Path
from typing import Any

MAX_STUDY_JSON_BYTES = 2 * 1024 * 1024
MAX_STUDY_RESULTS_BYTES = 8 * 1024
MAX_STUDY_QUESTION_CHARS = 600
MAX_STUDY_NOW_CHARS = 300
MAX_STUDY_ENTRY_SUMMARY_CHARS = 240
MAX_STUDY_SWARM_CHARS = 300
MAX_STUDY_REPORT_CHARS = 2000
MAX_STUDY_RECENT_EXPERIMENTS = 6
MAX_STUDY_RECENT_TIMELINE = 8


def _read_bounded_json(path: Path, *, max_bytes: int = MAX_STUDY_JSON_BYTES) -> dict[str, Any]:
    try:
        if path.is_symlink() or not path.is_file():
            return {}
        if path.stat().st_size > max_bytes:
            return {}
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _compact_text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = re.sub(r"\s+", " ", value).strip()
    if len(cleaned) <= limit:
        return cleaned
    if limit <= 1:
        return cleaned[:limit]
    return cleaned[: limit - 1].rstrip() + "…"


def _truncate_multiline(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = re.sub(r"\n{3,}", "\n\n", value.replace("\r\n", "\n")).strip()
    if len(cleaned) <= limit:
        return cleaned
    if limit <= 1:
        return cleaned[:limit]
    return cleaned[: limit - 1].rstrip() + "…"


def _resolve_owned_study_dir(
    parent_rec: dict[str, Any], *, campaign: str | None = None, application: Any = None
) -> tuple[dict[str, Any], Path] | None:
    """Resolve a study directory strictly owned by ``parent_rec['studies']``."""
    raw_studies = parent_rec.get("studies")
    if not isinstance(raw_studies, list) or not raw_studies:
        return None
    studies = [item for item in raw_studies if isinstance(item, dict)]
    if not studies:
        return None
    entry: dict[str, Any] | None = None
    if campaign is not None:
        if not isinstance(campaign, str):
            return None
        wanted = campaign.strip()
        if wanted:
            entry = next(
                (item for item in reversed(studies) if str(item.get("campaign") or "") == wanted),
                None,
            )
            if entry is None:
                return None
        else:
            entry = studies[-1]
    else:
        entry = studies[-1]

    raw_path = entry.get("path")
    if isinstance(raw_path, str) and raw_path.strip() and Path(raw_path).is_symlink():
        return None

    study_dir: Path | None = None
    campaign_id = str(entry.get("campaign") or "").strip()
    registry = getattr(application, "registry", None) if application is not None else None
    if registry is not None and campaign_id:
        if campaign_id in getattr(registry, "symlink_tokens", ()):
            return None
        try:
            study_dir = Path(registry.resolve(campaign_id))
        except Exception:
            study_dir = None
    if study_dir is None and isinstance(raw_path, str) and raw_path.strip():
        study_dir = Path(raw_path)
    if study_dir is None or study_dir.is_symlink() or not study_dir.is_dir():
        return None
    research_json = study_dir / "research.json"
    if research_json.is_symlink() or not research_json.is_file():
        return None
    return entry, study_dir


def _extract_report_text(obj: dict[str, Any]) -> str:
    if not isinstance(obj, dict) or not obj:
        return ""
    parts: list[str] = []
    for key in ("conclusion", "summary", "final_answer", "executive_summary", "findings"):
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            text = val.strip()
            if text not in parts:
                parts.append(text)
    if parts:
        return "\n\n".join(parts)
    verdict = obj.get("verdict")
    if isinstance(verdict, str) and verdict.strip():
        return verdict.strip()
    if isinstance(verdict, dict):
        v_parts = [
            str(verdict.get(k) or "").strip()
            for k in ("disposition", "decision", "rationale", "summary")
        ]
        joined = " — ".join(p for p in v_parts if p)
        if joined:
            return joined
    reviews = obj.get("reviews")
    if isinstance(reviews, list) and reviews:
        rev_lines: list[str] = []
        for rev in reviews[-4:]:
            if not isinstance(rev, dict):
                continue
            rv = rev.get("verdict")
            if not isinstance(rv, dict):
                continue
            disp = str(rv.get("disposition") or rv.get("decision") or "").strip()
            rat = str(rv.get("rationale") or "").strip()
            if disp or rat:
                rev_lines.append(f"{disp}: {rat}" if disp and rat else (disp or rat))
        if rev_lines:
            return "\n".join(rev_lines)
    brief = obj.get("research_brief")
    if isinstance(brief, dict):
        for key in ("conclusion", "summary", "findings"):
            val = brief.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
    return ""


def _extract_report_summary(
    study_dir: Path, report_json: dict[str, Any], research_report: dict[str, Any]
) -> str:
    raw = _extract_report_text(report_json) or _extract_report_text(research_report)
    if not raw:
        res_dir = study_dir / "research"
        results_md = res_dir / "RESULTS.md"
        if (
            not res_dir.is_symlink()
            and res_dir.is_dir()
            and not results_md.is_symlink()
            and results_md.is_file()
        ):
            try:
                if results_md.resolve().is_relative_to(res_dir.resolve()):
                    with results_md.open("rb") as stream:
                        chunk = stream.read(MAX_STUDY_RESULTS_BYTES)
                    raw = chunk.decode("utf-8", errors="replace").strip()
            except OSError:
                raw = ""
    return _truncate_multiline(raw, MAX_STUDY_REPORT_CHARS)


def _format_experiment_summary(exp: dict[str, Any]) -> str:
    parts: list[str] = []
    if exp.get("stage"):
        parts.append(str(exp["stage"]))
    if exp.get("returncode") is not None:
        parts.append(f"exit {exp['returncode']}")
    if exp.get("elapsed_seconds") is not None:
        parts.append(f"{exp['elapsed_seconds']}s")
    outputs = exp.get("outputs")
    if isinstance(outputs, dict) and outputs:
        out_items: list[str] = []
        for k, v in list(outputs.items())[:4]:
            if isinstance(v, (int, float, bool)):
                out_items.append(f"{k}={v}")
            elif isinstance(v, str) and len(v) <= 60:
                out_items.append(f"{k}={v.strip()}")
        if out_items:
            parts.append(", ".join(out_items))
    if exp.get("error"):
        parts.append(f"error: {exp['error']}")
    return _compact_text(" · ".join(parts), MAX_STUDY_ENTRY_SUMMARY_CHARS)


def _format_swarm_summary(
    swarm_data: dict[str, Any] | None, imports: list[dict[str, Any]]
) -> str:
    parts: list[str] = []
    if isinstance(swarm_data, dict):
        raw_counts = swarm_data.get("counts")
        counts: dict[str, Any] = raw_counts if isinstance(raw_counts, dict) else {}
        raw_swarms = swarm_data.get("swarms")
        swarms: list[Any] = raw_swarms if isinstance(raw_swarms, list) else []
        total = int(counts.get("total") or 0)
        if total > 0 or swarms:
            running = int(counts.get("running") or 0)
            queued = int(counts.get("queued") or 0) + int(counts.get("waiting") or 0)
            succeeded = int(counts.get("succeeded") or 0)
            failed = int(counts.get("failed") or 0)
            worker_bits = [f"{running} running"]
            if queued:
                worker_bits.append(f"{queued} queued")
            worker_bits.append(f"{succeeded} succeeded")
            if failed:
                worker_bits.append(f"{failed} failed")
            parts.append(f"{len(swarms)} swarm(s), {total} worker(s): " + ", ".join(worker_bits))
    if imports:
        names = [
            str(imp.get("destination") or imp.get("artifact") or imp.get("id") or "")
            for imp in imports[:3]
            if isinstance(imp, dict)
        ]
        names = [n for n in names if n]
        suffix = f" ({', '.join(names)})" if names else ""
        parts.append(f"{len(imports)} verified import(s){suffix}")
    return _compact_text(" · ".join(parts), MAX_STUDY_SWARM_CHARS)


def _finite_number(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return float(value)
    return None


def _compute_study_elapsed(
    manifest: dict[str, Any], state: dict[str, Any], report: dict[str, Any], status: str
) -> float | None:
    for direct in (state.get("elapsed_seconds"), report.get("elapsed_seconds")):
        num = _finite_number(direct)
        if num is not None:
            return round(max(0.0, num), 1)
    started = _finite_number(manifest.get("created_at"))
    if started is None:
        started = _finite_number(state.get("started_at"))
    if started is None:
        return None
    now = time.time()
    deadline = _finite_number(state.get("deadline"))
    if deadline is None:
        deadline = _finite_number(manifest.get("deadline"))
    if status in {"running", "starting", "initializing"}:
        end = min(now, deadline) if deadline is not None else now
    else:
        end = (
            _finite_number(state.get("updated_at"))
            or _finite_number(state.get("finished_at"))
            or now
        )
    return round(max(0.0, end - started), 1)


def _format_now_summary(live_now: dict[str, Any], fallback: str) -> str:
    if not isinstance(live_now, dict) or not live_now:
        return _compact_text(fallback, MAX_STUDY_NOW_CHARS)
    code = str(live_now.get("code") or "").strip()
    detail = str(live_now.get("detail") or "").strip()
    parts: list[str] = []
    if code and detail:
        code_label = code.replace("_", " ")
        parts.append(detail if code_label in detail.lower() else f"{code_label}: {detail}")
    elif detail:
        parts.append(detail)
    elif code:
        parts.append(code.replace("_", " "))
    active_exps = int(live_now.get("active_experiments") or 0)
    if active_exps > 0:
        parts.append(f"{active_exps} active experiment(s)")
    active_sw = int(live_now.get("active_swarm_workers") or 0)
    if active_sw > 0:
        parts.append(f"{active_sw} active swarm worker(s)")
    return _compact_text(" · ".join(parts) or fallback, MAX_STUDY_NOW_CHARS)


def _resolve_supervisor_state_dir(study_dir: Path, launch: dict[str, Any]) -> Path:
    sup_dir = study_dir / "supervisor"
    raw_state_dir = launch.get("state_dir")
    if isinstance(raw_state_dir, str) and raw_state_dir.strip():
        cand = Path(raw_state_dir)
        if not cand.is_symlink() and cand.is_dir():
            try:
                if cand.resolve().is_relative_to(study_dir.resolve()):
                    return cand
            except OSError:
                pass
    return sup_dir


def _collect_live_study_signals(
    study_dir: Path, manifest: dict[str, Any]
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    dict[str, Any] | None,
    list[dict[str, Any]],
]:
    from .study_status import (
        build_live_experiments,
        build_live_swarm_imports,
        build_live_timeline,
    )

    try:
        live_exps = build_live_experiments(study_dir, limit=MAX_STUDY_RECENT_EXPERIMENTS)
    except Exception:
        live_exps = []
    try:
        live_imports = build_live_swarm_imports(study_dir, limit=20)
    except Exception:
        live_imports = []
    try:
        from .research_swarm import read_swarm_status

        swarm_data: dict[str, Any] | None = read_swarm_status(
            study_dir, manifest=manifest, board_limit=10, compact=True
        )
    except Exception:
        swarm_data = None
    try:
        live_timeline = build_live_timeline(
            study_dir,
            experiments=live_exps,
            swarm=swarm_data,
            swarm_imports=live_imports,
            limit=MAX_STUDY_RECENT_TIMELINE,
        )
    except Exception:
        live_timeline = []
    return live_exps, live_imports, swarm_data, live_timeline


def _snapshot_study_context(
    workspace: Any,
    parent_rec: dict[str, Any],
    campaign: str | None = None,
    application: Any = None,
) -> dict[str, Any] | None:
    """Capture a bounded, read-only snapshot of an autonomous study owned by ``parent_rec``."""
    _ = workspace
    resolved = _resolve_owned_study_dir(parent_rec, campaign=campaign, application=application)
    if resolved is None:
        return None
    entry, study_dir = resolved
    manifest = _read_bounded_json(study_dir / "research.json")
    launch = _read_bounded_json(study_dir / "study-launch.json")
    sup_dir = _resolve_supervisor_state_dir(study_dir, launch)
    state = (
        _read_bounded_json(sup_dir / "state.json")
        if (not sup_dir.is_symlink() and sup_dir.is_dir())
        else {}
    )
    report_json = _read_bounded_json(study_dir / "report.json")
    research_report = _read_bounded_json(study_dir / "research_report.json")
    finalization = _read_bounded_json(study_dir / "finalization.json")
    worker_wait = _read_bounded_json(study_dir / "worker_wait.json")
    live_exps, live_imports, swarm_data, live_timeline = _collect_live_study_signals(
        study_dir, manifest
    )
    status_val = str(
        state.get("status")
        or report_json.get("status")
        or research_report.get("status")
        or "initialized"
    ).strip() or "initialized"
    status_dict: dict[str, Any] = {
        "status": status_val,
        "activity": str(state.get("activity") or ""),
        "swarm": swarm_data or {},
        "finalization": finalization,
        "worker_wait": worker_wait,
        "provider_attention": state.get("provider_attention"),
        "recorded_error": state.get("last_error"),
        "state": state,
        "last_activity": state.get("last_activity_at"),
        "heartbeat": state.get("heartbeat_at"),
    }
    from .study_status import build_live_now

    try:
        live_now = build_live_now(status_dict, experiments=live_exps)
    except Exception:
        live_now = {}

    return _assemble_study_context(
        entry=entry,
        study_dir=study_dir,
        manifest=manifest,
        launch=launch,
        state=state,
        report_json=report_json,
        research_report=research_report,
        status_val=status_val,
        live_now=live_now,
        live_exps=live_exps,
        live_timeline=live_timeline,
        swarm_data=swarm_data,
        live_imports=live_imports,
    )


def _assemble_study_context(
    *,
    entry: dict[str, Any],
    study_dir: Path,
    manifest: dict[str, Any],
    launch: dict[str, Any],
    state: dict[str, Any],
    report_json: dict[str, Any],
    research_report: dict[str, Any],
    status_val: str,
    live_now: dict[str, Any],
    live_exps: list[dict[str, Any]],
    live_timeline: list[dict[str, Any]],
    swarm_data: dict[str, Any] | None,
    live_imports: list[dict[str, Any]],
) -> dict[str, Any]:
    campaign_id = str(entry.get("campaign") or study_dir.name)
    question = _compact_text(
        manifest.get("hypothesis") or manifest.get("question") or entry.get("question") or "",
        MAX_STUDY_QUESTION_CHARS,
    )
    raw_round = state.get("round")
    if raw_round is None and isinstance(research_report.get("supervision"), dict):
        raw_round = research_report["supervision"].get("round")
    round_num = (
        int(raw_round) if isinstance(raw_round, int) and not isinstance(raw_round, bool) else None
    )
    report_primary = report_json or research_report
    elapsed = _compute_study_elapsed(manifest, state, report_primary, status_val)
    backend_name = str(
        launch.get("backend") or state.get("backend") or manifest.get("backend") or ""
    ).strip()
    model_name = str(
        launch.get("model") or state.get("model") or manifest.get("model") or ""
    ).strip()
    backend_str = (
        f"{backend_name}/{model_name}"
        if backend_name and model_name
        else (backend_name or model_name)
    )[:120]
    recent_experiments = [
        {
            "id": str(exp.get("id") or ""),
            "title": _compact_text(
                exp.get("purpose") or exp.get("key") or exp.get("command") or exp.get("id") or "",
                160,
            ),
            "status": str(exp.get("status") or "unknown"),
            "summary": _format_experiment_summary(exp),
        }
        for exp in (live_exps or [])[:MAX_STUDY_RECENT_EXPERIMENTS]
        if isinstance(exp, dict)
    ]
    recent_timeline = [
        {
            "kind": _compact_text(ev.get("kind") or "event", 40),
            "title": _compact_text(ev.get("title") or "", MAX_STUDY_ENTRY_SUMMARY_CHARS),
            "summary": _compact_text(ev.get("summary") or "", MAX_STUDY_ENTRY_SUMMARY_CHARS),
        }
        for ev in (live_timeline or [])[:MAX_STUDY_RECENT_TIMELINE]
        if isinstance(ev, dict)
    ]
    return {
        "campaign": campaign_id,
        "question": question,
        "status": status_val,
        "round": round_num,
        "elapsed_seconds": elapsed,
        "backend": backend_str,
        "now_summary": _format_now_summary(live_now, str(state.get("activity") or status_val)),
        "recent_experiments": recent_experiments,
        "recent_timeline": recent_timeline,
        "swarm_summary": _format_swarm_summary(swarm_data, live_imports),
        "report_summary": _extract_report_summary(study_dir, report_json, research_report),
        "study_dir": str(study_dir),
    }


def _format_study_context_block(study_ctx: dict[str, Any]) -> list[str]:
    lines = ["", "AUTONOMOUS STUDY CONTEXT (FORKED SNAPSHOT):"]
    campaign = str(study_ctx.get("campaign") or "")
    status = str(study_ctx.get("status") or "unknown")
    round_num = study_ctx.get("round")
    elapsed = _finite_number(study_ctx.get("elapsed_seconds"))
    backend = str(study_ctx.get("backend") or "")
    meta_parts = [f"campaign={campaign}" if campaign else "", f"status={status}"]
    if isinstance(round_num, int) and not isinstance(round_num, bool):
        meta_parts.append(f"round={round_num}")
    if elapsed is not None:
        meta_parts.append(f"elapsed={elapsed:.1f}s")
    if backend:
        meta_parts.append(f"backend={backend}")
    lines.append("- Study: " + " | ".join(part for part in meta_parts if part))
    question = str(study_ctx.get("question") or "").strip()
    if question:
        lines.append(f"- Question: {question}")
    now_summary = str(study_ctx.get("now_summary") or "").strip()
    if now_summary:
        lines.append(f"- Current activity: {now_summary}")
    recent_exps = study_ctx.get("recent_experiments")
    if isinstance(recent_exps, list) and recent_exps:
        lines.append("- Recent experiments:")
        for exp in recent_exps[:MAX_STUDY_RECENT_EXPERIMENTS]:
            if not isinstance(exp, dict):
                continue
            eid = str(exp.get("id") or "")
            etitle = str(exp.get("title") or "")
            estatus = str(exp.get("status") or "")
            esum = str(exp.get("summary") or "")
            tail = f" — {esum}" if esum else ""
            lines.append(f"  - [{estatus}] {eid}: {etitle}{tail}")
    recent_tl = study_ctx.get("recent_timeline")
    if isinstance(recent_tl, list) and recent_tl:
        lines.append("- Recent timeline highlights:")
        for ev in recent_tl[:MAX_STUDY_RECENT_TIMELINE]:
            if not isinstance(ev, dict):
                continue
            ekind = str(ev.get("kind") or "event")
            etitle = str(ev.get("title") or "")
            esum = str(ev.get("summary") or "")
            tail = f" — {esum}" if esum else ""
            lines.append(f"  - ({ekind}) {etitle}{tail}")
    swarm_summary = str(study_ctx.get("swarm_summary") or "").strip()
    if swarm_summary:
        lines.append(f"- Swarm: {swarm_summary}")
    report_summary = str(study_ctx.get("report_summary") or "").strip()
    if report_summary:
        lines.append(f"- Report summary: {report_summary}")
    study_dir = str(study_ctx.get("study_dir") or "").strip()
    if study_dir:
        lines.append(
            f"- Study directory (read-only): {study_dir} "
            "(inspect logs/scripts/artifacts there if needed; do not modify running study state)."
        )
    return lines


def _format_study_preview_entry(study_ctx: dict[str, Any], captured_at: float) -> dict[str, Any]:
    status = _compact_text(study_ctx.get("status") or "", 60)
    question = _compact_text(study_ctx.get("question") or "", 200)
    detail = _compact_text(
        study_ctx.get("now_summary") or study_ctx.get("report_summary") or "", 200
    )
    lead = " · ".join(part for part in (status, question) if part)
    study_text = (
        f"{lead} — {detail}"
        if lead and detail
        else (lead or detail or str(study_ctx.get("campaign") or "Autonomous study"))
    )
    return {
        "role": "study",
        "text": study_text[:300],
        "created_at": captured_at,
    }
