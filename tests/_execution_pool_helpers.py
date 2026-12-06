"""Shared fixtures and helpers for real numerical worker pool tests."""

from __future__ import annotations

import copy
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from conjecture_solver.execution import probe_execution_backend
from conjecture_solver.execution_pool import MachineRegistry, profile_identity
from conjecture_solver.research_service import ResearchService
from conjecture_solver.worker_protocol import fingerprint, load, private_put


def create_prepared_pool_template(tmp_path_factory):
    if not probe_execution_backend("bubblewrap")["available"]:
        pytest.skip("Real numerical worker tests require Bubblewrap namespaces")
    base = tmp_path_factory.mktemp("pool-template")
    result = MachineRegistry(base / "registry")
    for name in ("node-a", "node-b"):
        result.save(
            {
                "id": name,
                "kind": "local",
                "root": str(base / name),
                "python": sys.executable,
                "config": {"cpus": 2, "memory_mb": 4096, "max_jobs": 1},
            }
        )
    with ThreadPoolExecutor(max_workers=2) as pool_exec:
        list(pool_exec.map(result.prepare, ("node-a", "node-b")))
    pool = result.freeze(["node-a", "node-b"])
    return base, pool


def clone_registry_from_template(tmp_path, template):
    template_base, template_pool = template
    reg_root = tmp_path / "registry"
    result = MachineRegistry(reg_root)
    pool = copy.deepcopy(template_pool)
    pool["registry"] = str(reg_root.resolve())
    for name in ("node-a", "node-b"):
        worker_root = (tmp_path / name).resolve()
        (worker_root / "jobs").mkdir(parents=True)
        for filename in ("config.json", "identity.json"):
            shutil.copyfile(template_base / name / filename, worker_root / filename)
        saved = load(template_base / "registry" / "profiles" / f"{name}.json")
        saved["machine"]["root"] = str(worker_root)
        private_put(result.path(name), saved)
        profile = pool["workers"][name]["profile"]
        profile["root"] = str(worker_root)
        pool["workers"][name]["profile_sha256"] = fingerprint(profile_identity(profile))
    result._cloned_pool = pool
    return result


def cleanup_study_workers(tmp_path) -> None:
    for study_name in ("study", "monitor-study"):
        study_root = tmp_path / study_name
        if (study_root / "research.json").is_file():
            service = ResearchService(study_root)
            if any(
                r["status"] in {"queued", "running"} and r.get("worker_identity")
                for r in service._all("experiments")
            ):
                service.cancel_active()


def study(tmp_path, registry, source=None, seconds=120):
    cloned_pool = getattr(registry, "_cloned_pool", None)
    execution_pool = (
        copy.deepcopy(cloned_pool)
        if cloned_pool is not None
        else registry.freeze(["node-a", "node-b"])
    )
    service = ResearchService.create(
        tmp_path / "study",
        "Finite worker controls",
        wall_seconds=seconds,
        execution_pool=execution_pool,
        artifact_policy="eager",
    )
    (service.work / "calc.py").write_text(
        source
        or (
            "import time,json,os\nfrom pathlib import Path\n"
            "time.sleep(0.8)\nPath('result.json').write_text("
            "json.dumps({'value':4,'pid':os.getpid()}))\n"
        )
    )
    return service


def finish(service, ids, timeout=35):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        records = {r["id"]: r for r in service.status()["experiments"]}
        if all(records[i]["status"] not in {"queued", "running"} for i in ids):
            return [records[i] for i in ids]
        time.sleep(0.02)
    pytest.fail("Worker did not reach a terminal receipt")
