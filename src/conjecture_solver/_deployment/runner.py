"""Subprocess plumbing, progress reporting, path resolution, and atomic report I/O."""

from __future__ import annotations

import contextlib
import importlib.metadata as metadata
import json
import os
import shutil
import subprocess
import sys
import time
from collections import deque
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import conjecture_solver

from ..fs_atomic import atomic_write_text
from .models import DeploymentReport
from .specs import PROGRESS_FILE_ENV


def _facade() -> ModuleType | None:
    return sys.modules.get("conjecture_solver.deployment")


def facade_which(name: str) -> str | None:
    facade = _facade()
    shutil_mod = getattr(facade, "shutil", shutil) if facade is not None else shutil
    result = shutil_mod.which(name)
    return str(result) if result is not None else None


def facade_metadata_version(distribution: str) -> str:
    facade = _facade()
    metadata_mod = getattr(facade, "metadata", metadata) if facade is not None else metadata
    return str(metadata_mod.version(distribution))


def facade_metadata_package_not_found() -> type[BaseException]:
    facade = _facade()
    metadata_mod = getattr(facade, "metadata", metadata) if facade is not None else metadata
    exc_type = getattr(metadata_mod, "PackageNotFoundError", metadata.PackageNotFoundError)
    if isinstance(exc_type, type) and issubclass(exc_type, BaseException):
        return exc_type
    return metadata.PackageNotFoundError


def facade_subprocess_run(
    command: Sequence[str],
    *,
    check: bool = False,
    capture_output: bool = False,
    text: bool = True,
    errors: str | None = None,
    timeout: float | None = None,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    facade = _facade()
    subproc = getattr(facade, "subprocess", subprocess) if facade is not None else subprocess
    kwargs: dict[str, Any] = {
        "check": check,
        "capture_output": capture_output,
        "text": text,
    }
    if errors is not None:
        kwargs["errors"] = errors
    if timeout is not None:
        kwargs["timeout"] = timeout
    if env is not None:
        kwargs["env"] = dict(env)
    return cast(subprocess.CompletedProcess[str], subproc.run(command, **kwargs))


def facade_report_install_stage(stage: str, detail: str = "") -> None:
    facade = _facade()
    reporter = (
        getattr(facade, "report_install_stage", report_install_stage)
        if facade is not None
        else report_install_stage
    )
    reporter(stage, detail)


def facade_run_install_command(
    command: Sequence[str],
    *,
    capture_output: bool = False,
    environment: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    facade = _facade()
    runner = (
        getattr(facade, "_run_install_command", _run_install_command)
        if facade is not None
        else _run_install_command
    )
    if environment is not None:
        return cast(
            subprocess.CompletedProcess[str],
            runner(command, capture_output=capture_output, environment=environment),
        )
    return cast(
        subprocess.CompletedProcess[str],
        runner(command, capture_output=capture_output),
    )


def report_install_stage(stage: str, detail: str = "") -> None:
    """Record the current setup stage for a supervising interface, if one asked.

    The workspace sets ``SIMJECTURE_PROGRESS_FILE`` for browser-started setup. The
    CLI leaves it unset, so terminal output is unchanged. Stages describe what is
    running; they are not completion percentages.
    """
    target = os.environ.get(PROGRESS_FILE_ENV, "").strip()
    if not target:
        return
    path = Path(target)
    try:
        temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    except ValueError:
        return
    try:
        temporary.write_text(
            json.dumps({"stage": stage, "detail": detail[:240], "updated_at": time.time()})
        )
        temporary.replace(path)
    except OSError:
        # Progress is advisory; never fail an installation because it is unavailable.
        with contextlib.suppress(OSError):
            temporary.unlink(missing_ok=True)


def _run_install_command(
    command: Sequence[str],
    *,
    capture_output: bool = False,
    environment: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Keep live build output while retaining a bounded failure diagnostic."""
    facade = _facade()
    subproc = getattr(facade, "subprocess", subprocess) if facade is not None else subprocess
    env_map = dict(environment) if environment is not None else None
    command_name = Path(str(command[0])).name if command else "command"
    facade_report_install_stage("install", f"Running {command_name}")
    if capture_output:
        try:
            result = cast(
                subprocess.CompletedProcess[str],
                subproc.run(
                    command,
                    check=False,
                    text=True,
                    errors="replace",
                    capture_output=True,
                    env=env_map,
                ),
            )
        except OSError as error:
            return subprocess.CompletedProcess(list(command), 1, "", str(error))
        if result.returncode == 0:
            facade_report_install_stage("verify", "Checking the installed runtime")
        return result
    tail: deque[str] = deque(maxlen=40)
    try:
        with subproc.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            bufsize=1,
            env=env_map,
        ) as process:
            if process.stdout is not None:
                for line in process.stdout:
                    print(line, end="", flush=True)
                    tail.append(line[-2000:])
            code = int(process.wait())
    except OSError as error:
        return subprocess.CompletedProcess(list(command), 1, "", str(error))
    if code == 0:
        facade_report_install_stage("verify", "Checking the installed runtime")
    return subprocess.CompletedProcess(list(command), code, "", "".join(tail))


def _git_remote(value: str | Path | None) -> str | None:
    """Return a Git remote if *value* is a URL rather than a local directory."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    expanded = Path(text).expanduser()
    if expanded.is_dir():
        return None
    if text.startswith(("git@", "ssh://", "https://", "http://", "git://")):
        return text
    if text.endswith(".git"):
        return text
    return None


def normalize_source_path(source: str | Path) -> Path:
    """Expand ``~`` and resolve a local source path, rejecting empty/whitespace strings."""
    if isinstance(source, str) and not source.strip():
        raise ValueError("source path must not be empty")
    return Path(source).expanduser().resolve()


def resolve_project_root(explicit: str | Path | None = None) -> Path:
    """Find the source checkout that owns deployment assets."""
    if explicit is not None:
        if isinstance(explicit, str) and not explicit.strip():
            raise FileNotFoundError(
                "deployment requires a source checkout containing pyproject.toml, skills/, "
                "capabilities/, and environments/; none was found from ''"
            )
        candidates: tuple[Path, ...] = (Path(explicit).expanduser().resolve(),)
    else:
        current = Path.cwd().resolve()
        pkg_file = conjecture_solver.__file__
        source_fallback = (
            Path(pkg_file).resolve().parents[2]
            if pkg_file is not None
            else Path(__file__).resolve().parents[3]
        )
        candidates = (current, *current.parents, source_fallback)

    seen: set[Path] = set()
    for candidate in candidates:
        if candidate in seen:
            continue
        seen.add(candidate)
        if all(
            (candidate / marker).exists()
            for marker in ("pyproject.toml", "skills", "capabilities", "environments")
        ):
            return candidate
    requested = str(explicit) if explicit is not None else str(Path.cwd())
    raise FileNotFoundError(
        "deployment requires a source checkout containing pyproject.toml, skills/, "
        f"capabilities/, and environments/; none was found from {requested}"
    )


def write_report(runtime_root: Path, report: DeploymentReport) -> None:
    """Atomically write a deployment report under ``<runtime_root>/deployment/``."""
    destination = runtime_root / "deployment" / f"{report.profile}.json"
    atomic_write_text(destination, report.model_dump_json(indent=2) + "\n")
