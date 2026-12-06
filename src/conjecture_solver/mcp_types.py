"""Shared types, configuration, errors, and JSON helpers for the MCP bridge."""

from __future__ import annotations

import dataclasses
import hashlib
import inspect
import json
import math
import os
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any, Protocol, TypeVar

MAX_DEFAULT_OUTPUT_CHARS = 30_000
MAX_OUTPUT_CHARS = 1_000_000
MAX_RESULT_DEPTH = 12
MAX_RESULT_ITEMS = 500
MAX_RESULT_STRING_CHARS = 16_384
DEFAULT_CLAIM_PAGE_SIZE = 24
MAX_CLAIM_PAGE_SIZE = 100
MAX_ROLE_CLAIMS = 1
MAX_FULL_CLAIMS = 8
MAX_ROLE_CONTRACTS = 2
MAX_ROLE_EVIDENCE = 8
MAX_ROLE_NOTE_CHARS = 400
MAX_ROLE_VALIDATION_RESULTS = 8
MAX_CLAIM_SUMMARY_STATEMENT_CHARS = 512
MAX_SNAPSHOT_HYPOTHESIS_CHARS = 2_048
MAX_SNAPSHOT_INSTRUCTION_CHARS = 8_192
MAX_SNAPSHOT_CLAIM_STATEMENT_CHARS = 256
MAX_SNAPSHOT_REPAIR_TEXT_CHARS = 256
MAX_SNAPSHOT_ARTIFACTS = 8
MAX_SNAPSHOT_JOBS = 8
MAX_SNAPSHOT_LITERATURE_SOURCES = 3
MAX_HYPOTHESIS_CHARS = 16_384

_T = TypeVar("_T")
_UNSET = object()


class CampaignKernelProtocol(Protocol):
    """The intentionally frozen subset consumed by this bridge."""

    @classmethod
    def open(cls, *args: Any, **kwargs: Any) -> Any: ...

    def snapshot(self) -> Any: ...

    def perform(self, action: Any, *, iteration: int = 0) -> Any: ...

    def execute_operation(
        self,
        operation_id: str,
        action: Any,
        *,
        timeout_seconds: float | None = None,
    ) -> Any: ...

    def start_job(self, request: Any) -> Any: ...

    def job_status(self, job_id: str) -> Any: ...

    def cancel_job(self, job_id: str) -> Any: ...

    def prepare_adjudication(self, operation_id: str, **kwargs: Any) -> Any: ...

    def record_adjudication(self, operation_id: str, **kwargs: Any) -> Any: ...

    def finalize_campaign(self, operation_id: str, **kwargs: Any) -> Any: ...


class MCPBridgeError(RuntimeError):
    """Base error raised for bridge setup/dispatch failures."""


class MCPInputError(ValueError):
    """Raised before a malformed tool call reaches the campaign kernel."""


def _read_hypothesis_file(path: Path) -> str:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise MCPBridgeError(f"cannot read hypothesis file {path}: {error}") from error
    hypothesis = text.strip()
    if not hypothesis:
        raise MCPBridgeError(f"hypothesis file is empty: {path}")
    if len(text) > MAX_HYPOTHESIS_CHARS:
        raise MCPBridgeError(
            f"hypothesis file exceeds the {MAX_HYPOTHESIS_CHARS}-character limit: {path}"
        )
    # StrictModel canonicalizes operator hypotheses this way before writing
    # launch/manifest records.  Apply the same rule at the host boundary so a
    # normal POSIX text file's trailing newline does not change root identity
    # across an MCP restart.
    return hypothesis


@dataclasses.dataclass(frozen=True, slots=True)
class BridgeConfig:
    """Host-controlled configuration for one bridge process."""

    workspace: Path = dataclasses.field(default_factory=Path.cwd)
    campaign: str | None = None
    hypothesis_file: Path | None = None
    capabilities: Path | None = None
    skills: Path | None = None
    max_output_chars: int = MAX_DEFAULT_OUTPUT_CHARS
    default_timeout_seconds: float = 600.0

    def __post_init__(self) -> None:
        workspace = Path(self.workspace).expanduser().resolve()
        object.__setattr__(self, "workspace", workspace)
        if self.hypothesis_file is not None:
            object.__setattr__(
                self,
                "hypothesis_file",
                Path(self.hypothesis_file).expanduser().resolve(),
            )
        if self.capabilities is not None:
            object.__setattr__(
                self,
                "capabilities",
                Path(self.capabilities).expanduser().resolve(),
            )
        if self.skills is not None:
            object.__setattr__(self, "skills", Path(self.skills).expanduser().resolve())
        if not 1_024 <= self.max_output_chars <= MAX_OUTPUT_CHARS:
            raise ValueError(f"max_output_chars must lie in [1024, {MAX_OUTPUT_CHARS}]")
        if not math.isfinite(self.default_timeout_seconds) or self.default_timeout_seconds <= 0:
            raise ValueError("default_timeout_seconds must be finite and positive")

    @classmethod
    def from_environment(cls) -> BridgeConfig:
        """Resolve explicit ``SIMJECTURE_*`` settings without importing DSH."""

        workspace = Path(os.environ.get("SIMJECTURE_WORKSPACE", os.getcwd()))
        campaign = (
            os.environ.get("SIMJECTURE_CAMPAIGN")
            or os.environ.get("SIMJECTURE_CAMPAIGN_ID")
            or None
        )
        hypothesis_file = os.environ.get("SIMJECTURE_HYPOTHESIS_FILE") or None
        capabilities = os.environ.get("SIMJECTURE_CAPABILITIES") or None
        skills = os.environ.get("SIMJECTURE_SKILLS") or None
        try:
            max_output_chars = int(
                os.environ.get(
                    "SIMJECTURE_MCP_MAX_OUTPUT_CHARS",
                    str(MAX_DEFAULT_OUTPUT_CHARS),
                )
            )
        except ValueError as error:
            raise ValueError("SIMJECTURE_MCP_MAX_OUTPUT_CHARS must be an integer") from error
        try:
            default_timeout = float(os.environ.get("SIMJECTURE_MCP_TIMEOUT_SECONDS", "600"))
        except ValueError as error:
            raise ValueError("SIMJECTURE_MCP_TIMEOUT_SECONDS must be numeric") from error
        return cls(
            workspace=workspace,
            campaign=campaign,
            hypothesis_file=Path(hypothesis_file) if hypothesis_file else None,
            capabilities=Path(capabilities) if capabilities else None,
            skills=Path(skills) if skills else None,
            max_output_chars=max_output_chars,
            default_timeout_seconds=default_timeout,
        )


def _jsonable(value: Any, *, depth: int = 0) -> Any:
    """Convert Pydantic/dataclass/enum values into strict JSON values."""

    if depth > MAX_RESULT_DEPTH:
        return "... result depth truncated ..."
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Path):
        return value.as_posix()
    if isinstance(value, Mapping):
        return {
            str(key): _jsonable(item, depth=depth + 1)
            for key, item in list(value.items())[:MAX_RESULT_ITEMS]
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(item, depth=depth + 1) for item in list(value)[:MAX_RESULT_ITEMS]]
    if isinstance(value, bytes):
        return {"bytes": len(value), "sha256": hashlib.sha256(value).hexdigest()}
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        try:
            return _jsonable(model_dump(mode="json"), depth=depth + 1)
        except TypeError:
            return _jsonable(model_dump(), depth=depth + 1)
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return _jsonable(dataclasses.asdict(value), depth=depth + 1)
    enum_value = getattr(value, "value", None)
    if enum_value is not None and enum_value is not value:
        return _jsonable(enum_value, depth=depth + 1)
    return str(value)


def _dumps_json(value: Any) -> str:
    """Serialize an already JSON-safe value into compact UTF-8 JSON."""

    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        default=str,
    )


def _compact_json(value: Any) -> str:
    return _dumps_json(_jsonable(value))


def _bound_result(value: Any, maximum: int, *, preconverted: bool = False) -> Any:
    """Return JSON-safe output whose encoded size is bounded.

    The normal path preserves the kernel result shape.  If a pathological
    result still exceeds the configured budget, a deterministic digest and a
    head/tail preview preserve enough information for an operator to locate the
    full durable receipt without flooding DSH's context window.
    """

    converted = value if preconverted else _jsonable(value)
    encoded = _dumps_json(converted)
    if len(encoded) <= maximum:
        return converted
    digest = hashlib.sha256(encoded.encode()).hexdigest()
    encoded_bytes = len(encoded.encode())
    preview_chars = max(0, maximum - 180)
    while True:
        head = preview_chars // 2
        tail = preview_chars - head
        preview = encoded[:head]
        if preview_chars < len(encoded):
            preview += "..."
        if tail:
            preview += encoded[-tail:]
        bounded: dict[str, Any] = {
            "truncated": True,
            "sha256": digest,
            "bytes": encoded_bytes,
            "preview": preview,
        }
        overflow = len(_dumps_json(bounded)) - maximum
        if overflow <= 0:
            return bounded
        if preview_chars == 0:  # pragma: no cover - BridgeConfig has a 1 KiB floor
            bounded.pop("preview")
            return bounded
        preview_chars = max(0, preview_chars - max(1, overflow))


def _maybe_await(value: _T | Awaitable[_T]) -> Awaitable[_T] | _T:
    return value


async def _await_result(value: _T | Awaitable[_T]) -> _T:
    if inspect.isawaitable(value):
        return await value
    return value


def _signature_parameters(
    function: Callable[..., Any],
) -> tuple[dict[str, inspect.Parameter], bool]:
    try:
        signature = inspect.signature(function)
    except (TypeError, ValueError):
        return {}, True
    parameters = dict(signature.parameters)
    has_kwargs = any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD for parameter in parameters.values()
    )
    return parameters, has_kwargs


def _filtered_kwargs(function: Callable[..., Any], candidates: Mapping[str, Any]) -> dict[str, Any]:
    parameters, has_kwargs = _signature_parameters(function)
    if has_kwargs:
        return dict(candidates)
    return {key: value for key, value in candidates.items() if key in parameters}
