"""Operator-owned executor service for hosted scientific code.

Only the gateway UID can submit requests. Commands execute as separate reserved
UIDs with Landlock, seccomp and resource limits; the daemon never executes model
code as root. The gateway should use a private Unix HTTP socket on this profile.
"""

import argparse
import base64
import fnmatch
import functools
import hashlib
import io
import json
import math
import os
import pwd
import select
import shutil
import signal
import socket
import socketserver
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from contextlib import suppress
from pathlib import Path

from .confinement import landlock_abi
from .lab_archive import (
    MAX_BYTES,
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_FRAME,
    UNPACK_CHUNK_BYTES,
    collect_outputs,
    console_text,
    safe_name,
    unpack_archive,
)

__all__ = [
    "MAX_BYTES",
    "MAX_FILES",
    "MAX_FILE_BYTES",
    "MAX_FRAME",
    "UNPACK_CHUNK_BYTES",
    "Broker",
    "Handler",
    "collect",
    "console_text",
    "execute",
    "executor_revision",
    "main",
    "processes",
    "safe_name",
    "stop_uid",
    "unpack",
]

_LANDLOCK_ABI_CACHE: tuple[object, int] | None = None


@functools.lru_cache(maxsize=1)
def executor_revision() -> str:
    return hashlib.sha256(
        b"".join(
            Path(__file__).with_name(name).read_bytes()
            for name in (
                "lab_broker.py",
                "lab_archive.py",
                "lab_child.py",
                "confinement.py",
            )
        )
    ).hexdigest()


def _cached_landlock_abi() -> int:
    global _LANDLOCK_ABI_CACHE
    fn = landlock_abi
    if _LANDLOCK_ABI_CACHE is not None and _LANDLOCK_ABI_CACHE[0] is fn:
        return _LANDLOCK_ABI_CACHE[1]
    value = fn()
    _LANDLOCK_ABI_CACHE = (fn, value)
    return value


def _ensure_uid_cache(cache_root: Path, uid: int) -> tuple[Path, Path]:
    cache_root.mkdir(parents=True, exist_ok=True)
    cache_root.chmod(0o711)
    uid_cache = cache_root / f"cache-uid-{uid}"
    if uid_cache.is_symlink():
        raise RuntimeError("Refusing symlinked UID cache root")
    uid_cache.mkdir(exist_ok=True)
    uid_cache.chmod(0o711)
    mpl_cache = uid_cache / "matplotlib"
    warp_cache = uid_cache / "warp"
    for sub in (mpl_cache, warp_cache):
        if sub.is_symlink():
            raise RuntimeError("Refusing symlinked UID cache directory")
        sub.mkdir(exist_ok=True)
        os.chown(sub, uid, uid, follow_symlinks=False)
        sub.chmod(0o700)
    return mpl_cache, warp_cache


def unpack(data, directory, uid):
    return unpack_archive(
        data,
        directory,
        uid,
        max_file_bytes=MAX_FILE_BYTES,
        max_bytes=MAX_BYTES,
        max_files=MAX_FILES,
        chown=os.chown,
    )


def processes(uid):
    import psutil

    rows = []
    for p in psutil.process_iter(("pid", "uids", "memory_info", "create_time")):
        try:
            uids = p.info.get("uids")
            if uids is not None and uids.real == uid:
                rows.append(p)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return rows


def stop_uid(uid):
    # Dedicated, configured UIDs only. psutil identity checks guard PID reuse.
    import psutil

    rows = processes(uid)
    for p in rows:
        with suppress(psutil.NoSuchProcess, psutil.AccessDenied):
            p.kill()
    _, alive = psutil.wait_procs(rows, timeout=5)
    still_running = False
    for p in alive:
        try:
            if p.status() != psutil.STATUS_ZOMBIE:
                still_running = True
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    if still_running:
        raise RuntimeError("Unable to stop all executor processes")


def _is_unlinked_regular(info):
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def collect(directory, outputs):
    return collect_outputs(
        directory,
        outputs,
        max_bytes=MAX_BYTES,
        max_files=MAX_FILES,
        validate_stat=_is_unlinked_regular,
    )


def execute(
    request,
    config,
    uid,
    connection=None,
    *,
    slot_index=None,
    skip_pre_stop=False,
    cached_landlock_abi=None,
    cached_executor_revision=None,
    slot_state=None,
    defer_cleanup=None,
):
    if not isinstance(request, dict) or set(request) != {"command", "inputs", "outputs", "timeout"}:
        raise ValueError("Invalid executor request")
    command, timeout, outputs = request["command"], request["timeout"], request["outputs"]
    if not isinstance(command, str) or not 1 <= len(command) <= 12000:
        raise ValueError("Command must be 1–12,000 characters")
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or not 0 < timeout <= 86400
    ):
        raise ValueError("Invalid execution time")
    if (
        not isinstance(outputs, list)
        or len(outputs) > 64
        or not all(isinstance(p, str) for p in outputs)
    ):
        raise ValueError("Declare at most 64 output paths")
    for p in outputs:
        safe_name(p)
    encoded = request["inputs"]
    if not isinstance(encoded, str) or len(encoded) > MAX_FRAME:
        raise ValueError("Input frame is too large")
    if not skip_pre_stop:
        stop_uid(uid)
    parent = Path(config["work_root"])
    parent.mkdir(parents=True, exist_ok=True)
    parent.chmod(0o711)
    cache_root = Path(config.get("cache_root") or parent)
    mpl_cache, warp_cache = _ensure_uid_cache(cache_root, uid)
    directory = Path(tempfile.mkdtemp(prefix="lab-", dir=parent))
    trace_dir = None
    trace_path = None
    started = time.time()
    process = None
    uid_stopped = True
    try:
        unpack(base64.b64decode(encoded, validate=True), directory, uid)
        for name in ("tmp", ".home", ".cache"):
            path = directory / name
            path.mkdir(exist_ok=True)
            os.chown(path, uid, uid)
            path.chmod(0o700)
        resolved_slot = slot_index
        if resolved_slot is None:
            uids = config.get("uids")
            if isinstance(uids, list) and uid in uids:
                resolved_slot = uids.index(uid)
        effective_slot_index = 0 if resolved_slot is None else max(0, int(resolved_slot))
        gpu_ids = config.get("gpu_ids") or [""]
        gpu_selector = effective_slot_index if resolved_slot is not None else uid
        gpu = gpu_ids[gpu_selector % len(gpu_ids)]
        cpus = max(1, int(config.get("cpus", 4)))
        environment = {
            "PATH": config["path"],
            "HOME": str(directory / ".home"),
            "TMPDIR": str(directory / "tmp"),
            "XDG_CACHE_HOME": str(directory / ".cache"),
            "MPLCONFIGDIR": str(mpl_cache),
            "WARP_CACHE_PATH": str(warp_cache),
            "MPLBACKEND": "Agg",
            "OMP_NUM_THREADS": str(cpus),
            "OPENBLAS_NUM_THREADS": "1",
            "PYTHONUNBUFFERED": "1",
            "LANG": "C.UTF-8",
            "CUDA_VISIBLE_DEVICES": str(gpu),
            "OMPI_MCA_orte_tmpdir_base": str(directory / "tmp"),
            "LD_LIBRARY_PATH": config.get("library_path", ""),
        }
        devices = [
            "/dev/null",
            "/dev/zero",
            "/dev/random",
            "/dev/urandom",
            "/dev/nvidiactl",
            "/dev/nvidia-uvm",
            "/dev/nvidia-uvm-tools",
        ]
        if str(gpu) != "":
            devices.append(f"/dev/nvidia{gpu}")
        # CUDA enumerates visible devices before applying CUDA_VISIBLE_DEVICES;
        # ordinal IDs need not equal the host's device minor numbers.
        devices.extend(sorted(str(path) for path in Path("/dev").glob("nvidia[0-9]*")))
        devices += ["/dev/nvidia-modeset", "/dev/nvidia-caps"]
        devices = list(dict.fromkeys(devices))

        policy = directory / ".executor-policy.json"
        policy.write_text(
            json.dumps(
                {
                    "uid": uid,
                    "slot_index": effective_slot_index,
                    "work": str(directory),
                    "read_write": [str(mpl_cache), str(warp_cache)],
                    "cpus": cpus,
                    "timeout": timeout,
                    "read_only": config["read_only"],
                    "devices": devices,
                    "environment": environment,
                }
            )
        )
        policy.chmod(0o600)
        argv = [sys.executable, "-I", "-m", "conjecture_solver.public.lab_child", str(policy)]
        trace_this = bool(config.get("operator_trace") and "warpx" in command)
        if trace_this:
            # Keep strace output in a root-owned 0o700 directory outside the
            # job-owned workdir so the job cannot symlink-swap the trace file.
            trace_dir = Path(tempfile.mkdtemp(prefix="lab-trace-", dir=parent))
            trace_dir.chmod(0o700)
            trace_path = trace_dir / ".executor-trace"
            argv = [
                "/usr/bin/strace",
                "-f",
                "-o",
                str(trace_path),
                "-e",
                "trace=all",
                *argv,
            ]

        # Do not put the user's command/source in the globally visible argv.
        with (
            (directory / ".executor-stdout").open("w+b") as out,
            (directory / ".executor-stderr").open("w+b") as err,
        ):
            uid_stopped = False
            if slot_state is not None:
                slot_state["clean"] = False
            process = subprocess.Popen(
                argv,
                cwd=directory,
                env=environment,
                stdin=subprocess.PIPE,
                stdout=out,
                stderr=err,
                start_new_session=True,
                close_fds=True,
            )
            if process.stdin is not None:
                with suppress(BrokenPipeError, OSError):
                    process.stdin.write(command.encode() + b"\n")
                with suppress(BrokenPipeError, OSError):
                    process.stdin.close()
            reason = None
            last_storage_check = 0
            while process.poll() is None:
                rows = processes(uid)
                rss = sum(
                    mem.rss
                    for p in rows
                    if (mem := p.info.get("memory_info")) is not None
                )
                if time.time() - started > timeout:
                    reason = "time_limit"
                elif rss > config.get("memory_bytes", 4 * 1024**3):
                    reason = "memory_limit"
                elif connection is not None:
                    try:
                        if select.select([connection], [], [], 0)[0] and not connection.recv(
                            1, socket.MSG_PEEK
                        ):
                            reason = "caller_disconnected"
                    except (OSError, ValueError):
                        reason = "caller_disconnected"
                if time.time() - last_storage_check > 1:
                    last_storage_check = time.time()
                    count, size = 0, 0
                    for path in directory.rglob("*"):
                        with suppress(OSError):
                            info = path.lstat()
                            if stat.S_ISREG(info.st_mode):
                                count += 1
                                size += info.st_size
                    for path in Path("/dev/shm").rglob("*"):
                        with suppress(OSError):
                            info = path.lstat()
                            if info.st_uid == uid:
                                count += 1
                                size += info.st_size
                    if size > MAX_BYTES or count > MAX_FILES:
                        reason = "storage_limit"
                if reason:
                    stop_uid(uid)
                    if process.poll() is None:
                        with suppress(ProcessLookupError, OSError):
                            os.killpg(process.pid, signal.SIGKILL)
                        with suppress(ProcessLookupError, OSError):
                            process.kill()
                    break
                wait_slice = min(0.15, max(0.0, timeout - (time.time() - started)))
                if wait_slice > 0:
                    try:
                        if process.wait(timeout=wait_slice) is not None:
                            break
                    except subprocess.TimeoutExpired:
                        pass
                    else:
                        time.sleep(min(0.01, wait_slice))
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                with suppress(ProcessLookupError, OSError):
                    os.killpg(process.pid, signal.SIGKILL)
                with suppress(ProcessLookupError, OSError):
                    process.kill()
                process.wait(timeout=5)
            stop_uid(uid)
            uid_stopped = True
            stdout, stderr = console_text(out), console_text(err)
        with suppress(OSError):
            policy.unlink(missing_ok=True)
        payload = collect(directory, outputs)
        if outputs:
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                names = archive.namelist()
        else:
            names = []
        missing = [
            pattern
            for pattern in outputs
            if not any(
                fnmatch.fnmatchcase(name, pattern) or name.startswith(pattern.rstrip("/") + "/")
                for name in names
            )
        ]
        trace_payload = {}
        if trace_this:
            trace_text = ""
            if trace_path is not None and trace_path.is_file() and not trace_path.is_symlink():
                with trace_path.open("r", encoding="utf-8", errors="replace") as trace_stream:
                    trace_text = trace_stream.read(2000000)
            trace_payload = {"operator_trace": trace_text}
        return {
            "returncode": process.returncode,
            "stop_reason": reason,
            "seconds": time.time() - started,
            "uid": uid,
            "landlock_abi": (
                cached_landlock_abi
                if cached_landlock_abi is not None
                else _cached_landlock_abi()
            ),
            "executor_revision": (
                cached_executor_revision
                if cached_executor_revision is not None
                else executor_revision()
            ),
            "stdout": stdout,
            "stderr": stderr,
            "outputs": base64.b64encode(payload).decode(),
            "missing": missing,
            **trace_payload,
        }
    finally:
        cleanup_error = None
        if process is not None:
            if process.poll() is None:
                with suppress(ProcessLookupError, OSError):
                    os.killpg(process.pid, signal.SIGKILL)
                with suppress(ProcessLookupError, OSError):
                    process.kill()
            with suppress(Exception):
                process.wait(timeout=5)
        if not uid_stopped:
            try:
                stop_uid(uid)
                uid_stopped = True
            except Exception as error:
                cleanup_error = error
        with suppress(OSError):
            for path in sorted(
                Path("/dev/shm").rglob("*"), key=lambda p: len(p.parts), reverse=True
            ):
                with suppress(OSError):
                    if path.lstat().st_uid == uid:
                        if path.is_dir() and not path.is_symlink():
                            path.rmdir()
                        else:
                            path.unlink()
        if slot_state is not None:
            slot_state["clean"] = bool(uid_stopped and cleanup_error is None)
        if defer_cleanup is not None:
            if trace_dir is not None:
                defer_cleanup.append(trace_dir)
            defer_cleanup.append(directory)
        else:
            if trace_dir is not None:
                with suppress(OSError):
                    shutil.rmtree(trace_dir)
            with suppress(OSError):
                shutil.rmtree(directory)
        if cleanup_error is not None:
            raise cleanup_error


class Broker(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, config, *, clean_uids=()):
        self.config = config
        self.slots = list(config["uids"])
        self.uid_slots = {uid: index for index, uid in enumerate(config["uids"])}
        self.clean_slots = set(clean_uids) & set(self.slots)
        self.landlock_abi = _cached_landlock_abi()
        self.executor_revision = executor_revision()
        self.lock = threading.Condition()
        path = Path(config["socket"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.parent.chmod(0o710)
        os.chown(path.parent, 0, config.get("gateway_gid", config["gateway_uid"]))
        path.unlink(missing_ok=True)
        super().__init__(str(path), Handler)
        os.chown(path, 0, config.get("gateway_gid", config["gateway_uid"]))
        path.chmod(0o660)


class Handler(socketserver.BaseRequestHandler):
    server: Broker  # pyright: ignore[reportIncompatibleVariableOverride]

    def handle(self):
        try:
            _, peer, _ = struct.unpack(
                "iII", self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            )
        except (OSError, struct.error):
            return
        if peer not in {0, self.server.config["gateway_uid"]}:
            return
        self.request.settimeout(30)
        with self.request.makefile("rb") as stream:
            body = stream.readline(MAX_FRAME + 1)
        if not body.endswith(b"\n") or len(body) > MAX_FRAME:
            return
        try:
            request = json.loads(body)
        except Exception as error:
            with suppress(OSError):
                payload = {"error": str(error), "error_type": type(error).__name__}
                self.request.sendall(json.dumps(payload).encode() + b"\n")
            return
        with self.server.lock:
            while not self.server.slots:
                self.server.lock.wait(timeout=1)
            uid = self.server.slots.pop()
            slot_clean = uid in self.server.clean_slots
            self.server.clean_slots.discard(uid)
        slot_index = self.server.uid_slots.get(uid, 0)
        slot_state = {"clean": slot_clean}
        defer_cleanup: list[Path] = []
        try:
            self.request.settimeout(None)
            result = execute(
                request,
                self.server.config,
                uid,
                self.request,
                slot_index=slot_index,
                skip_pre_stop=slot_clean,
                cached_landlock_abi=self.server.landlock_abi,
                cached_executor_revision=self.server.executor_revision,
                slot_state=slot_state,
                defer_cleanup=defer_cleanup,
            )
        except Exception as error:
            result = {"error": str(error), "error_type": type(error).__name__}
        finally:
            with self.server.lock:
                if slot_state["clean"]:
                    self.server.clean_slots.add(uid)
                else:
                    self.server.clean_slots.discard(uid)
                self.server.slots.append(uid)
                self.server.lock.notify()
        for path in defer_cleanup:
            with suppress(OSError):
                shutil.rmtree(path)
        with suppress(OSError):
            self.request.sendall(json.dumps(result).encode() + b"\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    if os.getuid() != 0:
        parser.error("The executor daemon requires operator/root startup")
    config = json.loads(args.config.read_text())
    if len(set(config["uids"])) != len(config["uids"]) or not all(
        isinstance(uid, int)
        and uid >= 60000
        and pwd.getpwuid(uid).pw_name.startswith("simjecture-lab-")
        for uid in config["uids"]
    ):
        parser.error("Configure dedicated simjecture-lab-* UIDs only")
    _cached_landlock_abi()
    executor_revision()
    for uid in config["uids"]:
        stop_uid(uid)
    with Broker(config, clean_uids=config["uids"]) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
