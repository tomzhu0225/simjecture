"""Hosted 1D electrostatic PIC benchmark templates, execution, and review summaries."""

from __future__ import annotations

import copy
import hashlib
import json
import time
from pathlib import Path
from typing import Any

from pydantic import Field

from ..models import StrictModel
from ..research_audit import strict_json
from ..research_journal import sync_journal
from ..research_service import fingerprint, put, sha
from .store import LimitReached

DEFAULT_HYPOTHESIS = (
    "Density, mean velocity and variance are sufficient to determine the effective "
    "fundamental-mode growth rate of a periodic 1D electrostatic plasma at k=0.5."
)


class PICCase(StrictModel):
    stream_drift: float = Field(default=0.9, ge=0.5, le=0.95)
    grid_cells: int = Field(default=64)
    velocity_beams: int = Field(default=256)
    time_step: float = Field(default=0.05)
    seed: int = Field(default=7, ge=0, le=1000000)

    def validated(self) -> Any:
        from ..benchmarks.electrostatic_pic import PICConfig

        if self.grid_cells not in (32, 64, 128) or self.velocity_beams not in (64, 128, 256):
            raise ValueError("Choose 32/64/128 cells and 64/128/256 velocity beams")
        if self.time_step not in (0.025, 0.05):
            raise ValueError("Choose a timestep of 0.025 or 0.05")
        return PICConfig(**self.model_dump())


PROGRAM = """import json, hashlib
from pathlib import Path
from trial_numeric.benchmarks.electrostatic_pic import PICConfig, run_pic_sufficiency_benchmark
import trial_numeric.benchmarks.electrostatic_pic as implementation
import trial_numeric.benchmarks.kinetic_sufficiency as mixtures
import matplotlib

matplotlib.use("Agg")
from matplotlib import pyplot as plt

config = PICConfig(**json.loads(Path("case.json").read_text()))
result = run_pic_sufficiency_benchmark(config)
# The original fixed-pair benchmark declares drift=0.9; this public family varies it.
result.hypothesis.domain.fixed_parameters["stream_drift"] = config.stream_drift
Path("result.json").write_text(result.model_dump_json(indent=2))
fig, axes = plt.subplots(1, 2, figsize=(11, 4), layout="constrained")
for case, color in [(result.maxwellian, "#187e73"), (result.two_stream, "#d96e43")]:
    axes[0].semilogy(
        case.trace.times,
        case.trace.fundamental_mode_amplitudes,
        label=case.distribution.value,
        color=color,
    )
    e = case.trace.total_energies
    axes[1].plot(
        case.trace.times, [(v - e[0]) / e[0] for v in e], label=case.distribution.value, color=color
    )
axes[0].set(
    xlabel=r"Time ($\\omega_{pe}^{-1}$)",
    ylabel="Fundamental electric-field amplitude",
    title="Equal moments, different evolution",
)
axes[1].set(
    xlabel=r"Time ($\\omega_{pe}^{-1}$)",
    ylabel="Relative total-energy drift",
    title="Numerical validity",
)
for ax in axes:
    ax.legend()
    ax.grid(alpha=0.2)
fig.savefig("evolution.png", dpi=160)
print(
    json.dumps(
        {
            "moments_match": result.moments_match,
            "hypothesis_falsified": result.hypothesis_falsified,
            "validity_passed": result.maxwellian.validity_passed
            and result.two_stream.validity_passed,
        }
    )
)
"""

NUMERICAL_INPUTS = [
    "trial_numeric/__init__.py",
    "trial_numeric/models.py",
    "trial_numeric/semantics.py",
    "trial_numeric/benchmarks/__init__.py",
    "trial_numeric/benchmarks/electrostatic_pic.py",
    "trial_numeric/benchmarks/kinetic_sufficiency.py",
]


def materialize_pic_inputs(service: Any) -> None:
    """Copy the fixed PIC driver and numerical input package into service.work on demand."""
    program_path = service.work / "public_pic.py"
    if not program_path.exists():
        program_path.write_text(PROGRAM)
    source_root = Path(__file__).resolve().parents[1]
    for name in NUMERICAL_INPUTS:
        target = service.work / name
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        relative = Path(name).relative_to("trial_numeric")
        # Preserve exact original source; only the outer package name changes.
        target.write_bytes(
            b"" if relative.name == "__init__.py" else (source_root / relative).read_bytes()
        )


def configure_case(service: Any, values: dict[str, Any]) -> str:
    config = PICCase.model_validate(values).validated().model_dump(mode="json")
    name = "cases/" + fingerprint(config)[:24] + ".json"
    target = service.work / name
    target.parent.mkdir(exist_ok=True)
    put(target, config)
    return name


def check_running(store: Any, job: str) -> None:
    state = store.job(job)
    if not state or state["cancel_requested"]:
        raise LimitReached("Investigation cancelled")
    if state["deadline"] is not None and time.time() >= state["deadline"]:
        raise LimitReached("Time limit reached")


def run_case(
    store: Any, job: str, service: Any, values: dict[str, Any], *, commitment: Any = None
) -> dict[str, Any]:
    from . import worker as worker_facade

    worker_facade.check_running(store, job)
    settings_path = store.root / "settings.json"
    settings = json.loads(settings_path.read_text()) if settings_path.exists() else {}
    allowance = settings.get("experiments_per_job", 6)
    if not store.job(job).get("privileged") and len(service._all("experiments")) >= allowance:
        return {
            "status": "simulation_allowance_reached",
            "remaining_experiments": 0,
            "next_action": "Submit the smallest sufficient recorded evidence set for review; "
            "if scientifically insufficient, explain the concrete evidence gap.",
        }
    materialize_pic_inputs(service)
    case = configure_case(service, values)
    # The command is a constant. The parameter file is strictly validated by the host.
    # Copy it to a stable input name because the runner accepts no model-supplied argv.
    config = json.loads((service.work / case).read_text())
    put(service.work / "case.json", config)
    record = service.run(
        "public_pic.py",
        inputs=["case.json", *NUMERICAL_INPUTS],
        outputs=["result.json", "evolution.png"],
        commitment=commitment,
        timeout=min(180, (store.job(job)["deadline"] or (time.time() + 180)) - time.time()),
        purpose="comparison",
    )
    store.event(job, "experiment_started", {"experiment": record["id"], "parameters": values})
    wait_started = time.monotonic()
    while record["status"] in {"running", "queued"}:
        worker_facade.check_running(store, job)
        time.sleep(0.05 if time.monotonic() - wait_started < 2.0 else 0.25)
        record = service._read("experiments", record["id"])
    sync_journal(service)
    if record["status"] != "succeeded":
        store.event(
            job,
            "experiment_failed",
            {
                "experiment": record["id"],
                "message": "Simulation failed. Check the run log for details.",
            },
        )
        return {"experiment": record["id"], "status": record["status"]}
    result = strict_json(
        (service.root / "experiments" / record["id"] / "workspace/result.json").read_text()
    )
    summary = {
        "experiment": record["id"],
        "status": "succeeded",
        "parameters": values,
        "moments_match": result["moments_match"],
        "hypothesis_falsified_in_registered_benchmark": result["hypothesis_falsified"],
        "cases": [
            {
                k: result[c][k]
                for k in (
                    "distribution",
                    "initial_moments",
                    "effective_growth_rate",
                    "amplitude_ratio",
                    "relative_energy_drift",
                    "maximum_gauss_residual",
                    "validity_passed",
                    "classification",
                )
            }
            for c in ("maxwellian", "two_stream")
        ],
    }
    store.event(job, "experiment_finished", summary)
    return summary


def compact_review_packet(packet: dict[str, Any]) -> dict[str, Any]:
    """Deduplicate complete source text; keep the original packet as the verdict authority."""
    compact = copy.deepcopy(packet)
    sources: dict[str, str] = {}
    for experiment in compact["experiments"]:
        references: dict[str, str] = {}
        for path, text in experiment.pop("sources").items():
            digest = hashlib.sha256(text.encode()).hexdigest()
            sources[digest] = text
            references[path] = digest
        experiment["source_references"] = references
    compact["shared_sources"] = sources
    compact["source_reference_instructions"] = (
        "Every source_references entry identifies its complete UTF-8 source in shared_sources. "
        "Identical source is supplied once; inspect it with each case's frozen inputs/results."
    )
    return compact


def compact_status(service: Any) -> dict[str, Any]:
    experiments: list[dict[str, Any]] = []
    for record in service._all("experiments"):
        row: dict[str, Any] = {k: record.get(k) for k in ("id", "status", "stage")}
        workspace = service.root / "experiments" / record["id"] / "workspace"
        meta = record.get("artifacts", {}).get("result.json")
        if meta and sha(workspace / "result.json") == meta["sha256"]:
            result = strict_json((workspace / "result.json").read_text())
            if "tool" in result:
                row.update({k: result[k] for k in ("tool", "parameters", "scope", "metrics")})
                experiments.append(row)
                continue
            row["moments_match"] = result["moments_match"]
            row["cases"] = [
                {
                    k: result[name][k]
                    for k in (
                        "distribution",
                        "classification",
                        "effective_growth_rate",
                        "relative_energy_drift",
                    )
                }
                for name in ("maxwellian", "two_stream")
            ]
        experiments.append(row)
    return {
        "experiments": experiments,
        "reviews": [
            {k: r.get(k) for k in ("id", "status", "verdict")} for r in service._all("reviews")
        ],
    }
