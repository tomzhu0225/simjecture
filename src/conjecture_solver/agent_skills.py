"""Expose shipped research skills consistently to API and native CLI agents."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from .mvp_skills import MVPSkillCatalog

GENERAL_STUDY_SKILLS: frozenset[str] = frozenset(
    {"python-experiment", "scientific-markdown", "computer-use"}
)


def research_skills() -> MVPSkillCatalog:
    # Installation guidance must remain readable while a runtime is incomplete.
    # Loading documentation must not validate unrelated capability executables.
    package = Path(__file__).resolve().parent
    bundled = package / "builtin_skills"
    return MVPSkillCatalog.discover(bundled if bundled.is_dir() else package.parents[1] / "skills")


def _skill_matches_capabilities(descriptor: dict[str, Any], capabilities: set[str]) -> bool:
    if not capabilities:
        return False
    name = str(descriptor.get("name", ""))
    cap_names = {str(cap) for cap in descriptor.get("capability_names", ())}
    base_caps = {cap.split("--at-", 1)[0] for cap in capabilities}
    if cap_names & base_caps:
        return True
    prefixes = {name}
    if "-" in name:
        prefixes.add(name.split("-", 1)[0])
    for cap_name in cap_names:
        if "-" in cap_name:
            prefixes.add(cap_name.split("-", 1)[0])
    for cap in base_caps:
        cap_lower = cap.lower()
        for prefix in prefixes:
            if len(prefix) >= 3 and (
                cap_lower == prefix
                or cap_lower.startswith(prefix + "-")
                or cap_lower.startswith(prefix + "_")
            ):
                return True
    return False


def skill_context(
    *,
    capabilities: Iterable[str] | None = None,
    include_skills: Iterable[str] | None = None,
    include_general: bool = True,
) -> str:
    catalogue = research_skills()
    descriptors = list(catalogue.descriptors()) if catalogue.root is not None else []
    scoped = capabilities is not None or include_skills is not None
    if scoped:
        cap_set = {str(c).strip() for c in (capabilities or ()) if str(c).strip()}
        requested = {str(s).strip() for s in (include_skills or ()) if str(s).strip()}
        selected = [
            descriptor
            for descriptor in descriptors
            if descriptor["name"] in requested
            or (include_general and descriptor["name"] in GENERAL_STUDY_SKILLS)
            or _skill_matches_capabilities(descriptor, cap_set)
        ]
        if not selected:
            return ""
    else:
        selected = descriptors
    lines = [
        "AVAILABLE SIMJECTURE RESEARCH SKILLS",
        "Before operating a scientific tool, read the relevant SKILL.md and only the linked "
        "references needed for the task. Reuse its examples and documented interfaces instead "
        "of rediscovering the integration from host source code.",
        "Native CLI agents: read the absolute paths below with your file tools. "
        "Built-in API agents: call read_skill(name, path='SKILL.md'); "
        "pass a relative reference/example path to read further resources.",
        "Check which capabilities are installed on this host before invoking examples, "
        "as build names may differ. Keep interactive demos fast and concise.",
    ]
    if catalogue.root is not None:
        for descriptor in selected:
            path = catalogue.root / descriptor["name"] / descriptor["entrypoint"]
            lines.append(f"- {descriptor['name']}: {descriptor['description']}\n  {path}")
    return "\n".join(lines)
