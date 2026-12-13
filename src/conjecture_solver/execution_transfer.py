"""Streaming artifact retrieval, partial resumption, and frozen input staging."""

from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import json
import os
import re
import selectors
import signal
import stat
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

from .execution_transport import (
    CollectionCancelled,
    Transport,
    WorkerTimeout,
    WorkerUnavailable,
    _askpass_env,
    _pool_attr,
    _redact,
)
from .process_identity import is_self_or_own_session
from .worker_protocol import CHUNK_BYTES, checksum, fingerprint

# Runs against the installed worker's existing fetch method, including old workers.
# Requests still pass through its terminal-receipt, contained-path and size checks.
_FETCH_STREAM = r"""
import base64, json, sys
from conjecture_solver.execution_worker import Worker
request = json.load(sys.stdin)
worker = Worker(request["root"])
offset = request["offset"]
while offset < request["bytes"]:
    try:
        result = worker.fetch(request["job"], request["name"], offset, request["length"])
        data = base64.b64decode(result["data"], validate=True)
        if not data:
            raise ValueError("Empty artifact chunk")
        print(json.dumps({"ok": True, "result": result}), flush=True)
        offset += len(data)
    except Exception as error:
        print(json.dumps({"ok": False, "error": str(error)}), flush=True)
        sys.exit(1)
"""


def _decoded_chunk_bytes(chunk: Mapping[str, Any]) -> int:
    encoded = chunk.get("data")
    if not isinstance(encoded, str):
        raise ValueError("Invalid artifact chunk")
    return len(base64.b64decode(encoded, validate=True))


def _stream_fetch(
    transport: Transport,
    job: str,
    name: str,
    metadata: Mapping[str, Any],
    offset: int,
    *,
    timeout: float = 60,
    deadline: float | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> Iterator[dict[str, Any]]:
    """Read bounded JSON frames from one SSH process; stop after stalled frames."""
    sp = _pool_attr("subprocess", subprocess)
    clock = _pool_attr("time", time)
    fetch_script = _pool_attr("_FETCH_STREAM", _FETCH_STREAM)
    process: subprocess.Popen[bytes] | None = None
    with _askpass_env(transport.password) as env:
        try:
            with tempfile.TemporaryFile() as errors:
                try:
                    process = sp.Popen(
                        transport.command([transport.machine.python, "-u", "-c", fetch_script]),
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=errors,
                        env=env,
                        start_new_session=True,
                    )
                    assert process is not None
                    if process.stdin is None or process.stdout is None:
                        raise WorkerUnavailable("Could not open artifact stream pipes")
                    request = {
                        "root": transport.machine.root,
                        "job": job,
                        "name": name,
                        "offset": offset,
                        "bytes": metadata["bytes"],
                        "length": CHUNK_BYTES,
                    }
                    process.stdin.write(json.dumps(request).encode())
                    process.stdin.close()
                except OSError as error:
                    raise WorkerUnavailable("Could not start artifact stream") from error
                selector = selectors.DefaultSelector()
                try:
                    selector.register(process.stdout, selectors.EVENT_READ)
                    pending = bytearray()
                    frame_deadline = clock.monotonic() + timeout
                    while offset < metadata["bytes"]:
                        if should_stop and should_stop():
                            raise CollectionCancelled("Artifact collection cancelled")
                        remaining = frame_deadline - clock.monotonic()
                        if deadline is not None:
                            remaining = min(remaining, deadline - clock.time())
                        if remaining <= 0:
                            raise WorkerTimeout(
                                "Artifact stream deadline expired; response unconfirmed"
                            )
                        if not selector.select(min(remaining, 1) if should_stop else remaining):
                            continue
                        data = os.read(process.stdout.fileno(), 262144)
                        if not data:
                            raise WorkerUnavailable("Artifact stream ended before completion")
                        pending.extend(data)
                        while offset < metadata["bytes"] and b"\n" in pending:
                            idx = pending.index(b"\n")
                            line = bytes(pending[:idx])
                            del pending[: idx + 1]
                            try:
                                envelope = json.loads(line)
                            except (ValueError, UnicodeDecodeError) as error:
                                raise WorkerUnavailable(
                                    "Invalid artifact stream response"
                                ) from error
                            if (
                                not isinstance(envelope, dict)
                                or type(envelope.get("ok")) is not bool
                            ):
                                raise WorkerUnavailable("Invalid artifact stream envelope")
                            if not envelope["ok"]:
                                raise ValueError(
                                    "Worker rejected artifact stream: "
                                    + _redact(str(envelope.get("error")), transport.password)
                                )
                            chunk = envelope.get("result")
                            if not isinstance(chunk, dict):
                                raise WorkerUnavailable("Invalid artifact stream chunk")
                            if should_stop and should_stop():
                                raise CollectionCancelled("Artifact collection cancelled")
                            if deadline is not None and clock.time() >= deadline:
                                raise WorkerTimeout("Artifact collection deadline expired")
                            yield chunk
                            offset += _decoded_chunk_bytes(chunk)
                            frame_deadline = clock.monotonic() + timeout
                        if len(pending) > 2 * CHUNK_BYTES:
                            raise WorkerUnavailable("Oversized artifact stream frame")
                finally:
                    selector.close()
        finally:
            if process is not None:
                try:
                    if process.stdin is not None:
                        with contextlib.suppress(OSError):
                            process.stdin.close()
                    if process.poll() is None and not is_self_or_own_session(process.pid):
                        try:
                            os.killpg(process.pid, signal.SIGTERM)
                            process.wait(timeout=2)
                        except (
                            ProcessLookupError,
                            PermissionError,
                            OSError,
                            subprocess.TimeoutExpired,
                        ):
                            if process.poll() is None:
                                with contextlib.suppress(
                                    ProcessLookupError, PermissionError, OSError
                                ):
                                    os.killpg(process.pid, signal.SIGKILL)
                    with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                        process.wait(timeout=5)
                finally:
                    if process.stdout is not None:
                        with contextlib.suppress(OSError):
                            process.stdout.close()


def _partial_path(
    destination: Path, job: str, name: str, metadata: Mapping[str, Any]
) -> Path:
    identity = fingerprint(
        {
            "destination": destination.name,
            "job": job,
            "name": name,
            "bytes": metadata["bytes"],
            "sha256": metadata["sha256"],
        }
    )
    return destination.with_name(".simjecture-partial-" + identity)


def download(
    transport: Any,
    job: str,
    name: str,
    metadata: Mapping[str, Any],
    destination: str | Path,
    *,
    deadline: float | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> None:
    dest = Path(destination)
    expected_bytes = metadata.get("bytes")
    expected_sha = metadata.get("sha256")
    if (
        type(expected_bytes) is not int
        or expected_bytes < 0
        or not isinstance(expected_sha, str)
        or not re.fullmatch(r"[a-f0-9]{64}", expected_sha)
    ):
        raise ValueError("Invalid artifact identity")
    if dest.is_symlink():
        raise ValueError("Artifact destination is linked")
    # Check file size first to avoid hashing multi-GB stale files on size mismatch.
    if dest.is_file() and dest.stat().st_size == expected_bytes and checksum(dest) == expected_sha:
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial_path_fn = _pool_attr("_partial_path", _partial_path)
    stream_fetch_fn = _pool_attr("_stream_fetch", _stream_fetch)
    fcntl_mod = _pool_attr("fcntl", fcntl)
    clock = _pool_attr("time", time)
    temporary: Path = partial_path_fn(dest, job, name, metadata)
    # Do not follow links or append to a hard-linked file when resuming a partial.
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(temporary, flags, 0o600)
    except OSError as error:
        raise ValueError("Unsafe artifact partial") from error
    with os.fdopen(fd, "r+b") as output:
        try:
            fcntl_mod.flock(output, fcntl_mod.LOCK_EX | fcntl_mod.LOCK_NB)
        except BlockingIOError as error:
            raise WorkerUnavailable("Artifact retrieval is already in progress") from error
        info = os.fstat(output.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or info.st_uid != os.geteuid()
            or info.st_mode & 0o077
        ):
            raise ValueError("Unsafe artifact partial")
        try:
            path_info = temporary.lstat()
        except FileNotFoundError as error:
            raise WorkerUnavailable("Artifact partial moved while waiting for its lock") from error
        if not stat.S_ISREG(path_info.st_mode) or (path_info.st_dev, path_info.st_ino) != (
            info.st_dev,
            info.st_ino,
        ):
            raise WorkerUnavailable("Artifact partial changed while waiting for its lock")
        if info.st_size > expected_bytes:
            output.truncate(0)
        output.seek(0, os.SEEK_END)
        if output.tell() < expected_bytes:
            if isinstance(transport, Transport):
                chunks: Any = stream_fetch_fn(
                    transport,
                    job,
                    name,
                    metadata,
                    output.tell(),
                    deadline=deadline,
                    should_stop=should_stop,
                )
            else:

                def calls() -> Iterator[dict[str, Any]]:
                    while output.tell() < expected_bytes:
                        if should_stop and should_stop():
                            raise CollectionCancelled("Artifact collection cancelled")
                        remaining = 60 if deadline is None else min(60, deadline - clock.time())
                        if remaining <= 0:
                            raise WorkerTimeout("Artifact collection deadline expired")
                        yield transport.call(
                            "fetch",
                            identifier=job,
                            name=name,
                            offset=output.tell(),
                            length=CHUNK_BYTES,
                            timeout=remaining,
                        )

                chunks = calls()
            try:
                for chunk in chunks:
                    if not isinstance(chunk, Mapping):
                        raise ValueError("Invalid artifact chunk")
                    if (
                        chunk.get("sha256") != expected_sha
                        or chunk.get("bytes") != expected_bytes
                        or chunk.get("offset") != output.tell()
                    ):
                        raise ValueError("Artifact identity changed during retrieval")
                    encoded_data = chunk.get("data")
                    if not isinstance(encoded_data, str):
                        raise ValueError("Invalid artifact chunk")
                    raw = base64.b64decode(encoded_data, validate=True)
                    if (
                        not raw
                        or len(raw) > CHUNK_BYTES
                        or output.tell() + len(raw) > expected_bytes
                    ):
                        raise ValueError("Invalid artifact chunk")
                    output.write(raw)
            except ValueError:
                output.seek(0)
                output.truncate()
                raise
            finally:
                chunks.close()
            output.flush()
        if should_stop and should_stop():
            raise CollectionCancelled("Artifact collection cancelled")
        if deadline is not None and clock.time() >= deadline:
            raise WorkerTimeout("Artifact collection deadline expired")
        output.seek(0)
        digest = hashlib.sha256()
        for block in iter(lambda: output.read(CHUNK_BYTES), b""):
            if should_stop and should_stop():
                raise CollectionCancelled("Artifact collection cancelled")
            if deadline is not None and clock.time() >= deadline:
                raise WorkerTimeout("Artifact collection deadline expired")
            digest.update(block)
        if should_stop and should_stop():
            raise CollectionCancelled("Artifact collection cancelled")
        if deadline is not None and clock.time() >= deadline:
            raise WorkerTimeout("Artifact collection deadline expired")
        if digest.hexdigest() != expected_sha:
            # Clear corrupt bytes under the held lock without unlinking another opener's file.
            output.seek(0)
            output.truncate()
            raise ValueError("Retrieved artifact SHA256 mismatch")
        if dest.is_symlink():
            raise ValueError("Artifact destination is linked")
        try:
            current = temporary.lstat()
        except FileNotFoundError as error:
            raise WorkerUnavailable("Artifact partial moved before publication") from error
        if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino) or current.st_nlink != 1:
            raise WorkerUnavailable("Artifact partial changed before publication")
        temporary.replace(dest)


def _stage_input(transport: Any, job: str, name: str, path: Path) -> None:
    """Stop replaying once the worker confirms this entire frozen input exists."""
    size = path.stat().st_size
    with path.open("rb") as stream:
        while True:
            offset = stream.tell()
            raw = stream.read(CHUNK_BYTES)
            end = stream.tell()
            if end > size or (not raw and end < size):
                raise ValueError("Input size changed during staging")
            final = end == size
            reply = transport.call(
                "stage",
                identifier=job,
                name=name,
                offset=offset,
                data=base64.b64encode(raw).decode(),
                final=final,
            )
            if reply.get("complete"):
                if reply.get("offset") != size:
                    raise ValueError("Worker acknowledged an inconsistent input size")
                return
            if final or reply.get("offset") != end:
                raise ValueError("Worker did not acknowledge the staged input chunk")
