"""Durable local subprocess scheduler for WarpX run packages."""

from __future__ import annotations

import fcntl
import json
import re
import subprocess
from pathlib import Path

from ._hashing import _canonical_json, _sha256_text
from .base import JobReference, JobState, JobStatus, RawResult, RunPackage
from .warpx_models import WarpXExecutionProfile, WarpXPairSummary


class SubprocessWarpXScheduler:
    """Durable local runner contract used by qualification and site wrappers.

    The configured command receives ``--package``, ``--result`` and
    ``--work-directory``.  It must write one ``WarpXPairSummary`` JSON object.
    The scheduler is synchronous for now, but job identity and state are stored
    on disk so controller restarts reattach instead of creating a second run.
    """

    def __init__(
        self,
        *,
        work_root: Path,
        command: tuple[str, ...],
        profile: WarpXExecutionProfile,
        timeout_seconds: float = 3600.0,
    ) -> None:
        if not command:
            raise ValueError("runner command cannot be empty")
        self.work_root = Path(work_root).resolve()
        self.command = command
        self.profile = profile
        self.timeout_seconds = timeout_seconds

    def _job_id(self, run: RunPackage, idempotency_key: str) -> str:
        identity = _sha256_text(f"{run.package_hash}:{idempotency_key}")
        return f"warpx-{identity[:20]}"

    def _job_dir(self, job_id: str) -> Path:
        if not isinstance(job_id, str) or re.fullmatch(r"warpx-[0-9a-f]{20}", job_id) is None:
            raise ValueError(f"invalid WarpX job identifier: {job_id!r}")
        work_root = self.work_root.resolve()
        candidate = work_root / job_id
        if candidate.is_symlink():
            raise ValueError(f"WarpX job directory must not be a symlink: {job_id!r}")
        resolved = candidate.resolve()
        if resolved.parent != work_root:
            raise ValueError(f"WarpX job directory escapes work root: {job_id!r}")
        return resolved

    @staticmethod
    def _archive_interrupted_outputs(job_dir: Path) -> None:
        """Preserve partial outputs before replaying a controller-orphaned job."""

        for name in ("execution", "pair_summary.json", "pair_summary.json.tmp"):
            source = job_dir / name
            if not source.exists():
                continue
            ordinal = 1
            while (job_dir / f"interrupted_{ordinal}_{name}").exists():
                ordinal += 1
            source.rename(job_dir / f"interrupted_{ordinal}_{name}")

    def _commit_summary(
        self,
        *,
        job_id: str,
        run: RunPackage,
        summary: WarpXPairSummary,
        raw_path: Path,
        status_path: Path,
    ) -> None:
        result_payload = {
            "experiment_id": run.experiment_id,
            "run_package_hash": run.package_hash,
            "physical": run.payload["physical"],
            "numerical": run.payload["numerical"],
            "execution_profile": self.profile.model_dump(mode="json"),
            "pair_summary": summary.model_dump(mode="json"),
        }
        result_hash = _sha256_text(_canonical_json(result_payload))
        raw = RawResult(
            job_id=job_id,
            payload=result_payload,
            artifact_hashes=(result_hash,),
        )
        raw_path.write_text(raw.model_dump_json(indent=2) + "\n")
        status_path.write_text(
            json.dumps(
                {
                    "state": JobState.COMPLETED.value,
                    "package_hash": run.package_hash,
                    "detail": "runner produced a schema-valid pair summary",
                },
                indent=2,
                sort_keys=True,
            )
            + "\n"
        )

    def submit(self, run: RunPackage, *, idempotency_key: str) -> JobReference:
        job_id = self._job_id(run, idempotency_key)
        job_dir = self._job_dir(job_id)
        job_dir.mkdir(parents=True, exist_ok=True)
        status_path = job_dir / "status.json"
        raw_path = job_dir / "raw_result.json"
        result_path = job_dir / "pair_summary.json"
        lock_path = job_dir / "dispatch.lock"
        with lock_path.open("a+") as dispatch_lock:
            # The runner inherits this descriptor. After an accidental
            # controller stop, another controller waits for the still-running
            # child, then commits its completed result or safely replays it.
            fcntl.flock(dispatch_lock.fileno(), fcntl.LOCK_EX)
            if status_path.exists():
                status = json.loads(status_path.read_text())
                if status["package_hash"] != run.package_hash:
                    raise ValueError("stored job has a different run-package hash")
                if status["state"] in {JobState.COMPLETED.value, JobState.FAILED.value}:
                    return JobReference(
                        job_id=job_id,
                        experiment_id=run.experiment_id,
                        idempotency_key=idempotency_key,
                    )
                if result_path.exists():
                    try:
                        orphaned_summary = WarpXPairSummary.model_validate_json(
                            result_path.read_text()
                        )
                    except ValueError:
                        pass
                    else:
                        self._commit_summary(
                            job_id=job_id,
                            run=run,
                            summary=orphaned_summary,
                            raw_path=raw_path,
                            status_path=status_path,
                        )
                        return JobReference(
                            job_id=job_id,
                            experiment_id=run.experiment_id,
                            idempotency_key=idempotency_key,
                        )
                self._archive_interrupted_outputs(job_dir)

            package_path = job_dir / "run_package.json"
            package_path.write_text(run.model_dump_json(indent=2) + "\n")
            status_path.write_text(
                json.dumps(
                    {
                        "state": JobState.RUNNING.value,
                        "package_hash": run.package_hash,
                        "detail": "local subprocess owns the durable dispatch lock",
                    },
                    indent=2,
                    sort_keys=True,
                )
                + "\n"
            )
            command = (
                *self.command,
                "--package",
                str(package_path),
                "--result",
                str(result_path),
                "--work-directory",
                str(job_dir),
            )
            try:
                completed = subprocess.run(
                    command,
                    cwd=job_dir,
                    capture_output=True,
                    text=True,
                    timeout=self.timeout_seconds,
                    check=False,
                    pass_fds=(dispatch_lock.fileno(),),
                )
            except (OSError, subprocess.TimeoutExpired) as error:
                detail = f"{type(error).__name__}: {error}"
                status_path.write_text(
                    json.dumps(
                        {
                            "state": JobState.FAILED.value,
                            "package_hash": run.package_hash,
                            "detail": detail,
                        },
                        indent=2,
                        sort_keys=True,
                    )
                    + "\n"
                )
            else:
                if completed.returncode != 0 or not result_path.exists():
                    detail = (
                        f"runner exit={completed.returncode}; stderr={completed.stderr[-4000:]}"
                    )
                    status_path.write_text(
                        json.dumps(
                            {
                                "state": JobState.FAILED.value,
                                "package_hash": run.package_hash,
                                "detail": detail,
                            },
                            indent=2,
                            sort_keys=True,
                        )
                        + "\n"
                    )
                else:
                    try:
                        summary = WarpXPairSummary.model_validate_json(result_path.read_text())
                    except ValueError as error:
                        status_path.write_text(
                            json.dumps(
                                {
                                    "state": JobState.FAILED.value,
                                    "package_hash": run.package_hash,
                                    "detail": f"runner result failed schema validation: {error}",
                                },
                                indent=2,
                                sort_keys=True,
                            )
                            + "\n"
                        )
                    else:
                        self._commit_summary(
                            job_id=job_id,
                            run=run,
                            summary=summary,
                            raw_path=raw_path,
                            status_path=status_path,
                        )
        return JobReference(
            job_id=job_id,
            experiment_id=run.experiment_id,
            idempotency_key=idempotency_key,
        )

    def monitor(self, job: JobReference) -> JobStatus:
        status_path = self._job_dir(job.job_id) / "status.json"
        if not status_path.exists():
            return JobStatus(job_id=job.job_id, state=JobState.UNKNOWN)
        payload = json.loads(status_path.read_text())
        return JobStatus(
            job_id=job.job_id,
            state=JobState(payload["state"]),
            detail=str(payload.get("detail", "")),
        )

    def retrieve(self, job: JobReference) -> RawResult:
        path = self._job_dir(job.job_id) / "raw_result.json"
        if not path.exists():
            raise LookupError(f"WarpX job {job.job_id} has no completed result")
        result = RawResult.model_validate_json(path.read_text())
        if result.job_id != job.job_id or result.payload.get("experiment_id") != job.experiment_id:
            raise ValueError("stored WarpX result identity does not match the job reference")
        return result

    def cancel(self, job: JobReference) -> JobStatus:
        status = self.monitor(job)
        if status.state in {JobState.COMPLETED, JobState.FAILED, JobState.UNKNOWN}:
            return status
        return JobStatus(
            job_id=job.job_id,
            state=JobState.UNKNOWN,
            detail="the synchronous local runner cannot be safely cancelled cross-process",
        )
