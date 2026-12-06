"""Artifact provenance, guided commissioning installation, and literature startup gates."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .fs_atomic import atomic_write_json
from .literature import LiteratureSearchRecord
from .mvp_claims import ClaimEvidenceProvenance, ClaimInputArtifactProvenance
from .mvp_schemas import (
    _ARGV_OUTPUT_PATH_FLAGS,
    MVPAgentAction,
    MVPAuthorAndRunCapabilityAction,
    MVPCapabilityExecutionStage,
    MVPListClaimsAction,
    MVPListFilesAction,
    MVPListSkillsAction,
    MVPReadFileAction,
    MVPReadSkillAction,
    MVPRunCapabilityAction,
    MVPRunPythonAction,
    MVPSearchLiteratureAction,
)
from .path_safety import normalize_relative_path

if TYPE_CHECKING:
    from .mvp_schemas import MVPRunnerProtocol


def install_or_verify_guided_commissioning(runner: MVPRunnerProtocol) -> None:
    package = runner.guided_commissioning
    if package is None:
        if runner.guided_commissioning_path.exists():
            raise ValueError(
                "MVP output directory contains guided commissioning outside "
                "the current run contract"
            )
        return
    package.assert_identity()
    descriptor = runner.guided_commissioning_descriptor
    if any(record.bytes > runner.config.max_file_bytes for record in package.file_records):
        raise ValueError("guided commissioning file exceeds the sandbox per-file limit")
    if sum(record.bytes for record in package.file_records) > runner.config.max_workspace_bytes:
        raise ValueError("guided commissioning package exceeds the sandbox workspace limit")
    already_installed = runner.guided_commissioning_path.exists()
    if already_installed:
        existing = json.loads(runner.guided_commissioning_path.read_text())
        if existing != descriptor:
            raise ValueError("guided commissioning installation identity changed")
    elif runner.transcript.exists() and runner.transcript.stat().st_size:
        raise ValueError("cannot introduce guided commissioning after model turns exist")

    for record in package.file_records:
        encoded = package.read_file(record.path)
        snapshot_path = (runner.guided_commissioning_snapshot / record.path).resolve()
        if not snapshot_path.is_relative_to(runner.guided_commissioning_snapshot):
            raise ValueError("guided commissioning snapshot path escapes its root")
        if snapshot_path.exists():
            if (
                not snapshot_path.is_file()
                or snapshot_path.is_symlink()
                or hashlib.sha256(snapshot_path.read_bytes()).hexdigest() != record.sha256
            ):
                raise ValueError("guided commissioning snapshot identity changed")
        else:
            snapshot_path.parent.mkdir(parents=True, exist_ok=True)
            snapshot_path.write_bytes(encoded)
        if already_installed:
            continue
        result = runner.sandbox.write_bytes(record.path, encoded)
        metadata = runner.sandbox.artifact_metadata(record.path)
        runner._artifact_provenance["artifacts"][record.path] = {
            "bytes": metadata["bytes"],
            "mtime_ns": metadata["mtime_ns"],
            "generated_iteration": 0,
            "action": "guided_commissioning_input",
            "action_sha256": package.package_sha256,
            "active_claim_id": None,
            "command_argv": [],
            "capability": package.spec.capability,
            "program_path": package.spec.program_path,
            "program_sha256": next(
                (
                    item.sha256
                    for item in package.file_records
                    if item.path == package.spec.program_path
                ),
                None,
            ),
            "execution_succeeded": None,
            "execution_returncode": None,
            "execution_timed_out": None,
            "execution_workspace_exceeded": None,
            "execution_stage": None,
            "evidence_eligible": False,
            "guided_commissioning_package_sha256": package.package_sha256,
        }
        if result["sha256"] != record.sha256:
            raise RuntimeError("guided commissioning copy failed identity check")

    if not already_installed:
        runner._persist_artifact_provenance()
        atomic_write_json(runner.guided_commissioning_path, descriptor, fsync=False)


def load_artifact_provenance(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"schema_version": "0.1.0", "artifacts": {}}
    payload = json.loads(path.read_text())
    if payload.get("schema_version") != "0.1.0" or not isinstance(payload.get("artifacts"), dict):
        raise ValueError("invalid artifact provenance index")
    return payload


def persist_artifact_provenance(path: Path, provenance: dict[str, Any]) -> None:
    atomic_write_json(path, provenance, fsync=False)


def finalize_operation_provenance(
    runner: MVPRunnerProtocol,
    operation_id: str,
    status: str,
    *,
    job_id: str | None = None,
) -> None:
    """Bind provisional execution artifacts to a durable job outcome."""

    normalized_status = getattr(status, "value", status)
    if normalized_status not in {
        "queued",
        "running",
        "cancel_requested",
        "succeeded",
        "failed",
        "cancelled",
        "outcome_unknown",
    }:
        raise ValueError(f"unsupported durable job status: {normalized_status!r}")
    changed = False
    for record in runner._artifact_provenance["artifacts"].values():
        if not isinstance(record, dict) or record.get("operation_id") != operation_id:
            continue
        record["job_id"] = job_id
        record["job_status"] = normalized_status
        record["evidence_eligible"] = bool(
            normalized_status == "succeeded"
            and record.get("evidence_candidate") is True
            and record.get("execution_succeeded") is True
            and record.get("input_lineage_eligible", True) is True
            and record.get("argv_input_coverage_eligible", True) is True
        )
        changed = True
    if changed:
        runner._persist_artifact_provenance()


def load_literature_searches(path: Path, hypothesis: str) -> list[LiteratureSearchRecord]:
    if not path.exists():
        return []
    payload = json.loads(path.read_text())
    if payload.get("schema_version") != "0.1.0" or not isinstance(payload.get("searches"), list):
        raise ValueError("invalid literature search index")
    searches = [LiteratureSearchRecord.model_validate(item) for item in payload["searches"]]
    expected = hashlib.sha256(hypothesis.encode()).hexdigest()
    if any(item.hypothesis_sha256 != expected for item in searches):
        raise ValueError("literature search index belongs to another hypothesis")
    return searches


def persist_literature_searches(path: Path, searches: list[LiteratureSearchRecord]) -> None:
    atomic_write_json(
        path,
        {
            "schema_version": "0.1.0",
            "policy": {
                "required_attempt_when_available": True,
                "zero_hit_or_unavailable_satisfies_attempt": True,
                "scientific_evidence_eligible": False,
            },
            "searches": [item.model_dump(mode="json") for item in searches],
        },
        fsync=False,
    )


def literature_attempt_required(runner: MVPRunnerProtocol) -> bool:
    return (
        runner.literature_search is not None
        and not runner._literature_searches
        and not runner._literature_startup_grandfathered
    )


def enforce_literature_startup(runner: MVPRunnerProtocol, action: MVPAgentAction) -> None:
    if not runner._literature_attempt_required():
        return
    allowed_before_search = (
        MVPSearchLiteratureAction,
        MVPListSkillsAction,
        MVPReadSkillAction,
        MVPReadFileAction,
        MVPListFilesAction,
        MVPListClaimsAction,
    )
    if isinstance(action, allowed_before_search):
        return
    raise ValueError(
        "startup reconnaissance has not been attempted: call search_literature "
        "once before writing, computation, claim mutation, capability work, or "
        "finish. A completed zero-hit or provider-unavailable result satisfies "
        "this gate; finding a benchmark is not mandatory."
    )


def action_sha256(action: MVPAgentAction) -> str:
    excluded = {"input_artifacts"} if getattr(action, "input_artifacts", None) is None else None
    encoded = action.model_dump_json(exclude=excluded).encode()
    return hashlib.sha256(encoded).hexdigest()


def program_metadata(
    runner: MVPRunnerProtocol, relative: str | None
) -> tuple[str | None, str | None]:
    if relative is None:
        return None, None
    try:
        metadata = runner.sandbox.artifact_metadata(relative)
    except ValueError:
        return None, None
    return str(metadata["path"]), str(metadata["sha256"])


def _resolve_directory_input(
    metadata: dict[str, Any],
    artifacts: dict[str, Any],
    issues: list[str],
) -> ClaimInputArtifactProvenance:
    entries = list(metadata.get("entries") or ())
    child_records: list[tuple[dict[str, Any], dict[str, Any]]] = []
    directory_issues: list[str] = []
    for child in entries:
        record = artifacts.get(str(child["path"]))
        if not isinstance(record, dict):
            directory_issues.append(f"input provenance is untracked: {child['path']}")
            continue
        current = (
            record.get("bytes") == child["bytes"] and record.get("mtime_ns") == child["mtime_ns"]
        )
        if not current:
            directory_issues.append(f"input provenance is stale: {child['path']}")
        child_records.append((child, record))
        if record.get("evidence_eligible") is not True:
            directory_issues.append(f"input is not evidence eligible: {child['path']}")
    if not entries:
        directory_issues.append(f"input directory contains no regular files: {metadata['path']}")
    tracked = bool(entries) and not any(
        issue.startswith(("input provenance is untracked", "input provenance is stale"))
        for issue in directory_issues
    )
    eligible = tracked and not directory_issues
    if directory_issues:
        issues.extend(directory_issues)
    generated_iterations = [
        int(record["generated_iteration"])
        for _child, record in child_records
        if record.get("generated_iteration") is not None
    ]

    def _uniform(field: str) -> Any:
        if not child_records:
            return None
        first = child_records[0][1].get(field)
        return first if all(rec.get(field) == first for _c, rec in child_records) else None

    return ClaimInputArtifactProvenance(
        path=metadata["path"],
        sha256=metadata["sha256"],
        bytes=metadata["bytes"],
        tracked=tracked,
        evidence_eligible=eligible,
        generated_iteration=max(generated_iterations) if generated_iterations else None,
        action=_uniform("action"),
        action_sha256=_uniform("action_sha256"),
        operation_id=_uniform("operation_id"),
    )


def resolve_input_artifacts(
    runner: MVPRunnerProtocol,
    action: MVPAgentAction,
) -> tuple[tuple[ClaimInputArtifactProvenance, ...], bool, tuple[str, ...]]:
    declared = getattr(action, "input_artifacts", None)
    if not declared:
        return (), True, ()
    resolved: list[ClaimInputArtifactProvenance] = []
    issues: list[str] = []
    artifacts = runner._artifact_provenance["artifacts"]
    for item in declared:
        try:
            metadata = runner.sandbox.artifact_metadata(item.path)
        except ValueError as error:
            raise ValueError(
                f"declared input artifact {item.path!r} is unavailable: {error}"
            ) from error
        if metadata["sha256"] != item.sha256:
            raise ValueError(
                f"declared input artifact {item.path!r} changed: expected "
                f"sha256={item.sha256}, observed sha256={metadata['sha256']}"
            )
        if metadata.get("kind") == "directory":
            resolved.append(_resolve_directory_input(metadata, artifacts, issues))
            continue
        record = artifacts.get(metadata["path"])
        tracked = bool(
            isinstance(record, dict)
            and record.get("bytes") == metadata["bytes"]
            and record.get("mtime_ns") == metadata["mtime_ns"]
        )
        if not tracked or not isinstance(record, dict):
            record = {}
        argv_input_coverage_eligible, argv_input_coverage_issues = runner._argv_input_coverage(
            command_argv=tuple(record.get("command_argv") or ()),
            artifact_path=metadata["path"],
            input_artifacts_declared=bool(record.get("input_artifacts_declared", False)),
            input_artifacts=list(record.get("input_artifacts") or ()),
        )
        eligible = bool(
            tracked and record.get("evidence_eligible") is True and argv_input_coverage_eligible
        )
        if not tracked:
            issues.append(f"input provenance is untracked: {metadata['path']}")
        elif not eligible:
            issues.append(f"input is not evidence eligible: {metadata['path']}")
            issues.extend(argv_input_coverage_issues)
        resolved.append(
            ClaimInputArtifactProvenance(
                path=metadata["path"],
                sha256=metadata["sha256"],
                bytes=metadata["bytes"],
                tracked=tracked,
                evidence_eligible=eligible,
                generated_iteration=record.get("generated_iteration"),
                action=record.get("action"),
                action_sha256=record.get("action_sha256"),
                operation_id=record.get("operation_id"),
            )
        )
    return tuple(resolved), not issues, tuple(issues)


def _extract_argv_output_paths(
    command_argv: tuple[str, ...],
) -> tuple[set[Path], set[int]]:
    output_paths: set[Path] = set()
    output_value_indices: set[int] = set()
    index = 1  # argv[0] is the sealed program path
    while index < len(command_argv):
        token = command_argv[index]
        flag, separator, value = token.partition("=")
        if flag in _ARGV_OUTPUT_PATH_FLAGS:
            raw_out: str | None = None
            if separator:
                output_value_indices.add(index)
                raw_out = value
            elif index + 1 < len(command_argv):
                output_value_indices.add(index + 1)
                raw_out = command_argv[index + 1]
                index += 1
            if raw_out is not None:
                try:
                    norm_out = normalize_relative_path(raw_out, allow_root=False)
                except ValueError:
                    norm_out = None
                if norm_out is not None and norm_out != Path("."):
                    output_paths.add(norm_out)
        index += 1
    return output_paths, output_value_indices


def argv_input_coverage(
    runner: MVPRunnerProtocol,
    *,
    command_argv: tuple[str, ...],
    artifact_path: str,
    input_artifacts_declared: bool,
    input_artifacts: tuple[ClaimInputArtifactProvenance, ...] | list[dict[str, Any]],
) -> tuple[bool, tuple[str, ...]]:
    """Audit existing argv paths not covered by explicit direct inputs."""

    if not input_artifacts_declared:
        return True, ()
    declared_paths = {
        str(item.path if isinstance(item, ClaimInputArtifactProvenance) else item["path"])
        for item in input_artifacts
    }
    declared_directories = {
        Path(path) for path in declared_paths if (runner.sandbox.root / path).is_dir()
    }
    output = Path(artifact_path)
    output_paths, output_value_indices = _extract_argv_output_paths(command_argv)
    issues: list[str] = []
    for index, raw in enumerate(command_argv[1:], start=1):
        if index in output_value_indices:
            continue
        token_path = raw
        if raw.startswith("-"):
            flag, separator, value = raw.partition("=")
            if separator and value and flag not in _ARGV_OUTPUT_PATH_FLAGS:
                token_path = value
        try:
            rel_requested = normalize_relative_path(token_path, allow_root=False)
        except ValueError:
            continue
        current = runner.sandbox.root
        symlink_found = False
        try:
            for part in rel_requested.parts:
                current = current / part
                if current.is_symlink():
                    symlink_found = True
                    break
        except OSError:
            symlink_found = True
        if symlink_found:
            issues.append(f"argv workspace path traverses a symlink: {rel_requested.as_posix()}")
            continue
        try:
            candidate = runner.sandbox._path(rel_requested.as_posix(), allow_root=False)
        except ValueError:
            continue
        if not candidate.exists():
            continue
        relative = candidate.relative_to(runner.sandbox.root)
        if relative == output or relative in output.parents:
            continue
        if any(path == relative or path in relative.parents for path in output_paths):
            continue
        if any(
            relative == declared_directory or relative.is_relative_to(declared_directory)
            for declared_directory in declared_directories
        ):
            continue
        _check_uncovered_candidate(
            runner,
            candidate=candidate,
            relative=relative,
            declared_paths=declared_paths,
            declared_directories=declared_directories,
            issues=issues,
        )
    return not issues, tuple(issues)


def _check_uncovered_candidate(
    runner: MVPRunnerProtocol,
    *,
    candidate: Path,
    relative: Path,
    declared_paths: set[str],
    declared_directories: set[Path],
    issues: list[str],
) -> None:
    if candidate.is_file():
        uncovered: tuple[str, ...] = (
            () if relative.as_posix() in declared_paths else (relative.as_posix(),)
        )
    elif candidate.is_dir():
        children: list[str] = []
        unsafe_child = False
        for child in candidate.rglob("*"):
            if child.is_symlink():
                unsafe_child = True
                continue
            if child.is_file():
                children.append(child.relative_to(runner.sandbox.root).as_posix())
        uncovered = tuple(
            sorted(
                set(children)
                - declared_paths
                - {
                    child
                    for child in children
                    if any(Path(child).is_relative_to(d) for d in declared_directories)
                }
            )
        )
        if unsafe_child:
            issues.append(
                "argv workspace directory contains an undeclarable symlink: "
                f"{relative.as_posix()}"
            )
    else:
        uncovered = (relative.as_posix(),)
    if uncovered:
        preview = ", ".join(uncovered[:3])
        suffix = " ..." if len(uncovered) > 3 else ""
        issues.append(
            "argv workspace path is not covered by declared inputs: "
            f"{relative.as_posix()} ({preview}{suffix}); declare every "
            "file beneath an input directory, including sidecars, or "
            "stage a provenance-tracked flat input directory"
        )


def record_artifact_changes(
    runner: MVPRunnerProtocol,
    *,
    action: MVPAgentAction,
    iteration: int,
    before: dict[str, tuple[int, int]],
    active_claim_id: str | None = None,
    preserved_program: str | None = None,
    execution_result: dict[str, Any] | None = None,
    skill_resource: dict[str, str] | None = None,
    execution_stage: MVPCapabilityExecutionStage | None = None,
    input_artifacts: tuple[ClaimInputArtifactProvenance, ...] = (),
    input_lineage_eligible: bool = True,
    input_lineage_issues: tuple[str, ...] = (),
    authored_paths: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    after = runner.sandbox.artifact_inventory()
    changed = sorted(path for path, identity in after.items() if before.get(path) != identity)
    if not changed:
        return {"changed_artifact_count": 0, "changed_artifacts": []}
    command_argv: tuple[str, ...] = ()
    capability: str | None = None
    program_path = preserved_program
    if isinstance(action, MVPRunPythonAction):
        command_argv = action.argv
        if action.argv[0] == "-c" and preserved_program is not None:
            command_argv = ("-c", f"@{preserved_program}", *action.argv[2:])
        elif not action.argv[0].startswith("-"):
            program_path = action.argv[0]
    elif isinstance(action, MVPRunCapabilityAction):
        command_argv = action.argv
        capability = action.capability
        if not action.argv[0].startswith("-"):
            program_path = action.argv[0]
    elif isinstance(action, MVPAuthorAndRunCapabilityAction):
        command_argv = action.argv
        capability = action.capability
        program_path = action.path

    program_path, program_sha256 = runner._program_metadata(program_path)
    action_kind = action.action.value
    digest = runner._action_sha256(action)
    operation_id = getattr(runner, "_kernel_operation_id", None)
    execution_succeeded: bool | None = None
    execution_returncode: int | None = None
    execution_timed_out: bool | None = None
    execution_workspace_exceeded: bool | None = None
    if execution_result is not None:
        execution_returncode = execution_result.get("returncode")
        execution_timed_out = bool(execution_result.get("timed_out"))
        execution_workspace_exceeded = bool(execution_result.get("workspace_exceeded"))
        execution_succeeded = (
            execution_returncode == 0
            and not execution_timed_out
            and not execution_workspace_exceeded
        )
    artifacts = runner._artifact_provenance["artifacts"]
    guided_paths = {
        item.path
        for item in (
            runner.guided_commissioning.file_records
            if runner.guided_commissioning is not None
            else ()
        )
    }
    execution_action = isinstance(
        action,
        (MVPRunPythonAction, MVPRunCapabilityAction, MVPAuthorAndRunCapabilityAction),
    )
    input_artifacts_declared = bool(getattr(action, "input_artifacts", None) is not None)
    for path in changed:
        size, mtime_ns = after[path]
        if skill_resource is not None or not execution_action or path in authored_paths:
            stage_candidate = False
        elif path in guided_paths:
            stage_candidate = execution_stage == MVPCapabilityExecutionStage.EVIDENCE
        else:
            stage_candidate = execution_stage != MVPCapabilityExecutionStage.WORKBENCH
        evidence_candidate = bool(
            stage_candidate and (not execution_action or execution_succeeded is True)
        )
        argv_ok, argv_issues = runner._argv_input_coverage(
            command_argv=command_argv,
            artifact_path=path,
            input_artifacts_declared=input_artifacts_declared,
            input_artifacts=input_artifacts,
        )
        record: dict[str, Any] = {
            "bytes": size,
            "mtime_ns": mtime_ns,
            "generated_iteration": iteration,
            "action": action_kind,
            "action_sha256": digest,
            "active_claim_id": active_claim_id,
            "command_argv": list(command_argv),
            "capability": capability,
            "program_path": program_path,
            "program_sha256": program_sha256,
            "execution_succeeded": execution_succeeded,
            "execution_returncode": execution_returncode,
            "execution_timed_out": execution_timed_out,
            "execution_workspace_exceeded": execution_workspace_exceeded,
            "execution_stage": (execution_stage.value if execution_stage is not None else None),
            "operation_id": operation_id,
            "job_id": None,
            "job_status": "running" if operation_id and execution_action else None,
            "input_artifacts_declared": input_artifacts_declared,
            "input_artifacts": [item.model_dump(mode="json") for item in input_artifacts],
            "input_lineage_eligible": input_lineage_eligible,
            "input_lineage_issues": list(input_lineage_issues),
            "argv_input_coverage_eligible": argv_ok,
            "argv_input_coverage_issues": list(argv_issues),
            "evidence_candidate": evidence_candidate,
            "evidence_eligible": bool(
                evidence_candidate
                and input_lineage_eligible
                and argv_ok
                and not (operation_id and execution_action)
            ),
        }
        if skill_resource is not None:
            record["skill_resource"] = skill_resource
        artifacts[path] = record
    runner._persist_artifact_provenance()
    return {
        "changed_artifact_count": len(changed),
        "changed_artifacts": changed[:20],
        "changed_artifacts_truncated": len(changed) > 20,
    }


def evidence_provenance(
    runner: MVPRunnerProtocol,
    metadata: dict[str, Any],
) -> ClaimEvidenceProvenance:
    record = runner._artifact_provenance["artifacts"].get(metadata["path"])
    tracked = bool(
        isinstance(record, dict)
        and record.get("bytes") == metadata["bytes"]
        and record.get("mtime_ns") == metadata["mtime_ns"]
    )
    if not tracked or not isinstance(record, dict):
        record = {}
    command_argv = tuple(record.get("command_argv") or ())
    input_artifacts = tuple(record.get("input_artifacts") or ())
    argv_input_coverage_eligible, argv_input_coverage_issues = runner._argv_input_coverage(
        command_argv=command_argv,
        artifact_path=metadata["path"],
        input_artifacts_declared=bool(record.get("input_artifacts_declared", False)),
        input_artifacts=list(input_artifacts),
    )
    return ClaimEvidenceProvenance(
        sha256=metadata["sha256"],
        bytes=metadata["bytes"],
        tracked=tracked,
        generated_iteration=record.get("generated_iteration"),
        action=record.get("action"),
        action_sha256=record.get("action_sha256"),
        command_argv=command_argv,
        capability=record.get("capability"),
        program_path=record.get("program_path"),
        program_sha256=record.get("program_sha256"),
        execution_succeeded=record.get("execution_succeeded"),
        execution_returncode=record.get("execution_returncode"),
        execution_timed_out=record.get("execution_timed_out"),
        execution_workspace_exceeded=record.get("execution_workspace_exceeded"),
        execution_stage=record.get("execution_stage"),
        operation_id=record.get("operation_id"),
        job_id=record.get("job_id"),
        job_status=record.get("job_status"),
        input_artifacts_declared=bool(record.get("input_artifacts_declared", False)),
        input_artifacts=input_artifacts,
        input_lineage_eligible=bool(record.get("input_lineage_eligible", True)),
        input_lineage_issues=tuple(record.get("input_lineage_issues") or ()),
        argv_input_coverage_eligible=argv_input_coverage_eligible,
        argv_input_coverage_issues=argv_input_coverage_issues,
        evidence_eligible=bool(
            record.get("evidence_eligible", True) and argv_input_coverage_eligible
        ),
    )
