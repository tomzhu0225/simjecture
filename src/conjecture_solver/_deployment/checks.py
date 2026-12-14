"""Core host checks, capability configuration lookup, and sandboxed preflight probes."""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from functools import cached_property
from pathlib import Path
from typing import Any, Literal, Protocol

from ..mvp_agent import BubblewrapSandbox, MVPAgentConfig
from ..mvp_skills import (
    MVPCapabilityConfig,
    MVPCapabilityInstallation,
    MVPCapabilityRegistry,
)
from ..path_safety import resolve_contained_file, resolve_contained_path
from .models import DeploymentCheck, DeploymentCheckStatus, DeploymentReport, _check, _nested_value
from .runner import (
    facade_metadata_package_not_found,
    facade_metadata_version,
    facade_subprocess_run,
    facade_which,
)
from .specs import (
    _CORE_DISTRIBUTIONS,
    _MISSING_RUNTIME_REMEDY,
    _PREFLIGHT_REMEDY,
    _PROFILE_BY_CAPABILITY,
    CAPABILITY_BY_PROFILE,
    CAPABILITY_SPECS,
    DeploymentProfile,
)

ExecutionBackendName = Literal["bubblewrap", "proot-cooperative", "process-cooperative"]
_PREFLIGHT_RETAIN_COUNT = 5
_COOPERATIVE_BACKENDS = frozenset({"proot-cooperative", "process-cooperative"})
_PROOT_COOPERATIVE_WARNING = (
    "PRoot container mode is not a security sandbox: it does not isolate "
    "host files or networking. Use only trusted code under a dedicated non-root account."
)
_PROCESS_COOPERATIVE_WARNING = (
    "Native process execution is not a security sandbox: code runs "
    "with host filesystem and network access under an unprivileged account."
)


class DeploymentCheckHost(Protocol):
    project_root: Path
    capability_root: Path
    runtime_root: Path

    @cached_property
    def execution(self) -> dict[str, Any]: ...

    def _core_checks(self, *, probe: bool) -> list[DeploymentCheck]: ...

    def _capability_config_path(self, capability: str) -> Path: ...

    def _skill_resource(self, installation: MVPCapabilityInstallation) -> Path: ...

    def _probe_capability(self, installation: MVPCapabilityInstallation) -> str: ...

    def _capability_checks(
        self,
        capability: str,
        *,
        required: bool,
        probe: bool,
        sandbox_failed: bool = False,
    ) -> tuple[list[DeploymentCheck], MVPCapabilityInstallation | None]: ...


def _execution_backend_name(info: Mapping[str, Any]) -> ExecutionBackendName:
    backend = info.get("backend")
    if backend == "proot-cooperative":
        return "proot-cooperative"
    if backend == "process-cooperative":
        return "process-cooperative"
    return "bubblewrap"


def _is_root_user() -> bool:
    geteuid = getattr(os, "geteuid", None)
    return bool(callable(geteuid) and geteuid() == 0)


def _static_execution_checks(preference: str) -> list[DeploymentCheck] | None:
    if preference in {"auto", "bubblewrap"}:
        return None
    if preference not in _COOPERATIVE_BACKENDS:
        return [
            _check(
                "core.execution_backend",
                DeploymentCheckStatus.FAIL,
                f"unknown execution backend {preference!r}",
                remedy=(
                    "Set SIMJECTURE_DEFAULT_EXECUTION_BACKEND to auto, bubblewrap, "
                    "proot-cooperative, or process-cooperative."
                ),
            )
        ]
    warning = (
        _PROCESS_COOPERATIVE_WARNING
        if preference == "process-cooperative"
        else _PROOT_COOPERATIVE_WARNING
    )
    available = True
    reason = f"static check passed for {preference}"
    if preference == "proot-cooperative" and not facade_which("proot"):
        available = False
        reason = "Missing proot executable"
    elif _is_root_user():
        available = False
        reason = "Cooperative execution requires an unprivileged account"
    elif importlib.util.find_spec("psutil") is None:
        available = False
        reason = "Install simjecture[process] for resident-memory monitoring"
    return [
        _check(
            f"core.{preference}",
            DeploymentCheckStatus.PASS if available else DeploymentCheckStatus.FAIL,
            reason,
        ),
        _check(
            "core.cooperative_warning",
            DeploymentCheckStatus.WARNING,
            warning,
            required=False,
        ),
    ]


def _load_locked_versions(lock_path: Path) -> tuple[dict[str, set[str]], DeploymentCheck]:
    locked_versions: dict[str, set[str]] = {}
    try:
        lock = tomllib.loads(lock_path.read_text(encoding="utf-8"))
        packages = lock["package"]
        if not isinstance(packages, list):
            raise ValueError("uv.lock package table is not a list")
        for package in packages:
            if not isinstance(package, dict):
                raise ValueError("uv.lock contains a non-table package")
            name = str(package["name"])
            version = str(package["version"])
            locked_versions.setdefault(name, set()).add(version)
    except (OSError, KeyError, TypeError, ValueError, tomllib.TOMLDecodeError) as error:
        return (
            locked_versions,
            _check(
                "core.lock",
                DeploymentCheckStatus.FAIL,
                f"cannot read the project lock: {error}",
                remedy="Restore uv.lock and run `uv sync --frozen`.",
            ),
        )
    return (
        locked_versions,
        _check(
            "core.lock",
            DeploymentCheckStatus.PASS,
            f"loaded {len(packages)} locked package record(s) from {lock_path}",
        ),
    )


def _distribution_checks(locked_versions: Mapping[str, set[str]]) -> list[DeploymentCheck]:
    checks: list[DeploymentCheck] = []
    not_found_exc = facade_metadata_package_not_found()
    for distribution in _CORE_DISTRIBUTIONS:
        try:
            version = facade_metadata_version(distribution)
        except not_found_exc:
            checks.append(
                _check(
                    f"core.package.{distribution}",
                    DeploymentCheckStatus.FAIL,
                    f"{distribution} is not installed",
                    remedy="Install the locked project environment with `uv sync --frozen`.",
                )
            )
            continue
        expected = locked_versions.get(distribution, set())
        matches_lock = version in expected
        checks.append(
            _check(
                f"core.package.{distribution}",
                DeploymentCheckStatus.PASS if matches_lock else DeploymentCheckStatus.FAIL,
                f"{distribution}={version}; locked={','.join(sorted(expected)) or 'missing'}",
                remedy=(
                    "Synchronize the exact environment with `uv sync --frozen`."
                    if not matches_lock
                    else None
                ),
            )
        )
    return checks


def _bubblewrap_checks(*, probe: bool) -> list[DeploymentCheck]:
    bubblewrap = facade_which("bwrap")
    checks = [
        _check(
            "core.bubblewrap",
            DeploymentCheckStatus.PASS if bubblewrap else DeploymentCheckStatus.FAIL,
            f"bubblewrap={bubblewrap}" if bubblewrap else "bubblewrap is unavailable",
            remedy=(
                "Install `bwrap` (bubblewrap) to enable isolated runs." if not bubblewrap else None
            ),
        )
    ]
    if not (bubblewrap and probe):
        return checks
    command = [
        bubblewrap,
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
    ]
    for system_root in ("/usr", "/lib", "/lib64"):
        if Path(system_root).exists():
            command.extend(("--ro-bind", system_root, system_root))
    command.extend(("--dev", "/dev", "--proc", "/proc", "/usr/bin/true"))
    try:
        result = facade_subprocess_run(
            command,
            check=False,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError) as error:
        result_detail = str(error)
        returncode = 1
    else:
        returncode = result.returncode
        result_detail = result.stderr.strip() or (
            f"bwrap exited with {returncode}" if returncode else "namespace creation succeeded"
        )
    checks.append(
        _check(
            "core.bubblewrap_namespace",
            DeploymentCheckStatus.PASS if returncode == 0 else DeploymentCheckStatus.FAIL,
            result_detail,
            remedy=(
                "Enable unprivileged user namespaces for Bubblewrap on this host."
                if returncode != 0
                else None
            ),
        )
    )
    return checks


def core_checks(manager: DeploymentCheckHost, *, probe: bool) -> list[DeploymentCheck]:
    supported_python = sys.version_info >= (3, 11)
    linux = sys.platform.startswith("linux")
    checks: list[DeploymentCheck] = [
        _check(
            "core.python",
            DeploymentCheckStatus.PASS if supported_python else DeploymentCheckStatus.FAIL,
            f"Python {sys.version.split()[0]} at {Path(sys.executable).resolve()}",
            remedy="Install Python 3.11 or newer." if not supported_python else None,
        ),
        _check(
            "core.platform",
            DeploymentCheckStatus.PASS if linux else DeploymentCheckStatus.FAIL,
            f"platform={sys.platform}",
            remedy="Sandboxed execution requires Linux." if not linux else None,
        ),
    ]
    locked_versions, lock_check = _load_locked_versions(manager.project_root / "uv.lock")
    checks.append(lock_check)
    checks.extend(_distribution_checks(locked_versions))

    preference = os.environ.get("SIMJECTURE_DEFAULT_EXECUTION_BACKEND", "auto")
    if not probe:
        static_checks = _static_execution_checks(preference)
        if static_checks is not None:
            checks.extend(static_checks)
            return checks
        checks.extend(_bubblewrap_checks(probe=False))
        return checks

    try:
        execution = manager.execution
    except ValueError as error:
        checks.append(
            _check(
                "core.execution_backend",
                DeploymentCheckStatus.FAIL,
                str(error),
                remedy=(
                    "Set SIMJECTURE_DEFAULT_EXECUTION_BACKEND to auto, bubblewrap, "
                    "proot-cooperative, or process-cooperative."
                ),
            )
        )
        return checks
    backend = str(execution.get("backend") or "bubblewrap")
    if backend in _COOPERATIVE_BACKENDS:
        checks.append(
            _check(
                f"core.{backend}",
                (
                    DeploymentCheckStatus.PASS
                    if bool(execution.get("available"))
                    else DeploymentCheckStatus.FAIL
                ),
                str(execution.get("reason") or ""),
            )
        )
        checks.append(
            _check(
                "core.cooperative_warning",
                DeploymentCheckStatus.WARNING,
                str(execution.get("warning") or _PROOT_COOPERATIVE_WARNING),
                required=False,
            )
        )
        return checks
    checks.extend(_bubblewrap_checks(probe=True))
    return checks


def capability_config_path(manager: DeploymentCheckHost, capability: str) -> Path:
    try:
        spec = CAPABILITY_SPECS[capability]
    except KeyError as error:
        raise ValueError(f"unknown deployment capability {capability!r}") from error
    if spec.generated_runtime_subdir is not None:
        generated = (
            manager.runtime_root
            / spec.generated_runtime_subdir
            / "capabilities"
            / spec.config_filename
        )
        if generated.is_file():
            return generated
    return manager.capability_root / spec.config_filename


def configured_runtime_root(manager: DeploymentCheckHost, capability: str) -> Path:
    path = manager._capability_config_path(capability)
    config = MVPCapabilityConfig.model_validate_json(path.read_bytes())
    return (path.parent / config.runtime_root).resolve()


def skill_resource(
    manager: DeploymentCheckHost,
    installation: MVPCapabilityInstallation,
) -> Path:
    raw_resource = installation.manifest.preflight_resource or ""
    skill_root = manager.project_root / "skills" / installation.manifest.skill
    try:
        return resolve_contained_file(skill_root, raw_resource)
    except FileNotFoundError as error:
        raise FileNotFoundError(
            f"capability preflight resource is unavailable: {skill_root / raw_resource}"
        ) from error


def _prune_preflight_dirs(preflights_root: Path, *, keep: int, active: Path) -> None:
    try:
        candidates = sorted(
            (entry for entry in preflights_root.iterdir() if entry.is_dir() and entry != active),
            key=lambda entry: entry.name,
        )
    except OSError:
        return
    excess = len(candidates) - max(0, keep - 1)
    if excess <= 0:
        return
    for stale in candidates[:excess]:
        with contextlib.suppress(OSError):
            shutil.rmtree(stale)


def _read_preflight_failure_detail(
    workspace: Path,
    preflight_result: str,
    initial_detail: str,
) -> str:
    detail = initial_detail
    try:
        safe_result = resolve_contained_file(workspace, preflight_result)
    except (FileNotFoundError, OSError, ValueError):
        safe_result = None
    if safe_result is not None:
        try:
            if safe_result.stat().st_size <= 2 * 1024 * 1024:
                diagnostic: object = json.loads(
                    safe_result.read_text(encoding="utf-8", errors="replace")
                )
            else:
                diagnostic = None
        except (OSError, json.JSONDecodeError):
            diagnostic = None
        if isinstance(diagnostic, Mapping):
            error_value = diagnostic.get("error")
            if error_value:
                detail = str(error_value)
    logs: list[Path] = []
    for candidate in sorted(workspace.glob("*.stderr.log")):
        try:
            safe_log = resolve_contained_file(workspace, candidate.name)
        except (FileNotFoundError, OSError, ValueError):
            continue
        logs.append(safe_log)
    if logs:
        with contextlib.suppress(OSError):
            with logs[0].open("rb") as stream:
                stream.seek(0, os.SEEK_END)
                size = stream.tell()
                stream.seek(max(0, size - 65536))
                tail_text = stream.read().decode("utf-8", errors="replace")[-2500:]
            if tail_text:
                detail = f"{detail}\n{tail_text}" if detail else tail_text
    return detail


def probe_capability(
    manager: DeploymentCheckHost,
    installation: MVPCapabilityInstallation,
) -> str:
    manifest = installation.manifest
    if not manifest.preflight_resource or not manifest.preflight_result:
        return "capability has no declared preflight"
    source = manager._skill_resource(installation)
    preflights_root = manager.runtime_root / "deployment" / "preflights" / manifest.name
    preflights_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S-%f")
    workspace = Path(tempfile.mkdtemp(prefix=f"{stamp}-", dir=preflights_root))
    _prune_preflight_dirs(preflights_root, keep=_PREFLIGHT_RETAIN_COUNT, active=workspace)
    program = resolve_contained_path(workspace, manifest.preflight_resource, allow_root=False)
    program.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, program)
    registry = MVPCapabilityRegistry((installation,))
    sandbox = BubblewrapSandbox(
        workspace,
        MVPAgentConfig(
            execution_backend=_execution_backend_name(manager.execution),
            max_iterations=1,
            max_wall_seconds=180,
            max_command_seconds=120,
            max_workspace_bytes=128 * 1024 * 1024,
            # CUDA JIT compilers can map temporary files larger than 64 MiB.
            # Keep a bounded allowance while retaining the namespace/RAM limits.
            max_file_bytes=(128 if installation.device_paths else 64) * 1024 * 1024,
            max_memory_bytes=4 * 1024 * 1024 * 1024,
        ),
        registry,
    )
    result = sandbox.run_capability(
        manifest.name,
        (manifest.preflight_resource,),
        timeout_seconds=120,
    )
    if result.returncode != 0:
        detail = _read_preflight_failure_detail(
            workspace,
            manifest.preflight_result,
            result.stderr.strip() or result.stdout.strip(),
        )
        raise RuntimeError(
            f"preflight command exited with {result.returncode}: "
            f"{detail or 'see saved output'}. Logs: {workspace}"
        )
    try:
        safe_result = resolve_contained_file(workspace, manifest.preflight_result)
    except FileNotFoundError as error:
        raise RuntimeError(f"preflight did not create {manifest.preflight_result!r}") from error
    except ValueError as error:
        raise RuntimeError(f"preflight result path is unsafe: {manifest.preflight_result!r}") from (
            error
        )
    if safe_result.stat().st_size > 2 * 1024 * 1024:
        raise RuntimeError(f"preflight result {manifest.preflight_result!r} exceeds 2 MiB")
    payload: object = json.loads(safe_result.read_text(encoding="utf-8", errors="replace"))
    if not isinstance(payload, Mapping):
        raise RuntimeError(f"preflight result {manifest.preflight_result!r} is not a JSON object")
    failed = [
        path for path in manifest.preflight_checks if _nested_value(payload, path) is not True
    ]
    if failed:
        raise RuntimeError(f"preflight checks were false: {', '.join(failed)}")
    return (
        f"{manifest.name} passed {len(manifest.preflight_checks)} declared "
        f"preflight check(s). Logs: {workspace}"
    )


def capability_checks(
    manager: DeploymentCheckHost,
    capability: str,
    *,
    required: bool,
    probe: bool,
    sandbox_failed: bool = False,
) -> tuple[list[DeploymentCheck], MVPCapabilityInstallation | None]:
    status_on_failure = DeploymentCheckStatus.FAIL if required else DeploymentCheckStatus.WARNING
    config_path = manager._capability_config_path(capability)
    if not config_path.is_file():
        return (
            [
                _check(
                    f"capability.{capability}.configuration",
                    status_on_failure,
                    f"missing capability manifest {config_path}",
                    required=required,
                    remedy="Restore the versioned capability manifest from the repository.",
                )
            ],
            None,
        )
    try:
        installation = MVPCapabilityInstallation.read(config_path)
    except (OSError, ValueError, RuntimeError) as error:
        remedy = _MISSING_RUNTIME_REMEDY.get(
            capability,
            f"Run `simjecture install {_PROFILE_BY_CAPABILITY[capability].value}`.",
        )
        return (
            [
                _check(
                    f"capability.{capability}.runtime",
                    status_on_failure,
                    str(error),
                    required=required,
                    remedy=remedy,
                )
            ],
            None,
        )
    checks = [
        _check(
            f"capability.{capability}.runtime",
            DeploymentCheckStatus.PASS,
            (
                f"runtime={installation.runtime_root}; "
                f"contract_sha256={installation.contract_hash}"
            ),
            required=required,
        )
    ]
    if probe:
        if (
            sandbox_failed
            and installation.manifest.preflight_resource
            and installation.manifest.preflight_result
        ):
            remedy = _PREFLIGHT_REMEDY.get(
                capability,
                "Check the runtime build record and preflight logs.",
            )
            checks.append(
                _check(
                    f"capability.{capability}.preflight",
                    status_on_failure,
                    "skipped preflight because the host execution sandbox check failed",
                    required=required,
                    remedy=remedy,
                )
            )
        else:
            try:
                detail = manager._probe_capability(installation)
            except (OSError, ValueError, KeyError, RuntimeError, json.JSONDecodeError) as error:
                remedy = _PREFLIGHT_REMEDY.get(
                    capability,
                    "Check the runtime build record and preflight logs.",
                )
                checks.append(
                    _check(
                        f"capability.{capability}.preflight",
                        status_on_failure,
                        str(error),
                        required=required,
                        remedy=remedy,
                    )
                )
            else:
                checks.append(
                    _check(
                        f"capability.{capability}.preflight",
                        DeploymentCheckStatus.PASS,
                        detail,
                        required=required,
                    )
                )
    return checks, installation


def is_ready(checks: Sequence[DeploymentCheck]) -> bool:
    return not any(item.required and item.status is DeploymentCheckStatus.FAIL for item in checks)


def doctor(
    manager: DeploymentCheckHost,
    profile: DeploymentProfile | str = "all",
    *,
    probe: bool = True,
    core_checks_override: Sequence[DeploymentCheck] | None = None,
) -> DeploymentReport:
    profile_value = profile.value if isinstance(profile, DeploymentProfile) else str(profile)
    if profile_value not in {"all", *(item.value for item in DeploymentProfile)}:
        raise ValueError(f"unknown deployment profile {profile!r}")
    checks = (
        list(core_checks_override)
        if core_checks_override is not None
        else manager._core_checks(probe=probe)
    )
    sandbox_failed = any(
        item.name
        in {
            "core.bubblewrap",
            "core.bubblewrap_namespace",
            "core.proot-cooperative",
            "core.process-cooperative",
            "core.execution_backend",
        }
        and item.status is DeploymentCheckStatus.FAIL
        for item in checks
    )
    capabilities: tuple[tuple[str, bool], ...]
    if profile_value == "all":
        capabilities = tuple((capability, False) for capability in _PROFILE_BY_CAPABILITY)
    elif profile_value == DeploymentProfile.CORE.value:
        capabilities = ()
    else:
        selected = DeploymentProfile(profile_value)
        capabilities = ((CAPABILITY_BY_PROFILE[selected].capability, True),)
    for capability, required in capabilities:
        cap_checks, _ = (
            manager._capability_checks(
                capability,
                required=required,
                probe=probe,
                sandbox_failed=True,
            )
            if sandbox_failed
            else manager._capability_checks(
                capability,
                required=required,
                probe=probe,
            )
        )
        checks.extend(cap_checks)
    return DeploymentReport(
        profile=profile_value,
        project_root=str(manager.project_root),
        ready=is_ready(checks),
        checks=tuple(checks),
    )
