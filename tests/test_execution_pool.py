"""Real numerical workers: placement, queues, replay, recovery and artifact integrity."""

import base64
import json
import os
import signal
import time
from pathlib import Path

import pytest

from conjecture_solver.execution_pool import MachineRegistry, WorkerUnavailable, dispatch
from conjecture_solver.execution_worker import Worker
from conjecture_solver.research_service import ResearchService
from conjecture_solver.worker_protocol import Experiment, Machine, checksum, fingerprint, load
from tests._execution_pool_helpers import (
    cleanup_study_workers,
    clone_registry_from_template,
    create_prepared_pool_template,
    finish,
    study,
)


@pytest.fixture(scope="session")
def _prepared_pool_template(tmp_path_factory):
    return create_prepared_pool_template(tmp_path_factory)


@pytest.fixture
def registry(tmp_path, _prepared_pool_template):
    result = clone_registry_from_template(tmp_path, _prepared_pool_template)
    try:
        yield result
    finally:
        cleanup_study_workers(tmp_path)


def test_parallel_placement_retry_identity_and_central_artifacts(tmp_path, registry):
    # Give parallel sandboxed workers a wide overlap window under busy 2-vCPU CI runners.
    script = (
        "import json, time\n"
        "from pathlib import Path\n"
        "time.sleep(1.8)\n"
        "Path('result.json').write_text(json.dumps({'value': 4}))\n"
    )
    service = study(tmp_path, registry, script)
    first = service.run("calc.py", outputs=["result.json"], key="first", stage="exploration")
    second = service.run("calc.py", outputs=["result.json"], key="second", stage="exploration")
    assert first["machine"] != second["machine"]
    assert (
        service.run("calc.py", outputs=["result.json"], key="first", stage="exploration")["id"]
        == first["id"]
    )
    results = finish(service, [first["id"], second["id"]])
    assert all(r["status"] == "succeeded" for r in results), results
    assert max(r["started_at"] for r in results) < min(r["finished_at"] for r in results)
    for record in results:
        path = service.root / "experiments" / record["id"] / "workspace/result.json"
        assert checksum(path) == record["artifacts"]["result.json"]["sha256"]
        assert json.loads(path.read_text())["value"] == 4
        assert record["scientific_status"] == "unreviewed"
        assert record["remote_job"].startswith("job_")


def test_capacity_queues_jobs_without_oversubscription(tmp_path, registry):
    service = study(
        tmp_path,
        registry,
        "import time\nfrom pathlib import Path\ntime.sleep(0.4)\n"
        "Path('result.json').write_text('{\"value\":4}')\n",
    )
    ids = [
        service.run(
            "calc.py", outputs=["result.json"], machine="node-a", stage="exploration", key=str(i)
        )["id"]
        for i in range(2)
    ]
    results = finish(service, ids)
    assert all(r["status"] == "succeeded" for r in results)
    early, late = sorted(results, key=lambda r: r["started_at"])
    assert late["started_at"] >= early["finished_at"]


def test_coordinator_process_restart_reattaches_existing_remote_job(tmp_path, registry):
    service = study(
        tmp_path,
        registry,
        "import time,uuid\nfrom pathlib import Path\ntime.sleep(1.2)\n"
        "Path('result.json').write_text('{\"value\":4}')\n",
    )
    receipt = service.run("calc.py", outputs=["result.json"], machine="node-a", stage="exploration")
    deadline = time.time() + 20
    while time.time() < deadline:
        record = service._read("experiments", receipt["id"])
        if record.get("remote_job") and record.get("status") == "running":
            break
        time.sleep(0.02)
    assert record.get("remote_job")
    job = record["remote_job"]
    remote = registry.worker_status("node-a")
    assert sum(r["id"] == job for r in remote["jobs"]) == 1
    os.killpg(record["worker_identity"]["pid"], signal.SIGKILL)
    reopened = ResearchService(service.root)
    final = finish(reopened, [receipt["id"]])[0]
    assert final["status"] == "succeeded", final
    assert final["remote_job"] == job
    assert sum(r["id"] == job for r in registry.worker_status("node-a")["jobs"]) == 1


def test_lost_submit_response_reconnects_without_duplicate(tmp_path, registry, monkeypatch):
    service = study(
        tmp_path,
        registry,
        "from pathlib import Path\nPath('result.json').write_text('{\"value\":4}')\n",
    )
    monkeypatch.setattr(service, "_spawn_experiment", lambda record: None)
    receipt = service.run("calc.py", outputs=["result.json"], machine="node-a", stage="exploration")
    from conjecture_solver.execution_pool import Transport

    original = Transport.call
    lost = []

    def interrupted(self, method, **kwargs):
        result = original(self, method, **kwargs)
        if method == "submit" and not lost:
            lost.append(result["id"])
            raise WorkerUnavailable("Controlled lost submission response")
        return result

    monkeypatch.setattr(Transport, "call", interrupted)
    dispatch(service, receipt)
    final = service._read("experiments", receipt["id"])
    assert final["status"] == "succeeded"
    assert final["remote_job"] == lost[0]
    assert len(registry.worker_status("node-a")["jobs"]) == 1


def test_large_undeclared_arrays_stay_remote_and_fetch_checks_integrity(tmp_path, registry):
    service = study(
        tmp_path,
        registry,
        "from pathlib import Path\nPath('array.bin').write_bytes(b'x'*500000)\n"
        "Path('result.json').write_text('{\"value\":4}')\n",
    )
    receipt = service.run("calc.py", outputs=["result.json"], machine="node-a", stage="exploration")
    final = finish(service, [receipt["id"]])[0]
    destination = service.root / "experiments" / final["id"] / "workspace/array.bin"
    assert "array.bin" in final["remote_artifacts"] and not destination.exists()
    source = (
        Path(registry.machine("node-a").root) / "jobs" / final["remote_job"] / "workspace/array.bin"
    )
    source.write_bytes(b"y" * 500000)
    with pytest.raises(ValueError, match="SHA256"):
        service.fetch_remote(final["id"], "array.bin")
    assert not destination.exists()
    source.write_bytes(b"x" * 500000)
    imported = service.fetch_remote(final["id"], "array.bin")
    assert checksum(destination) == imported["sha256"]
    assert service.fetch_remote(final["id"], "array.bin") == imported


def test_worker_protocol_rejects_changed_requests_and_unsafe_chunks(tmp_path, registry):
    worker = Worker(registry.machine("node-a").root)
    probe = registry.public("node-a")["probe"]
    body = {
        "id": "job_" + "a" * 40,
        "binding": {
            "source": "calc.py",
            "args": [],
            "inputs": {"calc.py": fingerprint("source")},
            "capability": None,
            "runtime_sha256": None,
        },
        "outputs": ["result.json"],
        "deadline": time.time() + 120,
        "timeout": 30,
        "config_sha256": probe["config_sha256"],
        "worker_id": probe["worker_id"],
    }
    record = worker.create(body)
    assert worker.create(body) == record
    with pytest.raises(ValueError, match="different request"):
        worker.create(body | {"timeout": 31})
    with pytest.raises(ValueError, match="declared"):
        worker.stage(record["id"], "../escape", 0, "")
    with pytest.raises(ValueError, match="hash mismatch"):
        worker.stage(record["id"], "calc.py", 0, base64.b64encode(b"wrong").decode(), True)
    with pytest.raises(ValueError):
        Experiment.model_validate(body | {"outputs": ["/absolute"]})
    with pytest.raises(ValueError):
        Machine.model_validate({"id": "node", "host": "-oProxyCommand=evil", "root": "/tmp/node"})


def test_cancel_before_submit_is_durable_and_never_launches(tmp_path, registry):
    worker = Worker(registry.machine("node-a").root)
    job = "job_" + "b" * 40
    assert worker.cancel(job)["status"] == "cancelled"
    assert worker.status(job)["status"] == "cancelled"
    assert not (worker.directory(job) / "workspace").exists()


def test_passwords_remain_private_and_outside_public_metadata(tmp_path):
    registry = MachineRegistry(tmp_path)
    public = registry.save(
        {
            "id": "example",
            "host": "example.invalid",
            "root": "/tmp/worker",
            "password": "only-a-fixture-password",
        }
    )
    assert public["has_password"]
    assert "only-a-fixture-password" not in json.dumps(registry.catalogue())
    private = tmp_path / ".private/example.json"
    assert private.stat().st_mode & 0o777 == 0o600
    assert load(private)["password"] == "only-a-fixture-password"


def test_alternative_profiles_cannot_double_count_ssh_capacity(tmp_path):
    registry = MachineRegistry(tmp_path)
    for identifier, backend in [("traced", "proot-cooperative"), ("native", "process-cooperative")]:
        registry.save(
            {
                "id": identifier,
                "host": "example.invalid",
                "root": f"/tmp/{identifier}",
                "config": {"execution_backend": backend},
            }
        )
    with pytest.raises(ValueError, match="one execution profile per SSH endpoint"):
        registry.freeze(["traced", "native"])


def test_active_alternative_ssh_profile_blocks_new_reservation(tmp_path, monkeypatch):
    from conjecture_solver.execution_pool import select_worker
    from conjecture_solver.worker_protocol import put

    registry = MachineRegistry(tmp_path)
    for identifier in ["traced", "native"]:
        registry.save({"id": identifier, "host": "example.invalid", "root": f"/tmp/{identifier}"})
    receipt = tmp_path / "receipt.json"
    put(receipt, {"status": "running"})
    put(
        tmp_path / "allocations.json",
        {
            "old-job": {
                "machine": "traced",
                "receipt": str(receipt),
                "created_at": time.time(),
                "deadline": time.time() + 60,
            }
        },
    )
    pool = {
        "registry": str(tmp_path),
        "capabilities": {},
        "workers": {"native": {"profile": registry.machine("native").model_dump(mode="json")}},
    }
    with pytest.raises(ValueError, match="active.*profile|profile.*active"):
        select_worker(pool, None, "native", {"cpus": 1, "memory_mb": 1024})
    put(receipt, {"status": "succeeded"})

    class IdleTransport:
        def call(self, *_args, **_kwargs):
            return {"jobs": []}

    monkeypatch.setattr(MachineRegistry, "transport", lambda *_args, **_kwargs: IdleTransport())
    assert select_worker(pool, None, "native", {"cpus": 1, "memory_mb": 1024})[0] == "native"
