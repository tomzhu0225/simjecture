"""Versioned execution requests. Scientific state belongs to the coordinator."""

import contextlib
import fcntl
import hashlib
import json
import os
import re
import uuid
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_serializer, model_validator

from .research_control import ExperimentMonitor

PROTOCOL = "simjecture-worker/1"
ACTIVE = {"staging", "queued", "running", "cancelling"}
TERMINAL = {"succeeded", "failed", "cancelled", "timed_out", "interrupted"}
CHUNK_BYTES = 1024 * 1024


class Resources(BaseModel):
    model_config = ConfigDict(extra="forbid")
    cpus: int = Field(default=1, ge=1, le=65536)
    memory_mb: int = Field(default=1024, ge=128, le=16 * 1024**2)
    gpus: int = Field(default=0, ge=0, le=256)


class WorkerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    execution_backend: Literal["bubblewrap", "proot-cooperative", "process-cooperative"] = (
        "bubblewrap"
    )
    capabilities: list[str] = Field(default_factory=list, max_length=32)
    cpus: int = Field(default=2, ge=1, le=65536)
    memory_mb: int = Field(default=4096, ge=128, le=16 * 1024**2)
    gpu_ids: list[str] = Field(default_factory=list, max_length=256)
    max_jobs: int = Field(default=2, ge=1, le=256)

    @model_validator(mode="after")
    def valid_paths_devices(self):
        if any(not Path(p).is_absolute() or ".." in Path(p).parts for p in self.capabilities):
            raise ValueError("Worker capability directories must be absolute")
        if len(set(self.gpu_ids)) != len(self.gpu_ids) or any(
            not re.fullmatch(r"[0-9]+|GPU-[a-zA-Z0-9-]+", s) for s in self.gpu_ids
        ):
            raise ValueError("GPU IDs must be distinct indices or GPU UUIDs")
        return self


class AutomaticSetup(BaseModel):
    """Explicit overrides for otherwise automatic SSH provisioning."""

    model_config = ConfigDict(extra="forbid")
    execution_backend: Literal["auto", "bubblewrap", "proot-cooperative", "process-cooperative"] = (
        "auto"
    )
    root: str | None = None
    run_as: str | None = Field(default=None, pattern=r"^[a-zA-Z_][a-zA-Z0-9_.-]*$")
    cpus: int | None = Field(default=None, ge=1, le=65536)
    memory_mb: int | None = Field(default=None, ge=128, le=16 * 1024**2)
    max_jobs: int | None = Field(default=None, ge=1, le=256)
    gpu_ids: list[str] | None = None
    capabilities: list[str] = Field(default_factory=list, max_length=32)


class Machine(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z][a-z0-9-]{0,39}$")
    label: str = Field(default="", max_length=160)
    kind: Literal["local", "ssh"] = "ssh"
    host: str = Field(default="", max_length=253)
    port: int = Field(default=22, ge=1, le=65535)
    user: str = Field(default="", pattern=r"^[a-zA-Z0-9_.-]*$", max_length=64)
    root: str
    python: str = "python3"
    run_as: str | None = Field(default=None, pattern=r"^[a-zA-Z_][a-zA-Z0-9_.-]*$")
    identity_file: str | None = None
    control_path: str | None = None
    known_hosts: str | None = None
    config: WorkerConfig = Field(default_factory=WorkerConfig)
    automatic_setup: AutomaticSetup | None = None

    @model_validator(mode="after")
    def valid_machine(self):
        if not Path(self.root).is_absolute() or ".." in Path(self.root).parts or self.root == "/":
            raise ValueError("Choose an absolute, dedicated worker directory")
        if self.kind == "ssh" and (
            not self.host
            or self.host.startswith("-")
            or not re.fullmatch(r"[a-zA-Z0-9_.:\[\]-]+", self.host)
        ):
            raise ValueError("Use an SSH hostname, address or configured SSH alias")
        if not self.python or "\x00" in self.python:
            raise ValueError("Choose the worker Python executable")
        return self


class RemoteArtifactInput(BaseModel):
    """Immutable reference to an artifact recorded by a job on the same worker."""

    model_config = ConfigDict(extra="forbid")
    job: str = Field(pattern=r"^job_[a-f0-9]{40}$")
    path: str
    sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    bytes: int = Field(strict=True, ge=0)

    @model_validator(mode="after")
    def validate_path(self):
        safe_relative(self.path)
        return self


class Experiment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    protocol: Literal["simjecture-worker/1"] = PROTOCOL
    id: str = Field(pattern=r"^job_[a-f0-9]{40}$")
    binding: dict
    outputs: list[str] = Field(min_length=1, max_length=20000)
    deadline: float = Field(gt=0)
    timeout: float = Field(gt=0, le=604800)
    workspace_bytes: int = Field(default=4 * 1024**3, ge=1024**2, le=1024**4)
    resources: Resources = Field(default_factory=Resources)
    monitor: ExperimentMonitor | None = None
    remote_inputs: dict[str, RemoteArtifactInput] = Field(default_factory=dict)
    config_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    worker_code_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    worker_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")

    @model_serializer(mode="wrap")
    def preserve_legacy_identity(self, handler):
        value = handler(self)
        if self.monitor is None:
            value.pop("monitor", None)
        if not self.remote_inputs:
            value.pop("remote_inputs", None)
        return value

    @model_validator(mode="after")
    def validate_files(self):
        b = self.binding
        if not isinstance(b.get("inputs"), dict) or b.get("source") not in b["inputs"]:
            raise ValueError("Freeze source and input hashes")
        for name in [*b["inputs"], *self.outputs]:
            safe_relative(name)
        if len(set(self.outputs)) != len(self.outputs) or set(self.outputs) & set(b["inputs"]):
            raise ValueError("Outputs must be distinct and separate from inputs")
        distinct_files([*b["inputs"], *self.outputs])
        if any(
            not isinstance(h, str) or not re.fullmatch(r"[a-f0-9]{64}", h)
            for h in b["inputs"].values()
        ):
            raise ValueError("Invalid input SHA256")
        for name, reference in self.remote_inputs.items():
            safe_relative(name)
            if name not in b["inputs"] or b["inputs"][name] != reference.sha256:
                raise ValueError("Remote inputs must match frozen input hashes")
            if reference.job == self.id:
                raise ValueError("A job cannot reference its own artifact")
        if not isinstance(b.get("args"), list) or any(
            not isinstance(arg, str) or "\x00" in arg for arg in b["args"]
        ):
            raise ValueError("Arguments must be strings without NUL")
        return self


def safe_relative(name):
    if not isinstance(name, str):
        raise ValueError("Use a contained relative file path")
    path = Path(name)
    if (
        not name
        or not path.parts
        or path.is_absolute()
        or ".." in path.parts
        or name in {".", ""}
        or "\x00" in name
    ):
        raise ValueError("Use a contained relative file path")
    return path


def distinct_files(names):
    """Reject equivalent paths and files used as directories before any staging."""
    paths = [safe_relative(name) for name in names]
    selected = set(paths)
    if len(selected) != len(paths) or any(
        parent in selected for path in paths for parent in path.parents
    ):
        raise ValueError(
            "Input and output file paths must be distinct and cannot contain each other"
        )


def validate_artifact_receipt(remote):
    """Validate the terminal index even when no artifact bytes are downloaded."""
    artifacts = remote.get("artifacts", {})
    if not isinstance(artifacts, dict):
        raise ValueError("Worker artifact index must be a mapping")
    for name, metadata in artifacts.items():
        if safe_relative(name).as_posix() != name:
            raise ValueError("Worker artifact paths must be canonical")
        if not isinstance(metadata, dict) or not isinstance(metadata.get("sha256"), str):
            raise ValueError("Invalid worker artifact metadata")
        if not re.fullmatch(r"[a-f0-9]{64}", metadata["sha256"]):
            raise ValueError("Invalid worker artifact SHA256")
        if type(metadata.get("bytes")) is not int or metadata["bytes"] < 0:
            raise ValueError("Invalid worker artifact byte count")
    distinct_files(artifacts)
    execution = remote.get("execution") or {}
    if not isinstance(execution, dict):
        raise ValueError("Worker execution receipt must be a mapping")
    count = execution.get("workspace_bytes", 0)
    if type(count) is not int or count < 0:
        raise ValueError("Invalid worker workspace byte count")


def contained(root, name):
    root = Path(root).resolve()
    relative = safe_relative(name)
    current = root
    for part in relative.parts:
        current /= part
        if current.is_symlink():
            raise ValueError("Worker paths must not traverse symlinks")
    if not current.resolve().is_relative_to(root):
        raise ValueError("Worker path escapes its directory")
    return current


def checksum(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False).encode()).hexdigest()


def load(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        return {} if default is None else default


def put(path, value):
    from .research_service import put as atomic_put

    atomic_put(path, value)


@contextlib.contextmanager
def lock(root):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (root / ".worker.lock").open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def private_put(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    payload = (json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(temporary, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
