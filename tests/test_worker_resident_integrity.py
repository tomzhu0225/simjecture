"""Integrity, path-safety, and cancel-race tests for worker-resident artifacts."""

import copy
import json
from pathlib import Path

import pytest

from conjecture_solver.research_service import ResearchService, put
from tests._worker_resident_helpers import (
    cleanup_service,
    clone_produced_study,
    create_produced_template,
    create_resident_registry,
    finish,
    produce,
)


@pytest.fixture(scope="session")
def registry(tmp_path_factory):
    return create_resident_registry(tmp_path_factory)


@pytest.fixture(scope="session")
def frozen_pool(registry):
    return registry.freeze(["node-a", "node-b"])


@pytest.fixture
def make_service(tmp_path, frozen_pool):
    created = []

    def _create(**kwargs):
        service = ResearchService.create(
            tmp_path / "study",
            "A bounded synthetic claim.",
            wall_seconds=120,
            execution_pool=copy.deepcopy(frozen_pool),
            **kwargs,
        )
        created.append(service)
        return service

    try:
        yield _create
    finally:
        for service in created:
            cleanup_service(service)


@pytest.fixture(scope="session")
def produced_study_template(tmp_path_factory, frozen_pool):
    return create_produced_template(tmp_path_factory, frozen_pool)


@pytest.fixture
def produced_study(tmp_path, produced_study_template):
    service, parent = clone_produced_study(tmp_path, produced_study_template)
    try:
        yield service, parent
    finally:
        cleanup_service(service)


def test_mutated_worker_artifact_is_rejected_by_later_analysis(registry, make_service):
    service = make_service()
    parent = produce(service)
    path = (
        Path(registry.machine("node-a").root)
        / "jobs"
        / parent["remote_job"]
        / "workspace/dataset.bin"
    )
    path.write_bytes(b"z" * 600000)
    (service.work / "analyze.py").write_text(
        "from pathlib import Path\nPath('out').write_text('ok')\n"
    )
    record = service.run(
        "analyze.py",
        outputs=["out"],
        stage="exploration",
        remote_inputs={"input.bin": {"experiment": parent["id"], "path": "dataset.bin"}},
    )
    result = finish(service, record["id"])
    assert result["status"] == "failed", result
    assert "hash" in (result.get("error") or "").lower()
    assert result.get("scientific_status", "unreviewed") == "unreviewed"


def test_resident_cache_is_not_double_counted(produced_study):
    service, parent = produced_study
    before = service.artifact_storage()["used_bytes"]
    service.fetch_remote(parent["id"], "dataset.bin")
    after = service.artifact_storage()["used_bytes"]
    assert abs(after - before) < 8192


def test_resident_paths_cannot_be_ancestors_of_inputs_or_outputs(produced_study):
    service, parent = produced_study
    (service.work / "analyze.py").write_text("print('fixture')\n")
    source = {"experiment": parent["id"], "path": "dataset.bin"}
    with pytest.raises(ValueError, match="cannot contain"):
        service.run(
            "analyze.py",
            outputs=["input.bin/child"],
            stage="exploration",
            remote_inputs={"input.bin": source},
        )
    with pytest.raises(ValueError, match="cannot contain"):
        service.run(
            "analyze.py",
            outputs=["out"],
            stage="exploration",
            remote_inputs={"analyze.py/child": source},
        )
    with pytest.raises(ValueError, match="cannot contain"):
        service.method(
            source="analyze.py",
            model="fixture",
            geometry="none",
            observable="none",
            validation="fixture",
            rationale="fixture",
            remote_inputs={"analyze.py/child": source},
        )


@pytest.mark.parametrize(
    "receipt",
    [
        {"artifacts": []},
        {"artifacts": {"x": {"sha256": "bad", "bytes": 1}}},
        {"artifacts": {"x": {"sha256": "a" * 64, "bytes": True}}},
        {"artifacts": {"x": {"sha256": "a" * 64, "bytes": -1}}},
        {"artifacts": {"../escape": {"sha256": "a" * 64, "bytes": 1}}},
        {"artifacts": {"a//b": {"sha256": "a" * 64, "bytes": 1}}},
        {
            "artifacts": {
                "a": {"sha256": "a" * 64, "bytes": 1},
                "a/b": {"sha256": "a" * 64, "bytes": 1},
            }
        },
        {"artifacts": {}, "execution": {"workspace_bytes": -1}},
        {"artifacts": {}, "execution": {"workspace_bytes": False}},
    ],
)
def test_invalid_terminal_metadata_is_rejected_before_import(receipt):
    from conjecture_solver.execution_pool import import_result

    with pytest.raises(ValueError):
        import_result(object(), {}, object(), receipt)


def test_method_validation_requires_fetching_compact_remote_document(produced_study):
    service, parent = produced_study
    kwargs = dict(
        source="producer.py",
        model="fixture",
        geometry="none",
        observable="count",
        validation="synthetic",
        rationale="synthetic example",
        validation_experiments=[parent["id"]],
    )
    with pytest.raises(ValueError, match="fetch remote review documents"):
        service.method(**kwargs)
    assert not service._all("methods")
    service.fetch_remote(parent["id"], "summary.json")
    method = service.method(**kwargs)
    evidence = method["evidence"][0]
    assert json.loads(evidence["documents"]["summary.json"])["count"] == 600000
    assert evidence["raw_artifacts"]["dataset.bin"]["inspected"] is False
    assert method["status"] == "queued"


@pytest.mark.parametrize("observed", [False, True])
@pytest.mark.parametrize("terminal", ["succeeded", "cancelled"])
def test_cancel_racing_terminal_worker_imports_resident_receipt_without_fetch(
    produced_study, registry, monkeypatch, observed, terminal
):
    import conjecture_solver.execution_pool as module
    from conjecture_solver.execution_worker import Worker

    service, finished = produced_study
    job = finished["remote_job"]
    worker = Worker(registry.machine("node-a").root)
    state = worker.status(job)
    state["status"] = terminal
    # Simulate the coordinator still writing its record while the worker is terminal.
    record = dict(finished, status="running", worker_identity=None)
    record.pop("cancel_requested", None)
    if observed:
        record["remote_terminal_status"] = terminal
        record["remote_artifacts"] = state["artifacts"]
    else:
        record.pop("remote_terminal_status", None)
        record.pop("remote_artifacts", None)
    put(service.root / "experiments" / (record["id"] + ".json"), record)
    calls = []

    class FakeTransport:
        def call(self, method, **kwargs):
            calls.append(method)
            assert method in {"cancel", "status"}
            assert kwargs["identifier"] == job
            return state

    class FakeRegistry:
        def __init__(self, *_):
            pass

        def transport(self, *_args, **_kwargs):
            return FakeTransport()

    monkeypatch.setattr(module, "MachineRegistry", FakeRegistry)
    result = module.cancel_remote(service, record)
    assert result["status"] == terminal
    assert result["remote_job"] == job
    assert result["remote_artifacts"] == state["artifacts"]
    assert result.get("scientific_status", "unreviewed") == "unreviewed"
    assert not (service.root / "experiments" / record["id"] / "workspace/dataset.bin").exists()
    assert set(calls) <= {"cancel", "status"}


@pytest.mark.parametrize("observed", [False, True])
def test_cancel_race_rejects_mismatched_terminal_request(
    produced_study, registry, monkeypatch, observed
):
    import conjecture_solver.execution_pool as module
    from conjecture_solver.execution_worker import Worker

    service, finished = produced_study
    job = finished["remote_job"]
    state = Worker(registry.machine("node-a").root).status(job)
    state["request_sha256"] = "0" * 64
    record = dict(finished, status="running", worker_identity=None)
    if observed:
        record["remote_terminal_status"] = "succeeded"
    else:
        record.pop("remote_terminal_status", None)
    put(service.root / "experiments" / (record["id"] + ".json"), record)

    class FakeTransport:
        def call(self, method, **kwargs):
            assert method in {"cancel", "status"} and kwargs["identifier"] == job
            return state

    class FakeRegistry:
        def __init__(self, *_):
            pass

        def transport(self, *_args, **_kwargs):
            return FakeTransport()

    monkeypatch.setattr(module, "MachineRegistry", FakeRegistry)
    with pytest.raises(ValueError, match="different experiment request"):
        module.cancel_remote(service, record)
    assert service._read("experiments", record["id"])["status"] == "running"
