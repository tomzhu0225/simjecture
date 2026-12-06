"""Pydantic models and path validators for research helper tasks."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ACTIVE: set[str] = {"queued", "running"}
HELP_ID = r"^help_[a-f0-9]{24}$"


class HelperAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request: str = Field(pattern=HELP_ID)
    task: str = Field(min_length=16, max_length=8000)
    completion_criteria: str = Field(min_length=8, max_length=4000)
    outputs: list[str] = Field(min_length=1, max_length=32)
    timeout_seconds: float = Field(default=600, gt=0, allow_inf_nan=False)


class HelpReply(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request: str = Field(pattern=HELP_ID)
    advice: str = Field(min_length=16, max_length=8000)


class HelperResult(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    status: Literal["completed", "blocked"]
    summary: str = Field(min_length=16, max_length=8000)
    artifacts: list[str] = Field(default_factory=list, max_length=32)
    checks: list[str] = Field(default_factory=list, max_length=32)
    unresolved: list[str] = Field(default_factory=list, max_length=32)


def relative_path(name: str | Path) -> Path:
    path = Path(name)
    if not name or path.is_absolute() or ".." in path.parts or path == Path("."):
        raise ValueError("Use a nonempty relative file path without parent traversal")
    return path


def output_path(name: str | Path) -> Path:
    path = relative_path(name)
    if path.parts[0] in {"inputs", "CONTEXT.json", "HELPER_RESULT.json"}:
        raise ValueError("Helper output must be a new deliverable, not its inputs or handoff file")
    return path
