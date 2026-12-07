"""End-to-end synthetic tests for worker-resident output and reuse."""

import copy
import hashlib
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
    start_produce,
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


def test_default_resident_and_same_worker_analysis_with_on_demand_fetch(make_service):
    service = make_service()
    assert service.artifact_policy() == "remote"
    parent = produce(service)
    workspace = service.root / "experiments" / parent["id"] / "workspace"
    assert not (workspace / "dataset.bin").exists()
    assert not (workspace / "summary.json").exists()
    assert parent["remote_artifacts"]["dataset.bin"]["bytes"] == 600000
    assert parent["scientific_status"] == "unreviewed"
    reference = {"input.bin": {"experiment": parent["id"], "path": "dataset.bin"}}
    (service.work / "analyze.py").write_text(
        "from pathlib import Path\n"
        "data=Path('input.bin').read_bytes()\n"
        "Path('answer.json').write_text('{\\\"length\\\":%d}' % len(data))\n"
    )
    analysis = service.run(
        "analyze.py", outputs=["answer.json"], stage="exploration", remote_inputs=reference
    )
    assert analysis["machine"] == "node-a"
    assert not (service.root / "experiments" / analysis["id"] / "workspace/input.bin").exists()
    resolved = analysis["binding"]["remote_inputs"]["input.bin"]
    assert resolved["job"] == parent["remote_job"]
    assert resolved["sha256"] == parent["remote_artifacts"]["dataset.bin"]["sha256"]
    analysis = finish(service, analysis["id"])
    assert analysis["status"] == "succeeded", analysis
    assert "answer.json" in analysis["remote_artifacts"]
    assert not (service.root / "experiments" / analysis["id"] / "workspace/answer.json").exists()
    path = Path(service.fetch_remote(analysis["id"], "answer.json")["path"])
    assert json.loads(path.read_text()) == {"length": 600000}
    assert not (workspace / "dataset.bin").exists()
    assert service.fetch_remote(parent["id"], "dataset.bin")["sha256"] == resolved["sha256"]
    assert (
        hashlib.sha256((workspace / "dataset.bin").read_bytes()).hexdigest() == resolved["sha256"]
    )


def test_resident_bindings_reject_placement_and_namespace_conflicts(produced_study):
    service, parent = produced_study
    (service.work / "analyze.py").write_text("print('fixture')\n")
    ref = {"input.bin": {"experiment": parent["id"], "path": "dataset.bin"}}
    with pytest.raises(ValueError, match="same worker"):
        service.run(
            "analyze.py", outputs=["out"], stage="exploration", machine="node-b", remote_inputs=ref
        )
    with pytest.raises(ValueError, match="outputs cannot"):
        service.run("analyze.py", outputs=["input.bin"], stage="exploration", remote_inputs=ref)
    with pytest.raises(ValueError, match="cannot replace"):
        service.run(
            "analyze.py",
            outputs=["out"],
            stage="exploration",
            remote_inputs={"analyze.py": {"experiment": parent["id"], "path": "dataset.bin"}},
        )
    with pytest.raises(ValueError):
        service.run(
            "analyze.py",
            outputs=["out"],
            stage="exploration",
            remote_inputs={"../escape": {"experiment": parent["id"], "path": "dataset.bin"}},
        )
    with pytest.raises(ValueError, match="absent"):
        service.run(
            "analyze.py",
            outputs=["out"],
            stage="exploration",
            remote_inputs={"x": {"experiment": parent["id"], "path": "missing.bin"}},
        )


def test_method_commitment_and_remote_review_metadata_bind_reference(produced_study):
    service, parent = produced_study
    ref = {"input.bin": {"experiment": parent["id"], "path": "dataset.bin"}}
    (service.work / "analyze.py").write_text(
        "from pathlib import Path\nPath('result.json').write_text('{}')\n"
        "Path('raw.bin').write_bytes(b'uninspected')\n"
    )
    method = service.method(
        source="analyze.py",
        model="read bytes",
        geometry="none",
        observable="length",
        validation="fixture",
        rationale="bounded fixture",
        remote_inputs=ref,
    )
    frozen = method["binding"]["remote_inputs"]["input.bin"]
    assert frozen["sha256"] == parent["remote_artifacts"]["dataset.bin"]["sha256"]
    assert method["remote_inputs"]["input.bin"]["inspected"] is False
    commitment = service.commit(
        "The fixture reports a bounded length.",
        source="analyze.py",
        cases=[[]],
        acceptance="length is recorded",
        rationale="finite alternative",
        remote_inputs=ref,
    )
    assert commitment["bindings"][0]["remote_inputs"]["input.bin"] == frozen
    record = service.run(
        "analyze.py",
        outputs=["result.json", "raw.bin"],
        stage="evidence",
        remote_inputs=ref,
        commitment=commitment["id"],
    )
    result = finish(service, record["id"])
    assert result["status"] == "succeeded", result
    assert result["binding"] in commitment["bindings"]
    fetched = service.fetch_remote(result["id"], "result.json")
    assert Path(fetched["path"]).read_text() == "{}"
    packet = service.packet(
        {
            "experiments": [result["id"]],
            "claim": commitment["id"],
            "conclusion": "The fixture produces the requested bounded result.",
            "disposition": "falsified",
        }
    )
    view = packet["experiments"][0]["remote_inputs"]["input.bin"]
    assert view["sha256"] == frozen["sha256"] and view["inspected"] is False
    assert packet["experiments"][0]["record"]["scientific_status"] == "unreviewed"
    raw = packet["experiments"][0]["raw_artifacts"]["raw.bin"]
    assert raw["location"] == "worker" and raw["inspected"] is False
    assert raw["sha256"] == result["remote_artifacts"]["raw.bin"]["sha256"]


def test_cross_worker_and_missing_feature_rejected(make_service):
    service = make_service()
    first_receipt = start_produce(service, "node-a", "a")
    second_receipt = start_produce(service, "node-b", "b")
    first = finish(service, first_receipt["id"])
    second = finish(service, second_receipt["id"])
    assert first["status"] == "succeeded", first
    assert second["status"] == "succeeded", second
    refs = {
        "a.bin": {"experiment": first["id"], "path": "dataset.bin"},
        "b.bin": {"experiment": second["id"], "path": "dataset.bin"},
    }
    with pytest.raises(ValueError, match="share one worker"):
        service.resolve_remote_inputs(refs)
    manifest = dict(service.manifest)
    manifest["execution_pool"]["workers"]["node-a"]["probe"]["features"]["artifact_inputs"] = False
    put(service.root / "research.json", manifest)
    with pytest.raises(ValueError, match="lacks artifact_inputs"):
        service.resolve_remote_inputs({"a.bin": refs["a.bin"]})


def test_resident_outputs_consume_study_storage_allowance(make_service):
    service = make_service(max_experiment_bytes=2 * 1024**2, max_total_bytes=2 * 1024**2)
    parent = produce(service)
    assert service.artifact_storage()["used_bytes"] >= 600000
    (service.work / "analyze.py").write_text("print('fixture')\n")
    with pytest.raises(ValueError, match="storage reservation"):
        service.run(
            "analyze.py",
            outputs=["out"],
            stage="exploration",
            remote_inputs={"input.bin": {"experiment": parent["id"], "path": "dataset.bin"}},
        )


def test_absent_legacy_policy_remains_eager(tmp_path):
    service = ResearchService.create(tmp_path / "study", "synthetic")
    assert service.artifact_policy() == "remote"
    manifest = dict(service.manifest)
    del manifest["artifact_policy"]
    put(service.root / "research.json", manifest)
    assert ResearchService(service.root).artifact_policy() == "eager"


def test_capability_on_different_worker_is_rejected(produced_study):
    service, parent = produced_study
    (service.work / "analyze.py").write_text("print('fixture')\n")
    manifest = dict(service.manifest)
    runtime = "a" * 64
    manifest["execution_pool"]["capabilities"]["instrument--node-b"] = {
        "machine": "node-b",
        "runtime_sha256": runtime,
        "worker_capability": "instrument",
    }
    manifest["capability_hashes"]["instrument--node-b"] = runtime
    put(service.root / "research.json", manifest)
    with pytest.raises(ValueError, match="capability on the resident"):
        service.run(
            "analyze.py",
            outputs=["out"],
            stage="exploration",
            capability="instrument--node-b",
            remote_inputs={"input.bin": {"experiment": parent["id"], "path": "dataset.bin"}},
        )

