"""Provisioning workflows, install-state guards, and profile dispatch."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Protocol

from .checks import DeploymentCheckHost, is_ready
from .models import DeploymentCheck, DeploymentCheckStatus, DeploymentReport, _check
from .runner import (
    _git_remote,
    facade_report_install_stage,
    facade_run_install_command,
    facade_subprocess_run,
    facade_which,
    normalize_source_path,
)
from .specs import (
    _BOOTSTRAP_SPECS,
    FLASH_BOOTSTRAP_SCRIPT,
    FLASH_MHD_CAPABILITY,
    PINNED_WARPX_REVISION,
    PRIVATE_ROOT_ENV,
    WARPX_CPU_CAPABILITY,
    WARPX_CUDA_CAPABILITY,
    DeploymentProfile,
    _BootstrapSpec,
)


class DeploymentInstallHost(DeploymentCheckHost, Protocol):
    _dry_run_active: bool

    def _configured_runtime_root(self, capability: str) -> Path: ...
    def _already_ready(self, profile: DeploymentProfile) -> DeploymentReport | None: ...
    def _consume_cached_core_checks(self) -> list[DeploymentCheck] | None: ...
    def _write_report(self, report: DeploymentReport) -> None: ...
    def doctor(
        self, profile: DeploymentProfile | str = "all", *, probe: bool = True
    ) -> DeploymentReport: ...
    def _source_revision_check(
        self,
        source: Path,
        *,
        expected: str = PINNED_WARPX_REVISION,
        label: str = "WarpX",
        check_name: str = "install.warpx-cuda.source",
    ) -> DeploymentCheck: ...
    def _discover_private_bootstrap(self, profile: DeploymentProfile) -> Path | None: ...
    def _install_cpu(
        self, *, dry_run: bool, repair: bool, environment_manager: str | None, capture_output: bool
    ) -> DeploymentReport: ...
    def _install_bootstrap(
        self,
        profile: DeploymentProfile,
        *,
        dry_run: bool,
        repair: bool,
        source: str | Path | None,
        jobs: int,
        capture_output: bool,
        spec: _BootstrapSpec | None = None,
        git_url: str | None = None,
        git_ref: str | None = None,
    ) -> DeploymentReport: ...
    def _install_cuda(
        self, *, source: str | Path | None, jobs: int, arch: str | None,
        dry_run: bool, capture_output: bool,
    ) -> DeploymentReport: ...


@contextlib.contextmanager
def _dry_run_scope(manager: DeploymentInstallHost, dry_run: bool) -> Iterator[None]:
    prior = manager._dry_run_active
    manager._dry_run_active = dry_run
    try:
        yield
    finally:
        manager._dry_run_active = prior


def install_state_path(prefix: Path) -> Path:
    return prefix.parent / "install-state" / f"{prefix.name}.json"


def has_install_state(prefix: Path) -> bool:
    return install_state_path(prefix).is_file()


def check_existing_runtime(
    prefix: Path,
    *,
    check_name: str,
    repair: bool,
    managed_exists: bool,
    unhealthy_remedy: str,
    unmanaged_detail: str,
) -> DeploymentCheck | None:
    owned = has_install_state(prefix)
    if prefix.exists() and not repair and not owned:
        return _check(
            check_name,
            DeploymentCheckStatus.FAIL,
            f"an existing but unhealthy runtime was left unchanged at {prefix}",
            remedy=unhealthy_remedy,
        )
    if prefix.exists() and repair and not managed_exists and not owned:
        return _check(
            check_name,
            DeploymentCheckStatus.FAIL,
            unmanaged_detail,
            remedy="Move the directory aside and run the installer again.",
        )
    return None


def _fail_report(
    manager: DeploymentInstallHost,
    profile: DeploymentProfile,
    checks: list[DeploymentCheck],
    command: tuple[str, ...] = (),
) -> DeploymentReport:
    return DeploymentReport(
        profile=profile.value,
        project_root=str(manager.project_root),
        ready=False,
        command=command,
        checks=tuple(checks),
    )


def _planned_report(
    manager: DeploymentInstallHost,
    profile: DeploymentProfile,
    checks: list[DeploymentCheck],
    command: tuple[str, ...],
    check_name: str,
) -> DeploymentReport:
    checks.append(_check(check_name, DeploymentCheckStatus.PLANNED, " ".join(command)))
    return DeploymentReport(
        profile=profile.value,
        project_root=str(manager.project_root),
        ready=False,
        planned=True,
        command=command,
        checks=tuple(checks),
    )


def _failed_command_report(
    manager: DeploymentInstallHost,
    profile: DeploymentProfile,
    checks: list[DeploymentCheck],
    command: tuple[str, ...],
    check_name: str,
    result: subprocess.CompletedProcess[str],
    *,
    fallback_detail: str,
    remedy: str,
) -> DeploymentReport:
    detail = result.stderr.strip() or result.stdout.strip()
    checks.append(
        _check(check_name, DeploymentCheckStatus.FAIL, detail or fallback_detail, remedy=remedy)
    )
    report = _fail_report(manager, profile, checks, command=command)
    manager._write_report(report)
    return report


def _core_checks_for_install(
    manager: DeploymentInstallHost, *, dry_run: bool
) -> list[DeploymentCheck]:
    cached = manager._consume_cached_core_checks()
    return cached if cached is not None else manager._core_checks(probe=not dry_run)


def _resolve_configured_root(
    manager: DeploymentInstallHost,
    profile: DeploymentProfile,
    capability: str,
    checks: list[DeploymentCheck],
) -> Path | None:
    try:
        return manager._configured_runtime_root(capability)
    except (OSError, ValueError) as error:
        checks.append(
            _check(
                f"install.{profile.value}.configuration",
                DeploymentCheckStatus.FAIL,
                str(error),
                remedy="Restore the versioned capability manifest from the repository.",
            )
        )
        return None


def source_revision_check(
    source: Path,
    *,
    expected: str = PINNED_WARPX_REVISION,
    label: str = "WarpX",
    check_name: str = "install.warpx-cuda.source",
) -> DeploymentCheck:
    git = facade_which("git")
    if not source.is_dir():
        return _check(
            check_name,
            DeploymentCheckStatus.FAIL,
            f"{label} source directory is unavailable: {source}",
            remedy=f"Check out {label} revision {expected}.",
        )
    if not git:
        return _check(
            check_name,
            DeploymentCheckStatus.FAIL,
            f"git is unavailable, so the {label} source revision cannot be verified",
            remedy=f"Install Git and check out {label} revision {expected}.",
        )
    try:
        result = facade_subprocess_run(
            (git, "-C", str(source), "rev-parse", "HEAD"),
            check=False, capture_output=True, text=True, errors="replace", timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return _check(
            check_name,
            DeploymentCheckStatus.FAIL,
            f"cannot verify {label} source revision: {error}",
            remedy=f"Install Git and check out {label} revision {expected}.",
        )
    observed = result.stdout.strip()
    if result.returncode != 0 or observed != expected:
        return _check(
            check_name,
            DeploymentCheckStatus.FAIL,
            f"observed source revision={observed or 'unavailable'}",
            remedy=f"Check out {label} revision {expected}.",
        )
    return _check(check_name, DeploymentCheckStatus.PASS, f"{label} source revision={observed}")


def discover_private_bootstrap(
    manager: DeploymentInstallHost, profile: DeploymentProfile
) -> Path | None:
    """Return an operator-owned bootstrap, never a public FLASH/download script."""
    relative = Path(profile.value) / "bootstrap.sh"
    candidates: list[Path] = []
    overlay = os.environ.get(PRIVATE_ROOT_ENV, "").strip()
    if overlay:
        candidates.append(Path(overlay).expanduser() / relative)
    candidates.append(manager.project_root / ".private" / relative)
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return path.resolve()
    return None


def _resolve_environment_manager(
    manager: DeploymentInstallHost,
    *,
    environment_manager: str | None,
    dry_run: bool,
    checks: list[DeploymentCheck],
) -> str | None:
    env_mgr = (
        facade_which(environment_manager)
        if environment_manager
        else facade_which("micromamba") or facade_which("mamba")
    )
    if not env_mgr and not environment_manager:
        from ..runtime_bootstrap import ensure_micromamba

        try:
            env_mgr = ensure_micromamba(manager.runtime_root, dry_run=dry_run)
        except (OSError, ValueError) as error:
            checks.append(
                _check(
                    "install.warpx-cpu.environment_manager",
                    DeploymentCheckStatus.FAIL,
                    str(error),
                    remedy="Install Miniforge, Mambaforge, or Micromamba.",
                )
            )
            return None
    if not env_mgr:
        checks.append(
            _check(
                "install.warpx-cpu.environment_manager",
                DeploymentCheckStatus.FAIL,
                "neither micromamba nor mamba is available",
                remedy="Install Miniforge, Mambaforge, or Micromamba.",
            )
        )
        return None
    return env_mgr


def install_cpu(
    manager: DeploymentInstallHost,
    *,
    dry_run: bool,
    repair: bool,
    environment_manager: str | None,
    capture_output: bool,
) -> DeploymentReport:
    profile = DeploymentProfile.WARPX_CPU
    with _dry_run_scope(manager, dry_run):
        manager._consume_cached_core_checks()
        ready = None if repair else manager._already_ready(profile)
        if ready is not None:
            if not dry_run:
                manager._write_report(ready)
            return ready
        checks = _core_checks_for_install(manager, dry_run=dry_run)
        # Downloading a solver does not require a working experiment sandbox.
        # Doctor still reports sandbox failures and evidence execution stays blocked.
        install_checks = [c for c in checks if not c.name.startswith("core.bubblewrap")]
        if not is_ready(install_checks):
            return _fail_report(manager, profile, checks)
        prefix = _resolve_configured_root(manager, profile, WARPX_CPU_CAPABILITY, checks)
        if prefix is None:
            return _fail_report(manager, profile, checks)
        managed_prefix = (prefix / "conda-meta").is_dir()
        existing_issue = check_existing_runtime(
            prefix,
            check_name="install.warpx-cpu.existing_runtime",
            repair=repair,
            managed_exists=managed_prefix,
            unhealthy_remedy=(
                "Inspect it, then rerun with --repair to update a Conda-managed prefix."
            ),
            unmanaged_detail=f"refusing to modify a non-Conda directory at {prefix}",
        )
        if existing_issue is not None:
            checks.append(existing_issue)
            return _fail_report(manager, profile, checks)
        env_mgr = _resolve_environment_manager(
            manager, environment_manager=environment_manager, dry_run=dry_run, checks=checks
        )
        if env_mgr is None:
            return _fail_report(manager, profile, checks)
        environment_file = manager.project_root / "environments" / "warpx-cpu.yml"
        if not environment_file.is_file():
            checks.append(
                _check(
                    "install.warpx-cpu.environment_file",
                    DeploymentCheckStatus.FAIL,
                    f"environment specification is unavailable: {environment_file}",
                    remedy="Restore environments/warpx-cpu.yml from the repository.",
                )
            )
            return _fail_report(manager, profile, checks)
        ownership = install_state_path(prefix)
        action = "update" if managed_prefix and (repair or ownership.is_file()) else "create"
        if action == "update":
            command: tuple[str, ...] = (
                env_mgr, "env", "update", "--yes", "--prefix", str(prefix),
                "--file", str(environment_file), "--prune",
            )
        else:
            command = (
                env_mgr, "create", "--yes", "--prefix", str(prefix),
                "--file", str(environment_file),
            )
        if dry_run:
            return _planned_report(manager, profile, checks, command, "install.warpx-cpu.command")
        ownership.parent.mkdir(parents=True, exist_ok=True)
        ownership.write_text(json.dumps({"profile": "warpx-cpu"}) + "\n")
        result = facade_run_install_command(command, capture_output=capture_output)
        if result.returncode != 0:
            return _failed_command_report(
                manager,
                profile,
                checks,
                command,
                "install.warpx-cpu.command",
                result,
                fallback_detail="environment manager failed without diagnostic output",
                remedy="Review the Conda solver output.",
            )
        report = manager.doctor(profile, probe=True)
        report = report.model_copy(update={"changed": True, "command": command})
        manager._write_report(report)
        return report


def _validate_bootstrap_source(
    manager: DeploymentInstallHost,
    *,
    profile: DeploymentProfile,
    spec: _BootstrapSpec,
    source: str | Path | None,
    check_prefix: str,
    checks: list[DeploymentCheck],
) -> Path | None:
    if spec.source_required and source is None:
        checks.append(
            _check(
                f"{check_prefix}.source",
                DeploymentCheckStatus.FAIL,
                f"--source is required for {spec.source_label}",
                remedy=(
                    f"Pass `--source /path/to/install` pointing to an existing "
                    f"{spec.source_label}."
                ),
            )
        )
        return None
    if source is None:
        return None
    if not spec.supports_source:
        checks.append(
            _check(
                f"{check_prefix}.source",
                DeploymentCheckStatus.FAIL,
                f"--source is not supported for {spec.source_label}",
                remedy=f"Omit --source when running `simjecture install {profile.value}`.",
            )
        )
        return None
    try:
        normalized = normalize_source_path(source)
    except ValueError as error:
        checks.append(
            _check(
                f"{check_prefix}.source",
                DeploymentCheckStatus.FAIL,
                str(error),
                remedy=f"Supply a local {spec.source_label} source tree.",
            )
        )
        return None
    if spec.verify_revision:
        checks.append(
            manager._source_revision_check(
                normalized,
                expected=spec.pinned_revision,
                label=spec.source_label,
                check_name=f"{check_prefix}.source",
            )
        )
    elif not normalized.is_dir():
        checks.append(
            _check(
                f"{check_prefix}.source",
                DeploymentCheckStatus.FAIL,
                f"{spec.source_label} source directory is unavailable: {normalized}",
                remedy=f"Supply a local {spec.source_label} source tree.",
            )
        )
    elif profile is DeploymentProfile.QUANTUM_ESPRESSO:
        required = ("pw.x", "dos.x", "bands.x", "projwfc.x")
        candidate_bin = normalized / "bin"
        bin_dir = (
            candidate_bin
            if candidate_bin.is_dir() and any((candidate_bin / name).exists() for name in required)
            else normalized
        )
        missing = [
            name
            for name in required
            if not ((bin_dir / name).is_file() and os.access(bin_dir / name, os.X_OK))
        ]
        if missing:
            checks.append(
                _check(
                    f"{check_prefix}.source",
                    DeploymentCheckStatus.FAIL,
                    f"external Quantum ESPRESSO directory {bin_dir} is missing executable(s): "
                    + ", ".join(missing),
                    remedy=(
                        "Supply a prebuilt QE 7.x prefix or bin/ directory containing executable "
                        "pw.x, dos.x, bands.x, and projwfc.x."
                    ),
                )
            )
    return normalized


def install_bootstrap(
    manager: DeploymentInstallHost,
    profile: DeploymentProfile,
    *,
    dry_run: bool,
    repair: bool,
    source: str | Path | None,
    jobs: int,
    capture_output: bool,
    spec: _BootstrapSpec | None = None,
    git_url: str | None = None,
    git_ref: str | None = None,
) -> DeploymentReport:
    resolved_spec = spec or _BOOTSTRAP_SPECS[profile]
    with _dry_run_scope(manager, dry_run):
        manager._consume_cached_core_checks()
        ready = None if repair else manager._already_ready(profile)
        if ready is not None:
            if not dry_run:
                manager._write_report(ready)
            return ready
        checks = _core_checks_for_install(manager, dry_run=dry_run)
        prefix = _resolve_configured_root(manager, profile, resolved_spec.capability, checks)
        if prefix is None:
            return _fail_report(manager, profile, checks)
        marker = prefix / resolved_spec.managed_marker
        check_prefix = f"install.{profile.value}"
        existing_issue = check_existing_runtime(
            prefix,
            check_name=f"{check_prefix}.existing_runtime",
            repair=repair,
            managed_exists=marker.is_file(),
            unhealthy_remedy=(
                "Inspect it, then rerun with --repair to replace an installer-managed prefix."
            ),
            unmanaged_detail=(
                f"refusing to modify a directory that is not installer-managed at {prefix}"
            ),
        )
        if existing_issue is not None:
            checks.append(existing_issue)
        if jobs < 1:
            checks.append(
                _check(
                    f"{check_prefix}.jobs", DeploymentCheckStatus.FAIL, f"jobs={jobs}",
                    remedy="Choose at least one build job.",
                )
            )
        normalized_source = _validate_bootstrap_source(
            manager, profile=profile, spec=resolved_spec, source=source,
            check_prefix=check_prefix, checks=checks,
        )
        script_path = Path(resolved_spec.script)
        bootstrap = script_path if script_path.is_absolute() else manager.project_root / script_path
        if not bootstrap.is_file() or not os.access(bootstrap, os.X_OK):
            checks.append(
                _check(
                    f"{check_prefix}.bootstrap", DeploymentCheckStatus.FAIL,
                    f"bootstrap is unavailable or not executable: {bootstrap}",
                    remedy="Restore the versioned skill scripts.",
                )
            )
        if not is_ready(checks):
            return _fail_report(manager, profile, checks)
        command: tuple[str, ...] = (
            str(bootstrap), "--prefix", str(prefix), "--project-root", str(manager.project_root),
            "--jobs", str(jobs),
            *(("--source", str(normalized_source)) if normalized_source is not None else ()),
            *(("--git-url", git_url) if git_url else ()),
            *(("--git-ref", git_ref) if git_ref else ()),
            *(("--repair",) if repair else ()),
        )
        if dry_run:
            return _planned_report(manager, profile, checks, command, f"{check_prefix}.command")
        environment: dict[str, str] | None = None
        if profile is DeploymentProfile.QUANTUM_ESPRESSO:
            environment = os.environ.copy()
            if not environment.get("SIMJECTURE_BOOTSTRAP_PYTHON"):
                environment["SIMJECTURE_BOOTSTRAP_PYTHON"] = sys.executable
        result = facade_run_install_command(
            command, capture_output=capture_output, environment=environment
        )
        if result.returncode != 0:
            return _failed_command_report(
                manager, profile, checks, command, f"{check_prefix}.command", result,
                fallback_detail="bootstrap failed without diagnostic output",
                remedy="Check the build log for errors.",
            )
        report = manager.doctor(profile.value, probe=True)
        report = report.model_copy(update={"changed": True, "command": command})
        manager._write_report(report)
        return report


def install_cuda(
    manager: DeploymentInstallHost,
    *,
    source: str | Path | None,
    jobs: int,
    arch: str | None,
    dry_run: bool,
    capture_output: bool,
) -> DeploymentReport:
    profile = DeploymentProfile.WARPX_CUDA
    with _dry_run_scope(manager, dry_run):
        manager._consume_cached_core_checks()
        ready = manager._already_ready(profile)
        if ready is not None:
            if not dry_run:
                manager._write_report(ready)
            return ready
        checks = _core_checks_for_install(manager, dry_run=dry_run)
        prefix = _resolve_configured_root(manager, profile, WARPX_CUDA_CAPABILITY, checks)
        if prefix is None:
            return _fail_report(manager, profile, checks)
        cuda_roots = (
            prefix,
            manager.runtime_root / "cuda-toolkit-12.4",
            manager.runtime_root / "warpx-cuda-openpmd-deps",
        )
        existing_roots = tuple(
            path for path in cuda_roots if path.exists() and not has_install_state(path)
        )
        if existing_roots:
            checks.append(
                _check(
                    "install.warpx-cuda.existing_runtime",
                    DeploymentCheckStatus.FAIL,
                    "existing unhealthy CUDA runtime directories found: "
                    + ", ".join(str(path) for path in existing_roots),
                    remedy=(
                        "Move or remove the existing CUDA runtime directories, then run "
                        "`simjecture install warpx-cuda`."
                    ),
                )
            )
        normalized_source: Path | None = None
        if source is not None:
            try:
                normalized_source = normalize_source_path(source)
            except ValueError as error:
                checks.append(
                    _check(
                        "install.warpx-cuda.source", DeploymentCheckStatus.FAIL, str(error),
                        remedy=f"Check out WarpX revision {PINNED_WARPX_REVISION}.",
                    )
                )
            else:
                checks.append(manager._source_revision_check(normalized_source))
        if jobs < 1:
            checks.append(
                _check(
                    "install.warpx-cuda.jobs", DeploymentCheckStatus.FAIL, f"jobs={jobs}",
                    remedy="Choose at least one build job.",
                )
            )
        if arch is not None and not arch.isdigit():
            checks.append(
                _check(
                    "install.warpx-cuda.arch", DeploymentCheckStatus.FAIL,
                    f"invalid CUDA architecture={arch!r}",
                    remedy="Use digits such as 89, or omit --arch for detection.",
                )
            )
        if not is_ready(checks):
            return _fail_report(manager, profile, checks)
        bootstrap = (
            manager.project_root / "skills" / "warpx" / "scripts" / "bootstrap_local_cuda.sh"
        )
        if not bootstrap.is_file() or not os.access(bootstrap, os.X_OK):
            checks.append(
                _check(
                    "install.warpx-cuda.bootstrap", DeploymentCheckStatus.FAIL,
                    f"CUDA bootstrap is unavailable or not executable: {bootstrap}",
                    remedy="Restore the versioned WarpX skill scripts.",
                )
            )
            return _fail_report(manager, profile, checks)
        command: tuple[str, ...] = (
            str(bootstrap),
            *(("--source", str(normalized_source)) if normalized_source is not None else ()),
            "--jobs", str(jobs),
            *(("--arch", arch) if arch is not None else ()),
        )
        if dry_run:
            return _planned_report(manager, profile, checks, command, "install.warpx-cuda.command")
        result = facade_run_install_command(command, capture_output=capture_output)
        if result.returncode != 0:
            return _failed_command_report(
                manager, profile, checks, command, "install.warpx-cuda.command", result,
                fallback_detail="CUDA bootstrap failed without diagnostic output",
                remedy="Check the build log for errors.",
            )
        report = manager.doctor(profile, probe=True)
        report = report.model_copy(update={"changed": True, "command": command})
        manager._write_report(report)
        return report


def _install_flash(
    manager: DeploymentInstallHost,
    *,
    dry_run: bool,
    repair: bool,
    source: str | Path | None,
    jobs: int,
    capture_output: bool,
    repository: str | None,
    git_ref: str | None,
) -> DeploymentReport:
    profile = DeploymentProfile.FLASH
    cleaned_repo = repository.strip() if isinstance(repository, str) else ""
    cleaned_ref = git_ref.strip() if isinstance(git_ref, str) else ""
    git_url = cleaned_repo or _git_remote(source)
    local_source = None if git_url else source
    has_local_source = bool(
        local_source.strip() if isinstance(local_source, str) else local_source
    )
    overlay = manager._discover_private_bootstrap(profile)
    has_fetch = bool(git_url or has_local_source or os.environ.get("FLASH_GIT_URL", "").strip())
    if overlay is None and not has_fetch:
        report = manager.doctor(profile.value, probe=not dry_run)
        if not dry_run:
            manager._write_report(report)
        return report
    script = str(overlay) if overlay is not None else FLASH_BOOTSTRAP_SCRIPT
    return manager._install_bootstrap(
        profile,
        dry_run=dry_run,
        repair=repair,
        source=local_source,
        jobs=jobs,
        capture_output=capture_output,
        git_url=git_url or None,
        git_ref=cleaned_ref or None,
        spec=_BootstrapSpec(
            capability=FLASH_MHD_CAPABILITY,
            script=script,
            managed_marker="share/build-record.json",
            pinned_revision="",
            source_label="FLASH",
            source_required=False,
            verify_revision=False,
        ),
    )


def install(
    manager: DeploymentInstallHost,
    profile: DeploymentProfile | str,
    *,
    dry_run: bool = False,
    repair: bool = False,
    environment_manager: str | None = None,
    source: str | Path | None = None,
    jobs: int = 8,
    arch: str | None = None,
    capture_output: bool = False,
    repository: str | None = None,
    git_ref: str | None = None,
) -> DeploymentReport:
    try:
        resolved = DeploymentProfile(profile)
    except ValueError as error:
        raise ValueError(f"unsupported deployment profile {profile!r}") from error
    if not dry_run:
        facade_report_install_stage("prepare", "Checking prerequisites and existing runtimes")
    if resolved is DeploymentProfile.CORE:
        report = manager.doctor(resolved.value, probe=not dry_run)
        if not dry_run:
            manager._write_report(report)
        return report
    if resolved is DeploymentProfile.FLASH:
        return _install_flash(
            manager, dry_run=dry_run, repair=repair, source=source, jobs=jobs,
            capture_output=capture_output, repository=repository, git_ref=git_ref,
        )
    if resolved is DeploymentProfile.WARPX_CPU:
        return manager._install_cpu(
            dry_run=dry_run, repair=repair, environment_manager=environment_manager,
            capture_output=capture_output,
        )
    if resolved in _BOOTSTRAP_SPECS:
        return manager._install_bootstrap(
            resolved, dry_run=dry_run, repair=repair, source=source, jobs=jobs,
            capture_output=capture_output,
        )
    if resolved is DeploymentProfile.WARPX_CUDA:
        if repair:
            checks = manager._core_checks(probe=not dry_run)
            checks.append(
                _check(
                    "install.warpx-cuda.repair",
                    DeploymentCheckStatus.FAIL,
                    "In-place repair is not supported for WarpX CUDA.",
                    remedy=(
                        "Move or remove the existing CUDA runtime directories, then run "
                        "`simjecture install warpx-cuda`."
                    ),
                )
            )
            return _fail_report(manager, DeploymentProfile.WARPX_CUDA, checks)
        return manager._install_cuda(
            source=source, jobs=jobs, arch=arch, dry_run=dry_run, capture_output=capture_output
        )
    raise ValueError(f"unsupported deployment profile {resolved!r}")
