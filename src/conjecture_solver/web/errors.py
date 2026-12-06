"""Shared error types, constants, and input validators for the local web UI."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

API_SCHEMA_VERSION = "0.2.0"
MAX_CAMPAIGNS = 100
MAX_ARTIFACT_BYTES = 64 * 1024 * 1024
MAX_ENGINE_ACTIVITY_BYTES = 512 * 1024
MAX_ENGINE_ACTIVITY_EVENTS = 80
VISIBLE_RECORDS = frozenset(
    {
        "artifact_provenance.json",
        "claim_summary.md",
        "controller.log",
        "hypothesis_ledger.json",
        "mvp_manifest.json",
        "mvp_report.json",
        "research.json",
        "research_report.json",
        "finalization.json",
        "worker_wait.json",
        "study-mode.json",
        "RESULTS_INDEX.md",
        "STUDY_LEDGER.md",
        "project-brief.json",
    }
)
IMAGE_SUFFIXES = frozenset({".apng", ".gif", ".jpeg", ".jpg", ".png", ".svg", ".webp"})
TEXT_SUFFIXES = frozenset(
    {".csv", ".json", ".jsonl", ".log", ".md", ".py", ".txt", ".yaml", ".yml"}
)


class WebApplicationError(RuntimeError):
    """A safe operator-facing error returned by the local API."""

    def __init__(
        self, message: str, *, status: int = 400, payload: dict[str, Any] | None = None
    ) -> None:
        self.status = status
        self.payload = payload
        super().__init__(message)


@dataclass(frozen=True)
class ArtifactResource:
    path: Path
    content_type: str
    size: int


def required_text(payload: dict[str, Any], key: str, *, maximum: int) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise WebApplicationError(f"{key} is required")
    if len(value) > maximum:
        raise WebApplicationError(f"{key} exceeds {maximum} characters")
    return value.strip()


def optional_text(payload: dict[str, Any], key: str, *, maximum: int) -> str | None:
    value = payload.get(key)
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise WebApplicationError(f"{key} must be text")
    if len(value) > maximum:
        raise WebApplicationError(f"{key} exceeds {maximum} characters")
    stripped = value.strip()
    return stripped or None


def bounded_float(
    payload: dict[str, Any], key: str, default: float, minimum: float, maximum: float
) -> float:
    value = payload.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WebApplicationError(f"{key} must be a number")
    converted = float(value)
    if not minimum <= converted <= maximum:
        raise WebApplicationError(f"{key} must be between {minimum:g} and {maximum:g}")
    return converted


def bounded_int(
    payload: dict[str, Any], key: str, default: int, minimum: int, maximum: int
) -> int:
    value = payload.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise WebApplicationError(f"{key} must be an integer")
    if not minimum <= value <= maximum:
        raise WebApplicationError(f"{key} must be between {minimum} and {maximum}")
    return value


__all__ = [
    "API_SCHEMA_VERSION",
    "ArtifactResource",
    "IMAGE_SUFFIXES",
    "MAX_ARTIFACT_BYTES",
    "MAX_CAMPAIGNS",
    "MAX_ENGINE_ACTIVITY_BYTES",
    "MAX_ENGINE_ACTIVITY_EVENTS",
    "TEXT_SUFFIXES",
    "VISIBLE_RECORDS",
    "WebApplicationError",
    "bounded_float",
    "bounded_int",
    "optional_text",
    "required_text",
]
