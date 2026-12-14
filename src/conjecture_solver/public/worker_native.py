"""Hosted native solver preset execution, agent tools, and capability instructions."""

from __future__ import annotations

import json
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

from ..research_audit import strict_json
from ..research_journal import sync_journal
from ..research_service import sha


def run_native_case(
    store: Any, job: str, service: Any, identifier: str, parameters: dict[str, Any]
) -> dict[str, Any]:
    from . import native
    from . import worker as worker_facade

    worker_facade.check_running(store, job)
    entry = next((row for row in native.registry(store.root) if row["id"] == identifier), None)
    if not entry:
        raise ValueError("Choose a qualified installed native tool")
    if entry.get("runtime_only"):
        raise ValueError("This tool uses custom scripts through run_command, not a starter preset")
    settings_path = store.root / "settings.json"
    settings = json.loads(settings_path.read_text()) if settings_path.exists() else {}
    if not store.job(job).get("privileged") and len(service._all("experiments")) >= settings.get(
        "experiments_per_job", 6
    ):
        return {"status": "simulation_allowance_reached", "remaining_experiments": 0}
    native.materialize(entry, parameters, service.work)
    (service.work / "public_native.py").write_bytes(Path(native.__file__).read_bytes())
    inputs = ["native-case.json", "native-input.txt"]
    if entry["family"] == "iter":
        source = Path(entry["demo_source"])
        if sha(source) != entry["demo_source_sha256"]:
            raise ValueError("Qualified ITER demo source changed")
        (service.work / "iter-demo.py").write_bytes(source.read_bytes())
        inputs.append("iter-demo.py")
    record = service.run(
        "public_native.py",
        key="hosted-native-attempt-" + uuid.uuid4().hex,
        inputs=inputs,
        outputs=native.OUTPUTS,
        review_documents=["result.json", "provenance.json"],
        purpose="comparison",
        timeout=min(
            entry.get("timeout", 120) + 30,
            (store.job(job)["deadline"] or (time.time() + 180)) - time.time(),
        ),
    )
    store.event(job, "experiment_started", {"experiment": record["id"], "tool": identifier})
    wait_started = time.monotonic()
    while record["status"] in {"running", "queued"}:
        worker_facade.check_running(store, job)
        time.sleep(0.05 if time.monotonic() - wait_started < 2.0 else 0.25)
        record = service._read("experiments", record["id"])
    sync_journal(service)
    if record["status"] != "succeeded":
        return {
            "experiment": record["id"],
            "status": record["status"],
            "next_action": "Inspect the recorded failure; do not infer a physical result.",
            "diagnostic": record.get("error")
            or record.get("execution", {}).get("stderr", "")[-2000:],
        }
    result = strict_json(
        (service.root / "experiments" / record["id"] / "workspace/result.json").read_text()
    )
    summary: dict[str, Any] = {
        "experiment": record["id"],
        "status": "succeeded",
        **result,
        "figure": f"simulation:{job}.{record['id']}/evolution.png",
    }
    project = store.job(job).get("project")
    if project:
        target = store.root / "projects" / project / "files" / "runs" / record["id"]
        target.mkdir(parents=True, exist_ok=True, mode=0o700)
        source = service.root / "experiments" / record["id"] / "workspace"
        for name in native.OUTPUTS:
            if sha(source / name) != record["artifacts"][name]["sha256"]:
                raise ValueError("Native output changed after recording")
            shutil.copy2(source / name, target / name)
        summary["project_outputs"] = {
            name: f"runs/{record['id']}/{name}" for name in native.OUTPUTS
        }
    store.event(job, "experiment_finished", summary)
    return summary


def native_agent_tools(store: Any, job: str, service: Any) -> list[Any]:
    from smolagents import tool

    from . import worker as worker_facade
    from .native import registry

    if not registry(store.root):
        return []

    @tool
    def list_native_tools() -> str:
        """Read installed runtimes and presets. Use run_command for runtime_only entries."""
        return json.dumps(
            [
                {
                    k: row.get(k)
                    for k in (
                        "id",
                        "name",
                        "scope",
                        "parameters",
                        "binary",
                        "template",
                        "source_root",
                        "features",
                        "author",
                        "guide",
                        "runtime_only",
                        "environment",
                    )
                }
                for row in registry(store.root)
            ]
        )

    @tool
    def simulate_native(tool_id: str, parameters: dict) -> str:
        """Run a qualified native example and record actual outputs, input and runtime hashes.

        Args:
            tool_id: Exact installed example ID returned by list_native_tools.
            parameters: Only documented numerical scalar parameters; an empty dict uses defaults.
        """
        return json.dumps(worker_facade.run_native_case(store, job, service, tool_id, parameters))

    return [list_native_tools, simulate_native]


def native_instructions(store: Any) -> str:
    from .native import registry

    rows = registry(store.root)
    settings_path = store.root / "settings.json"
    settings = json.loads(settings_path.read_text()) if settings_path.exists() else {}
    if settings.get("executor_qualified"):
        ready_reconnection = (
            "A ready 2D magnetic-island example is flash-island-2d: "
            "simulate_native('flash-island-2d', {}) returns project_outputs['raw-output.zip']. "
            "Use Python's zipfile module to unpack its HDF5 fields for custom plots; "
            "unpack and plot in the same run_command call, since scratch directories are fresh. "
            "FLASH time is in the 'real scalars' table, not a dataset named 'time'; "
            "single-block 2D fields use f['magx'][0,0] and f['magy'][0,0]. "
            "The archive contains snapshots and the actual flash.par. "
            if any(row["id"] == "flash-island-2d" for row in rows)
            else ""
        )
        return (
            "You have general scientific execution: write_file, read_file and run_command. "
            "You can prepare arbitrary solver input files, run installed tools, write Python "
            "analysis, and compile application-specific FLASH initial conditions from read-only "
            "source into your own project. Templates are starting points, not a restriction "
            "on questions or input parameters. Inspect list_native_tools for actual binary paths "
            "and templates. Read the installed guides under "
            + settings.get("guides_root", "/opt/simjecture-public/tool-sources/skills")
            + ". Model settings and global installation remain managed by the host. "
            + "Entries marked runtime_only expose general software through run_command; "
            "they have no simulate_native starter preset. Use their binary paths, environment "
            "settings and guides "
            "to author CAD, meshing, finite-element or EOS calculations. "
            + "For run_command, label actual solver/integration runs kind='simulation'; "
            "label analysis, plots, compilation and inspection kind='command'. "
            "Give each execution a descriptive name. Create output folders before saving files. "
            "Installed WarpX builds may also support collisional photon emission and absorption; "
            "inspect their features and read warpx/references/radiation.md for custom radiation "
            "studies, diagnostics and material/table limits. Langmuir presets do not define "
            "the full binary's capabilities. "
            + (
                "Cylinder flow / Warp-LBM is installed for 2D isothermal fluid research. "
                "Read warp-lbm/SKILL.md and references/interface.md. Its source and "
                "driver are available under the tool's source_root; the cylinder "
                "preset is a starting point for custom Reynolds numbers, geometry "
                "and numerical controls. It is NVIDIA Warp, a separate runtime from WarpX. "
                if any(row.get("family") == "lbm" for row in rows)
                else ""
            )
            + (
                "Lean 4 and Mathlib (lean-4.24.0) are installed for formal theorem checking. "
                "Read lean/SKILL.md and invoke lean_check via run_command using the lean-4.24.0 "
                "binary and environment from list_native_tools. "
                if any(row.get("family") == "lean" for row in rows)
                else ""
            )
            + (
                "LaTeX (pdflatex, xelatex, lualatex, bibtex, biber, latexdiff) is installed for "
                "compiling manuscripts in files/ and verifying PDF builds. "
                if settings.get("writing_enabled")
                else ""
            )
            + ready_reconnection
            + "For 2D reconnection use the resistive-MHD island-coalescence binary if present; "
            "otherwise compile the appropriate FLASH application. Do not substitute an "
            "unrelated example for the user's requested physics. Preserve raw fields, write "
            "explicit diagnostic definitions and return links to actual plots. "
        )
    if not rows:
        return "No additional native solvers are installed on this host. "
    return (
        "Additional native examples are available: "
        + ", ".join(row["id"] for row in rows)
        + ". Call list_native_tools to inspect their model scope and numerical ranges, then "
        "simulate_native to execute them. FLASH builds are application-specific, WarpX "
        "examples are kinetic Langmuir waves, and ITER provides synthetic diagnostics/data. "
        "Do not infer radiation, reconnection or machine-validation capabilities from a "
        "solver's name. Request only the available parameterized physics. "
    )
