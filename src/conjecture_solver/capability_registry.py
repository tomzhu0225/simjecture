"""Installed executable capability manifests, identity hashing, and registry."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, model_validator

from .models import StrictModel
from .skill_catalog import _relative_path


class MVPCapabilityManifest(StrictModel):
    """Model-visible identity of one installed executable capability."""

    schema_version: Literal["0.1.0"] = "0.1.0"
    name: str = Field(pattern=r"^[a-z][a-z0-9_.-]*$")
    version: str = Field(min_length=1)
    description: str = Field(min_length=1)
    skill: str = Field(pattern=r"^[a-z][a-z0-9_.-]*$")
    executable_kind: str = Field(min_length=1)
    preflight_resource: str | None = Field(
        default=None,
        description=(
            "Optional examples/ Python script used for a cached capability health check"
        ),
    )
    preflight_result: str | None = Field(
        default=None,
        description="Workspace-relative JSON result written by preflight_resource",
    )
    preflight_checks: tuple[str, ...] = Field(
        default=(),
        description="Dot-separated JSON boolean paths that must all equal true",
    )

    @model_validator(mode="after")
    def preflight_stays_in_examples(self) -> MVPCapabilityManifest:
        configured = self.preflight_resource is not None
        if configured != (self.preflight_result is not None) or configured != bool(
            self.preflight_checks
        ):
            raise ValueError(
                "capability preflight_resource, preflight_result, and "
                "preflight_checks must be configured together"
            )
        if not configured:
            return self
        assert self.preflight_resource is not None
        assert self.preflight_result is not None
        path = _relative_path(
            self.preflight_resource,
            label="capability preflight resource",
        )
        if not path.parts or path.parts[0] != "examples" or path.suffix != ".py":
            raise ValueError("capability preflight resource must be a Python file under examples/")
        result_path = _relative_path(
            self.preflight_result,
            label="capability preflight result",
        )
        if self.preflight_result in {"", "."} or result_path.suffix != ".json":
            raise ValueError("capability preflight result must be a JSON workspace path")
        for check in self.preflight_checks:
            if not check or any(
                not part.replace("_", "").replace("-", "").isalnum() for part in check.split(".")
            ):
                raise ValueError("capability preflight checks must be dot-separated keys")
        return self


class MVPCapabilityConfig(StrictModel):
    """Host installation details that are never disclosed to the model."""

    manifest: MVPCapabilityManifest
    runtime_root: str = Field(min_length=1)
    executable: str = Field(min_length=1)
    identity_files: tuple[str, ...] = Field(
        default=(),
        description=(
            "Additional runtime-relative regular files whose contents are bound "
            "into the capability identity"
        ),
    )
    environment: dict[str, str] = Field(default_factory=dict)
    read_only_mounts: dict[str, str] = Field(
        default_factory=dict,
        description=(
            "Additional host roots, relative to the capability directory, mapped "
            "to absolute /opt/acs-dependencies paths"
        ),
    )
    device_paths: tuple[str, ...] = Field(
        default=(),
        description="Required host device nodes mapped at the same /dev path",
    )

    @model_validator(mode="after")
    def contained_executable(self) -> MVPCapabilityConfig:
        executable = _relative_path(self.executable, label="capability executable")
        identity_files = tuple(
            _relative_path(value, label="capability identity file") for value in self.identity_files
        )
        if len(identity_files) != len(set(identity_files)):
            raise ValueError("capability identity files must be unique")
        if executable in identity_files:
            raise ValueError("capability executable is already part of runtime identity")
        if any(
            not key or "=" in key or "\x00" in key or "\x00" in value
            for key, value in self.environment.items()
        ):
            raise ValueError("capability environment names and values are invalid")
        reserved = {
            "HOME",
            "LD_PRELOAD",
            "PATH",
            "SIMJECTURE_CPU_SLOTS",
            "SIMJECTURE_MPI_HELPER",
            "SIMJECTURE_EXECUTION_BACKEND",
        }.intersection(self.environment)
        if reserved:
            raise ValueError(
                f"capability environment cannot override sandbox variables: {sorted(reserved)}"
            )
        for destination, source in self.read_only_mounts.items():
            if "\x00" in destination:
                raise ValueError("capability dependency mounts must target /opt/acs-dependencies")
            destination_path = Path(destination)
            if (
                not destination_path.is_absolute()
                or not destination_path.is_relative_to("/opt/acs-dependencies")
                or destination_path == Path("/opt/acs-dependencies")
                or ".." in destination_path.parts
                or "." in destination_path.parts
            ):
                raise ValueError("capability dependency mounts must target /opt/acs-dependencies")
            if not source or "\x00" in source:
                raise ValueError("capability dependency source is invalid")
        for device in self.device_paths:
            if "\x00" in device:
                raise ValueError("capability device paths must be contained under /dev")
            device_path = Path(device)
            if (
                not device_path.is_absolute()
                or not device_path.is_relative_to("/dev")
                or device_path == Path("/dev")
                or ".." in device_path.parts
                or "." in device_path.parts
            ):
                raise ValueError("capability device paths must be contained under /dev")
        return self


def _python_distribution_records(runtime_root: Path) -> tuple[Path, ...]:
    """Find package records in bounded, conventional Python installation roots."""

    patterns = (
        "*.dist-info/RECORD",
        "Lib/site-packages/*.dist-info/RECORD",
        "lib/python*/site-packages/*.dist-info/RECORD",
        "lib/python*/dist-packages/*.dist-info/RECORD",
        "lib64/python*/site-packages/*.dist-info/RECORD",
        "lib64/python*/dist-packages/*.dist-info/RECORD",
        "local/lib/python*/site-packages/*.dist-info/RECORD",
        "local/lib/python*/dist-packages/*.dist-info/RECORD",
    )
    return tuple(sorted({path for pattern in patterns for path in runtime_root.glob(pattern)}))


def _read_contained_metadata_bytes(root: Path, path: Path, *, label: str) -> bytes:
    resolved_root = root.resolve()
    resolved = path.resolve(strict=True)
    if not resolved.is_relative_to(resolved_root):
        raise ValueError(f"{label} escapes its runtime root: {path}")
    if not resolved.is_file():
        raise ValueError(f"{label} is not a regular file: {path}")
    return resolved.read_bytes()


def _is_allowed_python_venv_executable(
    runtime_root: Path,
    executable: Path,
    resolved_executable: Path,
    executable_kind: str,
) -> bool:
    if executable_kind != "python" or not executable.is_symlink():
        return False
    resolved_root = runtime_root.resolve()
    try:
        resolved_parent = executable.parent.resolve(strict=True)
    except FileNotFoundError:
        return False
    if not resolved_parent.is_relative_to(resolved_root):
        return False
    if resolved_executable == Path(sys.executable).resolve():
        return True
    pyvenv_cfg = runtime_root / "pyvenv.cfg"
    return (
        pyvenv_cfg.is_file()
        and not pyvenv_cfg.is_symlink()
        and resolved_executable.name.lower().startswith("python")
    )


def _read_executable_identity_bytes(
    runtime_root: Path,
    executable: Path,
    *,
    executable_kind: str,
) -> bytes:
    resolved_root = runtime_root.resolve()
    resolved_parent = executable.parent.resolve(strict=True)
    resolved = executable.resolve(strict=True)
    if not resolved_parent.is_relative_to(resolved_root):
        raise ValueError(f"capability executable escapes its runtime root: {executable}")
    if not resolved.is_relative_to(resolved_root) and not _is_allowed_python_venv_executable(
        runtime_root, executable, resolved, executable_kind
    ):
        raise ValueError(f"capability executable escapes its runtime root: {executable}")
    if not resolved.is_file():
        raise ValueError(f"capability executable is not a regular file: {executable}")
    return resolved.read_bytes()


def _runtime_identity(
    runtime_root: Path,
    executable: Path,
    identity_files: tuple[Path, ...] = (),
    *,
    executable_kind: str = "executable",
) -> str:
    """Bind the executable and package-manager records without hashing a whole runtime."""

    digest = hashlib.sha256()
    relative = executable.relative_to(runtime_root).as_posix().encode()
    digest.update(relative)
    digest.update(
        _read_executable_identity_bytes(
            runtime_root, executable, executable_kind=executable_kind
        )
    )
    for path in sorted(identity_files, key=lambda item: item.relative_to(runtime_root).as_posix()):
        relative_identity = path.relative_to(runtime_root).as_posix().encode()
        content = _read_contained_metadata_bytes(
            runtime_root, path, label="capability identity file"
        )
        digest.update(len(relative_identity).to_bytes(8, "big"))
        digest.update(relative_identity)
        digest.update(len(content).to_bytes(8, "big"))
        digest.update(content)
    metadata = runtime_root / "conda-meta"
    if metadata.is_dir() and not metadata.is_symlink():
        for path in sorted(metadata.glob("*.json")):
            name = path.name.encode()
            digest.update(len(name).to_bytes(8, "big"))
            digest.update(name)
            digest.update(
                _read_contained_metadata_bytes(runtime_root, path, label="conda metadata")
            )
    for path in _python_distribution_records(runtime_root):
        relative_record = path.relative_to(runtime_root).as_posix().encode()
        digest.update(len(relative_record).to_bytes(8, "big"))
        digest.update(relative_record)
        digest.update(
            _read_contained_metadata_bytes(runtime_root, path, label="python distribution record")
        )
    return digest.hexdigest()


def _dependency_identity(root: Path) -> str:
    """Bind package-manager records for one read-only dependency root."""

    digest = hashlib.sha256()
    manifest = root / ".simjecture-source-manifest.json"
    if manifest.exists() or manifest.is_symlink():
        if manifest.is_symlink() or not manifest.is_file() or manifest.stat().st_size > 8 * 1024**2:
            raise ValueError("Dependency source manifest must be a bounded regular file")
        raw = manifest.read_bytes()
        files = json.loads(raw)
        if not isinstance(files, dict) or not files or len(files) > 50000:
            raise ValueError("Dependency source manifest must map declared paths to SHA256 hashes")
        for name, expected in sorted(files.items()):
            path = _relative_path(name, label="dependency source manifest path")
            if not isinstance(expected, str) or not re.fullmatch(r"[a-f0-9]{64}", expected):
                raise ValueError("Dependency source manifest must contain SHA256 hashes")
            source = (root / path).resolve(strict=True)
            if not source.is_relative_to(root.resolve()) or not source.is_file():
                raise ValueError("Dependency source manifest file escapes its reference root")
            actual = hashlib.sha256()
            with source.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    actual.update(block)
            if actual.hexdigest() != expected:
                raise RuntimeError(f"Dependency source file changed: {name}")
        digest.update(b"simjecture-source-manifest-v1\0")
        digest.update(raw)
        return digest.hexdigest()
    metadata = root / "conda-meta"
    if metadata.is_dir() and not metadata.is_symlink():
        for path in sorted(metadata.glob("*.json")):
            name = path.name.encode()
            digest.update(len(name).to_bytes(8, "big"))
            digest.update(name)
            digest.update(_read_contained_metadata_bytes(root, path, label="dependency metadata"))
    else:
        stat = root.stat()
        digest.update(f"{stat.st_dev}:{stat.st_ino}".encode())
    return digest.hexdigest()


@dataclass(frozen=True)
class MVPCapabilityInstallation:
    manifest: MVPCapabilityManifest
    runtime_root: Path
    executable: Path
    identity_files: tuple[Path, ...]
    environment: dict[str, str]
    read_only_mounts: tuple[tuple[Path, str], ...]
    dependency_identities: tuple[tuple[str, str], ...]
    device_paths: tuple[str, ...]
    config_hash: str
    runtime_identity: str

    @property
    def container_root(self) -> str:
        return f"/opt/acs-capabilities/{self.manifest.name}"

    @property
    def container_executable(self) -> str:
        relative = self.executable.relative_to(self.runtime_root).as_posix()
        return f"{self.container_root}/{relative}"

    @property
    def contract_hash(self) -> str:
        canonical = json.dumps(
            {
                "config_hash": self.config_hash,
                "runtime_identity": self.runtime_identity,
                "dependency_identities": self.dependency_identities,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode()).hexdigest()

    def descriptor(self) -> dict[str, Any]:
        return {
            **self.manifest.model_dump(mode="json"),
            "contract_sha256": self.contract_hash,
            "runtime_identity_sha256": self.runtime_identity,
        }

    def assert_runtime_identity(self) -> None:
        observed = _runtime_identity(
            self.runtime_root,
            self.executable,
            self.identity_files,
            executable_kind=self.manifest.executable_kind,
        )
        if observed != self.runtime_identity:
            raise RuntimeError(
                f"capability {self.manifest.name!r} changed after campaign discovery"
            )
        for source, destination in self.read_only_mounts:
            expected = dict(self.dependency_identities)[destination]
            if _dependency_identity(source) != expected:
                raise RuntimeError(f"capability dependency {destination!r} changed after discovery")

    @classmethod
    def read(cls, path: str | Path) -> MVPCapabilityInstallation:
        config_path = Path(path).resolve()
        raw = config_path.read_bytes()
        config = MVPCapabilityConfig.model_validate_json(raw)
        runtime_root = (config_path.parent / config.runtime_root).resolve()
        if not runtime_root.is_dir():
            raise FileNotFoundError(f"capability runtime is unavailable: {runtime_root}")
        executable = (runtime_root / config.executable).absolute()
        if not executable.is_relative_to(runtime_root):
            raise ValueError("capability executable escapes its runtime")
        try:
            resolved_parent = executable.parent.resolve(strict=True)
            resolved_executable = executable.resolve(strict=True)
        except FileNotFoundError as error:
            raise ValueError("capability executable is unavailable or not executable") from error
        if not resolved_parent.is_relative_to(runtime_root):
            raise ValueError("capability executable escapes its runtime")
        if (
            not resolved_executable.is_relative_to(runtime_root)
            and not _is_allowed_python_venv_executable(
                runtime_root,
                executable,
                resolved_executable,
                config.manifest.executable_kind,
            )
        ):
            raise ValueError("capability executable escapes its runtime")
        if not resolved_executable.is_file() or not os.access(resolved_executable, os.X_OK):
            raise ValueError("capability executable is unavailable or not executable")
        identity_files = _resolve_identity_files(runtime_root, config.identity_files)
        mounts: list[tuple[Path, str]] = []
        dependency_identities: list[tuple[str, str]] = []
        for destination, relative_source in sorted(config.read_only_mounts.items()):
            source = (config_path.parent / relative_source).resolve()
            if not source.is_dir():
                raise FileNotFoundError(f"capability dependency is unavailable: {source}")
            mounts.append((source, destination))
            dependency_identities.append((destination, _dependency_identity(source)))
        for device in config.device_paths:
            device_path = Path(device)
            if not device_path.exists():
                raise FileNotFoundError(f"capability device is unavailable: {device}")
            if not device_path.resolve().is_relative_to("/dev"):
                raise ValueError(f"capability device path escapes /dev: {device}")
        return cls(
            manifest=config.manifest,
            runtime_root=runtime_root,
            executable=executable,
            identity_files=identity_files,
            environment=dict(config.environment),
            read_only_mounts=tuple(mounts),
            dependency_identities=tuple(dependency_identities),
            device_paths=config.device_paths,
            config_hash=hashlib.sha256(raw).hexdigest(),
            runtime_identity=_runtime_identity(
                runtime_root,
                executable,
                identity_files,
                executable_kind=config.manifest.executable_kind,
            ),
        )


def _resolve_identity_files(runtime_root: Path, declared: tuple[str, ...]) -> tuple[Path, ...]:
    identity_files: list[Path] = []
    for relative in declared:
        relative_path = Path(relative)
        identity_file = (runtime_root / relative_path).absolute()
        component = runtime_root
        for part in relative_path.parts:
            component /= part
            if component.is_symlink():
                raise ValueError("capability identity files cannot be symlinks")
        try:
            resolved_identity = identity_file.resolve(strict=True)
        except FileNotFoundError as error:
            raise FileNotFoundError(
                f"capability identity file is unavailable: {identity_file}"
            ) from error
        if not resolved_identity.is_relative_to(runtime_root):
            raise ValueError("capability identity file escapes its runtime")
        if not identity_file.is_file():
            raise ValueError("capability identity path is not a regular file")
        identity_files.append(identity_file)
    return tuple(identity_files)


class MVPCapabilityRegistry:
    """Installed executables that can be mounted one at a time into Bubblewrap."""

    def __init__(
        self,
        installed: tuple[MVPCapabilityInstallation, ...] = (),
        *,
        root: str | Path | None = None,
    ) -> None:
        self._capabilities = {item.manifest.name: item for item in installed}
        self._root = Path(root).expanduser().resolve() if root is not None else None
        if len(self._capabilities) != len(installed):
            raise ValueError("capability names must be unique")

    @classmethod
    def discover(
        cls,
        root: str | Path,
        *,
        ignore_unavailable: bool = False,
        names: tuple[str, ...] | None = None,
    ) -> MVPCapabilityRegistry:
        config_root = Path(root).resolve()
        if not config_root.is_dir():
            return cls()
        installed: list[MVPCapabilityInstallation] = []
        for path in sorted(config_root.glob("*.json")):
            if names is not None:
                try:
                    name = json.loads(path.read_text()).get("manifest", {}).get("name")
                except (OSError, ValueError, AttributeError):
                    continue
                if name not in names:
                    continue
            try:
                installed.append(MVPCapabilityInstallation.read(path))
            except FileNotFoundError:
                if not ignore_unavailable:
                    raise
        return cls(tuple(installed), root=config_root)

    @property
    def root(self) -> Path | None:
        """Return the JSON manifest directory used for durable worker replay."""

        return self._root

    def __contains__(self, name: str) -> bool:
        return name in self._capabilities

    def get(self, name: str) -> MVPCapabilityInstallation:
        try:
            return self._capabilities[name]
        except KeyError as error:
            raise ValueError(f"unknown or unavailable capability {name!r}") from error

    @property
    def hashes(self) -> dict[str, str]:
        return {name: item.contract_hash for name, item in sorted(self._capabilities.items())}

    def descriptors(self) -> tuple[dict[str, Any], ...]:
        return tuple(
            item.descriptor()
            for item in sorted(self._capabilities.values(), key=lambda value: value.manifest.name)
        )
