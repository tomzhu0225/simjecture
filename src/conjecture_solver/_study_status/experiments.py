"""Read-only experiment projection, console tailing, and swarm import listing."""

from __future__ import annotations

import math
import shlex
import time
from contextlib import suppress
from pathlib import Path, PurePosixPath
from typing import Any

from .io import (
    MAX_STUDY_EXPERIMENT_CONSOLE_BYTES,
    _as_dict,
    _bound_text_tail,
    _read_bounded_tail,
    _read_non_symlink_json,
    _safe_artifact_rel,
    _timestamp_iso,
    _timestamp_seconds,
    _timestamp_sort_key,
    _valid_experiment_id,
)


def _format_experiment_command(record: dict[str, Any]) -> str:
    direct = record.get("command")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()[:280]
    binding = _as_dict(record.get("binding"))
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
        parts = ["python3", src_str, *args] if src_str.endswith(".py") else [src_str, *args]
    elif cap:
        parts = [str(cap), *args]
    elif args:
        parts = args
    return shlex.join(parts)[:280] if parts else ""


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
            info = _as_dict(raw_artifacts.get(rel_name))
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
            info = _as_dict(remote.get(rel_name))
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


def _experiment_elapsed_seconds(
    record: dict[str, Any], execution: dict[str, Any]
) -> float | None:
    heartbeat = _as_dict(record.get("execution_heartbeat"))
    for candidate in (
        execution.get("wall_seconds"),
        record.get("elapsed_seconds"),
        heartbeat.get("elapsed_wall_seconds"),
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
    execution = _as_dict(record.get("execution"))
    binding = _as_dict(record.get("binding"))
    raw_stdout = execution.get("stdout")
    stdout_raw = raw_stdout if isinstance(raw_stdout, str) else ""
    raw_stderr = execution.get("stderr")
    stderr_raw = raw_stderr if isinstance(raw_stderr, str) else ""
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
    rec_stdout_bytes = record.get("stdout_bytes")
    rec_stderr_bytes = record.get("stderr_bytes")
    stdout_bytes = max(
        len(stdout_raw.encode("utf-8", errors="replace")),
        stdout_log_bytes,
        rec_stdout_bytes
        if isinstance(rec_stdout_bytes, int) and not isinstance(rec_stdout_bytes, bool)
        else 0,
    )
    stderr_bytes = max(
        len(stderr_raw.encode("utf-8", errors="replace")),
        stderr_log_bytes,
        rec_stderr_bytes
        if isinstance(rec_stderr_bytes, int) and not isinstance(rec_stderr_bytes, bool)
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
    root: str | Path,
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


def build_live_swarm_imports(root: str | Path, limit: int = 50) -> list[dict[str, Any]]:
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


def read_study_experiment(root: str | Path, experiment_id: str) -> dict[str, Any]:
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
    execution = _as_dict(record.get("execution"))
    exp_dir = exp_root / experiment_id
    exp_dir_safe = (
        not exp_dir.is_symlink()
        and exp_dir.is_dir()
        and exp_dir.resolve().is_relative_to(exp_root_resolved)
    )
    exec_stdout = execution.get("stdout")
    if isinstance(exec_stdout, str) and exec_stdout:
        stdout_text, stdout_bytes, stdout_trunc = _bound_text_tail(
            exec_stdout, MAX_STUDY_EXPERIMENT_CONSOLE_BYTES
        )
    elif exp_dir_safe:
        stdout_text, stdout_bytes, stdout_trunc = _read_bounded_tail(
            exp_dir / "stdout.log", MAX_STUDY_EXPERIMENT_CONSOLE_BYTES, container=exp_root_resolved
        )
    else:
        stdout_text, stdout_bytes, stdout_trunc = "", 0, False
    exec_stderr = execution.get("stderr")
    if isinstance(exec_stderr, str) and exec_stderr:
        stderr_text, stderr_bytes, stderr_trunc = _bound_text_tail(
            exec_stderr, MAX_STUDY_EXPERIMENT_CONSOLE_BYTES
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
