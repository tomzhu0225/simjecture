"""Shared constants, dynamic facade lookups, and helpers for research swarms."""

from __future__ import annotations

import json
import re
import subprocess as _stdlib_subprocess
import sys
import time as _stdlib_time
import uuid
from contextlib import suppress
from pathlib import Path
from typing import Any

from .path_safety import resolve_contained_path
from .research_helper_runtime import (
    owned_alive as _default_owned_alive,
)
from .research_helper_runtime import (
    stop_native as _default_stop_native,
)
from .swarm_core import SWARM_ACTIVE_STATES, slugify

SWARM_WORKER_ACTIVE: frozenset[str] = SWARM_ACTIVE_STATES
MAX_STEERING_ROUNDS: int = 12
RESERVED_IMPORT_TOP_LEVEL: frozenset[str] = frozenset(
    {
        "RESULTS.md",
        "lab.py",
        "RESEARCH_GUIDE.md",
        "RESEARCH_BRIEF.md",
        "STUDY_LEDGER.md",
        "CONTINUATION.md",
        "inherited",
    }
)
RESERVED_IMPORT_PATHS: frozenset[str] = frozenset(
    {
        "RESULTS.md",
        "research/RESULTS.md",
        "lab.py",
        "RESEARCH_GUIDE.md",
        "RESEARCH_BRIEF.md",
        "STUDY_LEDGER.md",
        "CONTINUATION.md",
    }
)
RESERVED_WORKER_OUTPUTS: frozenset[str] = frozenset({"swarm_lab.py", "SWARM_GUIDE.md"})
_SWARM_ID_RE = re.compile(r"^swarm_[a-z0-9_-]{4,100}$")
_WORKER_ID_RE = re.compile(r"^sw_[a-z0-9_-]{4,100}$")


def _swarm_facade() -> Any:
    return sys.modules.get("conjecture_solver.research_swarm")


def _swarm_time() -> Any:
    mod = _swarm_facade()
    return getattr(mod, "time", _stdlib_time) if mod is not None else _stdlib_time


def _swarm_subprocess() -> Any:
    mod = _swarm_facade()
    return getattr(mod, "subprocess", _stdlib_subprocess) if mod is not None else _stdlib_subprocess


def _owned_alive(identity: Any) -> bool:
    mod = _swarm_facade()
    fn = (
        getattr(mod, "owned_alive", _default_owned_alive)
        if mod is not None
        else _default_owned_alive
    )
    return bool(fn(identity))


def _stop_native(directory: Path) -> None:
    mod = _swarm_facade()
    fn = (
        getattr(mod, "stop_native", _default_stop_native)
        if mod is not None
        else _default_stop_native
    )
    fn(directory)


def _read_json_safe(path: Path) -> dict[str, Any]:
    if not path.is_file() or path.is_symlink():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _min_compute_admission_seconds() -> float:
    from . import research_limits

    return float(getattr(research_limits, "SWARM_MIN_COMPUTE_ADMISSION_SECONDS", 30.0))


def _effective_swarm_limits(
    root: Path, *, manifest: dict[str, Any] | None = None
) -> dict[str, Any]:
    from . import research_limits

    fn = getattr(research_limits, "effective_swarm_limits", None)
    if callable(fn):
        result = fn(root, manifest=manifest)
        if isinstance(result, dict):
            return result
    root_path = Path(root)
    if manifest is None:
        manifest = _read_json_safe(root_path / "research.json")
    policy = manifest.get("swarm_policy") if isinstance(manifest, dict) else None
    if not isinstance(policy, dict) or policy.get("enabled") is not True:
        return {
            "enabled": False,
            "max_workers": 0,
            "policy_cap": 0,
            "override": None,
            "default_timeout_seconds": 600.0,
        }
    policy_cap = policy.get("max_workers")
    limits = research_limits.operating_limits(root_path)
    override = limits.get("swarm_workers")
    max_workers = (
        policy_cap
        if override is None
        else (override if policy_cap is None else min(override, policy_cap))
    )
    timeout = limits.get("swarm_worker_timeout_seconds")
    return {
        "enabled": True,
        "max_workers": max_workers,
        "policy_cap": policy_cap,
        "override": override,
        "default_timeout_seconds": 600.0 if timeout is None else float(timeout),
    }


def _merge_usage(
    existing: dict[str, Any] | None, incoming: dict[str, Any] | None
) -> dict[str, Any]:
    old = existing if isinstance(existing, dict) else {}
    new = incoming if isinstance(incoming, dict) else {}
    threads = dict(old.get("usage_by_thread") or {})
    for key, counts in (new.get("usage_by_thread") or {}).items():
        if isinstance(key, str) and isinstance(counts, dict):
            threads[key] = counts
    unreported = dict(old.get("usage_unreported_threads") or {})
    for key, role in (new.get("usage_unreported_threads") or {}).items():
        if isinstance(key, str):
            unreported[key] = role
    for key in list(unreported):
        if key in threads:
            unreported.pop(key, None)
    incomplete = max(
        int(old.get("usage_incomplete_turns") or 0),
        int(new.get("usage_incomplete_turns") or 0),
    )
    unidentified = max(
        int(old.get("usage_unidentified_calls") or 0),
        int(new.get("usage_unidentified_calls") or 0),
    )
    merged: dict[str, Any] = {}
    if threads:
        merged["usage_by_thread"] = threads
    if unreported:
        merged["usage_unreported_threads"] = unreported
    if incomplete:
        merged["usage_incomplete_turns"] = incomplete
    if unidentified:
        merged["usage_unidentified_calls"] = unidentified
    return merged


def _make_writable(path: Path) -> None:
    if path.is_symlink():
        return
    if path.is_dir():
        with suppress(OSError):
            path.chmod(0o700)
        for child in path.rglob("*"):
            if not child.is_symlink():
                with suppress(OSError):
                    child.chmod(0o700 if child.is_dir() else 0o600)
    elif path.exists():
        with suppress(OSError):
            path.chmod(0o600)


def _validate_import_destination(service: Any, destination: str) -> Path:
    work_root = Path(service.work)
    resolved_target = resolve_contained_path(
        work_root,
        destination,
        allow_root=False,
        allow_symlinks=False,
    )
    resolved_rel = resolved_target.relative_to(work_root.resolve())
    posix = resolved_rel.as_posix()
    if posix in RESERVED_IMPORT_PATHS or resolved_rel.parts[0] in RESERVED_IMPORT_TOP_LEVEL:
        raise ValueError(f"Cannot import swarm artifact over protected path {posix!r}")
    guided = service.manifest.get("guided_commissioning") or {}
    anchor_paths = {
        Path(entry["path"]).as_posix()
        for entry in guided.get("files", [])
        if isinstance(entry, dict) and isinstance(entry.get("path"), str)
    }
    if posix in anchor_paths:
        raise ValueError(f"Cannot import swarm artifact over guided anchor file {posix!r}")
    return resolved_rel


def _unique_member_slug(name: str, member_id: str, used_slugs: set[str]) -> str:
    base = slugify(name, "worker")
    if base not in used_slugs:
        used_slugs.add(base)
        return base
    suffix = member_id.removeprefix("sw_")[:6] or uuid.uuid4().hex[:6]
    candidate = f"{base[:41].rstrip('-')}-{suffix}"
    counter = 2
    while candidate in used_slugs:
        candidate = f"{base[:38].rstrip('-')}-{suffix}-{counter}"
        counter += 1
    used_slugs.add(candidate)
    return candidate


def _archive_worker_attempt_files(worker_dir: Path, prior_attempt_idx: int) -> None:
    sup_dir = worker_dir / "supervisor"
    if sup_dir.exists() and not sup_dir.is_symlink():
        archive = worker_dir / f"supervisor_attempt_{prior_attempt_idx}"
        if archive.exists():
            suffix = uuid.uuid4().hex[:6]
            archive = worker_dir / f"supervisor_attempt_{prior_attempt_idx}_{suffix}"
        sup_dir.rename(archive)
    (worker_dir / "steering.json").unlink(missing_ok=True)
    (worker_dir / ".steering.lock").unlink(missing_ok=True)
