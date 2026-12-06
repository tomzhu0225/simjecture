"""Campaign token registry and verified study-root containment helpers."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from ..mvp_monitor import discover_recent_runs
from .errors import MAX_CAMPAIGNS, WebApplicationError


class CampaignRegistry:
    """Resolve opaque browser identifiers to explicitly discovered run roots."""

    def __init__(
        self,
        *,
        initial_run: str | Path | None,
        scan_roots: tuple[str | Path, ...],
    ) -> None:
        self._raw_scan_roots = tuple(Path(item).expanduser() for item in scan_roots)
        self.scan_roots = tuple(path.resolve() for path in self._raw_scan_roots)
        self._paths: dict[str, Path] = {}
        self._symlink_tokens: set[str] = set()
        self.initial_token: str | None = None
        if initial_run is not None:
            raw_initial = Path(initial_run).expanduser()
            if not raw_initial.is_dir():
                raise FileNotFoundError(f"run directory does not exist: {raw_initial}")
            self.initial_token = self.register(raw_initial)
        self.refresh()

    @staticmethod
    def token_for(path: Path) -> str:
        return hashlib.sha256(str(path.resolve()).encode()).hexdigest()[:20]

    @property
    def symlink_tokens(self) -> frozenset[str]:
        return frozenset(self._symlink_tokens)

    def _path_uses_symlink(self, raw: Path) -> bool:
        if raw.is_symlink():
            return True
        for base in (*self._raw_scan_roots, *self.scan_roots):
            try:
                rel = raw.relative_to(base)
            except ValueError:
                continue
            current = base
            for part in rel.parts:
                current = current / part
                if current.is_symlink():
                    return True
        return False

    def register(self, path: str | Path) -> str:
        raw = Path(path).expanduser()
        uses_symlink = self._path_uses_symlink(raw)
        resolved = raw.resolve()
        if not resolved.is_dir():
            raise FileNotFoundError(f"run directory does not exist: {resolved}")
        token = self.token_for(resolved)
        previous = self._paths.get(token)
        if previous is not None and previous != resolved:
            raise RuntimeError("campaign identifier collision")
        self._paths[token] = resolved
        if uses_symlink:
            self._symlink_tokens.add(token)
        return token

    def refresh(self) -> None:
        self._paths = {token: path for token, path in self._paths.items() if path.is_dir()}
        self._symlink_tokens &= set(self._paths)
        if self.initial_token not in self._paths:
            self.initial_token = None
        for recent in discover_recent_runs(self.scan_roots, limit=MAX_CAMPAIGNS):
            try:
                self.register(recent.run_directory)
            except OSError:
                continue

    def resolve(self, token: str) -> Path:
        try:
            return self._paths[token]
        except KeyError as error:
            raise WebApplicationError("unknown campaign", status=404) from error

    def items(self) -> tuple[tuple[str, Path], ...]:
        return tuple(self._paths.items())


def is_contained_without_symlinks(target: Path, allowed_roots: tuple[Path, ...]) -> bool:
    for base in allowed_roots:
        try:
            rel = target.relative_to(base)
        except ValueError:
            continue
        if any(part.startswith(".") for part in rel.parts):
            continue
        current = base
        has_symlink = False
        for part in rel.parts:
            current = current / part
            if current.is_symlink():
                has_symlink = True
                break
        if not has_symlink:
            return True
    return False


def reject_symlink_path(root: Path, requested: Path) -> None:
    current = requested
    while current != root:
        if current.is_symlink():
            raise WebApplicationError("symbolic-link artifacts are not served", status=403)
        if root not in current.parents:
            raise WebApplicationError("invalid artifact path", status=400)
        current = current.parent


def iter_verified_project_studies(
    project: Any, *, allowed_external_roots: tuple[Path, ...]
) -> Iterator[tuple[dict[str, Any], Path]]:
    """Yield verified ``(study, resolved_root)`` pairs with containment and symlink checks."""
    if not isinstance(project, dict):
        return
    raw_project_path = project.get("path")
    if not isinstance(raw_project_path, str) or not raw_project_path:
        return
    project_path = Path(raw_project_path)
    if project_path.is_symlink():
        return
    try:
        studies_root = project_path.resolve() / "studies"
    except (OSError, RuntimeError):
        return
    studies = project.get("studies")
    if not isinstance(studies, list):
        return
    for study in studies:
        if not isinstance(study, dict):
            continue
        raw_path = study.get("path")
        if not isinstance(raw_path, str) or not raw_path or "\x00" in raw_path:
            continue
        raw_root = Path(raw_path)
        if raw_root.is_symlink():
            continue
        try:
            root = raw_root.resolve()
        except (OSError, RuntimeError):
            continue
        if not root.is_dir():
            continue
        in_studies = False
        if (
            not studies_root.is_symlink()
            and root.is_relative_to(studies_root)
            and root != studies_root
        ):
            rel: Path | None = None
            for base in (studies_root, project_path / "studies"):
                try:
                    rel = raw_root.relative_to(base)
                    break
                except ValueError:
                    continue
            if rel is not None:
                cur = studies_root
                has_sym = False
                for part in rel.parts:
                    cur = cur / part
                    if cur.is_symlink():
                        has_sym = True
                        break
                in_studies = not has_sym
        verified_external = (
            project.get("cli_attached") is True
            and study.get("external_cli") is True
            and is_contained_without_symlinks(root, allowed_external_roots)
            and (root / "research.json").is_file()
            and not (root / "research.json").is_symlink()
            and (root / "study-launch.json").is_file()
            and not (root / "study-launch.json").is_symlink()
        )
        if in_studies or verified_external:
            yield study, root


__all__ = [
    "CampaignRegistry",
    "is_contained_without_symlinks",
    "iter_verified_project_studies",
    "reject_symlink_path",
]
