"""Read-only skills and installed executable capabilities for the sandbox MVP."""

from __future__ import annotations

from pathlib import Path

from .capability_registry import (
    MVPCapabilityConfig,
    MVPCapabilityInstallation,
    MVPCapabilityManifest,
    MVPCapabilityRegistry,
    _dependency_identity,
    _python_distribution_records,
    _runtime_identity,
)
from .skill_catalog import (
    MVPSkillCatalog,
    MVPSkillManifest,
    _InstalledSkill,
    _is_generated_skill_path,
    _relative_path,
    _tree_hash,
)


def discover_builtin_mvp_resources(
    project_root: str | Path | None = None,
) -> tuple[MVPSkillCatalog, MVPCapabilityRegistry]:
    """Load repository-shipped skills and any locally installed runtimes."""

    root = (
        Path(project_root).resolve()
        if project_root is not None
        else Path(__file__).resolve().parents[2]
    )
    packaged_skills = Path(__file__).resolve().parent / "builtin_skills"
    packaged_capabilities = Path(__file__).resolve().parent / "builtin_capabilities"
    skill_root = (
        packaged_skills if project_root is None and packaged_skills.is_dir() else root / "skills"
    )
    capability_root = (
        packaged_capabilities
        if project_root is None and packaged_capabilities.is_dir()
        else root / "capabilities"
    )
    skills = MVPSkillCatalog.discover(skill_root)
    capabilities = MVPCapabilityRegistry.discover(
        capability_root,
        ignore_unavailable=True,
    )
    for descriptor in capabilities.descriptors():
        if descriptor["skill"] not in skills:
            raise ValueError(f"capability {descriptor['name']!r} references an unavailable skill")
    return skills, capabilities


__all__ = [
    "MVPCapabilityConfig",
    "MVPCapabilityInstallation",
    "MVPCapabilityManifest",
    "MVPCapabilityRegistry",
    "MVPSkillCatalog",
    "MVPSkillManifest",
    "_InstalledSkill",
    "_dependency_identity",
    "_is_generated_skill_path",
    "_python_distribution_records",
    "_relative_path",
    "_runtime_identity",
    "_tree_hash",
    "discover_builtin_mvp_resources",
]
