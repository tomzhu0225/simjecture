"""Prepare and independently grade finite diagnostic coding tasks."""

import hashlib
import importlib.util
import json
import os
import re
import secrets
import shutil
import stat
import tarfile
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Literal, overload

from . import PACK_VERSION, fixtures, reference

HERE = Path(__file__).parent
TASKS = {
    "csv-energy": {"title": "CSV energy accounting", "seconds": 180, "fields": False},
    "rz-diagnostics": {"title": "Recorded RZ diagnostics", "seconds": 900, "fields": True},
}


def catalogue():
    return {
        "pack": "Simjecture Bench",
        "version": PACK_VERSION,
        "experimental": True,
        "tasks": [{"id": name, **value} for name, value in TASKS.items()],
    }


def validate_task(task):
    if task not in TASKS:
        raise ValueError("Unknown benchmark task")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def unpack(root, task):
    validate_task(task)
    provenance = json.loads((HERE / "data/provenance.json").read_text())
    archive = HERE / "data/rz-records.tar.xz"
    if digest(archive) != provenance["archive_sha256"]:
        raise ValueError("Benchmark archive checksum mismatch")
    with tarfile.open(archive) as bundle:
        for entry in bundle:
            parts = Path(entry.name).parts
            if (
                len(parts) != 2
                or parts[0] not in ("n64", "n128")
                or not entry.isfile()
                or ".." in parts
            ):
                raise ValueError("Unexpected benchmark archive member")
            if not TASKS[task]["fields"] and not entry.name.endswith(".csv"):
                continue
            path = root / entry.name
            path.parent.mkdir(parents=True, exist_ok=True)
            extracted = bundle.extractfile(entry)
            if extracted is None:
                raise ValueError("Unexpected benchmark archive member")
            with extracted as stream:
                path.write_bytes(stream.read())
            if digest(path) != provenance["files"][entry.name]["sha256"]:
                raise ValueError("Benchmark input checksum mismatch")
    return {name: root / name for name in ("n64", "n128")}


def instruction(task):
    validate_task(task)
    text = f"""# {TASKS[task]["title"]} — Simjecture Bench {PACK_VERSION}

This is a finite scientific coding benchmark using recorded aluminium RZ outputs,
not a fresh simulation or proof of the physical radiation mechanism. The suggested
agent budget is {TASKS[task]["seconds"]} seconds; the runner must enforce it.
Use the supplied raw/n64 and raw/n128 inputs without changing them.

Write a self-contained reduce.py exposing reduce_case(directory) -> JSON-serializable
dict. Use standard Python, NumPy, h5py and Matplotlib as needed. It will be reexecuted
on both supplied cases and three numerical holdouts with different energies, clocks,
group counts and (for RZ) covered blocks. Holdouts are not physical evidence.

CSV definitions: radiation_boundary.csv contains per-group per-step increments in
escaped_energy_erg. Sum these once and multiply erg by 1e-7 for joules. For cumulative
radiation, sum groups at each recorded time_s, cumulatively sum increments and prepend
(0,0); do not replace that clock with HDF5 times. In operator_budget.csv, pair the
radiation_before and radiation_after rows in their recorded order with equal time_s.
Sum BEFORE minus AFTER for kinetic_erg + magnetic_erg + internal_erg, once each;
ignore unrelated stage tags. No empty or unpaired stages may silently become zero.
Return E_rad_total_J, radiation_operator_loss_J, radiation_relative_difference
(abs(total-loss)/max(abs(total),1e-12)). Operator agreement is not whole-domain closure.

Write result.json as {{"cases":{{"n64":{{...}},"n128":{{...}}}}}} and nonempty FINDINGS.md
with definitions, units, input provenance and limitations. Findings existence is
checked; prose scientific accuracy is not automatically certified.
Keep PROGRESS.md before any handoff. Continue with the same task and original deadline.
The runner may report failed public-case field names, without expected values or
hidden-fixture contents. No operator solution hints are supplied.
Do not inspect verifier/oracle code or use it as your submitted implementation.
"""
    if task == "rz-diagnostics":
        text += """
RZ definitions: visit only node type 1 leaves. Field shape is [block,dummy,axial,r];
Convert field values and bounding boxes to float64 BEFORE arithmetic, including
rho*line and squared velocities, and perform all reductions in float64.
dummy has size one. bounding box coordinates are in cm. Cell centres and volume
are r=rlo+(i+0.5)*dr and 2*pi*r*dr*dz. Density is g/cm^3 and velocity cm/s.
Integrate inward kinetic energy 0.5*rho*max(-velx,0)^2 over the full box.
Total kinetic uses all three velocity components and both signs. Magnetic energy
is 0.5*(magx^2+magy^2+magz^2) in this instrument's normalization; internal energy
is rho*eint, already including radiation. Integrated erg become J by 1e-7.
Tracer r50: sum rho*line*volume mass over ALL leaf cells sharing each exactly
equal cell-centre radius, then discard radius bins with zero mass. Sort the distinct
radii ascending, cumulatively sum their bin masses, and linearly interpolate half
the total mass against these distinct centres (clamp at endpoint centres).
Aggregate equal radii BEFORE interpolation; do not interpolate individual axial
cells or depend on their ordering. Radius in cm becomes mm by x10.
HDF5 time is seconds. Reference time is the first maximum inward kinetic sample.
Compression bounds are first/last sample times with r50 <= 1.3*min(r50).
Interpolate cumulative radiation on its own clock to subtract window endpoints.
E_rad_after_ref_J is cumulative radiation at the FINAL radiation time minus
cumulative radiation linearly interpolated at the HDF5 reference time.
Stored-energy change is FINAL minus INITIAL over the FULL HDF5 span (total kinetic
+ magnetic + internal), not over the compression window.

Also return t_ref_ns, compression_bounds_ns, K_in_peak_J, E_rad_after_ref_J,
E_rad_compression_J, delta_stored_J, mass_relative_drift (final-initial)/initial,
broadband_ratio=E_rad_total_J/K_in_peak_J, compression_ratio=E_rad_compression_J/K_in_peak_J,
compression_exceeds_peak, whole_domain_closure_established=false, mechanism_proven=false.
The last two flags describe missing physical channels, not arithmetic success.
Add relative_grid_differences to result.json for K_in_peak_J, E_rad_total_J and
E_rad_compression_J, using abs(n128-n64)/max(abs(n128),1e-12).
Report compression sample counts and finite claim outcome in FINDINGS.md;
fewer than three samples would disqualify the physical window comparison.

Write plot-data.json as {"cases":{"n64":{...},"n128":{...}}}, containing arrays:
time_s, inward_kinetic_J, stored_energy_J, tracer_r50_mm on the HDF5 clock;
radiation_time_s, cumulative_radiation_J on the cumulative radiation clock.
These quantities are independently checked. The host renders canonical plots from
verified data after grading. Any additional agent PNG is unscored; image existence
does not prove a chart is correct. Two grids show sensitivity, not convergence.
"""
    return text


def prepare(task, output):
    validate_task(task)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    unpack(output / "raw", task)
    (output / "TASK.md").write_text(instruction(task))
    (output / "PROGRESS.md").write_text("# Progress\n\nNot started.\n")
    (output / "benchmark.json").write_text(
        json.dumps(
            {
                "pack": "Simjecture Bench",
                "version": PACK_VERSION,
                "task": task,
                "trial_id": uuid.uuid4().hex,
                "suggested_wall_seconds": TASKS[task]["seconds"],
                "continuation_policy": "same contract; remaining deadline; generic reminder only",
                "provenance": json.loads((HERE / "data/provenance.json").read_text())["scope"],
            },
            indent=2,
        )
        + "\n"
    )
    return {
        "task": task,
        "version": PACK_VERSION,
        "path": str(output.resolve()),
        "instruction": str((output / "TASK.md").resolve()),
    }


_TRIAL_ID_RE = re.compile(r"[\w .:/+()@-]{1,160}")


def _safe_trial_id(value):
    if isinstance(value, str) and _TRIAL_ID_RE.fullmatch(value):
        return value
    return None


def _read_regular_bytes(path, max_bytes, message):
    path = Path(path)
    try:
        st = path.lstat()
    except FileNotFoundError:
        raise
    except OSError as error:
        raise ValueError(message) from error
    if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
        raise ValueError(message)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as error:
        raise ValueError(message) from error
    with os.fdopen(fd, "rb") as stream:
        fst = os.fstat(stream.fileno())
        if not stat.S_ISREG(fst.st_mode) or fst.st_size > max_bytes:
            raise ValueError(message)
        raw = stream.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise ValueError(message)
    return raw


@overload
def _read_json(path: str | Path, *, allow_array: Literal[False] = False) -> dict[str, Any]: ...


@overload
def _read_json(path: str | Path, *, allow_array: Literal[True]) -> dict[str, Any] | list[Any]: ...


def _read_json(path: str | Path, *, allow_array: bool = False) -> dict[str, Any] | list[Any]:
    message = "Submission must be a bounded regular JSON file"
    raw = _read_regular_bytes(path, 4_000_000, message)
    try:
        value = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(message) from error
    if not isinstance(value, dict) and not (allow_array and isinstance(value, list)):
        raise ValueError("Expected a JSON object")
    return value


def _run_candidate(work, backend, timeout):
    from ..mvp_agent import BubblewrapSandbox, MVPAgentConfig

    sandbox = BubblewrapSandbox(
        work,
        MVPAgentConfig(
            execution_backend=backend,
            max_command_seconds=timeout,
            max_tool_output_chars=2000,
            max_memory_bytes=3 * 1024**3,
        ),
    )
    return sandbox.run_python(
        ("runner.py", "reduce.py", "cases.json", "actual.json"), timeout_seconds=timeout
    )


def grade(
    task, submission, *, backend="bubblewrap", timeout=120, metadata=None, _candidate_executor=None
):
    """Trusted referee stays outside submitted-code execution and owns comparisons."""
    validate_task(task)
    if TASKS[task]["fields"] and importlib.util.find_spec("h5py") is None:
        raise ValueError("RZ grading requires h5py; install simjecture[flash-demo] or [workspace]")
    if _candidate_executor is None:
        from ..execution import require_execution_backend

        require_execution_backend(backend)
    submission = Path(submission).resolve()
    checks, error = [], None
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="simjecture-bench-") as temporary:
        root = Path(temporary)
        expected_cases = unpack(root / "original", task)
        protected = {
            str(p.relative_to(root / "original")): digest(p)
            for p in (root / "original").rglob("*")
            if p.is_file()
        }
        def _raw_intact(name, checksum):
            path = submission / "raw" / name
            try:
                st = path.lstat()
                return stat.S_ISREG(st.st_mode) and digest(path) == checksum
            except OSError:
                return False

        intact = all(_raw_intact(name, checksum) for name, checksum in protected.items())
        holdouts = fixtures.create(root / "holdouts", task, secrets.randbits(64))
        function = reference.csv_result if task == "csv-energy" else reference.rz_result
        expected = {name: function(path) for name, path in (expected_cases | holdouts).items()}
        work = root / "candidate"
        work.mkdir()
        manifest = {}
        for name, path in (expected_cases | holdouts).items():
            shutil.copytree(path, work / "inputs" / name)
            manifest[name] = f"inputs/{name}"
        (work / "cases.json").write_text(json.dumps(manifest))
        shutil.copyfile(HERE / "candidate_runner.py", work / "runner.py")
        reducer = submission / "reduce.py"
        try:
            reducer_bytes = _read_regular_bytes(
                reducer, 1_000_000, "Missing bounded, self-contained reduce.py"
            )
            (work / "reduce.py").write_bytes(reducer_bytes)
            result = (_candidate_executor or _run_candidate)(work, backend, timeout)
            if result.returncode != 0 or result.timed_out or result.workspace_exceeded:
                raise ValueError(f"Reducer failed: {result.stderr[-1000:]}")
            actual = _read_json(work / "actual.json")
        except (ValueError, OSError, RuntimeError) as failure:
            actual, error = {}, str(failure)[:1500]
        for name, (target, _curves) in expected.items():
            checks += reference.comparisons(actual.get(name), target, f"{name}:")
        try:
            saved = _read_json(submission / "result.json")
        except (OSError, ValueError):
            saved = {}
        if not isinstance(saved.get("cases"), dict):
            saved["cases"] = {}
        for name in expected_cases:
            checks += reference.comparisons(
                saved.get("cases", {}).get(name), expected[name][0], f"saved:{name}:"
            )
        if task == "rz-diagnostics":
            diffs = {
                key: abs(expected["n128"][0][key] - expected["n64"][0][key])
                / max(abs(expected["n128"][0][key]), 1e-12)
                for key in ("K_in_peak_J", "E_rad_total_J", "E_rad_compression_J")
            }
            checks += reference.comparisons(saved.get("relative_grid_differences"), diffs, "grid:")
            try:
                plot = _read_json(submission / "plot-data.json")
            except (OSError, ValueError):
                plot = {}
            if not isinstance(plot.get("cases"), dict):
                plot["cases"] = {}
            for name in expected_cases:
                checks += reference.comparisons(
                    plot.get("cases", {}).get(name), expected[name][1], f"plot:{name}:"
                )
        findings = submission / "FINDINGS.md"
        try:
            findings_bytes = _read_regular_bytes(
                findings, 999_999, "Missing bounded regular FINDINGS.md"
            )
            delivered = bool(findings_bytes.decode("utf-8").strip())
        except (OSError, ValueError, UnicodeDecodeError):
            delivered = False
        report = {
            "schema_version": "0.1.0",
            "pack_version": PACK_VERSION,
            "task": task,
            "task_contract_sha256": hashlib.sha256(instruction(task).encode()).hexdigest(),
            "passed": intact and delivered and all(c["passed"] for c in checks),
            "checks": checks,
            "intact_inputs": intact,
            "findings_present": delivered,
            "error": error,
            "grading_wall_seconds": time.monotonic() - start,
            "execution_backend": backend,
            "comparison_scope": "finite numerical contract",
            "scientific_claim_approved": False,
            "trial": {
                key: (metadata or {}).get(key)
                for key in (
                    "model",
                    "agent",
                    "settings",
                    "wall_seconds",
                    "input_tokens",
                    "output_tokens",
                    "cached_input_tokens",
                    "reasoning_output_tokens",
                    "requests_without_usage",
                    "agent_version",
                    "model_version",
                    "comparison",
                    "cache_write_input_tokens",
                    "max_request_input_tokens",
                    "first_verified_completion_seconds",
                    "reported_cost_usd",
                )
            },
            "usage_note": "Null means unknown; manual metadata is not provider billing evidence.",
        }
        trial_id = _safe_trial_id((metadata or {}).get("trial_id"))
        if trial_id is None:
            manifest = submission / "benchmark.json"
            try:
                prepared = _read_json(manifest)
            except (OSError, ValueError):
                prepared = {}
            if prepared.get("task") in (None, task):
                trial_id = _safe_trial_id(prepared.get("trial_id"))
        report["trial"]["trial_id"] = (
            trial_id or hashlib.sha256(str(submission).encode()).hexdigest()
        )
        if task == "rz-diagnostics" and report["passed"]:
            report["verified_plot_data"] = {name: expected[name][1] for name in expected_cases}
    return report


def render_verified_plots(task, submission, report, output):
    if task != "rz-diagnostics" or not report["passed"]:
        return
    import matplotlib

    matplotlib.use("Agg")
    from matplotlib import pyplot as plt

    curves = report["verified_plot_data"]
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    fig, axes = plt.subplots(1, 2, figsize=(10, 4))
    for name, data in curves.items():
        axes[0].plot([t * 1e9 for t in data["time_s"]], data["inward_kinetic_J"], label=name)
        axes[1].plot(
            [t * 1e9 for t in data["radiation_time_s"]], data["cumulative_radiation_J"], label=name
        )
    for axis, title in zip(
        axes, ("Inward kinetic energy", "Escaped broadband radiation"), strict=True
    ):
        axis.set(xlabel="Time (ns)", ylabel="Energy (J)", title=title)
        axis.legend()
    fig.tight_layout()
    fig.savefig(output / "verified-energies.png", dpi=150)
    plt.close(fig)


def configure_parser(parser):
    commands = parser.add_subparsers(dest="bench_command", required=True)
    commands.add_parser("list")
    run = commands.add_parser(
        "run", help="Run fresh timed coding-agent trials, including custom models"
    )
    run.add_argument(
        "--config", type=Path, required=True, help="JSON array of agent/model configurations"
    )
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("--repeats", type=int, default=5)
    run.add_argument("--workers", type=int, default=4)
    run.add_argument("--tasks", choices=tuple(TASKS), nargs="+")
    run.add_argument("--task-repeats", action="append", help="Override repetitions: TASK=COUNT")
    run.add_argument("--numerical-python", type=Path)
    run.add_argument(
        "--workspace", type=Path, help="Workspace root to receive completed public grades"
    )
    leaderboard = commands.add_parser("leaderboard")
    leaderboard.add_argument(
        "--reports",
        type=Path,
        nargs="+",
        required=True,
        help="Individual grades, JSON arrays or downloaded reports bundles",
    )
    leaderboard.add_argument("--output", type=Path)
    leaderboard.add_argument("--minimum-trials", type=int, default=5)
    page = commands.add_parser("export-page")
    page.add_argument(
        "--output", type=Path, required=True, help="Standalone read-only leaderboard HTML"
    )
    for command in ("prepare", "grade", "export"):
        sub = commands.add_parser(command)
        sub.add_argument("task", choices=tuple(TASKS))
        sub.add_argument("--output", type=Path, required=True)
        if command == "grade":
            sub.add_argument("--submission", type=Path, required=True)
            sub.add_argument(
                "--execution-backend",
                choices=("bubblewrap", "proot-cooperative", "process-cooperative"),
                default="bubblewrap",
            )
            sub.add_argument("--model")
            sub.add_argument("--agent")
            sub.add_argument(
                "--metadata", type=Path, help="Timed runner's trial measurements/configuration"
            )
    parser.set_defaults(handler=cli)


def cli(args):
    try:
        if args.bench_command == "list":
            result = catalogue()
        elif args.bench_command == "run":
            from .runner import cli as run_cli

            result = run_cli(args)
        elif args.bench_command == "leaderboard":
            from .leaderboard import summarize

            reports = []
            for path in args.reports:
                value = _read_json(path, allow_array=True)
                if isinstance(value, dict) and "reports" in value:
                    value = value["reports"]
                if not isinstance(value, list):
                    value = [value]
                reports.extend(value)
            result = summarize(reports, minimum_trials=args.minimum_trials)
            if args.output:
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(json.dumps(result, indent=2) + "\n")
        elif args.bench_command == "export-page":
            from .official import export_page

            result = export_page(args.output)
        elif args.bench_command == "prepare":
            result = prepare(args.task, args.output)
        elif args.bench_command == "export":
            from .exporter import export

            result = export(args.task, args.output)
        else:
            metadata = _read_json(args.metadata) if args.metadata else {}
            metadata.update(
                {
                    key: value
                    for key, value in {"model": args.model, "agent": args.agent}.items()
                    if value is not None
                }
            )
            result = grade(
                args.task,
                args.submission,
                backend=args.execution_backend,
                metadata=metadata,
            )
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(result, indent=2) + "\n")
            render_verified_plots(
                args.task, args.submission, result, args.output.parent / "verified-plots"
            )
        print(json.dumps({k: v for k, v in result.items() if k != "verified_plot_data"}, indent=2))
        return int(args.bench_command == "grade" and not result["passed"])
    except (ValueError, OSError, RuntimeError) as error:
        print(str(error))
        return 2
