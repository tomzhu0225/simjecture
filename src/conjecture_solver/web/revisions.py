"""Lightweight campaign revision hashing and display metadata helpers."""

from __future__ import annotations

import hashlib
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def _scan_dir_revision(directory: Path, pattern: str = "*.json") -> str:
    if directory.is_symlink() or not directory.is_dir():
        return "-"
    count = 0
    latest = 0
    total_size = 0
    ino_xor = 0
    for entry in directory.glob(pattern):
        if entry.is_symlink():
            continue
        with suppress(OSError):
            st = entry.stat()
            count += 1
            total_size += st.st_size
            ino_xor ^= st.st_ino
            if st.st_mtime_ns > latest:
                latest = st.st_mtime_ns
    return f"{count}:{latest}:{total_size}:{ino_xor}"


def compute_revision(snapshot: Any = None, *, root: Path | None = None, live: Any = None) -> str:
    pieces: list[str] = []
    if isinstance(snapshot, dict):
        raw_inner = snapshot.get("snapshot")
        inner: dict[str, Any] = raw_inner if isinstance(raw_inner, dict) else {}
        pieces.extend(
            [
                str(snapshot.get("revision") or ""),
                str(inner.get("phase") or ""),
                str(inner.get("execution_status") or ""),
            ]
        )
    elif snapshot is not None:
        pieces.extend(
            [
                str(snapshot.transcript_cursor.inode),
                str(snapshot.transcript_cursor.offset),
                snapshot.phase.value,
            ]
        )
    if isinstance(live, dict):
        pieces.extend(
            [
                str(live.get("status") or ""),
                str(live.get("round") or ""),
                str(live.get("activity") or ""),
                str(len(live.get("experiments") or [])),
                str(len(live.get("timeline") or [])),
            ]
        )
    else:
        pieces.append(str(live))
    if root is None:
        return hashlib.sha256("|".join(pieces).encode()).hexdigest()[:20]
    for name in (
        "hypothesis_ledger.json",
        "mvp_report.json",
        "mvp_manifest.json",
        "transcript.jsonl",
        "research_report.json",
        "research.json",
        "study-launch.json",
        "study-mode.json",
        "campaign_closeout.json",
        "budget_requests",
        "supervisor/state.json",
        "worker_wait.json",
        "finalization.json",
        "report_requests",
        "operating_limits.json",
        "swarm_workers",
        "swarms",
        "operator_input/control.json",
        "operator_input/launch.json",
        "operator_input/dsh_activity.jsonl",
        "operator_input/dsh_state.json",
        "operator_steering/delivery.json",
        "RESULTS.md",
        "research/RESULTS.md",
        "research/research/RESULTS.md",
    ):
        path = root / name
        if path.is_symlink():
            pieces.append("-")
            continue
        try:
            st = path.stat()
            pieces.append(f"{st.st_ino}:{st.st_mtime_ns}:{st.st_size}")
        except OSError:
            pieces.append("-")
    swarms_dir = root / "swarms"
    if swarms_dir.is_dir() and not swarms_dir.is_symlink():
        for swarm_path in sorted(swarms_dir.iterdir()):
            if not swarm_path.is_dir() or swarm_path.is_symlink():
                continue
            for inner_name in ("swarm.json", "board.jsonl", "control.json"):
                target = swarm_path / inner_name
                if target.is_symlink():
                    pieces.append(f"{swarm_path.name}/{inner_name}:-")
                    continue
                try:
                    st = target.stat()
                    pieces.append(
                        f"{swarm_path.name}/{inner_name}:{st.st_ino}:{st.st_mtime_ns}:{st.st_size}"
                    )
                except OSError:
                    pieces.append(f"{swarm_path.name}/{inner_name}:-")
    pieces.append("swarm_workers:" + _scan_dir_revision(root / "swarm_workers", "*.json"))
    pieces.append("experiments:" + _scan_dir_revision(root / "experiments", "*.json"))
    exp_dir = root / "experiments"
    if exp_dir.is_dir() and not exp_dir.is_symlink():
        log_count = log_latest = log_size = 0
        for child in exp_dir.iterdir():
            if child.is_symlink() or not child.is_dir():
                continue
            for log_name in ("stdout.log", "stderr.log"):
                log_path = child / log_name
                if log_path.is_symlink():
                    continue
                with suppress(OSError):
                    st = log_path.stat()
                    log_count += 1
                    log_size += st.st_size
                    if st.st_mtime_ns > log_latest:
                        log_latest = st.st_mtime_ns
        pieces.append(f"exp_logs:{log_count}:{log_latest}:{log_size}")
    pieces.append("director:" + _scan_dir_revision(root / "director", "*.json"))
    pieces.append("director_acks:" + _scan_dir_revision(root / "director-acks", "*.json"))
    pieces.append("reviews:" + _scan_dir_revision(root / "reviews", "*.json"))
    pieces.append(
        "steering_msgs:" + _scan_dir_revision(root / "operator_steering" / "messages", "*.json")
    )
    pieces.append("swarm_imports:" + _scan_dir_revision(root / "swarm_imports", "*.json"))
    pieces.append("budget_reqs:" + _scan_dir_revision(root / "budget_requests", "*.json"))
    pieces.append("report_reqs:" + _scan_dir_revision(root / "report_requests", "*.json"))
    pieces.append("methods:" + _scan_dir_revision(root / "methods", "*.json"))
    pieces.append("progress:" + _scan_dir_revision(root / "progress", "*.json"))
    pieces.append("cap_add:" + _scan_dir_revision(root / "capability_additions", "*.json"))
    jobs_dir = root / "jobs" / "jobs"
    if jobs_dir.is_dir() and not jobs_dir.is_symlink():
        pieces.append("jobs:" + _scan_dir_revision(jobs_dir, "*/state.json"))
    if (root / "study-launch.json").exists():
        from ..study_status import supervisor_directory

        with suppress(OSError):
            st = (supervisor_directory(root) / "state.json").stat()
            pieces.append(f"{st.st_ino}:{st.st_mtime_ns}:{st.st_size}")
    return hashlib.sha256("|".join(pieces).encode()).hexdigest()[:20]


def latest_campaign_mtime(root: Path) -> datetime | None:
    newest: int | None = None
    for name in (
        "mvp_report.json",
        "research.json",
        "research_report.json",
        "supervisor/state.json",
        "hypothesis_ledger.json",
        "transcript.jsonl",
        "mvp_manifest.json",
        "operator_input/launch.json",
        "operator_input/dsh_activity.jsonl",
        "operator_input/dsh_state.json",
    ):
        try:
            stamp = (root / name).stat().st_mtime_ns
        except OSError:
            continue
        newest = stamp if newest is None else max(newest, stamp)
    if newest is None:
        return None
    return datetime.fromtimestamp(newest / 1_000_000_000, UTC)


def campaign_display_name(snapshot: Any, root: Path) -> str:
    campaign_id = snapshot.identity.campaign_id or root.name
    if root.name == "record" and not (root / "operator_input" / "launch.json").is_file():
        return root.parent.name.replace("_", " ")
    return str(campaign_id)


def display_path(path: Path) -> str:
    try:
        relative = path.resolve().relative_to(Path.cwd().resolve())
    except ValueError:
        return path.name
    return relative.as_posix() or "."


__all__ = [
    "campaign_display_name",
    "compute_revision",
    "display_path",
    "latest_campaign_mtime",
]
