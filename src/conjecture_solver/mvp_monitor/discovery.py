"""Run discovery and installed capability descriptor lookup for ``mvp_monitor``."""

from __future__ import annotations

import sys
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .io import _latest_mtime
from .models import RecentRun


def _load_run_snapshot_dynamic(run_dir: Path) -> Any:
    facade = sys.modules.get("conjecture_solver.mvp_monitor")
    loader = getattr(facade, "load_run_snapshot", None) if facade is not None else None
    if callable(loader):
        return loader(run_dir)
    from .monitor import load_run_snapshot

    return load_run_snapshot(run_dir)


def discover_recent_runs(
    roots: Iterable[str | Path] | None = None,
    *,
    limit: int = 20,
) -> tuple[RecentRun, ...]:
    search_roots = [Path(item).expanduser() for item in roots] if roots else _default_run_roots()
    found: dict[str, RecentRun] = {}
    for search_root in search_roots:
        if not search_root.is_dir():
            continue
        for manifest in _candidate_manifests(search_root):
            run_dir = manifest.parent
            key = str(run_dir)
            if key in found:
                continue
            try:
                snapshot = _load_run_snapshot_dynamic(run_dir)
            except (OSError, ValueError):
                # A partial export or an invalid study must not prevent other
                # campaigns from being discovered. Explicit loads and resumes
                # still enforce the study's integrity checks.
                continue
            found[key] = RecentRun(
                run_directory=snapshot.identity.run_directory,
                campaign_id=snapshot.identity.campaign_id,
                phase=snapshot.phase,
                hypothesis=snapshot.identity.hypothesis,
                modified_at=_latest_mtime(run_dir),
            )
    ordered = sorted(
        found.values(),
        key=lambda item: item.modified_at or datetime.fromtimestamp(0, UTC),
        reverse=True,
    )
    return tuple(ordered[: max(0, limit)])


def _default_run_roots() -> list[Path]:
    cwd = Path.cwd()
    return [cwd, cwd / "artifacts"]


def _candidate_manifests(root: Path) -> list[Path]:
    if (root / "research.json").is_file():
        return [root / "research.json"]
    if (root / "mvp_manifest.json").is_file():
        return [root / "mvp_manifest.json"]
    matches: list[Path] = []
    try:
        children = list(root.iterdir())
    except OSError:
        return []
    for child in children:
        if child.is_symlink() or not child.is_dir() or child.name.startswith("."):
            continue
        manifest = child / (
            "research.json" if (child / "research.json").is_file() else "mvp_manifest.json"
        )
        if not manifest.is_symlink() and manifest.is_file():
            matches.append(manifest)
            continue
        try:
            grandchildren = list(child.iterdir())
        except OSError:
            continue
        for grandchild in grandchildren:
            if (
                grandchild.is_symlink()
                or not grandchild.is_dir()
                or grandchild.name.startswith(".")
            ):
                continue
            nested = grandchild / (
                "research.json"
                if (grandchild / "research.json").is_file()
                else "mvp_manifest.json"
            )
            if not nested.is_symlink() and nested.is_file():
                matches.append(nested)
    return matches


def installed_capability_descriptors(
    project_root: str | Path | None = None,
) -> tuple[dict[str, Any], ...]:
    """Return generic descriptors of currently installed capabilities."""

    from ..mvp_skills import discover_builtin_mvp_resources

    _skills, capabilities = discover_builtin_mvp_resources(project_root)
    descriptors: list[dict[str, Any]] = []
    for item in capabilities.descriptors():
        descriptors.append(
            {
                "name": item.get("name"),
                "version": item.get("version"),
                "description": item.get("description"),
                "skill": item.get("skill"),
                "runtime": item.get("runtime"),
            }
        )
    return tuple(descriptors)
