"""Host checks for explicit experiment execution backends."""

from __future__ import annotations

import contextlib
import fcntl
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

BACKENDS = ("bubblewrap", "proot-cooperative", "process-cooperative")
COOPERATIVE_WARNING = (
    "PRoot container mode is not a security sandbox: it does not isolate "
    "host files or networking. Use only trusted code under a dedicated non-root account."
)


def select_execution_backend(preference="auto") -> dict:
    """Choose a workspace default; explicit study backends never silently change."""
    if preference != "auto":
        report = probe_execution_backend(preference)
    else:
        report = probe_execution_backend("bubblewrap")
        if not report["available"]:
            fallback = probe_execution_backend("proot-cooperative")
            if fallback["available"]:
                report = fallback | {"fallback_reason": report["reason"]}
            else:
                report["fallback_unavailable"] = fallback["reason"]
    if report["backend"] in {"proot-cooperative", "process-cooperative"}:
        report["warning"] = COOPERATIVE_WARNING
        if report["backend"] == "process-cooperative":
            report["warning"] = (
                "Native process execution is not a security sandbox: code runs "
                "with host filesystem and network access under an unprivileged account."
            )
    return report


def probe_execution_backend(backend: str) -> dict:
    if backend not in BACKENDS:
        raise ValueError("Unknown execution backend")
    report = {
        "backend": backend,
        "available": False,
        "kernel_isolation": backend == "bubblewrap",
        "network_isolation": backend == "bubblewrap",
    }
    binary = (
        sys.executable
        if backend == "process-cooperative"
        else shutil.which("bwrap" if backend == "bubblewrap" else "proot")
    )
    if not binary:
        report["reason"] = (
            f"Missing {'bubblewrap' if backend == 'bubblewrap' else 'proot'} executable"
        )
        return report
    if backend in {"proot-cooperative", "process-cooperative"}:
        if os.geteuid() == 0:
            report["reason"] = "Cooperative execution requires an unprivileged account"
            return report
        if importlib.util.find_spec("psutil") is None:
            report["reason"] = "Install simjecture[process] for resident-memory monitoring"
            return report
        command = (
            [binary, "-c", "pass"]
            if backend == "process-cooperative"
            else [binary, "-r", "/", "/usr/bin/true"]
        )
    else:
        command = [
            binary,
            "--unshare-all",
            "--die-with-parent",
            "--ro-bind",
            "/",
            "/",
            "/usr/bin/true",
        ]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=10)
        report["available"] = result.returncode == 0
        report["reason"] = (
            result.stderr.strip()[-2000:] if result.returncode else "Execution probe passed"
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        report["reason"] = str(error)
    if not report["available"] and backend == "bubblewrap":
        report["remedy"] = (
            "Enable Linux namespaces or explicitly select --execution-backend "
            "proot-cooperative on a dedicated unprivileged account; "
            "the fallback is not a security sandbox and shares host networking."
        )
    return report


def require_execution_backend(backend: str) -> dict:
    report = probe_execution_backend(backend)
    if not report["available"]:
        raise ValueError(
            f"{backend} preflight failed: {report['reason']}. {report.get('remedy', '')}"
        )
    return report


def _positive_env_int(name: str) -> int | None:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return None
    try:
        value = int(raw.strip())
    except ValueError:
        return None
    return value if value >= 1 else None


def _detect_gpu_ids() -> list[str]:
    cuda_env = os.environ.get("CUDA_VISIBLE_DEVICES")
    if cuda_env is not None:
        cleaned = cuda_env.strip()
        if not cleaned or cleaned.lower() in {"none", "void", "-1", "nodevfiles"}:
            return []
        return [
            part.strip()
            for part in cleaned.split(",")
            if part.strip() and part.strip().lower() not in {"none", "void", "-1", "nodevfiles"}
        ]
    dev = Path("/dev")
    if dev.is_dir():
        try:
            indices = sorted(
                int(match.group(1))
                for entry in dev.iterdir()
                if (match := re.fullmatch(r"nvidia(\d+)", entry.name))
            )
            if indices:
                return [str(idx) for idx in indices]
        except OSError:
            pass
    nvidia_smi = shutil.which("nvidia-smi")
    if nvidia_smi:
        try:
            result = subprocess.run([nvidia_smi, "-L"], capture_output=True, text=True, timeout=2)
            if result.returncode == 0:
                matches = re.findall(r"^GPU\s+(\d+):", result.stdout, flags=re.MULTILINE)
                if matches:
                    return matches
        except (OSError, subprocess.TimeoutExpired):
            pass
    return []


def detect_local_compute_slots() -> dict[str, Any]:
    """Return local GPU IDs and CPU compute slot capacity for kernel-backed serialization."""
    gpu_ids = _detect_gpu_ids()
    total_cpus = max(1, os.cpu_count() or 1)
    cpu_slots = max(1, min(total_cpus, max(2, total_cpus // 2))) if total_cpus > 1 else 1
    cpu_override = _positive_env_int("SIMJECTURE_CPU_SLOTS")
    if cpu_override is not None:
        cpu_slots = cpu_override
    max_override = _positive_env_int("SIMJECTURE_LOCAL_MAX_COMPUTE_SLOTS")
    if max_override is not None:
        cpu_slots = max_override
        if gpu_ids:
            gpu_ids = gpu_ids[:max_override]
    cpus_per_slot = max(1, total_cpus // max(1, cpu_slots))
    return {
        "gpu_ids": gpu_ids,
        "gpu_count": len(gpu_ids),
        "cpu_slots": cpu_slots,
        "cpus_per_slot": cpus_per_slot,
    }


@contextlib.contextmanager
def local_compute_slot(
    lock_dir: Path,
    *,
    job_id: str,
    needs_gpu: bool = False,
    max_cpu_slots: int | None = None,
    deadline: float | None = None,
    cancel_check: Callable[[], bool] | None = None,
    poll_seconds: float = 0.2,
) -> Iterator[dict[str, Any]]:
    """Acquire a kernel-reaped advisory flock slot for local GPU/CPU execution."""
    slots = detect_local_compute_slots()
    use_gpu = bool(needs_gpu and slots["gpu_count"] > 0)
    kind = "gpu" if use_gpu else "cpu"
    cpu_slot_count = max(1, slots["cpu_slots"])
    if (
        not use_gpu
        and max_cpu_slots is not None
        and max_cpu_slots > 0
        and _positive_env_int("SIMJECTURE_CPU_SLOTS") is None
        and _positive_env_int("SIMJECTURE_LOCAL_MAX_COMPUTE_SLOTS") is None
    ):
        cpu_slot_count = min(cpu_slot_count, int(max_cpu_slots))
    count = slots["gpu_count"] if use_gpu else cpu_slot_count
    cpus_per_slot = (
        slots["cpus_per_slot"]
        if use_gpu
        else max(1, max(1, os.cpu_count() or 1) // max(1, cpu_slot_count))
    )
    slot_dir = Path(lock_dir) / "compute_slots"
    slot_dir.mkdir(parents=True, exist_ok=True)
    sleep_step = max(0.01, float(poll_seconds))
    acquired_fd: int | None = None
    acquired_idx: int | None = None
    while acquired_fd is None:
        if cancel_check and cancel_check():
            raise InterruptedError(f"Cancelled while waiting for local {kind} compute slot")
        if deadline is not None and time.time() >= deadline:
            raise TimeoutError(f"Timed out waiting for local {kind} compute slot")
        for idx in range(count):
            lock_path = slot_dir / f"{kind}-{idx}.lock"
            flags = os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(lock_path, flags, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                continue
            except BaseException:
                os.close(fd)
                raise
            acquired_fd = fd
            acquired_idx = idx
            with contextlib.suppress(OSError):
                os.ftruncate(fd, 0)
                os.lseek(fd, 0, os.SEEK_SET)
                payload = (
                    f"job_id={job_id}\npid={os.getpid()}\nkind={kind}\n"
                    f"slot={idx}\nat={time.time():.3f}\n"
                )
                os.write(fd, payload.encode())
            break
        if acquired_fd is not None:
            break
        if cancel_check and cancel_check():
            raise InterruptedError(f"Cancelled while waiting for local {kind} compute slot")
        if deadline is not None:
            remaining = deadline - time.time()
            if remaining <= 0:
                raise TimeoutError(f"Timed out waiting for local {kind} compute slot")
            time.sleep(min(sleep_step, remaining))
        else:
            time.sleep(sleep_step)
    assert acquired_idx is not None
    gpu_id = slots["gpu_ids"][acquired_idx] if use_gpu else None
    try:
        yield {
            "slot_id": acquired_idx,
            "kind": kind,
            "gpu_id": gpu_id,
            "cpus_per_slot": cpus_per_slot,
        }
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(acquired_fd, fcntl.LOCK_UN)
        with contextlib.suppress(OSError):
            os.close(acquired_fd)
