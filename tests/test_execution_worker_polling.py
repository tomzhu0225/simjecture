"""Receipt-only harness tests; these do not claim numerical sandbox execution."""

import json
import time

import pytest

from conjecture_solver import execution_worker
from conjecture_solver.execution_worker import Worker
from conjecture_solver.worker_protocol import WorkerConfig, load, private_put


def receipt(worker, index, status="succeeded", **values):
    identifier = f"job_{index:040x}"
    record = {"id": identifier, "status": status, "deadline": time.time() + 60, **values}
    directory = worker.directory(identifier)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "state.json").write_text(json.dumps(record))
    return record


def test_targeted_status_reads_one_receipt_independent_of_history(tmp_path, monkeypatch):
    worker = Worker(tmp_path)
    for index in range(100):
        receipt(worker, index)
    target = receipt(worker, 100, "staging", deadline=time.time() - 1)
    reads = []

    def counted(path):
        reads.append(path)
        return load(path)

    monkeypatch.setattr(execution_worker, "load", counted)
    result = worker.status(target["id"])
    assert result["status"] == "timed_out"
    assert reads == [worker.directory(target["id"]) / "state.json"]
    assert load(reads[0]) == result


def test_aggregate_status_reconciles_each_receipt_once(tmp_path, monkeypatch):
    worker = Worker(tmp_path)
    private_put(worker.root / "config.json", WorkerConfig().model_dump())
    expired = receipt(worker, 1, "staging", deadline=time.time() - 1)
    receipt(worker, 2)
    reads = []

    def counted(path):
        reads.append(path)
        return load(path)

    monkeypatch.setattr(execution_worker, "load", counted)
    result = worker.status()
    assert result["total_jobs"] == 2
    assert next(r for r in result["jobs"] if r["id"] == expired["id"])["status"] == "timed_out"
    assert len([p for p in reads if p.name == "state.json"]) == 2


@pytest.mark.parametrize("reason,terminal", [("operator", "cancelled"), ("deadline", "timed_out")])
def test_targeted_status_confirms_finished_cancellation(tmp_path, reason, terminal):
    worker = Worker(tmp_path)
    record = receipt(worker, 1, "cancelling", cancellation_reason=reason, cancellation_processes=[])
    result = worker.status(record["id"])
    assert result["status"] == terminal
    assert result["cancellation_confirmed"]


def test_targeted_status_does_not_require_worker_configuration(tmp_path):
    worker = Worker(tmp_path)
    identifier = "job_" + "a" * 40
    assert worker.status(identifier) == {"id": identifier, "status": "not_found"}


@pytest.mark.parametrize("stale_status", ["staging", "running", "cancelling", "active"])
def test_create_reclaims_stale_queue_slots_and_preserves_active_capacity(
    tmp_path, monkeypatch, stale_status
):
    import os

    import conjecture_solver.research_service as research_service
    from conjecture_solver.mvp_launch import read_process_identity
    from conjecture_solver.worker_protocol import fingerprint

    worker = Worker(tmp_path)
    config = WorkerConfig().model_dump(mode="json")
    private_put(worker.root / "config.json", config)
    fsync_calls = []
    monkeypatch.setattr(research_service.os, "fsync", fsync_calls.append)
    process = read_process_identity(os.getpid()).model_dump(mode="json")
    monkeypatch.setattr(
        "conjecture_solver.mvp_launch.process_identity_matches", lambda identity: False
    )
    for index in range(256):
        receipt(
            worker,
            index,
            "staging" if stale_status == "active" else stale_status,
            deadline=time.time() + (60 if stale_status == "active" else -1),
            process=None if stale_status == "active" else process,
            cancellation_reason="operator",
            cancellation_processes=[],
        )
    identifier = "job_" + "f" * 40
    assert worker.status(identifier)["status"] == "not_found"
    specification = {
        "id": identifier,
        "binding": {
            "source": "calc.py",
            "inputs": {"calc.py": "a" * 64},
            "args": [],
        },
        "outputs": ["result.json"],
        "deadline": time.time() + 60,
        "timeout": 30,
        "config_sha256": fingerprint(config),
    }
    if stale_status == "active":
        with pytest.raises(ValueError, match="queue is full"):
            worker.create(specification)
        assert len(worker.jobs()) == 256
        return
    result = worker.create(specification)
    assert result["status"] == "staging"
    assert sum(record["status"] == "staging" for record in worker.jobs()) == 1
    assert len(fsync_calls) >= 256
