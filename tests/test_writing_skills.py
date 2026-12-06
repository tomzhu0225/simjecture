"""Integration, schema, and de-personalization tests for the bundled writing skills."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from conjecture_solver.agent_skills import research_skills, skill_context
from conjecture_solver.mvp_skills import (
    MVPSkillManifest,
    _tree_hash,
    discover_builtin_mvp_resources,
)
from conjecture_solver.web.workspace import CATALOGUE

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SKILLS_ROOT = PROJECT_ROOT / "skills"
WRITING_SKILLS = (
    "scientific-paper-writing",
    "peer-review-revision",
    "grant-proposal-writing",
    "scientific-presentations",
    "academic-prose-craft",
)


def test_writing_skills_discovered_and_advertised_in_skill_context() -> None:
    skills = research_skills()
    builtin_skills, _capabilities = discover_builtin_mvp_resources(PROJECT_ROOT)
    context = skill_context()

    for name in WRITING_SKILLS:
        assert name in skills
        assert name in builtin_skills
        entrypoint = skills.root / name / "SKILL.md"
        assert entrypoint.is_file()
        assert str(entrypoint) in context
        assert skills.hashes[name] == builtin_skills.hashes[name]


@pytest.mark.parametrize("skill_name", WRITING_SKILLS)
def test_writing_skill_manifests_strict_and_capability_free(skill_name: str) -> None:
    skill_dir = SKILLS_ROOT / skill_name
    manifest_path = skill_dir / "manifest.json"
    assert manifest_path.is_file()

    manifest = MVPSkillManifest.model_validate_json(manifest_path.read_text(encoding="utf-8"))
    assert manifest.schema_version == "0.1.0"
    assert manifest.name == skill_dir.name == skill_name
    assert manifest.entrypoint == "SKILL.md"
    assert manifest.capability_names == ()
    assert len(manifest.description) >= 40

    catalogue_ids = {entry[0] for entry in CATALOGUE}
    assert skill_name not in catalogue_ids


@pytest.mark.parametrize("skill_name", WRITING_SKILLS)
def test_writing_skills_have_no_symlinks_cache_and_stable_tree_hash(skill_name: str) -> None:
    skill_dir = SKILLS_ROOT / skill_name
    assert skill_dir.is_dir()

    for path in sorted(skill_dir.rglob("*")):
        assert not path.is_symlink(), f"Unexpected symlink in {skill_name}: {path}"
        rel = path.relative_to(skill_dir)
        assert "__pycache__" not in rel.parts
        assert path.suffix not in {".pyc", ".pyo"}

    tree_hash = _tree_hash(skill_dir)
    assert re.fullmatch(r"[0-9a-f]{64}", tree_hash)
    assert research_skills().hashes[skill_name] == tree_hash


@pytest.mark.parametrize("skill_name", WRITING_SKILLS)
def test_writing_skill_frontmatter_and_openai_metadata(skill_name: str) -> None:
    skills = research_skills()
    entry = skills.read(skill_name, "SKILL.md", max_chars=32_000)
    content = entry["content"]
    assert entry["truncated"] is False
    assert 3_000 <= len(content) <= 15_000

    frontmatter = re.match(r"^---\n(.*?)\n---\n", content, flags=re.S)
    assert frontmatter is not None, f"{skill_name}/SKILL.md missing YAML frontmatter"
    header = frontmatter.group(1)
    assert re.search(rf"^name:\s*{re.escape(skill_name)}\s*$", header, flags=re.M)
    assert re.search(r"^description:\s*\S+", header, flags=re.M)

    assert "agents/openai.yaml" in entry["resources"]
    meta = skills.read(skill_name, "agents/openai.yaml", max_chars=4_000)["content"]
    assert "display_name:" in meta
    assert "short_description:" in meta
    assert f"${skill_name}" in meta


@pytest.mark.parametrize("skill_name", WRITING_SKILLS)
def test_writing_skill_references_linked_and_readable(skill_name: str) -> None:
    skills = research_skills()
    entry = skills.read(skill_name, "SKILL.md", max_chars=32_000)
    resources = set(entry["resources"])

    linked_refs = sorted(
        set(re.findall(r"\]\((references/[A-Za-z0-9._/-]+\.md)\)", entry["content"]))
    )
    disk_refs = sorted(
        path.relative_to(SKILLS_ROOT / skill_name).as_posix()
        for path in (SKILLS_ROOT / skill_name / "references").glob("*.md")
    )
    assert linked_refs, f"{skill_name}/SKILL.md links no references/*.md files"
    assert linked_refs == disk_refs, f"Mismatch between linked and on-disk refs for {skill_name}"

    for ref in linked_refs:
        assert ref in resources
        ref_entry = skills.read(skill_name, ref, max_chars=32_000)
        assert ref_entry["truncated"] is False
        assert len(ref_entry["content"].strip()) >= 500

    with pytest.raises(ValueError):
        skills.read(skill_name, "../../pyproject.toml", max_chars=4_000)


@pytest.mark.parametrize("skill_name", WRITING_SKILLS)
def test_writing_skills_preserve_scientific_integrity_contract(skill_name: str) -> None:
    content = research_skills().read(skill_name, "SKILL.md", max_chars=32_000)["content"].casefold()
    assert "never" in content
    assert "fabricat" in content
    assert any(term in content for term in ("quantitative", "evidence", "uncertainty"))


@pytest.mark.parametrize("skill_name", WRITING_SKILLS)
def test_writing_skills_are_depersonalized_and_case_agnostic(skill_name: str) -> None:
    """Mirror test_builtin_warpx_skill_has_no_demo_science for bundled writing skills."""
    skill_dir = SKILLS_ROOT / skill_name
    skill_files = [
        path
        for path in sorted(skill_dir.rglob("*"))
        if path.is_file() and path.suffix in {".md", ".json", ".yaml", ".yml", ".txt", ".py", ".sh"}
    ]
    assert skill_files

    regex_bans = (
        ("local_path", re.compile(r"(?:/home/|/Users/|/root/|[A-Za-z]:\\|~/src\b)")),
        ("local_tooling", re.compile(r"(?:\.gemini|\.codex|\.claude|\bantigravity\b)", re.I)),
        ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
        ("external_url", re.compile(r"https?://(?!(?:127\.0\.0\.1|localhost)\b)\S+", re.I)),
        ("github_url", re.compile(r"github\.com/[A-Za-z0-9_.-]+", re.I)),
        (
            "manuscript_or_grant_id",
            re.compile(
                r"\b(?:POP26|MRE26|JYB2025|CZ-?15|defense_20\d{2}|figures_20\d{2}|"
                r"proof_audit_20\d{6})\b",
                re.I,
            ),
        ),
        ("numeric_grant_id", re.compile(r"(?<![.#])\b\d{7,}\b")),
        (
            "raw_placeholder",
            re.compile(
                r"\[(?:AUTHOR|AUTHORS|INSTITUTION|LAB|UNIVERSITY|COMPANY|CITY|DEVICE|FACILITY|"
                r"CODE|SOFTWARE|MANUSCRIPT|PAPER|TITLE|PROPOSAL|GRANT|PROJECT|VENUE|JOURNAL|"
                r"REVIEWER|EDITOR|HOST|ADVISOR|PERSON|NAME|DATE|YEAR|ID|REDACTED|DATASET|"
                r"PAPERS|REVISIONS|BENZI|PRESENTATIONS|GENERAL_CRAFT|MUST|AVOID|PREFER)"
                r"(?:_[A-Z0-9]+|\d+)?\]"
            ),
        ),
    )

    forbidden_case_terms = (
        "FuZE",
        "ZaP-HD",
        "Yingguang",
        "CPLCoils",
        "GraphPulse",
        "Sheared-Flow Z-Pinch",
        "Z-pinch",
        "zpinch",
        "Sweet-Parker",
        "Sweet–Parker",
        "Lundquist",
        "WarpX",
        "FLASH-MHD",
        "Simjecture",
        "Elmer",
        "FreeCAD",
        "Gmsh",
        "Quantum ESPRESSO",
        "CST Studio",
        "3Blue1Brown",
        "0 sorry",
        "publications/",
    )

    generic_usernames = {
        "root",
        "user",
        "runner",
        "build",
        "test",
        "work",
        "admin",
        "ubuntu",
        "debian",
        "node",
        "python",
        "home",
        "guest",
        "vscode",
        "codespace",
        "ci",
    }
    runtime_usernames = {
        value
        for value in (os.environ.get("USER", ""), Path.home().name)
        if value and len(value) >= 4 and value.casefold() not in generic_usernames
    }
    username_patterns = [
        (
            username,
            re.compile(
                rf"(?:(?:/home/|/Users/|[A-Za-z]:\\Users\\){re.escape(username)}(?:[/\\]|$)"
                rf"|(?:author|by|owner|maintainer)\s*[:=]\s*['\"]?{re.escape(username)}\b"
                rf"|@{re.escape(username)}\b)",
                re.I,
            ),
        )
        for username in sorted(runtime_usernames)
    ]

    for path in skill_files:
        rel = path.relative_to(skill_dir).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        for label, pattern in regex_bans:
            match = pattern.search(text)
            assert match is None, (
                f"{skill_name}/{rel} matched forbidden {label}: {match.group(0)!r}"
            )
        lower = text.casefold()
        for phrase in forbidden_case_terms:
            assert phrase.casefold() not in lower, (
                f"{skill_name}/{rel} contains case-specific term {phrase!r}"
            )
        for _username, pattern in username_patterns:
            assert pattern.search(text) is None, (
                f"{skill_name}/{rel} leaked runtime username"
            )
