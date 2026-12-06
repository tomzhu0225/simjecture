"""Immutable, host-controlled skill catalog discovery and reading."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, model_validator

from .models import StrictModel


def _relative_path(value: str, *, label: str) -> Path:
    path = Path(value)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"{label} must be a contained relative path")
    return path


def _is_generated_skill_path(path: Path) -> bool:
    return "__pycache__" in path.parts or path.suffix in {".pyc", ".pyo"}


def _tree_hash(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"skill trees cannot contain symlinks: {path}")
        if _is_generated_skill_path(path.relative_to(root)):
            continue
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix().encode()
        digest.update(len(relative).to_bytes(8, "big"))
        digest.update(relative)
        data = path.read_bytes()
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
    return digest.hexdigest()


class MVPSkillManifest(StrictModel):
    """Versioned documentation made visible to the autonomous agent."""

    schema_version: Literal["0.1.0"] = "0.1.0"
    name: str = Field(pattern=r"^[a-z][a-z0-9_.-]*$")
    version: str = Field(min_length=1)
    description: str = Field(min_length=1)
    entrypoint: str = "SKILL.md"
    capability_names: tuple[str, ...] = ()

    @model_validator(mode="after")
    def contained_unique_paths(self) -> MVPSkillManifest:
        _relative_path(self.entrypoint, label="skill entrypoint")
        if len(self.capability_names) != len(set(self.capability_names)):
            raise ValueError("skill capability names must be unique")
        return self


@dataclass(frozen=True)
class _InstalledSkill:
    manifest: MVPSkillManifest
    root: Path
    content_hash: str

    def resources(self) -> list[str]:
        return [
            p.relative_to(self.root).as_posix()
            for p in sorted(self.root.rglob("*"))
            if p.is_file()
            and not p.is_symlink()
            and not _is_generated_skill_path(p.relative_to(self.root))
            and p.name != "manifest.json"
        ]


_PACKAGE_ROOT = Path(__file__).resolve().parent
_SHIPPED_SKILL_ROOTS = frozenset(
    {
        (_PACKAGE_ROOT / "builtin_skills").resolve(),
        (_PACKAGE_ROOT.parents[1] / "skills").resolve(),
    }
)


@lru_cache(maxsize=4)
def _discover_shipped_skill_catalog(catalog_root: Path) -> MVPSkillCatalog:
    return MVPSkillCatalog._discover_uncached(catalog_root)


class MVPSkillCatalog:
    """Discover and read immutable, host-controlled skill documentation."""

    def __init__(
        self,
        installed: tuple[_InstalledSkill, ...] = (),
        *,
        root: str | Path | None = None,
    ) -> None:
        self._skills = {item.manifest.name: item for item in installed}
        self._root = Path(root).expanduser().resolve() if root is not None else None
        if len(self._skills) != len(installed):
            raise ValueError("skill names must be unique")

    @classmethod
    def discover(cls, root: str | Path) -> MVPSkillCatalog:
        raw_root = Path(root)
        catalog_root = raw_root.resolve()
        if (
            cls is MVPSkillCatalog
            and not raw_root.is_symlink()
            and catalog_root in _SHIPPED_SKILL_ROOTS
        ):
            return _discover_shipped_skill_catalog(catalog_root)
        return cls._discover_uncached(catalog_root)

    @classmethod
    def _discover_uncached(cls, catalog_root: Path) -> MVPSkillCatalog:
        if not catalog_root.is_dir():
            return cls()
        installed: list[_InstalledSkill] = []
        for manifest_path in sorted(catalog_root.glob("*/manifest.json")):
            skill_root = manifest_path.parent.resolve()
            manifest = MVPSkillManifest.model_validate_json(manifest_path.read_text())
            entrypoint = (skill_root / manifest.entrypoint).resolve()
            if not entrypoint.is_relative_to(skill_root) or not entrypoint.is_file():
                raise ValueError(f"skill {manifest.name!r} has no valid entrypoint")
            installed.append(
                _InstalledSkill(
                    manifest=manifest,
                    root=skill_root,
                    content_hash=_tree_hash(skill_root),
                )
            )
        return cls(tuple(installed), root=catalog_root)

    @property
    def root(self) -> Path | None:
        """Return the manifest discovery root used for durable worker replay."""

        return self._root

    def __contains__(self, name: str) -> bool:
        return name in self._skills

    @property
    def hashes(self) -> dict[str, str]:
        return {name: item.content_hash for name, item in sorted(self._skills.items())}

    def descriptors(self) -> tuple[dict[str, Any], ...]:
        return tuple(
            {
                "name": item.manifest.name,
                "version": item.manifest.version,
                "description": item.manifest.description,
                "entrypoint": item.manifest.entrypoint,
                "capability_names": list(item.manifest.capability_names),
                "content_sha256": item.content_hash,
            }
            for item in sorted(self._skills.values(), key=lambda value: value.manifest.name)
        )

    def read(
        self, name: str, relative: str | None, *, max_chars: int, offset: int | None = None
    ) -> dict[str, Any]:
        try:
            installed = self._skills[name]
        except KeyError as error:
            raise ValueError(f"unknown skill {name!r}") from error
        if _tree_hash(installed.root) != installed.content_hash:
            raise RuntimeError(f"skill {name!r} changed after campaign discovery")
        requested = _relative_path(
            relative or installed.manifest.entrypoint,
            label="skill resource",
        )
        if _is_generated_skill_path(requested):
            raise ValueError("generated artifacts are not skill resources")
        path = (installed.root / requested).resolve()
        if not path.is_relative_to(installed.root) or not path.is_file():
            raise ValueError(
                f"requested skill resource is not a file; available: {installed.resources()}"
            )
        content = path.read_text(errors="replace")
        total_chars = len(content)
        if offset is not None:
            if type(offset) is not int or offset < 0:
                raise ValueError("Choose a nonnegative character offset")
            content = content[offset : offset + max_chars]
        truncated = (
            len(content) > max_chars if offset is None else offset + len(content) < total_chars
        )
        if truncated and offset is None:
            half = max(1, max_chars // 2)
            content = content[:half] + "\n... skill content truncated ...\n" + content[-half:]
        return {
            "skill": name,
            "version": installed.manifest.version,
            "path": requested.as_posix(),
            "content": content,
            "content_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "skill_sha256": installed.content_hash,
            "truncated": truncated,
            **(
                {"resources": installed.resources()}
                if requested.as_posix() == installed.manifest.entrypoint and not offset
                else {}
            ),
            **(
                {
                    "offset": offset,
                    "total_chars": total_chars,
                    "next_offset": offset + len(content)
                    if offset + len(content) < total_chars
                    else None,
                }
                if offset is not None
                else {}
            ),
        }

    def read_bytes(
        self,
        name: str,
        relative: str,
        *,
        max_bytes: int,
    ) -> tuple[dict[str, Any], bytes]:
        """Read one complete immutable resource for exact workspace materialization."""

        try:
            installed = self._skills[name]
        except KeyError as error:
            raise ValueError(f"unknown skill {name!r}") from error
        if _tree_hash(installed.root) != installed.content_hash:
            raise RuntimeError(f"skill {name!r} changed after campaign discovery")
        requested = _relative_path(relative, label="skill resource")
        if _is_generated_skill_path(requested):
            raise ValueError("generated artifacts are not skill resources")
        path = (installed.root / requested).resolve()
        if not path.is_relative_to(installed.root) or not path.is_file():
            raise ValueError("requested skill resource is not a file")
        content = path.read_bytes()
        if len(content) > max_bytes:
            raise ValueError("skill resource exceeds the sandbox materialization limit")
        return (
            {
                "skill": name,
                "version": installed.manifest.version,
                "path": requested.as_posix(),
                "content_sha256": hashlib.sha256(content).hexdigest(),
                "skill_sha256": installed.content_hash,
            },
            content,
        )
