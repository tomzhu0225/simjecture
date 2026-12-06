"""Live timeline, steering, director-decision, and current-activity projections."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from ..fs_atomic import read_json_safe
from ..path_safety import resolve_contained_file, validate_identifier
from .experiments import build_live_experiments, build_live_swarm_imports
from .io import (
    _UNSET,
    _as_dict,
    _as_list,
    _read_non_symlink_json,
    _timestamp_iso,
    _timestamp_sort_key,
)


def _read_steering_records(root: Path) -> list[dict[str, Any]]:
    base = Path(root) / "operator_steering"
    if not base.is_dir() or base.is_symlink():
        return []
    delivered = _read_non_symlink_json(base / "delivery.json") or {}
    messages_dir = base / "messages"
    if not messages_dir.is_dir() or messages_dir.is_symlink():
        return []
    records: list[dict[str, Any]] = []
    for path in sorted(messages_dir.glob("*.json")):
        rec = _read_non_symlink_json(path)
        if not rec:
            continue
        rec_id = str(rec.get("id") or path.stem)
        entry = dict(rec)
        entry["id"] = rec_id
        entry["delivered_at"] = delivered.get(rec_id, rec.get("delivered_at"))
        records.append(entry)
    records.sort(key=lambda r: (_timestamp_sort_key(r.get("created_at")), r["id"]))
    return records


def _read_director_decisions_readonly(root: Path) -> list[dict[str, Any]]:
    director_dir = Path(root) / "director"
    if not director_dir.is_dir() or director_dir.is_symlink():
        return []
    acks_dir = Path(root) / "director-acks"
    decisions: list[dict[str, Any]] = []
    for path in sorted(director_dir.glob("*.json")):
        rec = _read_non_symlink_json(path)
        if not rec:
            continue
        entry = dict(rec)
        rec_id = str(entry.get("id") or path.stem)
        entry["id"] = rec_id
        if "acknowledgement" not in entry and acks_dir.is_dir() and not acks_dir.is_symlink():
            ack = None
            try:
                safe_rec_id = validate_identifier(rec_id, label="director decision id")
                ack_path = resolve_contained_file(acks_dir, f"{safe_rec_id}.json")
            except (FileNotFoundError, ValueError, OSError):
                ack_path = None
            if ack_path is not None:
                loaded_ack = read_json_safe(ack_path, default=None, reject_symlink=True)
                if isinstance(loaded_ack, dict):
                    ack = loaded_ack
            if ack:
                entry["acknowledgement"] = ack
        decisions.append(entry)
    decisions.sort(
        key=lambda r: (_timestamp_sort_key(r.get("created_at") or r.get("timestamp")), r["id"]),
        reverse=True,
    )
    return decisions


def _timeline_swarm_events(swarm: dict[str, Any]) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for sw in _as_list(swarm.get("swarms")):
        if not isinstance(sw, dict) or not sw.get("id"):
            continue
        swarm_id = str(sw["id"])
        swarm_title = str(sw.get("title") or swarm_id)
        sw_status = str(sw.get("status") or "running")
        sw_ts = _timestamp_iso(
            sw.get("updated_at") or sw.get("finished_at") or sw.get("created_at")
        )
        counts = _as_dict(sw.get("counts"))
        events.append(
            {
                "id": f"swarm:{swarm_id}",
                "kind": "swarm_event",
                "category": "swarm",
                "timestamp": sw_ts,
                "status": sw_status,
                "title": swarm_title,
                "summary": str(sw.get("objective") or "")[:200],
                "data": {
                    "event_type": "lifecycle",
                    "swarm_id": swarm_id,
                    "swarm_title": swarm_title,
                    "status": sw_status,
                    "strategy": sw.get("strategy"),
                    "objective": sw.get("objective"),
                    "counts": counts,
                    "created_at": _timestamp_iso(sw.get("created_at")),
                    "updated_at": _timestamp_iso(sw.get("updated_at")),
                    "finished_at": _timestamp_iso(sw.get("finished_at")),
                },
            }
        )
        board = _as_list(sw.get("board"))
        for idx, post in enumerate(board[-20:]):
            if not isinstance(post, dict):
                continue
            post_text = str(
                post.get("content") or post.get("text") or post.get("message") or ""
            ).strip()
            sender = str(post.get("sender") or "worker")
            recipient = str(post.get("recipient") or "all")
            post_ts = _timestamp_iso(post.get("timestamp"))
            post_id = post.get("id") or post.get("seq") or idx
            events.append(
                {
                    "id": f"swarm_board:{swarm_id}:{post_id}",
                    "kind": "swarm_event",
                    "category": "swarm",
                    "timestamp": post_ts,
                    "status": str(post.get("kind") or "message"),
                    "title": f"{swarm_title}: {sender} -> @{recipient}",
                    "summary": post_text[:240],
                    "data": {
                        "event_type": "board",
                        "swarm_id": swarm_id,
                        "swarm_title": swarm_title,
                        "sender": sender,
                        "sender_role": post.get("sender_role"),
                        "recipient": recipient,
                        "kind": post.get("kind") or "message",
                        "text": post_text,
                        "content": post_text,
                        "seq": post.get("seq"),
                        "timestamp": post_ts,
                    },
                }
            )
    return events


def _timeline_experiment_entry(exp: dict[str, Any]) -> dict[str, Any]:
    parts: list[str] = []
    if exp.get("returncode") is not None:
        parts.append(f"exit {exp['returncode']}")
    if exp.get("elapsed_seconds") is not None:
        parts.append(f"{exp['elapsed_seconds']}s")
    if exp.get("machine"):
        parts.append(str(exp["machine"]))
    return {
        "id": f"exp:{exp['id']}",
        "kind": "experiment",
        "category": "runs",
        "timestamp": exp.get("started_at") or exp.get("created_at") or exp.get("finished_at"),
        "status": str(exp.get("status") or "unknown"),
        "title": str(exp.get("purpose") or exp.get("key") or exp.get("command") or exp["id"]),
        "summary": " · ".join(parts),
        "data": dict(exp),
    }


def _timeline_director_entry(decision_rec: dict[str, Any]) -> dict[str, Any]:
    dec = str(decision_rec.get("decision") or "continue")
    next_action = str(decision_rec.get("next_action") or "").strip()
    rationale = str(decision_rec.get("rationale") or "").strip()
    title = next_action or rationale[:140] or dec
    feasibility = " · ".join(
        str(v)
        for v in (
            decision_rec.get("budget_feasibility"),
            decision_rec.get("scientific_feasibility"),
        )
        if v
    )
    return {
        "id": f"director:{decision_rec['id']}",
        "kind": "director",
        "category": "director",
        "timestamp": _timestamp_iso(
            decision_rec.get("created_at") or decision_rec.get("timestamp")
        ),
        "status": dec,
        "title": title,
        "summary": rationale[:240] if (next_action and rationale) else feasibility,
        "data": {
            "id": decision_rec.get("id"),
            "decision": dec,
            "budget_feasibility": decision_rec.get("budget_feasibility"),
            "scientific_feasibility": decision_rec.get("scientific_feasibility"),
            "rationale": decision_rec.get("rationale"),
            "next_action": decision_rec.get("next_action"),
            "control_actions": list(_as_list(decision_rec.get("control_actions"))),
            "swarm_control_actions": list(_as_list(decision_rec.get("swarm_control_actions"))),
            "acknowledgement": decision_rec.get("acknowledgement"),
            "storage_action": decision_rec.get("storage_action"),
            "registration_action": decision_rec.get("registration_action"),
            "worker_wait_action": decision_rec.get("worker_wait_action"),
            "report_assessment_action": decision_rec.get("report_assessment_action"),
        },
    }


def build_live_timeline(
    root: str | Path,
    *,
    experiments: list[dict[str, Any]] | None = None,
    director_decisions: list[dict[str, Any]] | None = None,
    swarm: dict[str, Any] | None = _UNSET,
    swarm_imports: list[dict[str, Any]] | None = None,
    steering_records: list[dict[str, Any]] | None = None,
    reviews: list[dict[str, Any]] | None = None,
    limit: int = 120,
) -> list[dict[str, Any]]:
    _ = reviews  # Reserved; 4 filter buckets stay runs/swarm/director/guidance.
    root_path = Path(root)
    exp_list = build_live_experiments(root_path) if experiments is None else experiments
    dir_list = (
        _read_director_decisions_readonly(root_path)
        if director_decisions is None
        else director_decisions
    )
    if swarm is _UNSET:
        try:
            from ..research_swarm import read_swarm_status

            swarm_data: dict[str, Any] | None = read_swarm_status(root_path)
        except ImportError:
            swarm_data = None
    else:
        swarm_data = swarm
    imp_list = build_live_swarm_imports(root_path) if swarm_imports is None else swarm_imports
    steer_list = _read_steering_records(root_path) if steering_records is None else steering_records
    items: list[dict[str, Any]] = []
    for exp in exp_list or []:
        if isinstance(exp, dict) and exp.get("id"):
            items.append(_timeline_experiment_entry(exp))
    for dec in dir_list or []:
        if isinstance(dec, dict) and dec.get("id"):
            items.append(_timeline_director_entry(dec))
    if isinstance(swarm_data, dict):
        items.extend(_timeline_swarm_events(swarm_data))
    for imp in imp_list or []:
        if not isinstance(imp, dict):
            continue
        imp_id = str(imp.get("id") or "")
        artifact = str(imp.get("artifact") or "")
        destination = str(imp.get("destination") or "")
        worker_name = str(imp.get("worker_name") or imp.get("worker_id") or "")
        sha_short = str(imp.get("sha256") or "")[:12]
        items.append(
            {
                "id": f"swarm_import:{imp_id}",
                "kind": "swarm_import",
                "category": "swarm",
                "timestamp": _timestamp_iso(imp.get("imported_at")),
                "status": "verified",
                "title": f"{artifact} -> {destination}" if (artifact or destination) else imp_id,
                "summary": " · ".join(
                    p for p in (worker_name, f"sha256:{sha_short}" if sha_short else "") if p
                ),
                "data": {
                    "id": imp.get("id"),
                    "swarm_id": imp.get("swarm_id"),
                    "worker_id": imp.get("worker_id"),
                    "worker_name": imp.get("worker_name"),
                    "artifact": imp.get("artifact"),
                    "destination": imp.get("destination"),
                    "bytes": imp.get("bytes"),
                    "sha256": imp.get("sha256"),
                    "imported_at": _timestamp_iso(imp.get("imported_at")),
                },
            }
        )
    for msg in steer_list or []:
        if not isinstance(msg, dict):
            continue
        msg_id = str(msg.get("id") or "")
        created_iso = _timestamp_iso(msg.get("created_at"))
        delivered_iso = _timestamp_iso(msg.get("delivered_at"))
        text_body = str(msg.get("message") or "").strip()
        items.append(
            {
                "id": f"guidance:{msg_id}",
                "kind": "guidance",
                "category": "guidance",
                "timestamp": created_iso,
                "status": "applied" if delivered_iso else "queued",
                "title": text_body[:140] or "Operator guidance",
                "summary": text_body[:280],
                "data": {
                    "id": msg.get("id"),
                    "message": text_body,
                    "author": msg.get("author") or "operator",
                    "kind": msg.get("kind") or "advisory",
                    "created_at": created_iso,
                    "delivered_at": delivered_iso,
                    "request_key": msg.get("request_key"),
                },
            }
        )
    items.sort(
        key=lambda item: (_timestamp_sort_key(item.get("timestamp")), str(item.get("id") or "")),
        reverse=True,
    )
    return items[: max(0, int(limit))]


def build_live_now(
    status_dict: dict[str, Any],
    *,
    experiments: list[dict[str, Any]] | None = None,
    steering_records: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    raw_status = str(status_dict.get("status") or "idle").lower()
    activity = str(status_dict.get("activity") or "").strip()
    raw_exps = status_dict.get("experiments")
    exp_list = (
        experiments
        if experiments is not None
        else (raw_exps if isinstance(raw_exps, list) else [])
    )
    steer_list = steering_records if steering_records is not None else []
    running_exps = [
        e for e in exp_list if isinstance(e, dict) and e.get("status") in {"running", "queued"}
    ]
    active_experiments = len(running_exps)
    swarm = _as_dict(status_dict.get("swarm"))
    swarm_counts = _as_dict(swarm.get("counts"))
    active_swarm_workers = int(
        swarm_counts.get("active")
        or (
            int(swarm_counts.get("running") or 0)
            + int(swarm_counts.get("queued") or 0)
            + int(swarm_counts.get("waiting") or 0)
        )
        or len(_as_list(swarm.get("active_workers")))
    )
    queued_guidance = sum(
        1 for rec in steer_list if isinstance(rec, dict) and not rec.get("delivered_at")
    )
    terminal_map = {
        "completed": "completed",
        "completed_with_issues": "completed",
        "failed": "failed",
        "stopped": "stopped",
        "cancelled": "stopped",
        "budget_exhausted": "budget_exhausted",
    }
    fin = _as_dict(status_dict.get("finalization"))
    fin_state = str(fin.get("status") or fin.get("report_status") or "").lower()
    fin_phase = str(fin.get("phase") or "").lower()
    ww = _as_dict(status_dict.get("worker_wait"))
    active = raw_status in {"running", "starting", "initializing"}
    if raw_status in terminal_map:
        code = terminal_map[raw_status]
        detail = str(status_dict.get("recorded_error") or activity)
    elif raw_status == "paused":
        code, detail = "paused", activity
    elif status_dict.get("provider_attention") or raw_status == "paused_external_error":
        code = "provider_wait"
        detail = str(status_dict.get("provider_attention") or activity)
    elif fin_state in {"drafting", "assessing", "reviewing"} or fin_phase in {
        "finalization",
        "drafting",
        "assessing",
        "reviewing",
    }:
        code, detail = "drafting_report", activity or fin_state or fin_phase
    elif ww.get("waiting") is True or ww.get("status") == "waiting":
        code, detail = "worker_wait", str(ww.get("reason") or activity)
    elif active_swarm_workers > 0:
        code = "swarm_active"
        active_swarm = next(
            (
                sw.get("title") or sw.get("id")
                for sw in _as_list(swarm.get("swarms"))
                if isinstance(sw, dict) and sw.get("status") in {"running", "queued"}
            ),
            None,
        )
        detail = str(active_swarm or activity or f"{active_swarm_workers} active workers")
    elif active_experiments > 0:
        code = "running_experiments"
        top = next((e for e in running_exps if e.get("status") == "running"), running_exps[0])
        detail = (
            f"{top['id']}: {top['purpose']}"
            if top.get("purpose")
            else str(top.get("id") or "")
        )
    elif "director" in activity.lower():
        code, detail = "director_check", activity
    elif active:
        code, detail = "lead_active", activity
    else:
        code, detail = "idle", activity
    state = _as_dict(status_dict.get("state"))
    updated_raw = (
        status_dict.get("last_activity")
        or status_dict.get("heartbeat")
        or state.get("updated_at")
    )
    return {
        "active": active,
        "code": code,
        "phase": raw_status,
        "detail": detail,
        "active_experiments": active_experiments,
        "active_swarm_workers": active_swarm_workers,
        "queued_guidance": queued_guidance,
        "updated_at": _timestamp_iso(updated_raw) or _timestamp_iso(time.time()),
    }
