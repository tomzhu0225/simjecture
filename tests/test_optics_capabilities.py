"""Tests for optics-prt and mitsuba-polarized capabilities, skills, and installers."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from conjecture_solver.agent_skills import research_skills
from conjecture_solver.capability_registry import MVPCapabilityConfig
from conjecture_solver.cli import build_parser
from conjecture_solver.deployment import DeploymentManager, DeploymentProfile
from conjecture_solver.web.workspace import CATALOGUE

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("profile", "capability", "skill", "ref_doc"),
    [
        ("optics-prt", "optics-prt-1.0", "optics-prt", "references/numerical-hazards.md"),
        (
            "mitsuba-polarized",
            "mitsuba-polarized-1.0",
            "mitsuba-polarized",
            "references/polarized-rendering.md",
        ),
    ],
)
def test_optics_capability_descriptors_cli_and_skills(
    profile: str,
    capability: str,
    skill: str,
    ref_doc: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    assert DeploymentProfile(profile).value == profile
    assert build_parser().parse_args(["install", profile]).profile == profile
    assert build_parser().parse_args(["doctor", "--profile", profile]).profile == profile

    cap_path = REPO_ROOT / "capabilities" / f"{capability}.json"
    raw = json.loads(cap_path.read_text(encoding="utf-8"))
    cfg = MVPCapabilityConfig.model_validate(raw)
    assert cfg.manifest.name == capability
    assert cfg.manifest.skill == skill
    assert cfg.runtime_root == f"../.runtime/{capability}"
    # Capabilities checked into the repository must never hardcode user home paths.
    assert "/home/" not in cap_path.read_text(encoding="utf-8")

    skills = research_skills()
    assert skill in skills
    assert skills.read(skill, "SKILL.md", max_chars=32000)["content"]
    assert skills.read(skill, ref_doc, max_chars=32000)["content"]
    assert skills.read(skill, cfg.manifest.preflight_resource, max_chars=32000)["content"]

    cards = {row[0]: row[3] for row in CATALOGUE}
    assert cards[profile] == "install"

    # Dry-run deployment check on isolated project root
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'simjecture'\n", encoding="utf-8")
    (tmp_path / "environments").mkdir(exist_ok=True)
    for rel in (
        f"capabilities/{capability}.json",
        f"skills/{skill}/scripts/bootstrap.sh",
        f"skills/{skill}/scripts/bootstrap.py",
    ):
        dst = tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes((REPO_ROOT / rel).read_bytes())
        if rel.endswith(".sh"):
            dst.chmod(0o755)
    manager = DeploymentManager(tmp_path)
    monkeypatch.setattr(manager, "_core_checks", lambda **_: [])
    monkeypatch.setattr(manager, "_already_ready", lambda *_: None)
    report = manager.install(DeploymentProfile(profile), dry_run=True)
    assert report.planned, report


@pytest.mark.parametrize("skill", ["optics-prt", "mitsuba-polarized"])
def test_optics_bootstrap_survives_autocrlf_checkout(skill: str, tmp_path: Path):
    """Bootstrap wrappers must keep LF endings and accept --help under Windows autocrlf."""
    repository = tmp_path / "repo"
    repository.mkdir()
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    paths = [
        ".gitattributes",
        f"skills/{skill}/scripts/bootstrap.sh",
        f"skills/{skill}/scripts/bootstrap.py",
    ]
    for name in paths:
        target = repository / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((REPO_ROOT / name).read_bytes())
    subprocess.run(
        ["git", "-C", str(repository), "-c", "core.autocrlf=true", "add", *paths],
        check=True,
    )
    checkout = tmp_path / "checkout"
    subprocess.run(
        [
            "git",
            "-C",
            str(repository),
            "-c",
            "core.autocrlf=true",
            "checkout-index",
            "--all",
            f"--prefix={checkout}/",
        ],
        check=True,
    )
    script = checkout / paths[1]
    assert b"\r\n" not in script.read_bytes()
    script.chmod(0o755)
    result = subprocess.run(
        [str(script), "--help"],
        capture_output=True,
        text=True,
        env=os.environ | {"SIMJECTURE_BOOTSTRAP_PYTHON": sys.executable},
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert "--prefix" in result.stdout
