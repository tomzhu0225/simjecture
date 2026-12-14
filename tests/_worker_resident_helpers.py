"""Shared synthetic worker-resident artifact helpers and fixtures."""

import copy
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from conjecture_solver.execution_pool import MachineRegistry
from conjecture_solver.research_service import ResearchService


def create_resident_registry(tmp_path_factory, names=("node-a", "node-b")):
    base = tmp_path_factory.mktemp("resident-registry")
    result = MachineRegistry(base / "registry")
    for name in names:
        result.save(
            {
                "id": name,
                "kind": "local",
                "root": str(base / name),
                "python": sys.executable,
                "config": {
                    "cpus": 2,
                    "memory_mb": 4096,
                    "max_jobs": 1,
                    "execution_backend": "process-cooperative",
                },
            }
        )
    if len(names) == 1:
        result.prepare(names[0])
    else:
        with ThreadPoolExecutor(max_workers=len(names)) as pool:
            list(pool.map(result.prepare, names))
    return result


def finish(service, identifier, timeout=25):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        state = service._read("experiments", identifier)
        if state["status"] not in {"queued", "running"}:
            return state
        time.sleep(0.02)
    pytest.fail("synthetic worker did not finish")


def cleanup_service(service):
    if any(r["status"] in {"queued", "running"} for r in service._all("experiments")):
        service.cancel_active()


def start_produce(service, machine="node-a", key="producer"):
    (service.work / "producer.py").write_text(
        "import json\nfrom pathlib import Path\n"
        "Path('dataset.bin').write_bytes(b'abc123'*100000)\n"
        "Path('summary.json').write_text(json.dumps({'count': 600000}))\n"
    )
    return service.run(
        "producer.py",
        outputs=["dataset.bin", "summary.json"],
        machine=machine,
        stage="exploration",
        key=key,
    )


def produce(service, machine="node-a", key="producer"):
    receipt = start_produce(service, machine=machine, key=key)
    result = finish(service, receipt["id"])
    assert result["status"] == "succeeded", result
    return result


def create_produced_template(tmp_path_factory, frozen_pool):
    root = tmp_path_factory.mktemp("resident-produced")
    service = ResearchService.create(
        root / "study",
        "A bounded synthetic claim.",
        wall_seconds=1800,
        execution_pool=copy.deepcopy(frozen_pool),
    )
    try:
        parent = produce(service)
    except BaseException:
        cleanup_service(service)
        raise
    return service.root, parent


def clone_produced_study(tmp_path, produced_study_template):
    template_root, parent = produced_study_template
    study_root = tmp_path / "study"
    shutil.copytree(template_root, study_root)
    return ResearchService(study_root), copy.deepcopy(parent)
