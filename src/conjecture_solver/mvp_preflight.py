"""Harness-managed capability health preflight execution and shared caching."""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .fs_atomic import ReentrantFileLock, atomic_write_json
from .mvp_sandbox import BubblewrapSandbox

if TYPE_CHECKING:
    from .mvp_schemas import MVPRunnerProtocol


def load_capability_preflights(path: Path) -> dict[str, dict[str, Any]]:
    if not path.exists():
        return {}
    payload = json.loads(path.read_text())
    if payload.get("schema_version") != "0.1.0" or not isinstance(
        payload.get("capabilities"), dict
    ):
        raise ValueError("invalid capability preflight index")
    return dict(payload["capabilities"])


def persist_capability_preflights(
    path: Path, preflights: dict[str, dict[str, Any]]
) -> None:
    atomic_write_json(
        path,
        {"schema_version": "0.1.0", "capabilities": preflights},
        fsync=False,
    )


def ensure_capability_preflight(
    runner: MVPRunnerProtocol,
    capability: str,
    *,
    timeout_seconds: float,
    progress_callback: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Run one harness-owned health check per exact capability/skill identity."""

    installed = runner.capabilities.get(capability)
    resource = installed.manifest.preflight_resource
    if resource is None:
        return {"status": "not_declared", "capability": capability}
    assert installed.manifest.preflight_result is not None
    resource_meta, content = runner.skills.read_bytes(
        installed.manifest.skill,
        resource,
        max_bytes=runner.config.max_file_bytes,
    )
    cache_key = hashlib.sha256(
        json.dumps(
            {
                "capability_contract_sha256": installed.contract_hash,
                "skill_sha256": resource_meta["skill_sha256"],
                "resource_sha256": resource_meta["content_sha256"],
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()
    cached = runner._capability_preflights.get(capability)
    if cached is not None and cached.get("cache_key") == cache_key:
        if cached.get("healthy") is True:
            return {**cached, "status": "cached"}
        if cached.get("timed_out") is True:
            runner._capability_preflights.pop(capability, None)
        else:
            raise RuntimeError(
                f"cached capability preflight failed for {capability!r}: "
                f"{cached.get('stderr') or cached.get('stdout') or 'unknown failure'}"
            )
    return _run_or_load_shared_preflight(
        runner,
        capability=capability,
        installed=installed,
        resource=resource,
        resource_meta=resource_meta,
        content=content,
        cache_key=cache_key,
        timeout_seconds=timeout_seconds,
        progress_callback=progress_callback,
    )


def _run_or_load_shared_preflight(
    runner: MVPRunnerProtocol,
    *,
    capability: str,
    installed: Any,
    resource: str,
    resource_meta: dict[str, Any],
    content: bytes,
    cache_key: str,
    timeout_seconds: float,
    progress_callback: Callable[[dict[str, Any]], None] | None,
) -> dict[str, Any]:
    cache_directory = runner.capability_preflight_cache / cache_key
    shared_record_path = cache_directory / "record.json"
    cache_directory.mkdir(parents=True, exist_ok=True)
    cache_lock = ReentrantFileLock(
        cache_directory / ".lock",
        wait_seconds=max(30.0, float(timeout_seconds or 60.0)),
    )
    with cache_lock:
        if shared_record_path.is_file() and not shared_record_path.is_symlink():
            try:
                shared = json.loads(shared_record_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                shared = None
            if (
                isinstance(shared, dict)
                and shared.get("cache_key") == cache_key
                and shared.get("healthy") is True
            ):
                runner._capability_preflights[capability] = shared
                runner._persist_capability_preflights()
                return {**shared, "status": "shared_cache"}

        run_dir = Path(tempfile.mkdtemp(prefix="workspace-", dir=cache_directory))
        try:
            preflight_sandbox = BubblewrapSandbox(run_dir, runner.config, runner.capabilities)
            relative = Path(resource).name
            preflight_sandbox.write_bytes(relative, content)
            result = preflight_sandbox.run_capability(
                capability,
                (relative,),
                timeout_seconds=timeout_seconds,
                progress_callback=progress_callback,
            ).model_dump(mode="json")
            created = sorted(preflight_sandbox.artifact_inventory())
            check_results: dict[str, bool] = {}
            preflight_document_error: str | None = None
            try:
                document = preflight_sandbox.read_json_artifact(installed.manifest.preflight_result)
                for check in installed.manifest.preflight_checks:
                    value: Any = document
                    for part in check.split("."):
                        if not isinstance(value, dict) or part not in value:
                            raise ValueError(f"missing preflight JSON path {check!r}")
                        value = value[part]
                    check_results[check] = value is True
            except ValueError as error:
                preflight_document_error = str(error)
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)
        record = {
            "cache_key": cache_key,
            "capability_contract_sha256": installed.contract_hash,
            "skill": installed.manifest.skill,
            "skill_sha256": resource_meta["skill_sha256"],
            "resource": resource,
            "resource_sha256": resource_meta["content_sha256"],
            "result_path": installed.manifest.preflight_result,
            "check_results": check_results,
            "result_error": preflight_document_error,
            "healthy": (
                result["returncode"] == 0
                and not result["timed_out"]
                and not result["workspace_exceeded"]
                and preflight_document_error is None
                and bool(check_results)
                and all(check_results.values())
            ),
            "returncode": result["returncode"],
            "timed_out": result["timed_out"],
            "workspace_exceeded": result["workspace_exceeded"],
            "wall_seconds": result["wall_seconds"],
            "stdout": result["stdout"],
            "stderr": result["stderr"],
            "created_artifacts": created,
            "evidence_eligible": False,
        }
        if not record["timed_out"]:
            runner._capability_preflights[capability] = record
            runner._persist_capability_preflights()
        if record["healthy"] is True:
            atomic_write_json(shared_record_path, record, indent=2, sort_keys=True)
        if not record["healthy"]:
            raise RuntimeError(
                f"capability preflight failed for {capability!r}: "
                f"{record['stderr'] or record['stdout'] or 'unknown failure'}"
            )
        return {**record, "status": "executed"}
