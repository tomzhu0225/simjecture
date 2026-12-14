"""Chunked input staging, same-worker artifact copying, and artifact fetching."""

from __future__ import annotations

import base64
import os
from pathlib import Path
from typing import Any

from ..worker_protocol import CHUNK_BYTES, TERMINAL, Experiment, checksum, contained
from .store import WorkerHost, worker_load, worker_lock, worker_time


def stage(
    worker: WorkerHost,
    identifier: str,
    name: str,
    offset: int,
    data: str,
    final: bool = False,
) -> dict[str, Any]:
    if not isinstance(data, str):
        raise ValueError("Input chunk data must be base64 text")
    raw = base64.b64decode(data, validate=True)
    if len(raw) > CHUNK_BYTES or type(offset) is not int or offset < 0:
        raise ValueError("Invalid input chunk size or offset")
    job_dir = worker.directory(identifier)
    spec = Experiment.model_validate(worker_load(job_dir / "request.json"))
    if name not in spec.binding["inputs"]:
        raise ValueError("Input was not declared")
    with worker_lock(worker.root):
        state = worker_load(job_dir / "state.json")
        destination = contained(job_dir / "workspace", name)
        expected = spec.binding["inputs"][name]
        if destination.is_file():
            if destination.stat().st_nlink != 1:
                raise ValueError("Staged inputs must not be hard links")
            if checksum(destination) != expected:
                raise ValueError("Previously staged input changed")
            return {"offset": destination.stat().st_size, "complete": True}
        if state["status"] != "staging":
            raise ValueError("Job is no longer accepting inputs")
        destination.parent.mkdir(parents=True, exist_ok=True)
        partial_name = Path(name).with_name("." + Path(name).name + ".upload")
        partial = contained(job_dir / "workspace", str(partial_name))
        if partial.exists() and partial.stat().st_nlink != 1:
            raise ValueError("Staged inputs must not be hard links")
        size = partial.stat().st_size if partial.exists() else 0
        if offset < size:
            with partial.open("rb") as stream:
                stream.seek(offset)
                if stream.read(len(raw)) != raw:
                    raise ValueError("Replayed chunk differs")
        elif offset == size:
            used = sum(
                p.stat().st_size
                for p in (job_dir / "workspace").rglob("*")
                if p.is_file() and not p.is_symlink()
            )
            if used + len(raw) > spec.workspace_bytes:
                raise ValueError("Input upload exceeds workspace reservation")
            with partial.open("ab") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
        else:
            raise ValueError("Input chunk skips data")
        if final:
            if checksum(partial) != expected:
                partial.unlink(missing_ok=True)
                raise ValueError("Staged input hash mismatch")
            partial.replace(destination)
        return {"offset": offset + len(raw), "complete": final}


def stage_artifact(worker: WorkerHost, identifier: str, name: str) -> dict[str, Any]:
    """Copy a frozen same-worker artifact through bounded staged input checks."""
    job_dir = worker.directory(identifier)
    spec = Experiment.model_validate(worker_load(job_dir / "request.json"))
    reference = spec.remote_inputs.get(name)
    if reference is None:
        raise ValueError("Input has no frozen remote artifact reference")

    def check_deadline() -> None:
        if worker_time().time() >= spec.deadline:
            worker.status(identifier)
            raise ValueError("Artifact staging deadline expired")

    check_deadline()
    source_state = worker.status(reference.job)
    if source_state.get("status") not in TERMINAL:
        raise ValueError("Source job has no terminal receipt")
    metadata = source_state.get("artifacts", {}).get(reference.path)
    if (
        not isinstance(metadata, dict)
        or type(metadata.get("bytes")) is not int
        or metadata.get("bytes") != reference.bytes
        or metadata.get("sha256") != reference.sha256
    ):
        raise ValueError("Source artifact does not match its recorded identity")
    source = contained(worker.directory(reference.job) / "workspace", reference.path)
    if not source.is_file() or source.stat().st_size != reference.bytes:
        raise ValueError("Source artifact unavailable or changed size")
    # Resume by length; the final full-file hash verifies the complete prefix.
    # Only hold the worker lock for this short snapshot, never the whole copy.
    with worker_lock(worker.root):
        target = contained(job_dir / "workspace", name)
        partial_name = Path(name).with_name("." + Path(name).name + ".upload")
        partial = contained(job_dir / "workspace", str(partial_name))
        state = worker_load(job_dir / "state.json")
        completed = target.is_file()
        if not completed and state.get("status") != "staging":
            raise ValueError("Job is no longer accepting inputs")
        if partial.exists() and partial.stat().st_nlink != 1:
            raise ValueError("Staged inputs must not be hard links")
        offset = partial.stat().st_size if partial.exists() else 0
        if offset > reference.bytes:
            raise ValueError("Staged artifact exceeds its frozen size")
    if completed:
        result = worker.stage(identifier, name, 0, "", False)
        if result.get("offset") != reference.bytes or not result.get("complete"):
            raise ValueError("Staged artifact size mismatch")
        return result
    check_deadline()
    if offset == reference.bytes:
        return worker.stage(identifier, name, offset, "", True)
    while offset < reference.bytes:
        check_deadline()
        chunk = worker.fetch(reference.job, reference.path, offset, CHUNK_BYTES)
        if (
            chunk.get("sha256") != reference.sha256
            or chunk.get("bytes") != reference.bytes
            or chunk.get("offset") != offset
        ):
            raise ValueError("Source artifact identity changed during copy")
        raw = base64.b64decode(chunk["data"], validate=True)
        if not raw or len(raw) > CHUNK_BYTES or offset + len(raw) > reference.bytes:
            raise ValueError("Invalid source artifact chunk")
        final = offset + len(raw) == reference.bytes
        result = worker.stage(identifier, name, offset, chunk["data"], final)
        if result.get("complete"):
            if result.get("offset") != reference.bytes:
                raise ValueError("Staged artifact size mismatch")
            return result
        if result.get("offset") != offset + len(raw):
            raise ValueError("Staged artifact offset mismatch")
        offset += len(raw)
    raise ValueError("Incomplete artifact staging")


def fetch(
    worker: WorkerHost,
    identifier: str,
    name: str,
    offset: int = 0,
    length: int = CHUNK_BYTES,
) -> dict[str, Any]:
    if (
        type(offset) is not int
        or offset < 0
        or type(length) is not int
        or not 0 < length <= CHUNK_BYTES
    ):
        raise ValueError("Invalid artifact byte range")
    state = worker.status(identifier)
    if state["status"] not in TERMINAL:
        raise ValueError("Fetch artifacts after the worker writes its terminal receipt")
    metadata = state.get("artifacts", {}).get(name)
    if not metadata:
        raise ValueError("Artifact was not recorded")
    path = contained(worker.directory(identifier) / "workspace", name)
    if path.stat().st_size != metadata["bytes"]:
        raise ValueError("Remote artifact changed after recording")
    with path.open("rb") as stream:
        stream.seek(offset)
        raw = stream.read(length)
    return {
        "data": base64.b64encode(raw).decode(),
        "offset": offset,
        "sha256": metadata["sha256"],
        "bytes": metadata["bytes"],
    }
