"""Operator-side deployment and health checks for optional scientific runtimes."""

from __future__ import annotations

import importlib.metadata as metadata
import os
import shutil
import subprocess
from collections.abc import Sequence
from functools import cached_property
from pathlib import Path
from typing import Any

from ._deployment import checks as _checks
from ._deployment import installers as _installers
from ._deployment import runner as _runner
from ._deployment.checks import capability_config_path
from ._deployment.models import (
    DeploymentCheck,
    DeploymentCheckStatus,
    DeploymentReport,
    _check,
    _nested_value,
    print_deployment_report,
)
from ._deployment.runner import (
    _git_remote,
    _run_install_command,
    report_install_stage,
    resolve_project_root,
)
from ._deployment.specs import (
    _BOOTSTRAP_SPECS,
    _CAPABILITY_BY_PROFILE,
    _CAPABILITY_CONFIGS,
    _CORE_DISTRIBUTIONS,
    _MISSING_RUNTIME_REMEDY,
    _PREFLIGHT_REMEDY,
    _PROFILE_BY_CAPABILITY,
    ATOMEC_CAPABILITY,
    CAPABILITY_BY_PROFILE,
    CAPABILITY_SPECS,
    ELMER_CAPABILITY,
    FAC_CAPABILITY,
    FEOS_CAPABILITY,
    FLASH_BOOTSTRAP_SCRIPT,
    FLASH_MHD_CAPABILITY,
    FREECAD_CAPABILITY,
    GMSH_CAPABILITY,
    ITER_PACK_CAPABILITY,
    LEAN_CAPABILITY,
    M_ANEOS_CAPABILITY,
    MATERIAL_EOS_CAPABILITY,
    OPTAB_CAPABILITY,
    PINNED_ATOMEC_REVISION,
    PINNED_FAC_REVISION,
    PINNED_MANEOS_REVISION,
    PINNED_OPTAB_REVISION,
    PINNED_SINGULARITY_EOS_REVISION,
    PINNED_WARPX_REVISION,
    PRIVATE_ROOT_ENV,
    PROGRESS_FILE_ENV,
    QE_CAPABILITY,
    SINGULARITY_EOS_CAPABILITY,
    WARP_LBM_CAPABILITY,
    WARPX_CPU_CAPABILITY,
    WARPX_CUDA_CAPABILITY,
    CapabilitySpec,
    DeploymentProfile,
    _BootstrapSpec,
)
from .mvp_skills import MVPCapabilityInstallation


class DeploymentManager:
    """Provision project-local runtimes without granting authority to an agent."""

    def __init__(self, project_root: str | Path) -> None:
        self.project_root = resolve_project_root(project_root)
        self.capability_root = self.project_root / "capabilities"
        self.runtime_root = self.project_root / ".runtime"
        self._dry_run_active = False
        self._cached_core_checks: list[DeploymentCheck] | None = None

    @cached_property
    def execution(self) -> dict[str, Any]:
        from .execution import select_execution_backend

        return select_execution_backend(
            os.environ.get("SIMJECTURE_DEFAULT_EXECUTION_BACKEND", "auto")
        )

    def _core_checks(self, *, probe: bool) -> list[DeploymentCheck]:
        return _checks.core_checks(self, probe=probe)

    def _capability_config_path(self, capability: str) -> Path:
        return _checks.capability_config_path(self, capability)

    def capability_config_path(self, capability: str) -> Path:
        return self._capability_config_path(capability)

    def _configured_runtime_root(self, capability: str) -> Path:
        return _checks.configured_runtime_root(self, capability)

    def _skill_resource(self, installation: MVPCapabilityInstallation) -> Path:
        return _checks.skill_resource(self, installation)

    def _probe_capability(self, installation: MVPCapabilityInstallation) -> str:
        return _checks.probe_capability(self, installation)

    def probe_capability(self, installation: MVPCapabilityInstallation) -> str:
        return self._probe_capability(installation)

    def _capability_checks(
        self, capability: str, *, required: bool, probe: bool, sandbox_failed: bool = False
    ) -> tuple[list[DeploymentCheck], MVPCapabilityInstallation | None]:
        return _checks.capability_checks(
            self, capability, required=required, probe=probe, sandbox_failed=sandbox_failed
        )

    @staticmethod
    def _ready(checks: Sequence[DeploymentCheck]) -> bool:
        return _checks.is_ready(checks)

    def doctor(
        self, profile: DeploymentProfile | str = "all", *, probe: bool = True
    ) -> DeploymentReport:
        return _checks.doctor(self, profile, probe=probe)

    def _write_report(self, report: DeploymentReport) -> None:
        _runner.write_report(self.runtime_root, report)

    def _already_ready(self, profile: DeploymentProfile) -> DeploymentReport | None:
        probe = not self._dry_run_active
        if type(self).doctor is DeploymentManager.doctor and "doctor" not in self.__dict__:
            core = self._core_checks(probe=probe)
            report = _checks.doctor(self, profile.value, probe=probe, core_checks_override=core)
            self._cached_core_checks = None if report.ready else list(core)
        else:
            report = self.doctor(profile.value, probe=probe)
            self._cached_core_checks = None
        return report if report.ready else None

    def _consume_cached_core_checks(self) -> list[DeploymentCheck] | None:
        cached, self._cached_core_checks = self._cached_core_checks, None
        return cached

    def _source_revision_check(
        self,
        source: Path,
        *,
        expected: str = PINNED_WARPX_REVISION,
        label: str = "WarpX",
        check_name: str = "install.warpx-cuda.source",
    ) -> DeploymentCheck:
        return _installers.source_revision_check(
            source, expected=expected, label=label, check_name=check_name
        )

    def _discover_private_bootstrap(self, profile: DeploymentProfile) -> Path | None:
        return _installers.discover_private_bootstrap(self, profile)

    def _install_cpu(
        self, *, dry_run: bool, repair: bool, environment_manager: str | None, capture_output: bool
    ) -> DeploymentReport:
        return _installers.install_cpu(
            self,
            dry_run=dry_run,
            repair=repair,
            environment_manager=environment_manager,
            capture_output=capture_output,
        )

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
    ) -> DeploymentReport:
        return _installers.install_bootstrap(
            self,
            profile,
            dry_run=dry_run,
            repair=repair,
            source=source,
            jobs=jobs,
            capture_output=capture_output,
            spec=spec,
            git_url=git_url,
            git_ref=git_ref,
        )

    def _install_cuda(
        self, *, source: str | Path | None, jobs: int, arch: str | None,
        dry_run: bool, capture_output: bool,
    ) -> DeploymentReport:
        return _installers.install_cuda(
            self, source=source, jobs=jobs, arch=arch,
            dry_run=dry_run, capture_output=capture_output,
        )

    def install(
        self,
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
        return _installers.install(
            self, profile, dry_run=dry_run, repair=repair,
            environment_manager=environment_manager, source=source, jobs=jobs,
            arch=arch, capture_output=capture_output, repository=repository, git_ref=git_ref,
        )


__all__ = [
    "ATOMEC_CAPABILITY", "CAPABILITY_BY_PROFILE", "CAPABILITY_SPECS", "CapabilitySpec",
    "DeploymentCheck", "DeploymentCheckStatus", "DeploymentManager", "DeploymentProfile",
    "DeploymentReport", "ELMER_CAPABILITY", "FAC_CAPABILITY", "FEOS_CAPABILITY",
    "FLASH_BOOTSTRAP_SCRIPT", "FLASH_MHD_CAPABILITY", "FREECAD_CAPABILITY", "GMSH_CAPABILITY",
    "ITER_PACK_CAPABILITY", "LEAN_CAPABILITY", "MATERIAL_EOS_CAPABILITY", "M_ANEOS_CAPABILITY",
    "OPTAB_CAPABILITY", "PINNED_ATOMEC_REVISION", "PINNED_FAC_REVISION", "PINNED_MANEOS_REVISION",
    "PINNED_OPTAB_REVISION", "PINNED_SINGULARITY_EOS_REVISION", "PINNED_WARPX_REVISION",
    "PRIVATE_ROOT_ENV", "PROGRESS_FILE_ENV", "QE_CAPABILITY", "SINGULARITY_EOS_CAPABILITY",
    "WARPX_CPU_CAPABILITY", "WARPX_CUDA_CAPABILITY", "WARP_LBM_CAPABILITY", "_BOOTSTRAP_SPECS",
    "_BootstrapSpec", "_CAPABILITY_BY_PROFILE", "_CAPABILITY_CONFIGS", "_CORE_DISTRIBUTIONS",
    "_MISSING_RUNTIME_REMEDY", "_PREFLIGHT_REMEDY", "_PROFILE_BY_CAPABILITY", "_check",
    "_git_remote", "_nested_value", "_run_install_command", "capability_config_path",
    "metadata", "print_deployment_report", "report_install_stage", "resolve_project_root",
    "shutil", "subprocess",
]
