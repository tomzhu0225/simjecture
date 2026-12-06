"""Shared, read-only native-study status and a quiet live terminal display."""

from __future__ import annotations

import json
import math
import re
import shlex
import sys
import threading
import time
from collections import Counter
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from .fs_atomic import read_json_safe, sha256_file
from .path_safety import resolve_contained_file, validate_identifier

USAGE_COST_NOTE = "Token counts only; check your provider for billing."
MAX_STUDY_EXPERIMENT_CONSOLE_BYTES = 64 * 1024
_EXPERIMENT_ID_RE = re.compile(r"[\w.-]{1,120}")


def read(path):
    try:
        value = json.loads(Path(path).read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _read_non_symlink_json(path: Path) -> dict[str, Any] | None:
    value = read_json_safe(path, default=None, reject_symlink=True)
    return value if isinstance(value, dict) else None


def _timestamp_seconds(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            return datetime.fromisoformat(stripped.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _timestamp_iso(value: Any) -> str | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        if not math.isfinite(value):
            return None
        dt = datetime.fromtimestamp(float(value), UTC)
        return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def _timestamp_sort_key(value: Any) -> tuple[float, str]:
    seconds = _timestamp_seconds(value)
    return (seconds if seconds is not None else -1.0, str(_timestamp_iso(value) or ""))


def _valid_experiment_id(experiment_id: Any) -> bool:
    return (
        isinstance(experiment_id, str)
        and bool(_EXPERIMENT_ID_RE.fullmatch(experiment_id))
        and ".." not in experiment_id
        and experiment_id not in {".", ".."}
    )


def _format_experiment_command(record: dict[str, Any]) -> str:
    direct = record.get("command")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()[:280]
    binding = record.get("binding") if isinstance(record.get("binding"), dict) else {}
    cap = binding.get("capability")
    src = binding.get("source")
    raw_args = binding.get("args")
    args = (
        [str(item) for item in raw_args if item is not None]
        if isinstance(raw_args, list)
        else []
    )
    parts: list[str] = []
    if cap and src:
        parts = [str(cap), str(src), *args]
    elif src:
        src_str = str(src)
        parts = (["python3", src_str, *args] if src_str.endswith(".py") else [src_str, *args])
    elif cap:
        parts = [str(cap), *args]
    elif args:
        parts = args
    return shlex.join(parts)[:280] if parts else ""


def _safe_artifact_rel(rel_name: Any) -> str | None:
    if not isinstance(rel_name, str) or not rel_name or "\x00" in rel_name:
        return None
    posix = PurePosixPath(rel_name)
    if posix.is_absolute() or ".." in posix.parts or not posix.parts:
        return None
    return posix.as_posix()


def _project_experiment_artifacts(exp_id: str, record: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if not _valid_experiment_id(exp_id):
        return items
    raw_artifacts = record.get("artifacts")
    if isinstance(raw_artifacts, dict):
        for rel_name in sorted(raw_artifacts):
            norm = _safe_artifact_rel(rel_name)
            if not norm:
                continue
            meta = raw_artifacts.get(rel_name)
            info = meta if isinstance(meta, dict) else {}
            items.append(
                {
                    "name": PurePosixPath(norm).name,
                    "path": f"experiments/{exp_id}/workspace/{norm}",
                    "bytes": info.get("bytes"),
                    "sha256": info.get("sha256"),
                }
            )
    elif isinstance(raw_artifacts, list):
        for entry in raw_artifacts:
            if not isinstance(entry, dict):
                continue
            rel_path = _safe_artifact_rel(entry.get("path"))
            if not rel_path:
                continue
            items.append(
                {
                    "name": str(entry.get("name") or PurePosixPath(rel_path).name),
                    "path": rel_path,
                    "bytes": entry.get("bytes"),
                    "sha256": entry.get("sha256"),
                    **({"remote": True} if entry.get("remote") else {}),
                }
            )
    remote = record.get("remote_artifacts")
    if isinstance(remote, dict):
        for rel_name in sorted(remote):
            norm = _safe_artifact_rel(rel_name)
            if not norm:
                continue
            meta = remote.get(rel_name)
            info = meta if isinstance(meta, dict) else {}
            items.append(
                {
                    "name": PurePosixPath(norm).name,
                    "path": f"experiments/{exp_id}/workspace/{norm}",
                    "bytes": info.get("bytes"),
                    "sha256": info.get("sha256"),
                    "remote": True,
                }
            )
    return items


def _experiment_elapsed_seconds(record: dict[str, Any], execution: dict[str, Any]) -> float | None:
    for candidate in (
        execution.get("wall_seconds"),
        record.get("elapsed_seconds"),
        (record.get("execution_heartbeat") or {}).get("elapsed_wall_seconds")
        if isinstance(record.get("execution_heartbeat"), dict)
        else None,
    ):
        if (
            isinstance(candidate, (int, float))
            and not isinstance(candidate, bool)
            and math.isfinite(candidate)
        ):
            return round(max(0.0, float(candidate)), 2)
    start_s = _timestamp_seconds(record.get("started_at") or record.get("created_at"))
    if start_s is None:
        return None
    end_s = _timestamp_seconds(record.get("finished_at"))
    if end_s is not None:
        return round(max(0.0, end_s - start_s), 2)
    if (
        record.get("status") in {"running", "queued"}
        and _timestamp_seconds(record.get("started_at")) is not None
    ):
        return round(max(0.0, time.time() - start_s), 2)
    return None


def _summarize_experiment(root: Path, record: dict[str, Any]) -> dict[str, Any]:
    exp_id = str(record.get("id") or "")
    status = str(record.get("status") or "unknown")
    execution = record.get("execution") if isinstance(record.get("execution"), dict) else {}
    binding = record.get("binding") if isinstance(record.get("binding"), dict) else {}
    stdout_raw = execution.get("stdout") if isinstance(execution.get("stdout"), str) else ""
    stderr_raw = execution.get("stderr") if isinstance(execution.get("stderr"), str) else ""
    stdout_log_file = stderr_log_file = False
    stdout_log_bytes = stderr_log_bytes = 0
    if _valid_experiment_id(exp_id):
        exp_dir = root / "experiments" / exp_id
        if not exp_dir.is_symlink() and exp_dir.is_dir():
            for log_name in ("stdout.log", "stderr.log"):
                log_path = exp_dir / log_name
                if not log_path.is_symlink() and log_path.is_file():
                    with suppress(OSError):
                        size = log_path.stat().st_size
                        if log_name == "stdout.log":
                            stdout_log_file, stdout_log_bytes = True, size
                        else:
                            stderr_log_file, stderr_log_bytes = True, size
    stdout_bytes = max(
        len(stdout_raw.encode("utf-8", errors="replace")),
        stdout_log_bytes,
        record["stdout_bytes"]
        if isinstance(record.get("stdout_bytes"), int)
        and not isinstance(record.get("stdout_bytes"), bool)
        else 0,
    )
    stderr_bytes = max(
        len(stderr_raw.encode("utf-8", errors="replace")),
        stderr_log_bytes,
        record["stderr_bytes"]
        if isinstance(record.get("stderr_bytes"), int)
        and not isinstance(record.get("stderr_bytes"), bool)
        else 0,
    )
    has_console = bool(
        stdout_bytes
        or stderr_bytes
        or stdout_raw
        or stderr_raw
        or stdout_log_file
        or stderr_log_file
    )
    src = str(binding.get("source") or "")
    capability = (
        binding.get("capability")
        or record.get("capability")
        or ("python" if src.endswith(".py") else None)
    )
    outputs = dict(record["outputs"]) if isinstance(record.get("outputs"), dict) else {}
    gpu_ids = record.get("assigned_gpu_ids")
    return {
        "id": exp_id,
        "status": status,
        "stage": record.get("stage"),
        "purpose": record.get("purpose"),
        "key": record.get("key"),
        "created_at": _timestamp_iso(record.get("created_at")),
        "started_at": _timestamp_iso(record.get("started_at")),
        "finished_at": _timestamp_iso(record.get("finished_at")),
        "elapsed_seconds": _experiment_elapsed_seconds(record, execution),
        "returncode": execution.get("returncode", record.get("returncode")),
        "timed_out": bool(execution.get("timed_out", record.get("timed_out", False))),
        "cancelled": bool(
            execution.get("cancelled", record.get("cancelled", False)) or status == "cancelled"
        ),
        "cancel_requested": bool(record.get("cancel_requested", False)),
        "stop_reason": record.get("stop_reason"),
        "error": record.get("error") or execution.get("error"),
        "machine": record.get("machine") or "local",
        "remote_job": record.get("remote_job"),
        "transport_status": record.get("transport_status"),
        "assigned_gpu_ids": list(gpu_ids) if isinstance(gpu_ids, list) else [],
        "command": _format_experiment_command(record),
        "capability": capability,
        "swarm_id": record.get("swarm_id"),
        "swarm_member": record.get("swarm_member"),
        "has_console": has_console,
        "stdout_bytes": stdout_bytes,
        "stderr_bytes": stderr_bytes,
        "outputs": outputs,
        "artifacts": _project_experiment_artifacts(exp_id, record),
    }


def build_live_experiments(
    root: Path,
    limit: int = 80,
    *,
    raw_experiments: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    root_path = Path(root)
    if raw_experiments is None:
        exp_dir = root_path / "experiments"
        records: list[dict[str, Any]] = []
        if exp_dir.is_dir() and not exp_dir.is_symlink():
            for path in sorted(exp_dir.glob("*.json")):
                rec = _read_non_symlink_json(path)
                if rec and isinstance(rec.get("id"), str) and rec["id"]:
                    records.append(rec)
    else:
        records = [
            r
            for r in raw_experiments
            if isinstance(r, dict) and isinstance(r.get("id"), str) and r["id"]
        ]
    items = [_summarize_experiment(root_path, rec) for rec in records]
    items.sort(
        key=lambda item: (
            _timestamp_sort_key(
                item.get("started_at") or item.get("created_at") or item.get("finished_at")
            ),
            item["id"],
        ),
        reverse=True,
    )
    return items[: max(0, int(limit))]


def build_live_swarm_imports(root: Path, limit: int = 50) -> list[dict[str, Any]]:
    folder = Path(root) / "swarm_imports"
    if not folder.is_dir() or folder.is_symlink():
        return []
    items: list[dict[str, Any]] = []
    for path in sorted(folder.glob("*.json")):
        rec = _read_non_symlink_json(path)
        if not rec:
            continue
        item_id = str(rec.get("id") or path.stem)
        items.append(
            {
                "id": item_id,
                "swarm_id": rec.get("swarm_id"),
                "worker_id": rec.get("worker_id"),
                "worker_name": rec.get("worker_name") or rec.get("worker_id"),
                "artifact": rec.get("artifact"),
                "destination": rec.get("destination"),
                "bytes": rec.get("bytes"),
                "sha256": rec.get("sha256"),
                "imported_at": _timestamp_iso(rec.get("imported_at")),
                "overwrite": bool(rec.get("overwrite", False)),
            }
        )
    items.sort(
        key=lambda item: (_timestamp_sort_key(item.get("imported_at")), item["id"]),
        reverse=True,
    )
    return items[: max(0, int(limit))]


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


_UNSET: Any = object()


def _timeline_swarm_events(swarm: dict[str, Any]) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for sw in swarm.get("swarms") or []:
        if not isinstance(sw, dict) or not sw.get("id"):
            continue
        swarm_id = str(sw["id"])
        swarm_title = str(sw.get("title") or swarm_id)
        sw_status = str(sw.get("status") or "running")
        sw_ts = _timestamp_iso(
            sw.get("updated_at") or sw.get("finished_at") or sw.get("created_at")
        )
        counts = sw.get("counts") if isinstance(sw.get("counts"), dict) else {}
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
        board = sw.get("board") if isinstance(sw.get("board"), list) else []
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
            "control_actions": list(decision_rec.get("control_actions") or [])
            if isinstance(decision_rec.get("control_actions"), list)
            else [],
            "swarm_control_actions": list(decision_rec.get("swarm_control_actions") or [])
            if isinstance(decision_rec.get("swarm_control_actions"), list)
            else [],
            "acknowledgement": decision_rec.get("acknowledgement"),
            "storage_action": decision_rec.get("storage_action"),
            "registration_action": decision_rec.get("registration_action"),
            "worker_wait_action": decision_rec.get("worker_wait_action"),
            "report_assessment_action": decision_rec.get("report_assessment_action"),
        },
    }


def build_live_timeline(
    root: Path,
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
            from .research_swarm import read_swarm_status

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
    swarm = status_dict.get("swarm") if isinstance(status_dict.get("swarm"), dict) else {}
    swarm_counts = swarm.get("counts") if isinstance(swarm.get("counts"), dict) else {}
    active_swarm_workers = int(
        swarm_counts.get("active")
        or (
            int(swarm_counts.get("running") or 0)
            + int(swarm_counts.get("queued") or 0)
            + int(swarm_counts.get("waiting") or 0)
        )
        or len(swarm.get("active_workers") or [])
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
    raw_fin = status_dict.get("finalization")
    fin = raw_fin if isinstance(raw_fin, dict) else {}
    fin_state = str(fin.get("status") or fin.get("report_status") or "").lower()
    fin_phase = str(fin.get("phase") or "").lower()
    ww = status_dict.get("worker_wait") if isinstance(status_dict.get("worker_wait"), dict) else {}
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
                for sw in (swarm.get("swarms") or [])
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
    state = status_dict.get("state") if isinstance(status_dict.get("state"), dict) else {}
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


def _bound_text_tail(text: str, limit: int) -> tuple[str, int, bool]:
    raw = text.encode("utf-8", errors="replace")
    total = len(raw)
    if total <= limit:
        return text, total, False
    return raw[-limit:].decode("utf-8", errors="replace"), total, True


def _read_bounded_tail(path: Path, limit: int, *, container: Path) -> tuple[str, int, bool]:
    if path.is_symlink() or not path.is_file():
        return "", 0, False
    try:
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(container):
            return "", 0, False
        size = resolved.stat().st_size
        with resolved.open("rb") as stream:
            if size > limit:
                stream.seek(size - limit)
                chunk = stream.read(limit)
                truncated = True
            else:
                chunk = stream.read(limit)
                truncated = False
        return chunk.decode("utf-8", errors="replace"), size, truncated
    except OSError:
        return "", 0, False


def read_study_experiment(root: Path, experiment_id: str) -> dict[str, Any]:
    if not _valid_experiment_id(experiment_id):
        raise ValueError("Invalid experiment id")
    root_path = Path(root).resolve()
    exp_root = root_path / "experiments"
    if exp_root.is_symlink() or not exp_root.is_dir():
        raise FileNotFoundError(f"Experiment not found: {experiment_id}")
    exp_root_resolved = exp_root.resolve()
    record_path = exp_root / f"{experiment_id}.json"
    if record_path.is_symlink():
        raise ValueError("Invalid experiment path")
    if not record_path.is_file():
        raise FileNotFoundError(f"Experiment not found: {experiment_id}")
    resolved_record = record_path.resolve()
    if not resolved_record.is_relative_to(exp_root_resolved):
        raise ValueError("Invalid experiment path")
    record = _read_non_symlink_json(resolved_record)
    if record is None:
        raise ValueError("Experiment record is unreadable")
    record = dict(record)
    record.setdefault("id", experiment_id)
    summary = _summarize_experiment(root_path, record)
    execution = record.get("execution") if isinstance(record.get("execution"), dict) else {}
    exp_dir = exp_root / experiment_id
    exp_dir_safe = (
        not exp_dir.is_symlink()
        and exp_dir.is_dir()
        and exp_dir.resolve().is_relative_to(exp_root_resolved)
    )
    if isinstance(execution.get("stdout"), str) and execution["stdout"]:
        stdout_text, stdout_bytes, stdout_trunc = _bound_text_tail(
            execution["stdout"], MAX_STUDY_EXPERIMENT_CONSOLE_BYTES
        )
    elif exp_dir_safe:
        stdout_text, stdout_bytes, stdout_trunc = _read_bounded_tail(
            exp_dir / "stdout.log", MAX_STUDY_EXPERIMENT_CONSOLE_BYTES, container=exp_root_resolved
        )
    else:
        stdout_text, stdout_bytes, stdout_trunc = "", 0, False
    if isinstance(execution.get("stderr"), str) and execution["stderr"]:
        stderr_text, stderr_bytes, stderr_trunc = _bound_text_tail(
            execution["stderr"], MAX_STUDY_EXPERIMENT_CONSOLE_BYTES
        )
    elif exp_dir_safe:
        stderr_text, stderr_bytes, stderr_trunc = _read_bounded_tail(
            exp_dir / "stderr.log", MAX_STUDY_EXPERIMENT_CONSOLE_BYTES, container=exp_root_resolved
        )
    else:
        stderr_text, stderr_bytes, stderr_trunc = "", 0, False
    if stdout_text and stderr_text:
        combined = stdout_text.rstrip("\n") + "\n\n[stderr]\n" + stderr_text
    elif stdout_text:
        combined = stdout_text
    elif stderr_text:
        combined = "[stderr]\n" + stderr_text
    else:
        combined = ""
    console_excerpt, _, excerpt_trunc = _bound_text_tail(
        combined, MAX_STUDY_EXPERIMENT_CONSOLE_BYTES
    )
    return {
        "experiment_id": summary["id"],
        "status": summary["status"],
        "stage": summary["stage"],
        "purpose": summary["purpose"],
        "command": summary["command"],
        "returncode": summary["returncode"],
        "timed_out": summary["timed_out"],
        "cancelled": summary["cancelled"],
        "elapsed_seconds": summary["elapsed_seconds"],
        "machine": summary["machine"],
        "stdout": stdout_text,
        "stderr": stderr_text,
        "console_excerpt": console_excerpt,
        "truncated": bool(stdout_trunc or stderr_trunc or excerpt_trunc),
        "stdout_bytes": stdout_bytes,
        "stderr_bytes": stderr_bytes,
        "outputs": summary["outputs"],
        "artifacts": summary["artifacts"],
        "error": summary["error"],
    }


def supervisor_directory(root):
    launch = read(Path(root) / "study-launch.json")
    return Path(launch.get("state_dir") or Path(root) / "supervisor")


def _empty_swarm_status(limits=None):
    limits = limits or {}
    return dict(
        enabled=bool(limits.get("enabled", False)),
        effective_max_workers=limits.get("max_workers", 0),
        policy_cap=limits.get("policy_cap", 0),
        counts=dict(
            total=0,
            active=0,
            queued=0,
            waiting=0,
            running=0,
            succeeded=0,
            failed=0,
            cancelled=0,
            skipped=0,
        ),
        swarms=[],
        active_workers=[],
        recent_completed=[],
        recent_board=[],
    )


def _project_report_assessments_readonly(root: Path) -> list[dict[str, Any]]:
    """Project report assessment reconciliation in memory without locking or writing."""
    req_dir = Path(root) / "report_requests"
    if not req_dir.is_dir() or req_dir.is_symlink():
        return []
    records: list[dict[str, Any]] = []
    for path in sorted(req_dir.glob("*.json")):
        rec = _read_non_symlink_json(path)
        if rec is not None:
            records.append(dict(rec))
    if not records:
        return records
    final = _read_non_symlink_json(Path(root) / "finalization.json")
    verdict: dict[str, Any] | None = None
    if final and final.get("report_status") in {"reviewed", "needs_revision"}:
        from .research_finalization import ReportAssessment

        try:
            verdict = ReportAssessment.model_validate(final["assessment"]).model_dump(mode="json")
            for key in ("report", "packet"):
                rel = final.get(key)
                if not isinstance(rel, str):
                    verdict = None
                    break
                target = resolve_contained_file(Path(root), rel)
                if sha256_file(target) != final[key + "_sha256"]:
                    verdict = None
                    break
        except (FileNotFoundError, OSError, KeyError, ValueError):
            verdict = None
    if verdict is None or final is None:
        return records
    projected: list[dict[str, Any]] = []
    for record in records:
        if (
            record.get("status") in {"queued", "running", "failed", "deferred"}
            and record.get("report_sha256") == final.get("report_sha256")
            and record.get("packet_sha256") == final.get("packet_sha256")
            and record.get("report") == final.get("report")
            and record.get("packet") == final.get("packet")
        ):
            item = dict(record)
            if item.get("error"):
                prev = list(item.get("previous_errors") or [])
                prev.append(item.pop("error"))
                item["previous_errors"] = prev
            item.update(
                status="resolved",
                assessment=verdict,
                resolved_at=final.get("finished_at") or final.get("updated_at"),
                reviewed_during_finalization=True,
            )
            projected.append(item)
        else:
            projected.append(record)
    return projected


def _project_worker_wait_readonly(
    root: Path,
    *,
    projected_reports: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Project effective worker wait state in memory without locking or writing."""
    root_path = Path(root)
    try:
        wait_path = resolve_contained_file(root_path, "worker_wait.json")
    except (FileNotFoundError, ValueError, OSError):
        return dict(status="active")
    value = _read_non_symlink_json(wait_path)
    if value is None:
        return dict(status="active")
    if value.get("status") != "waiting":
        return dict(value)
    report_map = {
        str(rec["id"]): rec
        for rec in (projected_reports or ())
        if isinstance(rec, dict) and isinstance(rec.get("id"), str)
    }
    changes: list[dict[str, Any]] = []
    subjects = value.get("subjects")
    if isinstance(subjects, dict):
        for kind, identifiers in subjects.items():
            if not isinstance(kind, str) or not isinstance(identifiers, list):
                continue
            try:
                clean_kind = validate_identifier(kind, label="wait subject kind")
            except ValueError:
                continue
            for identifier in identifiers:
                try:
                    clean_id = validate_identifier(identifier, label="wait subject id")
                except ValueError:
                    continue
                record = report_map.get(clean_id) if clean_kind == "report_requests" else None
                if record is None:
                    try:
                        rec_path = resolve_contained_file(
                            root_path, Path(clean_kind) / f"{clean_id}.json"
                        )
                    except (FileNotFoundError, ValueError, OSError):
                        continue
                    record = _read_non_symlink_json(rec_path)
                if isinstance(record, dict) and record.get("status") not in {
                    "queued",
                    "running",
                    "waiting_deps",
                }:
                    changes.append(
                        dict(kind=clean_kind, id=clean_id, status=record.get("status"))
                    )
    messages_dir = root_path / "operator_steering" / "messages"
    operator_ids: set[str] = set()
    if messages_dir.is_dir() and not messages_dir.is_symlink():
        operator_ids = {p.stem for p in messages_dir.glob("*.json")}
    seen_ids = set(value["operator_ids"]) if isinstance(value.get("operator_ids"), list) else set()
    if operator_ids - seen_ids:
        changes.append(dict(kind="operator_steering", status="new_guidance"))
    if changes:
        projected = dict(value)
        projected.update(status="woken", wake_events=changes, woken_at=time.time())
        return projected
    return dict(value)


def study_status(root):
    root = Path(root)
    manifest = read(root / "research.json") or read(root / "mvp_manifest.json")
    launch = read(root / "study-launch.json")
    directory = supervisor_directory(root)
    state = read(directory / "state.json")
    mode = (
        read(root / "study-mode.json").get("mode")
        or state.get("mode")
        or ("minimal" if (root / "research.json").exists() else state.get("workflow", "structured"))
    )
    raw_experiments = [
        rec
        for p in sorted((root / "experiments").glob("*.json"))
        if (rec := _read_non_symlink_json(p)) is not None
    ]
    if mode != "minimal":
        raw_experiments = [
            rec
            for p in sorted((root / "jobs/jobs").glob("*/state.json"))
            if (rec := _read_non_symlink_json(p)) is not None
        ]
    reviews = [read(p) for p in sorted((root / "reviews").glob("*.json"))]
    raw_experiments.sort(key=lambda e: str(e.get("created_at", "")))
    reviews.sort(key=lambda r: r.get("created_at", 0))
    now = time.time()
    started = manifest.get("created_at") or state.get("started_at", now)
    deadline = (
        manifest["deadline"]
        if manifest.get("budget_extensions")
        else state.get("deadline", manifest.get("deadline", now))
    )
    status = state.get("status", "initialized")
    recorded_status = status
    if deadline <= now and status not in {"completed", "cancelled"}:
        status = "budget_exhausted"
    elif status == "running":
        from .mvp_launch import load_supervisor_record, process_identity_matches

        identity = load_supervisor_record(root)
        if identity and not process_identity_matches(identity):
            status = "interrupted"
    early_stop = (
        recorded_status in {"paused_external_error", "interrupted"}
        and state.get("updated_at", now) < deadline
    )
    elapsed_end = (
        min(now, state.get("updated_at", now))
        if early_stop
        else min(now, deadline)
        if status in {"running", "budget_exhausted"}
        else state.get("updated_at", now)
    )
    counts = Counter(e.get("status", "unknown") for e in raw_experiments)
    activity = state.get("activity", "Starting backend")
    if state.get("waiting_for"):
        activity = "Running numerical experiments"
    report_assessments = _project_report_assessments_readonly(root)
    worker_wait = {}
    if mode == "minimal" and (root / "worker_wait.json").exists():
        worker_wait = _project_worker_wait_readonly(root, projected_reports=report_assessments)
        if worker_wait.get("status") == "waiting":
            activity = "Waiting for feedback · " + str(worker_wait.get("reason") or "")
    if status != "running":
        activity = status.replace("_", " ")
        if status == "completed" and (root / "campaign_closeout.json").exists():
            activity = state.get("activity") or "Investigation finished"
        if status == "paused_external_error" and state.get("last_error"):
            activity = state.get("provider_attention") or (activity + ": " + state["last_error"])
        if status == "budget_exhausted" and early_stop:
            activity += " · stopped early: " + str(state.get("last_error") or recorded_status)
    if state.get("provider_next_retry_at") and status == "running":
        activity = (
            f"Reconnecting provider (attempt {state.get('provider_retry_count', 0)}, "
            f"{max(0, state['provider_next_retry_at'] - now):.0f}s to retry)"
        )
    if (
        status == "running"
        and worker_wait.get("status") != "waiting"
        and state.get("no_progress_streak", 0) >= 2
    ):
        activity += f" · {state['no_progress_streak']} turns without observed progress"
    by_thread = dict(state.get("usage_by_thread", {}))
    if state.get("active_usage_directory") and status == "running":
        from .provider_usage import request_accounting

        active = Path(state["active_usage_directory"])
        if active.resolve().is_relative_to(directory.resolve()):
            current = request_accounting(active / "response.json")
            if current is not None:
                by_thread[active.resolve().relative_to(directory.resolve()).as_posix()] = current
    if mode == "minimal":
        try:
            from .research_swarm import active_swarm_usage_overlay
        except ImportError:
            active_swarm_usage_overlay = None
        if active_swarm_usage_overlay is not None:
            collected_swarm = set(state.get("swarm_usage_collected", []))
            for thread_key, counter in active_swarm_usage_overlay(root, collected_swarm).items():
                by_thread[thread_key] = counter
    counters = list(by_thread.values())
    usage = {
        k: sum(u.get(k, 0) for u in counters)
        for k in ["input_tokens", "output_tokens", "cached_input_tokens", "reasoning_output_tokens"]
    }
    from .research_methods import instrument_requirement

    by_role, cache_complete = {}, {}
    for name, counter in by_thread.items():
        role = state.get("usage_roles_by_thread", {}).get(name) or (
            "swarm_worker"
            if name.startswith("sw_")
            else "memory"
            if name.startswith("journal-summary-")
            else "reviewer"
            if name.startswith(("oversight-", "judge-", "review-"))
            else "director"
            if name.startswith("director-")
            else "worker"
            if name.startswith("turn-")
            else "other"
        )
        row = by_role.setdefault(
            role, dict(input_tokens=0, output_tokens=0, requests=0, cached_input_tokens=0)
        )
        for key in row:
            row[key] += counter.get(key, 0)
        cache_complete[role] = cache_complete.get(role, True) and bool(
            counter.get("cache_usage_complete", "cached_input_tokens" in counter)
        )
    for role, row in by_role.items():
        complete = cache_complete[role]
        row["cache_usage_complete"] = complete
        row["uncached_input_tokens"] = (
            row["input_tokens"] - row["cached_input_tokens"]
            if complete and row["input_tokens"] >= row["cached_input_tokens"]
            else None
        )
    usage_details = dict(
        by_role=by_role,
        requests=sum(u.get("requests", 0) for u in counters),
        request_count_complete=bool(counters) and all("requests" in u for u in counters),
        requests_without_usage=sum(u.get("requests_without_usage", 0) for u in counters),
        cache_usage_complete=bool(counters)
        and all(u.get("cache_usage_complete", "cached_input_tokens" in u) for u in counters),
        reasoning_usage_complete=bool(counters)
        and all(
            u.get("reasoning_usage_complete", "reasoning_output_tokens" in u) for u in counters
        ),
        cost_status="unavailable",
        cost_note=USAGE_COST_NOTE,
        unreported_native_threads=len(state.get("usage_unreported_threads", {}))
        if "usage_unreported_threads" in state
        else None,
        unreported_native_by_role=dict(Counter(state.get("usage_unreported_threads", {}).values())),
        unidentified_calls=state.get("usage_unidentified_calls", 0),
        legacy_unmeasured_calls=state.get("usage_legacy_unmeasured_calls", 0)
        if "usage_unreported_threads" in state
        else state.get("usage_incomplete_turns", 0),
        coverage_since=state.get("usage_coverage_since"),
    )
    available = set(manifest.get("capability_hashes", {}))
    available.update(
        r["name"]
        for p in (root / "capability_additions").glob("*.json")
        if (r := read(p)).get("name")
    )
    progress = []
    if mode == "minimal" and (root / "progress").is_dir():
        from .research_service import ResearchService

        progress = ResearchService(root).progress_summary(max(0, deadline - now))
    director_decisions = []
    if (root / "director").is_dir():
        if (root / "research.json").is_file():
            from .research_service import ResearchService

            try:
                director_decisions = ResearchService(root).director_status()
            except (OSError, ValueError, KeyError):
                director_decisions = _read_director_decisions_readonly(root)
        else:
            director_decisions = _read_director_decisions_readonly(root)
    resource_limits, resource_policy, solver_development, registration = {}, {}, {}, {}
    if mode == "minimal":
        from .research_service import ResearchService

        service = ResearchService(root)
        # Read-only usage/status also supports historical or partial study manifests.
        # Missing allowances are unknown; do not invent admission limits for these records.
        if all(k in manifest for k in ("max_experiment_bytes", "max_total_bytes")):
            resource_limits = service.storage_limits()
        resource_policy = service.resource_policy()
        solver_development = service.solver_development_status()
        registration = service.registration_status()
    from .research_budget import budget_status
    from .research_finalization import report_status
    from .research_limits import effective_swarm_limits

    if mode == "minimal":
        swarm_limits = effective_swarm_limits(root, manifest=manifest)
        swarm_policy = dict(
            enabled=swarm_limits["enabled"],
            max_workers=swarm_limits["policy_cap"] if swarm_limits["enabled"] else 0,
            effective_max_workers=swarm_limits["max_workers"],
            override=swarm_limits["override"],
            default_timeout_seconds=swarm_limits["default_timeout_seconds"],
        )
        try:
            from .research_swarm import read_swarm_status
        except ImportError:
            read_swarm_status = None
        swarm = (
            read_swarm_status(root, manifest=manifest)
            if read_swarm_status is not None
            else _empty_swarm_status(swarm_limits)
        )
        budget_control = budget_status(root, manifest=manifest, experiments=raw_experiments) | dict(
            swarm_enabled=swarm_limits["enabled"],
            swarm_policy_cap=swarm_limits["policy_cap"],
        )
    else:
        swarm_policy = dict(enabled=False, max_workers=0, effective_max_workers=0, override=None)
        swarm = _empty_swarm_status()
        budget_control = {
            "supported": False,
            "can_extend": False,
            "swarm_enabled": False,
            "swarm_policy_cap": 0,
        }

    live_exp_list = build_live_experiments(
        root, raw_experiments=raw_experiments if mode == "minimal" else None
    )
    swarm_imports = build_live_swarm_imports(root)
    steering_records = _read_steering_records(root)
    timeline = build_live_timeline(
        root,
        experiments=live_exp_list,
        director_decisions=director_decisions,
        swarm=swarm,
        swarm_imports=swarm_imports,
        steering_records=steering_records,
        reviews=reviews,
    )
    result = dict(
        budget_control=budget_control,
        swarm=swarm,
        swarm_policy=swarm_policy,
        finalization=report_status(root, manifest),
        report_assessments=report_assessments,
        campaign_closeout=read(root / "campaign_closeout.json"),
        worker_wait=worker_wait,
        director_policy=manifest.get("director_policy", {"enabled": False}),
        director_route=state.get("director_route", state.get("reviewer_route", {})),
        background_review=state.get("background_review"),
        director_decisions=director_decisions,
        resource_limits=resource_limits,
        resource_policy=resource_policy,
        registration=registration,
        solver_development=solver_development,
        director_next_review_at=state.get("director_next_review_at"),
        director_deferred_count=state.get("director_deferred_count", 0),
        diagnostic_errors=state.get("diagnostic_errors", {}),
        recorded_error=state.get("last_error") if early_stop else None,
        stopped_with_remaining_seconds=max(0, deadline - state["updated_at"])
        if early_stop
        else None,
        live_experiments=[
            {
                k: e.get(k)
                for k in ["id", "status", "monitor", "telemetry", "cancel_requested", "stop_reason"]
            }
            for e in raw_experiments
            if e.get("monitor") and e.get("status") in {"queued", "running"}
        ],
        receipt_progress=progress,
        execution_costs=[
            dict(
                id=e["id"],
                source=e.get("binding", {}).get("source"),
                args=e.get("binding", {}).get("args", []),
                machine=e.get("machine", "local"),
                status=e["status"],
                stage=e.get("stage"),
                wall_seconds=e["execution"]["wall_seconds"],
                end_to_end_seconds=max(0, e["finished_at"] - e["created_at"])
                if all(
                    type(e.get(k)) in {int, float} and math.isfinite(e[k])
                    for k in ("finished_at", "created_at")
                )
                else None,
            )
            for e in reversed(raw_experiments)
            if (e.get("execution") or {}).get("wall_seconds") is not None
        ][:6],
        execution_backend="worker-pool"
        if manifest.get("execution_pool")
        else launch.get(
            "execution_backend",
            manifest.get(
                "execution_backend",
                manifest.get("config", {}).get("execution_backend", "bubblewrap"),
            ),
        ),
        provider_retry_count=state.get("provider_retry_count", 0),
        provider_error_category=state.get("provider_error_category"),
        provider_attention=state.get("provider_attention")
        if status == "paused_external_error"
        else None,
        provider_wait_seconds=state.get("provider_wait_seconds", 0),
        failed_provider_turn_seconds=state.get("failed_provider_turn_seconds", 0),
        oversight_count=state.get("oversight_count", 0),
        oversight_feedback=state.get("oversight_feedback"),
        no_progress_streak=state.get("no_progress_streak", 0),
        session_recoveries=state.get("session_recoveries", 0),
        methods=[read(p) for p in sorted((root / "methods").glob("*.json"))],
        usage=usage,
        usage_details=usage_details,
        instrument_requirement=instrument_requirement(manifest, available=sorted(available)),
        usage_available=any(
            u.get("accounting") != "provider_requests" or u.get("reported_requests", 0)
            for u in counters
        ),
        usage_incomplete_turns=state.get("usage_incomplete_turns", 0),
        mode=mode,
        backend=launch.get("backend", state.get("backend", "unknown")),
        model=launch.get("model", state.get("model", "unknown")),
        status=status,
        recorded_status=recorded_status,
        budget_expired=deadline <= now,
        activity=activity,
        round=state.get("round", 0),
        elapsed=max(0, elapsed_end - started),
        remaining=max(0, deadline - now),
        budget=max(0, deadline - started),
        heartbeat=state.get("heartbeat_at"),
        last_activity=state.get("last_activity_at"),
        experiments=live_exp_list,
        raw_experiments=raw_experiments,
        swarm_imports=swarm_imports,
        timeline=timeline,
        experiment_counts=dict(counts),
        reviews=reviews,
        state=state,
        hypothesis=manifest.get("hypothesis", ""),
        launch=launch,
        manifest=manifest,
    )
    result["now"] = build_live_now(
        result, experiments=live_exp_list, steering_records=steering_records
    )
    return result


def status_line(status):
    counts = status["experiment_counts"]
    placement = ""
    if status.get("execution_backend") == "worker-pool":
        active = Counter(
            e["machine"]
            for e in status["experiments"]
            if e.get("machine") and e["status"] in {"queued", "running"}
        )
        unreachable = sorted(
            {
                e["machine"]
                for e in status["experiments"]
                if e.get("machine") and e.get("transport_status") == "unreachable"
            }
        )
        if active:
            placement += " | workers " + ", ".join(
                f"{name}:{n}" for name, n in sorted(active.items())
            )
        if unreachable:
            placement += " | SSH unreachable " + ", ".join(unreachable)
    swarm_counts = (status.get("swarm") or {}).get("counts") or {}
    if swarm_counts.get("total", 0) > 0:
        placement += (
            f" | swarm {swarm_counts.get('running', 0)} running / "
            f"{swarm_counts.get('succeeded', 0)} done / "
            f"{swarm_counts.get('failed', 0)} failed ({swarm_counts.get('total', 0)} total)"
        )
    return (
        f"{status['mode']} · {status['backend']}/{status['model']} · "
        f"{status.get('execution_backend', 'bubblewrap')} | "
        f"{status['activity']} | {int(status['elapsed']) // 60:02d}:"
        f"{int(status['elapsed']) % 60:02d} elapsed · {int(status['remaining']) // 60}m left | "
        f"jobs {counts.get('running', 0)} running / {counts.get('succeeded', 0)} done / "
        f"{counts.get('failed', 0)} failed | "
        f"reviews {sum(r.get('status') == 'queued' for r in status['reviews'])} queued · "
        f"oversight {status.get('oversight_count', 0)} | "
        f"tokens {status['usage']['input_tokens']:,} in / "
        f"{status['usage']['output_tokens']:,} out · "
        f"provider wait {status.get('provider_wait_seconds', 0) / 60:.1f}m{placement}"
    )


class TerminalProgress:
    def __init__(self, root, *, quiet=False, stream=None):
        self.root, self.quiet = root, quiet
        self.stream = stream or sys.stderr
        self.stop = threading.Event()
        self.thread = None
        self.tty_drawn = False

    def __enter__(self):
        if not self.quiet:
            self.thread = threading.Thread(target=self._watch, daemon=True)
            self.thread.start()
        return self

    def _watch(self):
        previous, last = None, 0
        tty = self.stream.isatty()
        while not self.stop.is_set():
            status = study_status(self.root)
            key = (
                status["activity"],
                status["experiment_counts"],
                [(r.get("id"), r.get("status")) for r in status["reviews"]],
                (status.get("swarm") or {}).get("counts"),
            )
            if tty or key != previous or time.monotonic() - last >= 30:
                line = status_line(status)
                if tty:
                    import shutil

                    width = shutil.get_terminal_size((120, 24)).columns
                    usage = status["usage"]
                    accounting = (
                        f"Tokens {usage['input_tokens']:,} in / {usage['output_tokens']:,} out | "
                        f"Retry wait {status.get('provider_wait_seconds', 0) / 60:.1f}m | "
                        f"Requests {status['usage_details']['requests']}"
                    )
                    if self.tty_drawn:
                        self.stream.write("\033[F")
                    self.stream.write("\r\033[K" + line[: max(20, width - 1)] + "\n")
                    self.stream.write("\r\033[K" + accounting[: max(20, width - 1)])
                    self.tty_drawn = True
                else:
                    self.stream.write(line + "\n")
                self.stream.flush()
                previous, last = key, time.monotonic()
            self.stop.wait(1)

    def __exit__(self, *exc):
        self.stop.set()
        if self.thread:
            self.thread.join(timeout=2)
            prefix = "\r\033[K\033[F\033[K" if self.tty_drawn else ""
            self.stream.write(prefix + status_line(study_status(self.root)) + "\n")
            self.stream.write(f"Records: {self.root}\n")
            self.stream.flush()


def minimal_snapshot(root):
    from .mvp_agent import MVPLoopState
    from .mvp_monitor import (
        ArtifactPaths,
        ClaimSummary,
        ComputeExecutionSummary,
        CurrentAction,
        HeartbeatObservation,
        HumanizedEvent,
        MVPRunSnapshot,
        RunIdentity,
        RunPhase,
        TerminalReportSummary,
        TokenUsageSummary,
    )

    root = Path(root)
    status = study_status(root)
    state, manifest = status["state"], status["manifest"]
    phases = {
        "running": RunPhase.INCOMPLETE,
        "initialized": RunPhase.INITIALIZED,
        "paused": RunPhase.PAUSED,
        "paused_external_error": RunPhase.PROVIDER_FAILED,
    }
    try:
        phase = RunPhase(status["status"])
    except ValueError:
        phase = phases.get(status["status"], RunPhase.INCOMPLETE)
    nodes = [dict(id="root", statement=status["hypothesis"], parent=None)]
    nodes += [read(p) for p in sorted((root / "commitments").glob("*.json"))]
    claims = []
    for node in nodes:
        reviews = [r for r in status["reviews"] if r.get("claim") == node["id"]]
        accepted = [r for r in reviews if r.get("verdict", {}).get("decision") == "approved"]
        verdict = accepted[-1].get("verdict", {}) if accepted else {}
        claims.append(
            ClaimSummary(
                id=node["id"],
                status=verdict.get("disposition", "open"),
                kind="scientific",
                relation="root" if node["id"] == "root" else "repairs",
                parent_id=node.get("parent"),
                statement=node["statement"],
                evidence_count=sum(len(r.get("experiments", [])) for r in reviews),
                sufficient_evidence_count=sum(len(r.get("experiments", [])) for r in accepted),
                closed_reason=verdict.get("rationale"),
            )
        )
    executions = tuple(
        ComputeExecutionSummary(
            id=e["id"],
            iteration=i,
            action_name="run_python",
            description=e.get("binding", {}).get("source", e["id"]),
            status=e["status"],
            returncode=e.get("execution", {}).get("returncode"),
            console_excerpt=(
                e.get("execution", {}).get("stdout", "")
                + "\n"
                + e.get("execution", {}).get("stderr", "")
            )[-12000:].strip()
            or None,
            capability=e.get("binding", {}).get("capability"),
            machine=e.get("machine", "local"),
            remote_job=e.get("remote_job"),
            transport_status=e.get("transport_status"),
            assigned_gpu_ids=e.get("assigned_gpu_ids") or [],
            active_claim_id=e.get("commitment") or "root",
            elapsed_wall_seconds=max(
                0,
                (_timestamp_seconds(e.get("finished_at")) or time.time())
                - (
                    _timestamp_seconds(e.get("started_at"))
                    or _timestamp_seconds(e.get("created_at"))
                    or time.time()
                ),
            ),
        )
        for i, e in enumerate(status.get("raw_experiments", []), 1)
    )
    events = []
    for r in status["reviews"][-40:]:
        verdict = r.get("verdict", {})
        events.append(
            HumanizedEvent(
                sequence=len(events),
                kind="review",
                summary=f"{r.get('claim')}: {verdict.get('disposition', r.get('status'))}",
                research_note=verdict.get("rationale"),
                outcome=verdict.get("decision"),
            )
        )
    current = CurrentAction(
        iteration=max(1, status["round"]),
        description=status["activity"],
        pending=status["status"] == "running",
        model=status["model"],
        route=status["backend"],
    )
    now = datetime.now(UTC)
    report = None
    if (root / "research_report.json").exists():
        accepted = [c for c in claims if c.status in {"supported", "falsified"}]
        conclusion = "\n\n".join(
            f"**{c.status.title()}**: {c.statement}\n\n{c.closed_reason or ''}" for c in accepted
        )
        if status["status"] != "completed":
            conclusion = (
                "No completed scientific conclusion. Study status: "
                + status["activity"]
                + ".\n\n"
                + conclusion
            )
        finishing = status.get("finalization", {})
        if finishing:
            report_state = finishing.get("report_status", "not_started").replace("_", " ")
            conclusion = f"Report status: {report_state}.\n\n" + conclusion
        report = TerminalReportSummary(
            status=status["status"],
            final_answer=conclusion or "No accepted scientific conclusion.",
            iterations=status["round"],
            elapsed_wall_seconds=status["elapsed"],
        )
    return MVPRunSnapshot(
        phase=phase,
        phase_label=status["status"].replace("_", " ").title(),
        identity=RunIdentity(
            run_directory=str(root),
            campaign_id=root.name,
            hypothesis=status["hypothesis"],
            campaign_instruction=manifest.get("operator_protocol"),
            config=dict(
                mode="minimal",
                backend=status["backend"],
                model=status["model"],
                execution_backend=status["execution_backend"],
                provider_retry_count=status["provider_retry_count"],
                provider_wait_seconds=status["provider_wait_seconds"],
            ),
            capability_hashes=manifest.get("capability_hashes", {}),
        ),
        configured_wall_seconds=status["budget"],
        elapsed_wall_seconds=status["elapsed"],
        iterations=status["round"],
        claims=tuple(claims),
        current_action=current,
        executions=executions,
        execution_total=len(executions),
        recent_events=tuple(events),
        loop_state=MVPLoopState(
            stage="falsification", role="falsifier", detail=status["activity"], updated_at=now
        ),
        latest_heartbeat=HeartbeatObservation(
            iteration=max(1, status["round"]),
            age_seconds=max(
                0, time.time() - state.get("heartbeat_at", state.get("updated_at", time.time()))
            ),
        ),
        artifacts=ArtifactPaths(
            run_directory=str(root),
            manifest=str(root / "research.json"),
            workspace=str(root / "research"),
            report=str(root / "research_report.json"),
        ),
        token_usage=TokenUsageSummary(
            prompt_tokens=status["usage"]["input_tokens"],
            completion_tokens=status["usage"]["output_tokens"],
            total_tokens=status["usage"]["input_tokens"] + status["usage"]["output_tokens"],
            cached_tokens=status["usage"]["cached_input_tokens"],
            reasoning_tokens=status["usage"]["reasoning_output_tokens"],
            label=(
                f"Reported: {status['usage']['input_tokens']:,} in / "
                f"{status['usage']['output_tokens']:,} out"
            )
            if status["usage_available"]
            else "Usage pending",
        ),
        last_model=status["model"],
        report=report,
        workspace_bytes=sum(
            meta.get("bytes", 0)
            for e in status.get("raw_experiments", [])
            if isinstance(e.get("artifacts"), dict)
            for meta in e["artifacts"].values()
            if isinstance(meta, dict)
        ),
        warnings=(
            ()
            if status["usage_available"]
            else ("No model usage reported yet.",)
        ),
    )


def native_snapshot_overlay(root, snapshot):
    """Keep the legacy scientific ledger, overlay the actual native supervisor activity."""
    from .mvp_monitor import (
        ComputeExecutionSummary,
        CurrentAction,
        HeartbeatObservation,
        RunPhase,
        TokenUsageSummary,
    )

    status = study_status(root)
    phase = snapshot.phase
    if status["status"] == "paused":
        phase = RunPhase.PAUSED
    elif status["status"] == "paused_external_error":
        phase = RunPhase.PROVIDER_FAILED
    elif status["status"] in ["cancelled", "budget_exhausted"]:
        phase = RunPhase(status["status"])
    usage = status["usage"]
    jobs = []
    jobs_dir = Path(root) / "jobs" / "jobs"
    for number, job in enumerate(status.get("raw_experiments", []), 1):
        identifier = job.get("job_id")
        if not identifier:
            continue
        try:
            safe_id = validate_identifier(identifier, label="job_id")
        except ValueError:
            continue
        request: dict[str, Any] = {}
        try:
            request_path = resolve_contained_file(jobs_dir, Path(safe_id) / "request.json")
        except (FileNotFoundError, ValueError, OSError):
            request_path = None
        if request_path is not None:
            loaded_req = read_json_safe(request_path, default=None, reject_symlink=True)
            if isinstance(loaded_req, dict):
                request = loaded_req
        raw_meta = request.get("metadata")
        meta = raw_meta if isinstance(raw_meta, dict) else {}
        jobs.append(
            ComputeExecutionSummary(
                id=safe_id,
                iteration=number,
                status=job["status"],
                action_name=meta.get("action", "run_python"),
                description=meta.get("research_note") or "Recorded numerical job",
                capability=meta.get("capability"),
                active_claim_id=meta.get("active_claim_id"),
                argv=tuple(meta.get("argv", [])),
                stage=meta.get("stage"),
            )
        )
    return snapshot.model_copy(
        update=dict(
            identity=snapshot.identity.model_copy(
                update={
                    "config": snapshot.identity.config
                    | dict(
                        mode=status["mode"],
                        backend=status["backend"],
                        model=status["model"],
                        execution_backend=status["execution_backend"],
                        provider_retry_count=status["provider_retry_count"],
                        provider_wait_seconds=status["provider_wait_seconds"],
                    )
                }
            ),
            phase=phase,
            phase_label=status["status"].replace("_", " ").title(),
            elapsed_wall_seconds=status["elapsed"],
            configured_wall_seconds=status["budget"],
            iterations=status["round"],
            last_model=status["model"],
            current_action=CurrentAction(
                iteration=max(1, status["round"]),
                description=status["activity"],
                pending=status["status"] == "running",
                model=status["model"],
                route=status["backend"],
            ),
            latest_heartbeat=HeartbeatObservation(
                iteration=max(1, status["round"]),
                age_seconds=max(0, time.time() - status["state"].get("heartbeat_at", time.time())),
            ),
            executions=tuple(jobs) or snapshot.executions,
            execution_total=len(jobs) or snapshot.execution_total,
            token_usage=TokenUsageSummary(
                prompt_tokens=usage["input_tokens"],
                completion_tokens=usage["output_tokens"],
                total_tokens=usage["input_tokens"] + usage["output_tokens"],
                cached_tokens=usage["cached_input_tokens"],
                reasoning_tokens=usage["reasoning_output_tokens"],
                label=f"Reported: {usage['input_tokens']:,} in / {usage['output_tokens']:,} out"
                if status["usage_available"]
                else "Usage pending",
            ),
        )
    )
