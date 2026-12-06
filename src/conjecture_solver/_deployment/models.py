"""Pydantic models, check constructors, and report formatting for deployment."""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum
from typing import Literal

from pydantic import Field

from ..models import StrictModel


class DeploymentCheckStatus(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    WARNING = "warning"
    PLANNED = "planned"


class DeploymentCheck(StrictModel):
    name: str = Field(min_length=1)
    status: DeploymentCheckStatus
    required: bool = True
    detail: str = Field(min_length=1)
    remedy: str | None = None


class DeploymentReport(StrictModel):
    schema_version: Literal["0.1.0"] = "0.1.0"
    profile: str = Field(min_length=1)
    project_root: str = Field(min_length=1)
    ready: bool
    planned: bool = False
    changed: bool = False
    command: tuple[str, ...] = ()
    checks: tuple[DeploymentCheck, ...]


def _check(
    name: str,
    status: DeploymentCheckStatus,
    detail: str,
    *,
    required: bool = True,
    remedy: str | None = None,
) -> DeploymentCheck:
    normalized_detail = " ".join(detail.split()) or f"{name}: {status.value}"
    normalized_remedy = " ".join(remedy.split()) if remedy else None
    return DeploymentCheck(
        name=name,
        status=status,
        required=required,
        detail=normalized_detail,
        remedy=normalized_remedy or None,
    )


def _nested_value(payload: object, dotted_path: str) -> object:
    current: object = payload
    for part in dotted_path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            raise KeyError(dotted_path)
        current = current[part]
    return current


def print_deployment_report(report: DeploymentReport, *, as_json: bool) -> None:
    if as_json:
        print(report.model_dump_json(indent=2))
        return
    print(f"profile={report.profile}")
    print(f"ready={str(report.ready).lower()}")
    print(f"planned={str(report.planned).lower()}")
    print(f"changed={str(report.changed).lower()}")
    print(f"project_root={report.project_root}")
    for item in report.checks:
        print(
            f"check={item.name} status={item.status.value} "
            f"required={str(item.required).lower()} detail={item.detail}"
        )
        if item.remedy:
            print(f"remedy={item.name}: {item.remedy}")
