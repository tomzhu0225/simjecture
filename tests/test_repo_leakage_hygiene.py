"""Repository-wide regression guards for zero-leakage public hygiene."""

from __future__ import annotations

import hashlib
import importlib.util
import re
from pathlib import Path
from typing import Any

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCAN_ROOTS = ("src", "skills", "capabilities", "scripts", "tests")
EXTRA_SCAN_PATHS = (Path("research/evaluations/research-service-v2"),)
TEXT_SUFFIXES = frozenset(
    {
        ".py",
        ".md",
        ".txt",
        ".json",
        ".yaml",
        ".yml",
        ".sh",
        ".ps1",
        ".toml",
        ".html",
        ".css",
        ".js",
        ".ts",
    }
)
SKIP_DIR_NAMES = frozenset(
    {"__pycache__", ".git", ".venv", ".pytest_cache", ".ruff_cache", "node_modules"}
)

GRANT_ID_RE = re.compile(r"\bSQ20\d{2}[A-Z]{2,}\d+\b")
DESKTOP_HOST_RE = re.compile(r"\b(?:[A-Z0-9]+-)?DESKTOP-[A-Z0-9]{5,}\b")
HOME_PATH_RE = re.compile(r"/home/([A-Za-z0-9._-]+)")
DATED_OPERATOR_PATH_RE = re.compile(
    r"/(?:opt/(?:simote|simjecture)|srv/simjecture-public)/[a-z0-9-]+-202\d{5}\b",
    re.I,
)

ALLOWED_HOME_PLACEHOLDERS = frozenset(
    {
        "you",
        "user",
        "example",
        "alice",
        "bob",
        "researcher",
        "operator",
        "sandbox",
        "worker",
        "runner",
        "ubuntu",
        "simjecture",
        "test",
    }
)
_USER_SALT = "simjecture-repo-hygiene-user-v1:"
_BLOCKED_HOME_USER_SHA256 = frozenset(
    {
        "54fec87d553d33c03adc2db057fd4b245637baa8a9ca6fc28ee35f525a14146e",
    }
)


def _iter_scanned_files() -> list[Path]:
    targets = [PROJECT_ROOT / name for name in SCAN_ROOTS]
    targets.extend(PROJECT_ROOT / rel for rel in EXTRA_SCAN_PATHS)
    files: list[Path] = []
    for root in targets:
        if not root.exists():
            continue
        for path in sorted(root.rglob("*")):
            if path.is_symlink() or not path.is_file():
                continue
            if any(part in SKIP_DIR_NAMES for part in path.parts):
                continue
            if path.suffix.lower() not in TEXT_SUFFIXES:
                continue
            files.append(path)
    return files


def _find_leakage_violations(text: str) -> list[str]:
    hits: list[str] = []
    for label, pattern in (
        ("grant_id", GRANT_ID_RE),
        ("desktop_hostname", DESKTOP_HOST_RE),
        ("dated_operator_path", DATED_OPERATOR_PATH_RE),
    ):
        match = pattern.search(text)
        if match is not None:
            hits.append(f"{label}={match.group(0)!r}")
    for match in HOME_PATH_RE.finditer(text):
        user = match.group(1)
        digest = hashlib.sha256(f"{_USER_SALT}{user.casefold()}".encode()).hexdigest()
        if digest in _BLOCKED_HOME_USER_SHA256 or user.casefold() not in ALLOWED_HOME_PLACEHOLDERS:
            hits.append(f"local_home_path={match.group(0)!r}")
    return hits


def _load_script_module(name: str, rel_path: str) -> Any:
    script_path = PROJECT_ROOT / rel_path
    spec = importlib.util.spec_from_file_location(name, script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_repo_tracked_trees_have_no_grant_ids_desktop_hosts_or_local_home_paths() -> None:
    assert not (PROJECT_ROOT / "scripts/build_iter_pts_showcase.py").exists()
    scanned = _iter_scanned_files()
    assert scanned
    failures: list[str] = []
    for path in scanned:
        text = path.read_text(encoding="utf-8", errors="replace")
        hits = _find_leakage_violations(text)
        if hits:
            rel = path.relative_to(PROJECT_ROOT).as_posix()
            failures.append(f"{rel}: {', '.join(hits)}")
    assert not failures, "Repo leakage hygiene violations:\n" + "\n".join(failures)


def test_leakage_hygiene_patterns_catch_synthetic_samples() -> None:
    assert _find_leakage_violations("placeholder=" + "/home/you/research") == []
    assert any("grant_id" in h for h in _find_leakage_violations("Grant " + "SQ20" + "99ABC00012"))
    assert any(
        "desktop_hostname" in h
        for h in _find_leakage_violations("-site=" + "AA-" + "DESKTOP-" + "9Z8Y7X")
    )
    assert any(
        "local_home_path" in h
        for h in _find_leakage_violations("path=" + "/home/" + "privateuser99/x")
    )
    assert any(
        "dated_operator_path" in h
        for h in _find_leakage_violations("/opt/" + "simote/prod-features-" + "20260101/warpx")
    )


def test_public_operator_scripts_parameterize_paths_and_flash_site(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    tools_dir = tmp_path / "sim-tools"
    flash_dir = tmp_path / "sim-flash"
    warpx_dir = tmp_path / "sim-warpx"
    qual_dir = tmp_path / "sim-qual"
    work_dir = tmp_path / "sim-work"
    logs_dir = tmp_path / "sim-logs"
    monkeypatch.setenv("SIMJECTURE_TOOLS_ROOT", str(tools_dir))
    monkeypatch.setenv("SIMJECTURE_FLASH_ROOT", str(flash_dir))
    monkeypatch.setenv("SIMJECTURE_WARPX_ROOT", str(warpx_dir))
    monkeypatch.setenv("SIMJECTURE_FLASH_SITE", "ci-site-01")
    monkeypatch.setenv("SIMJECTURE_QUALIFICATION_ROOT", str(qual_dir))
    monkeypatch.setenv("SIMJECTURE_WORK_ROOT", str(work_dir))
    monkeypatch.setenv("SIMJECTURE_LOG_DIR", str(logs_dir))

    tools_mod = _load_script_module("_test_setup_public_tools", "scripts/setup_public_tools.py")
    tools_args = tools_mod.build_parser().parse_args([])
    assert tools_args.tools_root == tools_dir
    assert tools_args.flash_root == flash_dir
    assert tools_args.warpx_root == warpx_dir
    assert tools_args.flash_site == "ci-site-01"
    cmd_with_site = tools_mod.build_flash_setup_command(
        flash_dir, "Sod", "1d", "cartesian", "+uhd", "Public-flash-1d-ci", "ci-site-01"
    )
    assert "-site=ci-site-01" in cmd_with_site
    cmd_no_site = tools_mod.build_flash_setup_command(
        flash_dir, "Sod", "1d", "cartesian", "+uhd", "Public-flash-1d-ci", ""
    )
    assert not any(arg.startswith("-site=") for arg in cmd_no_site)

    lab_mod = _load_script_module("_test_qualify_public_lab", "scripts/qualify_public_lab.py")
    lab_args = lab_mod.build_parser().parse_args(["--skip-gpu"])
    assert lab_args.qualification_root == qual_dir
    assert lab_args.flash_site == "ci-site-01"
    compile_with_site = lab_mod.build_flash_compile_command(flash_dir, tools_dir, "ci-site-01")
    assert "-site=ci-site-01 " in compile_with_site
    compile_no_site = lab_mod.build_flash_compile_command(flash_dir, tools_dir, "")
    assert "-site=" not in compile_no_site

    exec_mod = _load_script_module(
        "_test_setup_public_executor", "scripts/setup_public_executor.py"
    )
    exec_args = exec_mod.build_parser().parse_args([])
    cfg = exec_mod.build_executor_config(
        exec_args, gateway_uid=1000, gateway_gid=1000, uids=[73000]
    )
    assert cfg["work_root"] == str(work_dir)
    assert str(flash_dir) in cfg["read_only"]
    assert str(warpx_dir) in cfg["read_only"]

    tpl_mod = _load_script_module(
        "_test_setup_public_templates", "scripts/setup_public_templates.py"
    )
    tpl_args = tpl_mod.build_parser().parse_args([])
    assert tpl_args.tools_root == tools_dir
    assert tpl_args.warpx_root == warpx_dir

    qual_mod = _load_script_module("_test_qualify_public_tools", "scripts/qualify_public_tools.py")
    qual_args = qual_mod.build_parser().parse_args(["--only", "flash-1d"])
    assert qual_args.tools_root == tools_dir
    assert qual_args.qualification_root == qual_dir
    assert qual_args.only == "flash-1d"
