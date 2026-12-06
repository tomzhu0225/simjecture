"""Recorded operating settings for running studies."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

DEFAULT_HELPER_WORKERS = 2
DEFAULT_SWARM_WORKERS: int | None = None
DEFAULT_SWARM_WORKER_TIMEOUT_SECONDS = 600.0
MAX_SWARM_WORKER_TIMEOUT_SECONDS = 7200.0
SWARM_MIN_COMPUTE_ADMISSION_SECONDS = 30.0
SWARM_DRAIN_NOTICE_SECONDS = 120.0


class OperatingLimits(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    worker_action_limit: int | None = Field(default=None, gt=0)
    worker_checkpoint_seconds: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    review_seconds: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    helper_workers: int | None = Field(default=None, ge=0)
    swarm_workers: int | None = Field(default=None, ge=0)
    swarm_worker_timeout_seconds: float | None = Field(
        default=None, gt=0, le=MAX_SWARM_WORKER_TIMEOUT_SECONDS, allow_inf_nan=False
    )


def operating_limits(root):
    path = Path(root) / "operating_limits.json"
    body = json.loads(path.read_text()) if path.exists() else {}
    return OperatingLimits.model_validate(body.get("limits", {})).model_dump()


def effective_swarm_limits(
    root: Path | str, *, manifest: dict[str, Any] | None = None
) -> dict[str, Any]:
    root_path = Path(root)
    if manifest is None:
        manifest_path = root_path / "research.json"
        try:
            raw = json.loads(manifest_path.read_text()) if manifest_path.is_file() else {}
            manifest = raw if isinstance(raw, dict) else {}
        except (OSError, ValueError):
            manifest = {}
    limits = operating_limits(root_path)
    override = limits.get("swarm_workers")
    timeout_override = limits.get("swarm_worker_timeout_seconds")
    default_timeout = (
        float(timeout_override)
        if timeout_override is not None
        else DEFAULT_SWARM_WORKER_TIMEOUT_SECONDS
    )
    policy = manifest.get("swarm_policy") if isinstance(manifest, dict) else None
    if not isinstance(policy, dict) or policy.get("enabled") is not True:
        return dict(
            enabled=False,
            max_workers=0,
            policy_cap=0,
            override=override,
            default_timeout_seconds=default_timeout,
        )
    raw_cap = policy.get("max_workers")
    policy_cap = raw_cap if type(raw_cap) is int and raw_cap >= 1 else None
    if override is None:
        max_workers = policy_cap
    elif policy_cap is None:
        max_workers = override
    else:
        max_workers = min(override, policy_cap)
    return dict(
        enabled=True,
        max_workers=max_workers,
        policy_cap=policy_cap,
        override=override,
        default_timeout_seconds=default_timeout,
    )


def _validate_swarm_policy_limits(manifest: dict[str, Any], after: dict[str, Any]) -> None:
    requested = after.get("swarm_workers")
    if requested is None:
        return
    policy = manifest.get("swarm_policy") if isinstance(manifest, dict) else None
    if not isinstance(policy, dict) or policy.get("enabled") is not True:
        if requested > 0:
            raise ValueError("Swarm workers are disabled by this study's launch policy")
        return
    policy_cap = policy.get("max_workers")
    if type(policy_cap) is int and requested > policy_cap:
        raise ValueError(
            f"swarm_workers ({requested}) cannot exceed the study launch cap ({policy_cap})"
        )


def configure_limits(root, values, *, actor="operator", reason):
    from .research_service import ResearchService
    from .research_storage import dispatch_put as put
    from .research_storage import fingerprint

    if not isinstance(values, dict) or not values:
        raise ValueError("Supply operating settings to change")
    if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 2400:
        raise ValueError("Enter a reason (max 2400 characters).")
    service = ResearchService(root)
    with service.lock():
        before = operating_limits(service.root)
        after = OperatingLimits.model_validate(before | values).model_dump()
        _validate_swarm_policy_limits(service.manifest, after)
        if before == after:
            return dict(limits=after, changed=False)
        record = dict(
            before=before,
            limits=after,
            actor=actor,
            reason=reason.strip(),
            created_at=time.time(),
            authority="Operating settings",
        )
        directory = service.root / "operating_limit_changes"
        directory.mkdir(exist_ok=True)
        put(directory / (fingerprint(record) + ".json"), record)
        put(service.root / "operating_limits.json", record)
    return dict(limits=after, changed=True)
