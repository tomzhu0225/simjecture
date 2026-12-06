"""Shared read-only I/O, timestamp, and path helpers for ``study_status``."""

from __future__ import annotations

import json
import math
import re
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from ..fs_atomic import read_json_safe

USAGE_COST_NOTE = "Token counts only; check your provider for billing."
MAX_STUDY_EXPERIMENT_CONSOLE_BYTES = 64 * 1024
_EXPERIMENT_ID_RE = re.compile(r"[\w.-]{1,120}")
_UNSET: Any = object()


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def read(path: str | Path) -> dict[str, Any]:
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


def _safe_artifact_rel(rel_name: Any) -> str | None:
    if not isinstance(rel_name, str) or not rel_name or "\x00" in rel_name:
        return None
    posix = PurePosixPath(rel_name)
    if posix.is_absolute() or ".." in posix.parts or not posix.parts:
        return None
    return posix.as_posix()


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


def supervisor_directory(root: str | Path) -> Path:
    launch = read(Path(root) / "study-launch.json")
    return Path(launch.get("state_dir") or Path(root) / "supervisor")


def _empty_swarm_status(limits: dict[str, Any] | None = None) -> dict[str, Any]:
    resolved = limits or {}
    return {
        "enabled": bool(resolved.get("enabled", False)),
        "effective_max_workers": resolved.get("max_workers", 0),
        "policy_cap": resolved.get("policy_cap", 0),
        "counts": {
            "total": 0,
            "active": 0,
            "queued": 0,
            "waiting": 0,
            "running": 0,
            "succeeded": 0,
            "failed": 0,
            "cancelled": 0,
            "skipped": 0,
        },
        "swarms": [],
        "active_workers": [],
        "recent_completed": [],
        "recent_board": [],
    }
