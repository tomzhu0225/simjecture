"""Isolated Bubblewrap/cooperative workspace sandbox for MVP agent execution."""

from __future__ import annotations

import hashlib
import json
import math
import os
import resource
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

from .fs_atomic import atomic_write_bytes
from .mvp_schemas import (
    BWRAP_ISOLATION_FLAGS,
    MVPArtifactInput,
    SandboxCommandResult,
    _MVPAgentConfigBase,
)
from .mvp_skills import MVPCapabilityRegistry
from .path_safety import resolve_contained_path


class BubblewrapSandbox:
    """A writable workspace isolated from the host, credentials, and network."""

    assigned_cpus: int | None
    assigned_gpu_ids: tuple[str, ...] | list[str] | None
    cancel_check: Callable[[], bool] | None
    live_workspace: Path | None
    _resident_memory_guard: bool

    def __init__(
        self,
        root: str | Path,
        config: _MVPAgentConfigBase,
        capabilities: MVPCapabilityRegistry | None = None,
    ) -> None:
        self.isolation_backend = config.execution_backend
        if self.isolation_backend in {"proot-cooperative", "process-cooperative"}:
            if os.geteuid() == 0:
                raise RuntimeError("Cooperative process execution requires an unprivileged account")
            if self.isolation_backend == "proot-cooperative" and shutil.which("proot") is None:
                raise RuntimeError("Install proot for the explicitly selected cooperative backend")
            try:
                import psutil  # noqa: F401
            except ImportError as error:
                raise RuntimeError(
                    "Install simjecture[process] for cooperative execution"
                ) from error
            executable = sys.executable
        else:
            executable = shutil.which("bwrap")
        if executable is None:
            raise RuntimeError("bubblewrap (bwrap) is required for the MVP sandbox")
        self.executable = executable
        self.python_runtime_root = Path(sys.base_prefix).resolve()
        host_python = Path(sys.executable).resolve()
        try:
            executable_relative = host_python.relative_to(self.python_runtime_root)
        except ValueError as error:
            raise RuntimeError(
                "the active Python executable is outside its base runtime"
            ) from error
        self.python_executable = f"/opt/acs-python-runtime/{executable_relative.as_posix()}"
        package_roots = {
            Path(value).resolve()
            for key in ("purelib", "platlib")
            if (value := sysconfig.get_path(key))
        }
        self.python_packages = tuple(sorted(path for path in package_roots if path.is_dir()))
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.config = config
        self.capabilities = capabilities or MVPCapabilityRegistry()

    def _path(self, relative: str, *, allow_root: bool = False) -> Path:
        try:
            return resolve_contained_path(
                self.root,
                relative,
                allow_root=allow_root,
                allow_symlinks=False,
            )
        except ValueError as error:
            if "parent traversal" in str(error):
                raise ValueError(f"sandbox path escapes the workspace: {error}") from error
            raise

    @staticmethod
    def _tree_bytes(root: Path) -> int:
        total = 0
        stack: list[str] = [os.fspath(root)]
        while stack:
            current = stack.pop()
            try:
                with os.scandir(current) as entries:
                    for entry in entries:
                        try:
                            if entry.is_symlink():
                                continue
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(entry.path)
                            elif entry.is_file(follow_symlinks=False):
                                total += entry.stat(follow_symlinks=False).st_size
                        except OSError:
                            continue
            except OSError:
                continue
        return total

    def workspace_bytes(self) -> int:
        return self._tree_bytes(self.root)

    def write_file(self, relative: str, content: str) -> dict[str, Any]:
        return self.write_bytes(relative, content.encode())

    def write_bytes(self, relative: str, encoded: bytes) -> dict[str, Any]:
        if len(encoded) > self.config.max_file_bytes:
            raise ValueError("file exceeds the sandbox per-file limit")
        path = self._path(relative, allow_root=False)
        if path.exists() and path.is_dir():
            raise ValueError(f"cannot overwrite existing directory: {relative!r}")
        old_size = path.stat().st_size if path.exists() and path.is_file() else 0
        projected = self.workspace_bytes() - old_size + len(encoded)
        if projected > self.config.max_workspace_bytes:
            raise ValueError("write would exceed the sandbox workspace limit")
        atomic_write_bytes(path, encoded, fsync=True)
        return {
            "path": relative,
            "bytes": len(encoded),
            "sha256": hashlib.sha256(encoded).hexdigest(),
            "workspace_bytes": projected,
        }

    def read_file(
        self,
        relative: str,
        *,
        start_line: int = 1,
        line_count: int | None = None,
    ) -> dict[str, Any]:
        if start_line < 1:
            raise ValueError("start_line must be at least 1")
        if line_count is not None and not 1 <= line_count <= 400:
            raise ValueError("line_count must lie in [1, 400]")
        path = self._path(relative)
        if not path.is_file():
            raise ValueError("requested sandbox path is not a file")
        if path.stat().st_size > self.config.max_file_bytes:
            raise ValueError("file exceeds the sandbox readable-file limit")
        encoded = path.read_bytes()
        content = encoded.decode(errors="replace")
        lines = content.splitlines(keepends=True)
        selected = content
        end_line = len(lines)
        next_start_line: int | None = None
        if line_count is not None or start_line != 1:
            start_index = min(start_line - 1, len(lines))
            end_index = (
                len(lines) if line_count is None else min(start_index + line_count, len(lines))
            )
            selected = "".join(lines[start_index:end_index])
            end_line = end_index
            if line_count is not None and end_index < len(lines):
                next_start_line = end_index + 1
        selected_truncated = len(selected) > self.config.max_tool_output_chars
        return {
            "path": relative,
            "content": self._truncate(selected),
            "bytes": len(encoded),
            "sha256": hashlib.sha256(encoded).hexdigest(),
            "start_line": start_line,
            "end_line": end_line,
            "total_lines": len(lines),
            "next_start_line": next_start_line,
            "eof": next_start_line is None,
            "truncated": selected_truncated,
        }

    def list_files(self, relative: str) -> dict[str, Any]:
        path = self._path(relative, allow_root=True)
        if not path.exists():
            raise ValueError("requested sandbox path does not exist")
        candidates = (path,) if path.is_file() else path.rglob("*")
        items: list[dict[str, Any]] = []
        for child in candidates:
            if len(items) >= 500:
                break
            if child.is_symlink():
                kind = "symlink"
                size = 0
            elif child.is_dir():
                kind = "directory"
                size = 0
            elif child.is_file():
                kind = "file"
                size = child.stat().st_size
            else:
                continue
            items.append(
                {
                    "path": child.relative_to(self.root).as_posix(),
                    "kind": kind,
                    "bytes": size,
                }
            )
        return {
            "items": sorted(items, key=lambda item: str(item["path"])),
            "truncated": len(items) >= 500,
            "workspace_bytes": self.workspace_bytes(),
        }

    def artifact_inventory(self) -> dict[str, tuple[int, int]]:
        """Return cheap file identities for detecting action-created artifacts."""
        inventory: dict[str, tuple[int, int]] = {}
        stack: list[tuple[str, str]] = [(os.fspath(self.root), "")]
        while stack:
            current_dir, prefix = stack.pop()
            try:
                with os.scandir(current_dir) as entries:
                    for entry in entries:
                        try:
                            if entry.is_symlink():
                                continue
                            rel = f"{prefix}/{entry.name}" if prefix else entry.name
                            if entry.is_dir(follow_symlinks=False):
                                stack.append((entry.path, rel))
                            elif entry.is_file(follow_symlinks=False):
                                st = entry.stat(follow_symlinks=False)
                                inventory[rel] = (st.st_size, st.st_mtime_ns)
                        except OSError:
                            continue
            except OSError:
                continue
        return inventory

    def artifact_metadata(self, relative: str) -> dict[str, Any]:
        """Resolve and hash one existing workspace file or input directory."""
        path = self._path(relative)
        if path.is_dir() and not path.is_symlink():
            entries = self._directory_file_metadata(path)
            return {
                "path": path.relative_to(self.root).as_posix(),
                "kind": "directory",
                "bytes": sum(int(item["bytes"]) for item in entries),
                "mtime_ns": max((int(item["mtime_ns"]) for item in entries), default=0),
                "sha256": self._directory_sha256(entries),
                "entries": entries,
            }
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"evidence path {relative!r} is not a workspace file or directory")
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        stat = path.stat()
        return {
            "path": path.relative_to(self.root).as_posix(),
            "bytes": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
            "sha256": digest.hexdigest(),
            "kind": "file",
        }

    def read_json_artifact(self, relative: str) -> Any:
        """Parse one bounded workspace artifact for deterministic contract checks."""
        path = self._path(relative)
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"evidence path {relative!r} is not a workspace file")
        if path.stat().st_size > self.config.max_file_bytes:
            raise ValueError("JSON evidence exceeds the sandbox readable-file limit")

        def reject_constant(value: str) -> Any:
            raise ValueError(f"non-finite JSON constant is not allowed: {value}")

        try:
            return json.loads(path.read_text(), parse_constant=reject_constant)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError(f"evidence artifact is not valid JSON: {error}") from error

    def _truncate(self, value: str) -> str:
        limit = self.config.max_tool_output_chars
        if len(value) <= limit:
            return value
        half = max(1, limit // 2)
        return value[:half] + "\n... sandbox output truncated ...\n" + value[-half:]

    def _limits(self) -> None:
        cpus = getattr(self, "assigned_cpus", None)
        cpus = 1 if cpus is None else cpus
        if type(cpus) is not int or not 1 <= cpus <= 65536:
            raise ValueError("Assigned CPUs must be a positive bounded integer")
        cpu_seconds = self.config.max_command_seconds * cpus
        if not math.isfinite(cpu_seconds) or cpu_seconds <= 0:
            raise ValueError("CPU-time allowance must be positive and finite")
        cpu = max(1, math.ceil(cpu_seconds) + 1)

        def _clamped(limit_id: int, desired: int) -> tuple[int, int]:
            _soft, hard = resource.getrlimit(limit_id)
            if hard != resource.RLIM_INFINITY and desired > hard:
                return (hard, hard)
            return (desired, desired)

        resource.setrlimit(resource.RLIMIT_CPU, _clamped(resource.RLIMIT_CPU, cpu))
        desired_as = (
            (1 << 47)
            if self.isolation_backend in {"proot-cooperative", "process-cooperative"}
            or getattr(self, "_resident_memory_guard", False)
            else self.config.max_memory_bytes
        )
        resource.setrlimit(resource.RLIMIT_AS, _clamped(resource.RLIMIT_AS, desired_as))
        resource.setrlimit(
            resource.RLIMIT_FSIZE,
            _clamped(resource.RLIMIT_FSIZE, self.config.max_file_bytes),
        )
        resource.setrlimit(resource.RLIMIT_CORE, _clamped(resource.RLIMIT_CORE, 0))

    def _base_command(self, workspace_root: Path | None = None) -> list[str]:
        workspace_root = self.root if workspace_root is None else workspace_root
        assigned_cpus = getattr(self, "assigned_cpus", None)
        assigned_gpu_ids = getattr(self, "assigned_gpu_ids", None)
        return [
            self.executable,
            *(
                ["-m", "conjecture_solver.process_runner"]
                if self.isolation_backend in {"proot-cooperative", "process-cooperative"}
                else []
            ),
            *BWRAP_ISOLATION_FLAGS,
            "--ro-bind",
            "/usr",
            "/usr",
            "--ro-bind",
            "/lib",
            "/lib",
            "--ro-bind",
            "/lib64",
            "/lib64",
            "--dir",
            "/etc",
            *(
                argument
                for directory in ("/etc/alternatives", "/etc/fonts")
                if Path(directory).is_dir()
                for argument in ("--ro-bind", directory, directory)
            ),
            "--dev",
            "/dev",
            "--proc",
            "/proc",
            "--tmpfs",
            "/tmp",
            "--dir",
            "/opt",
            "--dir",
            "/opt/acs-tools",
            "--ro-bind",
            str(Path(__file__).with_name("mpi_launch.py")),
            "/opt/acs-tools/mpi_launch.py",
            "--setenv",
            "SIMJECTURE_MPI_HELPER",
            "/opt/acs-tools/mpi_launch.py",
            "--setenv",
            "SIMJECTURE_EXECUTION_BACKEND",
            self.isolation_backend,
            *(
                ["--setenv", "SIMJECTURE_CPU_SLOTS", str(assigned_cpus)]
                if assigned_cpus is not None
                else []
            ),
            "--dir",
            "/work",
            "--bind",
            str(workspace_root),
            "/work",
            "--chdir",
            "/work",
            "--setenv",
            "HOME",
            "/work",
            "--setenv",
            "PATH",
            "/usr/local/bin:/usr/bin",
            "--setenv",
            "MPLBACKEND",
            "Agg",
            "--setenv",
            "MPLCONFIGDIR",
            "/tmp/matplotlib",
            "--setenv",
            "PYTHONDONTWRITEBYTECODE",
            "1",
            "--setenv",
            "OMP_NUM_THREADS",
            "1",
            "--setenv",
            "OPENBLAS_NUM_THREADS",
            "1",
            *(
                ["--setenv", "CUDA_VISIBLE_DEVICES", ",".join(assigned_gpu_ids)]
                if assigned_gpu_ids is not None
                else []
            ),
        ]

    def _regular_workspace_file(
        self,
        relative: str,
        *,
        allow_directory: bool = False,
    ) -> tuple[Path, str]:
        """Resolve one regular file or explicitly permitted input directory."""

        requested = Path(relative)
        if (
            not relative
            or not requested.parts
            or requested.is_absolute()
            or ".." in requested.parts
            or "\x00" in relative
        ):
            raise ValueError("isolated workspace paths must stay relative and contained")
        lexical = self.root / requested
        component = self.root
        for part in requested.parts:
            if part in {"", "."}:
                continue
            component /= part
            if component.is_symlink():
                raise ValueError(f"isolated workspace path {relative!r} traverses a symlink")
        try:
            resolved = lexical.resolve(strict=True)
        except FileNotFoundError as error:
            raise ValueError(f"isolated workspace file {relative!r} is unavailable") from error
        if resolved == self.root or not resolved.is_relative_to(self.root) or not (
            resolved.is_file() or (allow_directory and resolved.is_dir())
        ):
            suffix = " file or directory" if allow_directory else " regular file"
            raise ValueError(f"isolated workspace path {relative!r} is not a{suffix}")
        return resolved, resolved.relative_to(self.root).as_posix()

    @staticmethod
    def _file_sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _directory_file_metadata(self, root: Path) -> list[dict[str, Any]]:
        """Return deterministic identities for every regular file below ``root``."""

        entries: list[dict[str, Any]] = []
        for path in sorted(root.rglob("*")):
            if path.is_symlink():
                raise ValueError(
                    "workspace input directory cannot contain symlinks: "
                    f"{path.relative_to(self.root).as_posix()}"
                )
            if not path.is_file():
                continue
            stat = path.stat()
            entries.append(
                {
                    "path": path.relative_to(self.root).as_posix(),
                    "bytes": stat.st_size,
                    "mtime_ns": stat.st_mtime_ns,
                    "sha256": self._file_sha256(path),
                }
            )
        return entries

    @staticmethod
    def _directory_sha256(entries: list[dict[str, Any]]) -> str:
        """Hash a directory manifest without depending on directory mtimes."""

        digest = hashlib.sha256(b"simjecture-directory-v1\n")
        for entry in entries:
            digest.update(f"{entry['path']}\0{entry['bytes']}\0{entry['sha256']}\n".encode())
        return digest.hexdigest()

    def _prepare_declared_input_view(
        self,
        view: Path,
        *,
        input_artifacts: tuple[MVPArtifactInput, ...],
        program_path: str | None,
        program_sha256: str | None,
    ) -> tuple[list[str], dict[str, tuple[Path, str, bool]]]:
        """Create mount points for a sealed program and exact read-only inputs."""

        requested: list[tuple[str, str | None, str]] = [
            (item.path, item.sha256, "declared input") for item in input_artifacts
        ]
        if program_path is not None:
            requested.append((program_path, program_sha256, "sealed program"))
        mounts: dict[str, tuple[Path, str, bool]] = {}
        for relative, expected_sha256, label in requested:
            source, canonical = self._regular_workspace_file(
                relative,
                allow_directory=label == "declared input",
            )
            is_directory = source.is_dir()
            observed_sha256 = (
                self._directory_sha256(self._directory_file_metadata(source))
                if is_directory
                else self._file_sha256(source)
            )
            if expected_sha256 is not None and observed_sha256 != expected_sha256:
                raise ValueError(
                    f"{label} {relative!r} changed before isolated execution: expected "
                    f"sha256={expected_sha256}, observed sha256={observed_sha256}"
                )
            existing = mounts.get(canonical)
            if existing is not None:
                if existing[1] != observed_sha256:
                    raise ValueError(f"conflicting sealed identities for {canonical!r}")
                continue
            mounts[canonical] = (source, observed_sha256, is_directory)
        arguments: list[str] = []
        for relative, (source, _digest, is_directory) in sorted(mounts.items()):
            target = view / relative
            if is_directory:
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.touch(exist_ok=False)
            arguments.extend(("--ro-bind", str(source), f"/work/{relative}"))
        return arguments, mounts

    def _verify_sealed_mounts(self, mounts: dict[str, tuple[Path, str, bool]]) -> None:
        for relative, (source, expected_sha256, is_directory) in mounts.items():
            unavailable = source.is_symlink() or (
                not source.is_dir() if is_directory else not source.is_file()
            )
            if unavailable:
                label = "directory" if is_directory else "file"
                raise ValueError(f"sealed workspace {label} {relative!r} became unavailable")
            observed_sha256 = (
                self._directory_sha256(self._directory_file_metadata(source))
                if is_directory
                else self._file_sha256(source)
            )
            if observed_sha256 != expected_sha256:
                label = "directory" if is_directory else "file"
                raise ValueError(
                    f"sealed workspace {label} {relative!r} changed during execution: expected "
                    f"sha256={expected_sha256}, observed sha256={observed_sha256}"
                )

    def _output_destination(self, relative: Path) -> Path:
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("generated output path escapes the workspace")
        component = self.root
        for part in relative.parts[:-1]:
            component /= part
            if component.is_symlink():
                raise ValueError(
                    f"generated output path {relative.as_posix()!r} traverses a symlink"
                )
            if component.exists() and not component.is_dir():
                raise ValueError(
                    "generated output parent "
                    f"{component.relative_to(self.root)!s} is not a directory"
                )
        destination = self.root / relative
        if destination.is_symlink() or destination.is_dir():
            raise ValueError(
                f"generated output destination {relative.as_posix()!r} is not a regular-file path"
            )
        return destination

    def _collect_declared_view_outputs(
        self,
        view: Path,
        *,
        protected_paths: frozenset[str],
    ) -> None:
        outputs: list[tuple[Path, Path, int]] = []
        for source in sorted(view.rglob("*")):
            relative = source.relative_to(view)
            canonical = relative.as_posix()
            if any(
                canonical == protected or relative.is_relative_to(Path(protected))
                for protected in protected_paths
            ):
                continue
            if source.is_symlink():
                raise ValueError(f"generated output {canonical!r} cannot be a symlink")
            if source.is_dir():
                continue
            if not source.is_file():
                raise ValueError(f"generated output {canonical!r} is not a regular file")
            size = source.stat().st_size
            if size > self.config.max_file_bytes:
                raise ValueError(f"generated output {canonical!r} exceeds the per-file limit")
            outputs.append((source, self._output_destination(relative), size))

        current_size = self.workspace_bytes()
        replaced_size = sum(
            destination.stat().st_size
            for _source, destination, _size in outputs
            if destination.is_file()
        )
        projected_size = current_size - replaced_size + sum(item[2] for item in outputs)
        if projected_size > self.config.max_workspace_bytes:
            raise ValueError("generated outputs would exceed the sandbox workspace limit")

        for source, destination, _size in outputs:
            destination.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=f".{destination.name}.isolated-output-",
                dir=destination.parent,
            )
            os.close(descriptor)
            temporary = Path(temporary_name)
            try:
                shutil.copyfile(source, temporary)
                os.chmod(temporary, source.stat().st_mode & 0o777)
                os.replace(temporary, destination)
            finally:
                with suppress(FileNotFoundError):
                    temporary.unlink()

    def _run_with_declared_input_view(
        self,
        build_command: Callable[[Path, list[str]], list[str]],
        *,
        input_artifacts: tuple[MVPArtifactInput, ...],
        program_path: str | None,
        program_sha256: str | None,
        timeout_seconds: float | None,
        progress_callback: Callable[[dict[str, Any]], None] | None,
    ) -> SandboxCommandResult:
        starting_workspace_bytes = self.workspace_bytes()
        with tempfile.TemporaryDirectory(prefix="simjecture-declared-work-") as temporary:
            view = Path(temporary) / "work"
            view.mkdir()
            has_previous_live = hasattr(self, "live_workspace")
            previous_live = getattr(self, "live_workspace", None)
            self.live_workspace = view
            try:
                mount_arguments, mounts = self._prepare_declared_input_view(
                    view,
                    input_artifacts=input_artifacts,
                    program_path=program_path,
                    program_sha256=program_sha256,
                )

                def measured_workspace_bytes() -> int:
                    return starting_workspace_bytes + self._tree_bytes(view)

                result = self._run_command(
                    build_command(view, mount_arguments),
                    timeout_seconds=timeout_seconds,
                    progress_callback=progress_callback,
                    workspace_measure=measured_workspace_bytes,
                )
                self._verify_sealed_mounts(mounts)
                self._ensure_tree_traversable(view)
                if not result.workspace_exceeded:
                    self._collect_declared_view_outputs(
                        view,
                        protected_paths=frozenset(mounts),
                    )
                return result.model_copy(update={"workspace_bytes": self.workspace_bytes()})
            finally:
                self._ensure_tree_traversable(view)
                if has_previous_live:
                    self.live_workspace = previous_live
                elif hasattr(self, "live_workspace"):
                    delattr(self, "live_workspace")

    @staticmethod
    def _ensure_tree_traversable(root: Path) -> None:
        """Restore owner rwx bits on view directories so collection and cleanup succeed."""
        stack: list[Path] = [root]
        while stack:
            current = stack.pop()
            if current.is_symlink():
                continue
            with suppress(OSError):
                st = current.lstat()
                if (st.st_mode & 0o700) != 0o700:
                    os.chmod(current, (st.st_mode & 0o777) | 0o700)
            with suppress(OSError):
                for entry in current.iterdir():
                    if not entry.is_symlink() and entry.is_dir():
                        stack.append(entry)

    @staticmethod
    def _terminate(process: subprocess.Popen[bytes]) -> None:
        if process.poll() is not None:
            return
        descendants: list[Any] = []
        with suppress(Exception):
            import psutil

            descendants = psutil.Process(process.pid).children(recursive=True)
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            for child in descendants:
                with suppress(Exception):
                    child.kill()
            process.kill()
            with suppress(subprocess.TimeoutExpired):
                process.wait(timeout=2)
        for child in descendants:
            with suppress(Exception):
                if child.is_running():
                    child.kill()

    def _bounded_stream(self, stream: Any) -> tuple[str, bool]:
        stream.flush()
        stream.seek(0, os.SEEK_END)
        size = stream.tell()
        byte_budget = max(4, self.config.max_tool_output_chars * 4)
        stream.seek(0)
        if size <= byte_budget:
            text = stream.read().decode(errors="replace")
            truncated = len(text) > self.config.max_tool_output_chars
            return self._truncate(text), truncated
        half = max(1, byte_budget // 2)
        head = stream.read(half)
        stream.seek(max(0, size - half))
        tail = stream.read(half)
        text = (
            head.decode(errors="replace")
            + "\n... sandbox output truncated ...\n"
            + tail.decode(errors="replace")
        )
        return self._truncate(text), True

    def _run_command(
        self,
        command: list[str],
        *,
        timeout_seconds: float | None = None,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
        workspace_measure: Callable[[], int] | None = None,
    ) -> SandboxCommandResult:
        timeout = min(
            self.config.max_command_seconds,
            timeout_seconds if timeout_seconds is not None else self.config.max_command_seconds,
        )
        if timeout <= 0:
            raise ValueError("sandbox command has no remaining wall-time budget")
        started = time.monotonic()
        timed_out = False
        cancelled = False
        workspace_exceeded = False
        memory_exceeded = False
        heartbeat_count = 0
        measure_workspace = workspace_measure or self.workspace_bytes
        with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
            process = subprocess.Popen(
                command,
                stdout=stdout,
                stderr=stderr,
                preexec_fn=self._limits,
                env={**os.environ, "SIMJECTURE_PROCESS_MAX_RSS": str(self.config.max_memory_bytes)},
            )
            next_workspace_check = started
            next_heartbeat = started + self.config.command_heartbeat_seconds
            try:
                while process.poll() is None:
                    now = time.monotonic()
                    if (check := getattr(self, "cancel_check", None)) and check():
                        cancelled = True
                        self._terminate(process)
                        break
                    if now - started >= timeout:
                        timed_out = True
                        self._terminate(process)
                        break
                    if now >= next_workspace_check:
                        if getattr(self, "_resident_memory_guard", False):
                            from .resident_memory import process_tree_rss

                            if process_tree_rss(process.pid) > self.config.max_memory_bytes:
                                memory_exceeded = True
                                self._terminate(process)
                                break
                        if measure_workspace() > self.config.max_workspace_bytes:
                            workspace_exceeded = True
                            self._terminate(process)
                            break
                        next_workspace_check = now + 0.25
                    if now >= next_heartbeat:
                        heartbeat_count += 1
                        if progress_callback is not None:
                            progress_callback(
                                {
                                    "elapsed_wall_seconds": now - started,
                                    "stdout_bytes": os.fstat(stdout.fileno()).st_size,
                                    "stderr_bytes": os.fstat(stderr.fileno()).st_size,
                                    "workspace_bytes": measure_workspace(),
                                }
                            )
                        next_heartbeat = now + self.config.command_heartbeat_seconds
                    next_event = min(started + timeout, next_workspace_check, next_heartbeat)
                    max_slice = 0.05 if getattr(self, "cancel_check", None) else 0.25
                    wait_for = max(0.0, min(max_slice, next_event - time.monotonic()))
                    try:
                        process.wait(timeout=wait_for)
                        break
                    except subprocess.TimeoutExpired:
                        pass
            except BaseException:
                self._terminate(process)
                raise
            return self._finalize_command_result(
                process=process,
                stdout=stdout,
                stderr=stderr,
                started=started,
                timed_out=timed_out,
                cancelled=cancelled,
                workspace_exceeded=workspace_exceeded,
                memory_exceeded=memory_exceeded,
                heartbeat_count=heartbeat_count,
                measure_workspace=measure_workspace,
            )

    def _finalize_command_result(
        self,
        *,
        process: subprocess.Popen[bytes],
        stdout: Any,
        stderr: Any,
        started: float,
        timed_out: bool,
        cancelled: bool,
        workspace_exceeded: bool,
        memory_exceeded: bool,
        heartbeat_count: int,
        measure_workspace: Callable[[], int],
    ) -> SandboxCommandResult:
        with suppress(subprocess.TimeoutExpired):
            process.wait(timeout=2)
        if (check := getattr(self, "cancel_check", None)) and check():
            cancelled = True
        workspace_bytes = measure_workspace()
        workspace_exceeded = workspace_exceeded or workspace_bytes > self.config.max_workspace_bytes
        stdout_text, stdout_truncated = self._bounded_stream(stdout)
        stderr_text, stderr_truncated = self._bounded_stream(stderr)
        if memory_exceeded:
            stderr_text += (
                "\nResident memory budget exceeded; "
                "GPU virtual address reservations are not counted as resident memory."
            )
        elapsed = time.monotonic() - started
        return SandboxCommandResult(
            isolation_backend=self.isolation_backend,
            returncode=(
                None
                if timed_out or workspace_exceeded
                else 137
                if memory_exceeded
                else process.returncode
            ),
            stdout=stdout_text,
            stderr=stderr_text,
            timed_out=timed_out,
            cancelled=cancelled,
            workspace_exceeded=workspace_exceeded,
            stdout_truncated=stdout_truncated,
            stderr_truncated=stderr_truncated,
            heartbeat_count=heartbeat_count,
            wall_seconds=elapsed,
            workspace_bytes=workspace_bytes,
        )

    @staticmethod
    def _validate_argv(argv: tuple[str, ...]) -> None:
        if any("\x00" in item for item in argv):
            raise ValueError("command arguments cannot contain NUL bytes")

    def run_python(
        self,
        argv: tuple[str, ...],
        *,
        input_artifacts: tuple[MVPArtifactInput, ...] | None = None,
        program_path: str | None = None,
        program_sha256: str | None = None,
        timeout_seconds: float | None = None,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> SandboxCommandResult:
        self._validate_argv(argv)

        def build_command(workspace_root: Path, workspace_mounts: list[str]) -> list[str]:
            command = self._base_command(workspace_root)
            command.extend(workspace_mounts)
            command.extend(
                [
                    "--ro-bind",
                    str(self.python_runtime_root),
                    "/opt/acs-python-runtime",
                    "--setenv",
                    "PYTHONHOME",
                    "/opt/acs-python-runtime",
                    "--setenv",
                    "PYTHONNOUSERSITE",
                    "1",
                    "--setenv",
                    "VTK_DEFAULT_OPENGL_WINDOW",
                    "vtkEGLRenderWindow",
                    "--setenv",
                    "LP_NUM_THREADS",
                    "1",
                    "--setenv",
                    "PATH",
                    "/opt/acs-python-runtime/bin:/usr/local/bin:/usr/bin",
                    "--setenv",
                    "LD_LIBRARY_PATH",
                    "/opt/acs-python-runtime/lib:/opt/acs-python-runtime/lib64",
                ]
            )
            if self.python_packages:
                command.extend(("--dir", "/opt/acs-python-packages"))
                mounted_packages: list[str] = []
                for index, source in enumerate(self.python_packages):
                    destination = f"/opt/acs-python-packages/{index}"
                    command.extend(("--ro-bind", str(source), destination))
                    mounted_packages.append(destination)
                command.extend(["--setenv", "PYTHONPATH", ":".join(mounted_packages)])
            command.extend((self.python_executable, *argv))
            return command

        if input_artifacts is not None:
            return self._run_with_declared_input_view(
                build_command,
                input_artifacts=input_artifacts,
                program_path=program_path,
                program_sha256=program_sha256,
                timeout_seconds=timeout_seconds,
                progress_callback=progress_callback,
            )
        return self._run_command(
            build_command(self.root, []),
            timeout_seconds=timeout_seconds,
            progress_callback=progress_callback,
        )

    def run_capability(
        self,
        name: str,
        argv: tuple[str, ...],
        *,
        input_artifacts: tuple[MVPArtifactInput, ...] | None = None,
        program_path: str | None = None,
        program_sha256: str | None = None,
        timeout_seconds: float | None = None,
        progress_callback: Callable[[dict[str, Any]], None] | None = None,
    ) -> SandboxCommandResult:
        self._validate_argv(argv)
        installed = self.capabilities.get(name)
        installed.assert_runtime_identity()

        def build_command(workspace_root: Path, workspace_mounts: list[str]) -> list[str]:
            command = self._base_command(workspace_root)
            command.extend(workspace_mounts)
            command.extend(
                [
                    "--dir",
                    "/opt/acs-capabilities",
                    "--ro-bind",
                    str(installed.runtime_root),
                    installed.container_root,
                ]
            )
            for source, destination in installed.read_only_mounts:
                command.extend(("--ro-bind", str(source), destination))
            for device in installed.device_paths:
                command.extend(("--dev-bind", device, device))
            for key, value in sorted(installed.environment.items()):
                command.extend(("--setenv", key, value))
            assigned_gpu_ids = getattr(self, "assigned_gpu_ids", None)
            if assigned_gpu_ids is not None:
                command.extend(("--setenv", "CUDA_VISIBLE_DEVICES", ",".join(assigned_gpu_ids)))
            command.extend(
                (
                    "--setenv",
                    "PATH",
                    f"{installed.container_root}/bin:/usr/bin",
                    installed.container_executable,
                    *argv,
                )
            )
            return command

        previous_guard = getattr(self, "_resident_memory_guard", False)
        uses_gpu_devices = any(
            path == "/dev/dxg" or path.startswith("/dev/nvidia") for path in installed.device_paths
        )
        uses_mpi_runtime = any(
            key == "OPAL_PREFIX" or key.startswith("OMPI_")
            for key in installed.environment
        )
        self._resident_memory_guard = self.isolation_backend == "bubblewrap" and (
            uses_gpu_devices or uses_mpi_runtime
        )
        try:
            if input_artifacts is not None:
                return self._run_with_declared_input_view(
                    build_command,
                    input_artifacts=input_artifacts,
                    program_path=program_path,
                    program_sha256=program_sha256,
                    timeout_seconds=timeout_seconds,
                    progress_callback=progress_callback,
                )
            return self._run_command(
                build_command(self.root, []),
                timeout_seconds=timeout_seconds,
                progress_callback=progress_callback,
            )
        finally:
            self._resident_memory_guard = previous_guard

    def artifact_hashes(self) -> dict[str, str]:
        artifacts: dict[str, str] = {}
        for path in sorted(self.root.rglob("*")):
            if path.is_file() and not path.is_symlink():
                relative = path.relative_to(self.root).as_posix()
                digest = hashlib.sha256()
                with path.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(chunk)
                artifacts[relative] = digest.hexdigest()
        return artifacts
