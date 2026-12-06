"""Real numerical worker operations: native analysis, cancel, timeout, GPU, and monitor tests."""

from __future__ import annotations

import copy
import json
import os
import sys
import time

import pytest

from conjecture_solver.execution import probe_execution_backend
from conjecture_solver.execution_pool import MachineRegistry
from conjecture_solver.execution_worker import Worker
from conjecture_solver.research_service import ResearchService
from conjecture_solver.worker_protocol import checksum, load, private_put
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


def test_native_worker_analysis_preserves_frozen_inputs_and_receipt(tmp_path):
    if not probe_execution_backend("process-cooperative")["available"]:
        pytest.skip("Needs an unprivileged native process worker")
    registry = MachineRegistry(tmp_path / "registry")
    registry.save(
        {
            "id": "native",
            "kind": "local",
            "root": str(tmp_path / "native"),
            "python": sys.executable,
            "config": {
                "cpus": 2,
                "memory_mb": 2048,
                "execution_backend": "process-cooperative",
            },
        }
    )
    registry.prepare("native")
    service = ResearchService.create(
        tmp_path / "study",
        "Native analysis receipt",
        execution_pool=registry.freeze(["native"]),
        artifact_policy="eager",
    )
    (service.work / "input.json").write_text('{"value": 21}')
    (service.work / "calc.py").write_text(
        "import json,os\nfrom pathlib import Path\n"
        "assert Path(os.environ['SIMJECTURE_MPI_HELPER']).is_file()\n"
        "assert os.environ['SIMJECTURE_EXECUTION_BACKEND']=='process-cooperative'\n"
        "assert int(os.environ['SIMJECTURE_CPU_SLOTS'])==2\n"
        "Path('result.json').write_text(json.dumps({'value':json.loads("
        "Path('input.json').read_text())['value']*2}))\n"
    )
    receipt = service.analyze(
        "calc.py",
        inputs=["input.json"],
        outputs=["result.json"],
        resources={"cpus": 2, "memory_mb": 1024},
    )
    result = finish(service, [receipt["id"]])[0]
    assert result["status"] == "succeeded", result
    assert result["stage"] == "exploration"
    assert result["execution"]["isolation_backend"] == "process-cooperative"
    output = service.root / "experiments" / result["id"] / "workspace/result.json"
    assert json.loads(output.read_text())["value"] == 42
    assert checksum(output) == result["artifacts"]["result.json"]["sha256"]


def test_running_cancel_stops_descendants_before_releasing_resources(tmp_path, registry):
    service = study(
        tmp_path,
        registry,
        "import subprocess,sys,time\nfrom pathlib import Path\n"
        "subprocess.Popen([sys.executable,'-c',"
        '"import signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);time.sleep(60)"])\n'
        "Path('started.txt').write_text('ready')\ntime.sleep(60)\n",
    )
    receipt = service.run("calc.py", outputs=["result.json"], machine="node-a", stage="exploration")
    worker = Worker(registry.machine("node-a").root)
    from conjecture_solver.execution_pool import job_identifier
    from conjecture_solver.mvp_launch import ProcessIdentity, process_identity_matches

    job = job_identifier(service, receipt)
    deadline = time.time() + 20
    import psutil

    while time.time() < deadline:
        current = worker.status(job)
        if current.get("process"):
            owner = psutil.Process(current["process"]["pid"])
            if any(
                "-c" in child.cmdline() and any("signal.signal" in arg for arg in child.cmdline())
                for child in owner.children(recursive=True)
            ):
                break
        time.sleep(0.02)
    else:
        pytest.fail("Bounded worker never started its subprocess")
    service.cancel_active()
    record = worker.status(job)
    # Cancellation keeps the reservation while partial artifacts are harvested.
    deadline = time.time() + 10
    while record["status"] == "cancelling" and time.time() < deadline:
        assert not record["cancellation_confirmed"]
        time.sleep(0.02)
        record = worker.status(job)
    assert record["status"] == "cancelled", record
    assert record["cancellation_confirmed"]
    assert len(record["cancellation_processes"]) >= 2
    assert not any(
        process_identity_matches(ProcessIdentity.model_validate(p))
        for p in record["cancellation_processes"]
    )
    assert finish(service, [receipt["id"]])[0]["status"] == "cancelled"


def test_worker_command_timeout_and_queue_deadline_are_terminal(tmp_path, registry):
    service = study(tmp_path, registry, "import time\ntime.sleep(30)\n")
    receipt = service.run(
        "calc.py", outputs=["result.json"], machine="node-a", stage="exploration", timeout=0.5
    )
    result = finish(service, [receipt["id"]])[0]
    assert result["status"] == "timed_out", result
    assert result["execution"]["timed_out"]
    worker = Worker(registry.machine("node-a").root)
    # No detached process is needed to test expiry while awaiting resources.
    from conjecture_solver.worker_protocol import put

    job = "job_" + "c" * 40
    path = worker.directory(job)
    path.mkdir()
    put(
        path / "state.json",
        {
            "id": job,
            "status": "queued",
            "deadline": time.time() - 1,
            "resources": {"cpus": 1, "memory_mb": 1024, "gpus": 0},
        },
    )
    record, reserved = worker._reserve(job)
    assert record["status"] == "timed_out" and not reserved


def test_gpu_reservations_are_distinct_and_not_released_while_cancelling(tmp_path):
    from conjecture_solver.worker_protocol import WorkerConfig, put

    worker = Worker(tmp_path)
    private_put(
        tmp_path / "config.json",
        WorkerConfig(cpus=4, memory_mb=4096, max_jobs=3, gpu_ids=["0", "1"]).model_dump(),
    )
    for index in range(3):
        job = "job_" + str(index) * 40
        directory = worker.directory(job)
        directory.mkdir(parents=True)
        put(
            directory / "state.json",
            {
                "id": job,
                "status": "queued",
                "deadline": time.time() + 60,
                "resources": {"cpus": 1, "memory_mb": 1024, "gpus": 1},
            },
        )
    first, second, third = ("job_" + str(i) * 40 for i in range(3))
    assert worker._reserve(first)[0]["assigned_gpu_ids"] == ["0"]
    assert worker._reserve(second)[0]["assigned_gpu_ids"] == ["1"]
    assert not worker._reserve(third)[1]
    from conjecture_solver.mvp_launch import read_process_identity

    record = worker.status(first)
    record.update(
        status="cancelling",
        cancellation_reason="operator",
        cancellation_processes=[read_process_identity(os.getpid()).model_dump()],
    )
    put(worker.directory(first) / "state.json", record)
    assert not worker._reserve(third)[1]
    record.update(status="cancelled")
    put(worker.directory(first) / "state.json", record)
    assert worker._reserve(third)[0]["assigned_gpu_ids"] == ["0"]


def test_frozen_worker_identity_and_code_cannot_silently_change(tmp_path, registry):
    service = study(tmp_path, registry)
    worker = Worker(registry.machine("node-a").root)
    monkey_record = {
        "id": "exp_" + "d" * 24,
        "machine": "node-a",
        "binding": service._binding("calc.py", [], [], None),
        "outputs": ["result.json"],
        "timeout": 5,
        "workspace_limit_bytes": 1024**2,
        "resources": {"cpus": 1, "memory_mb": 1024, "gpus": 0},
    }
    from conjecture_solver.execution_pool import _specification

    spec = _specification(service, monkey_record)
    with pytest.raises(ValueError, match="identity differs"):
        worker.create(spec | {"worker_id": "0" * 32})
    with pytest.raises(ValueError, match="code changed"):
        worker.create(spec | {"worker_code_sha256": "0" * 64})
    link = worker.directory(spec["id"])
    link.symlink_to(tmp_path)
    with pytest.raises(ValueError, match="symlinks"):
        worker.create(spec)


def test_running_pool_blocks_routing_changes_but_allows_authentication_renewal(tmp_path, registry):
    service = study(tmp_path, registry)
    service._spawn_experiment = lambda record: None
    service.run("calc.py", outputs=["result.json"], machine="node-a", stage="exploration")
    machine = registry.machine("node-a").model_dump(mode="json")
    with pytest.raises(ValueError, match="Drain active studies"):
        registry.save(machine | {"root": str(tmp_path / "replacement")})
    registry.save(machine | {"password": "fixture-renewed-password"})
    assert registry.public("node-a")["has_password"]
    with pytest.raises(ValueError, match="pool is immutable"):
        ResearchService.create(service.root, service.manifest["hypothesis"], execution_pool={})


def test_read_only_instrument_source_is_bounded_and_traversal_is_rejected(tmp_path):
    from conjecture_solver.worker_protocol import WorkerConfig

    runtime = tmp_path / "runtime"
    (runtime / "bin").mkdir(parents=True)
    (runtime / "bin/python").write_text("#!/bin/sh\nexit 0\n")
    (runtime / "bin/python").chmod(0o755)
    (runtime / "source.F90").write_text("! source\n" * 100)
    caps = tmp_path / "capabilities"
    caps.mkdir()
    (caps / "example.json").write_text(
        json.dumps(
            {
                "manifest": {
                    "name": "example",
                    "version": "1",
                    "description": "fixture",
                    "skill": "python-tool",
                    "executable_kind": "python",
                },
                "runtime_root": str(runtime),
                "executable": "bin/python",
            }
        )
    )
    worker = Worker(tmp_path / "worker")
    private_put(worker.root / "config.json", WorkerConfig(capabilities=[str(caps)]).model_dump())
    content = worker.read_instrument("example", path="source.F90", max_bytes=16)
    assert len(content["content"].encode()) == 16 and content["truncated"]
    assert (runtime / "source.F90").read_text() == "! source\n" * 100
    with pytest.raises(ValueError, match="relative"):
        worker.read_instrument("example", path="../secret")
    with pytest.raises(ValueError, match="registered"):
        worker.read_instrument("example", root="/etc")


def test_process_identity_recovers_briefly_empty_cmdline(monkeypatch):
    import conjecture_solver.mvp_launch as launch

    original = launch._read_process_argv(os.getpid())
    replies = iter([None, None, original])
    monkeypatch.setattr(launch, "_read_process_argv", lambda pid: next(replies))
    assert launch.read_process_identity(os.getpid()).argv == original


def test_generated_agent_client_exposes_worker_controls_through_real_rpc(tmp_path, registry):
    import argparse
    import runpy

    from conjecture_solver.research_supervisor import ResearchSupervisor

    service = study(
        tmp_path,
        registry,
        "from pathlib import Path\nPath('array.bin').write_bytes(b'x'*500000)\n"
        "Path('result.json').write_text('{\"value\":4}')\n",
    )
    instructions = tmp_path / "instructions.txt"
    instructions.write_text("Commission the selected pool and retain recorded results.")
    ResearchSupervisor(
        argparse.Namespace(
            campaign=service.root,
            state_dir=service.root / "supervisor",
            instructions_file=instructions,
            wall_seconds=120,
            turn_seconds=10,
            backend="codex-glm",
            executable="unused",
            model="unused",
            judge_model="unused",
        )
    )
    client = runpy.run_path(str(service.work / "lab.py"))["lab"]
    assert set(client.machines()) == {"node-a", "node-b"}
    receipt = client.run("calc.py", outputs=["result.json"], machine="node-b", stage="exploration")
    assert finish(service, [receipt["id"]])[0]["status"] == "succeeded"
    fetched = client.fetch_remote(experiment=receipt["id"], path="array.bin")
    assert checksum(fetched["path"]) == fetched["sha256"]
    with pytest.raises(RuntimeError, match="machine-scoped"):
        client.read_instrument("missing-alias")
    from conjecture_solver.study_status import status_line, study_status

    snapshot = study_status(service.root)
    assert snapshot["execution_backend"] == "worker-pool"
    snapshot["experiments"][0].update(status="running", transport_status="unreachable")
    line = status_line(snapshot)
    assert "workers node-b:1" in line and "SSH unreachable node-b" in line


def test_monitor_placement_rejects_legacy_worker_before_recording_and_uses_new_worker(
    tmp_path, registry
):
    pool = copy.deepcopy(registry._cloned_pool)
    pool["workers"]["node-a"]["probe"].pop("features")
    service = ResearchService.create(
        tmp_path / "monitor-study",
        "Live monitor compatibility",
        execution_pool=pool,
        wall_seconds=60,
    )
    (service.work / "calc.py").write_text(
        "from pathlib import Path\nPath('result.json').write_text('{\"value\":4}')\n"
    )
    options = dict(
        outputs=["result.json"],
        stage="exploration",
        monitor={"path": "result.json", "target": 10.0},
    )
    before = load(registry.root / "allocations.json")
    with pytest.raises(ValueError, match="do not support live monitoring"):
        service.run("calc.py", machine="node-a", **options)
    assert not service._all("experiments")
    assert load(registry.root / "allocations.json") == before
    r = service.run("calc.py", **options)
    assert r["machine"] == "node-b"
    result = finish(service, [r["id"]])[0]
    assert result["status"] == "succeeded"
    assert result["telemetry"]["value"] == 4
