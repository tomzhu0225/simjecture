"""Task integrity, numeric controls, isolated execution and visible GUI entry."""

import copy
import csv
import functools
import json
import math
import re
import shutil
import tomllib
from pathlib import Path

import numpy as np
import pytest

from conjecture_solver.execution import probe_execution_backend
from conjecture_solver.llm_bench import fixtures, reference
from conjecture_solver.llm_bench import pack as benchmark_pack
from conjecture_solver.llm_bench.exporter import export
from conjecture_solver.llm_bench.pack import HERE, grade, prepare, render_verified_plots
from conjecture_solver.web.application import SimjectureWebApplication
from tests.conftest import serve_http


@pytest.fixture(scope="module", autouse=True)
def unpacked_records(tmp_path_factory):
    """Unpack and SHA-256-verify rz-records.tar.xz once per module."""
    cache_root = tmp_path_factory.mktemp("rz-records")
    benchmark_pack.unpack(cache_root, "rz-diagnostics")
    verified_dirs: dict[Path, tuple[str, bool, tuple[tuple[str, int, int], ...]]] = {}
    real_rz_result = reference.rz_result
    real_csv_result = reference.csv_result
    result_cache: dict[tuple[str, str], tuple[dict, dict]] = {}

    def _dir_signature(path: Path) -> tuple[tuple[str, int, int], ...]:
        return tuple(
            (p.name, p.stat().st_size, p.stat().st_mtime_ns)
            for p in sorted(path.iterdir())
        )

    def fast_unpack(root, task):
        benchmark_pack.validate_task(task)
        root = Path(root)
        include_fields = benchmark_pack.TASKS[task]["fields"]
        for case in ("n64", "n128"):
            src_dir = cache_root / case
            dst_dir = root / case
            dst_dir.mkdir(parents=True, exist_ok=True)
            for src in src_dir.iterdir():
                if not include_fields and src.suffix != ".csv":
                    continue
                shutil.copyfile(src, dst_dir / src.name)
            verified_dirs[dst_dir.resolve()] = (case, include_fields, _dir_signature(dst_dir))
        return {name: root / name for name in ("n64", "n128")}

    @functools.wraps(real_rz_result)
    def cached_rz_result(directory):
        resolved = Path(directory).resolve()
        marker = verified_dirs.get(resolved)
        if marker is not None and marker[1] and _dir_signature(resolved) == marker[2]:
            key = ("rz", marker[0])
            if key not in result_cache:
                result_cache[key] = real_rz_result(resolved)
            return copy.deepcopy(result_cache[key])
        return real_rz_result(directory)

    @functools.wraps(real_csv_result)
    def cached_csv_result(directory):
        resolved = Path(directory).resolve()
        marker = verified_dirs.get(resolved)
        if marker is not None and _dir_signature(resolved) == marker[2]:
            key = ("csv", marker[0])
            if key not in result_cache:
                result_cache[key] = real_csv_result(resolved)
            return copy.deepcopy(result_cache[key])
        return real_csv_result(directory)

    mp = pytest.MonkeyPatch()
    mp.setattr(benchmark_pack, "unpack", fast_unpack)
    mp.setattr(reference, "rz_result", cached_rz_result)
    mp.setattr(reference, "csv_result", cached_csv_result)
    try:
        yield cache_root
    finally:
        mp.undo()


def oracle(task, path):
    prepare(task, path)
    function = reference.csv_result if task == "csv-energy" else reference.rz_result
    values = {name: function(path / "raw" / name) for name in ("n64", "n128")}
    result = {"cases": {name: value[0] for name, value in values.items()}}
    if task == "rz-diagnostics":
        result["relative_grid_differences"] = {
            key: abs(values["n128"][0][key] - values["n64"][0][key])
            / max(abs(values["n128"][0][key]), 1e-12)
            for key in ("K_in_peak_J", "E_rad_total_J", "E_rad_compression_J")
        }
        (path / "plot-data.json").write_text(
            json.dumps({"cases": {name: value[1] for name, value in values.items()}})
        )
    (path / "result.json").write_text(json.dumps(result))
    (path / "reduce.py").write_text(
        (HERE / "reference.py").read_text()
        + f"\ndef reduce_case(directory):\n    return {function.__name__}"
        + "(directory)[0]\n"
    )
    (path / "FINDINGS.md").write_text("Oracle control only; no physical claim approval.")


@pytest.fixture
def bubblewrap():
    if not probe_execution_backend("bubblewrap")["available"]:
        pytest.skip("Bubblewrap namespaces are required for submitted-code grading")


def test_closed_form_csv_and_unpaired_rejection(tmp_path):
    cases = fixtures.create(tmp_path / "fixtures", "csv-energy", 104)
    totals = []
    for path in cases.values():
        with (path / "radiation_boundary.csv").open() as stream:
            increments = [float(row["escaped_energy_erg"]) for row in csv.DictReader(stream)]
        result, curves = reference.csv_result(path)
        assert math.isclose(result["E_rad_total_J"], sum(increments) * 1e-7)
        assert math.isclose(curves["cumulative_radiation_J"][-1], result["E_rad_total_J"])
        totals.append(result["E_rad_total_J"])
    assert len(set(totals)) == 3
    file = next(iter(cases.values())) / "operator_budget.csv"
    file.write_text(
        "\n".join(
            line for line in file.read_text().splitlines() if not line.startswith("radiation_after")
        )
        + "\n"
    )
    with pytest.raises(ValueError, match="Unpaired"):
        reference.csv_result(file.parent)


def test_closed_form_rz_leaf_volume_and_clock(tmp_path):
    h5py = pytest.importorskip("h5py")
    path = next(iter(fixtures.create(tmp_path / "fields", "rz-diagnostics", 19).values()))
    for step, file in enumerate(sorted(path.glob("stagnation_hdf5_plt_cnt_*"))):
        clock = (0, 1e-9, 2.3e-9, 4.6e-9, 8e-9)[step]
        with h5py.File(file, "w") as f:
            f["real scalars"] = np.array(
                [(b"time", clock)], dtype=[("name", "S80"), ("value", "f8")]
            )
            f["node type"] = [1, 2, 1]
            f["bounding box"] = [
                [[0, 1], [0, 1], [0, 1]],
                [[0, 2], [0, 1], [0, 1]],
                [[1, 2], [0, 1], [0, 1]],
            ]
            for key, value in {
                "dens": 1,
                "line": 1,
                "velx": -2,
                "vely": 3,
                "velz": 0,
                "magx": 2,
                "magy": 0,
                "magz": 0,
                "eint": 10 + step,
                "erad": 1,
            }.items():
                a = np.full((3, 1, 1, 1), float(value))
                a[1] = 1e25  # Covered field contributes nothing.
                f[key] = a
    result, curves = reference.rz_result(path)
    assert math.isclose(result["K_in_peak_J"], 8 * math.pi * 1e-7)
    assert math.isclose(result["delta_stored_J"], 16 * math.pi * 1e-7)
    assert result["t_ref_ns"] == 0
    assert result["mechanism_proven"] is False
    assert len(curves["time_s"]) == 5
    assert reference.comparisons({"time_s": [1e-9]}, {"time_s": [2e-9]})[0]["passed"] is False


def test_tracer_radius_aggregates_equal_centres_before_interpolation():
    radii = np.array([1, 1, 2, 2, 3, 3])
    masses = np.array([1, 3, 4, 2, 0, 0])
    for permutation in np.random.default_rng(13).permuted(np.tile(np.arange(6), (40, 1)), axis=1):
        assert math.isclose(
            reference.tracer_radius(radii[permutation], masses[permutation]), 1 + 1 / 6
        )
    assert reference.tracer_radius([1, 1], [2, 4]) == 1
    with pytest.raises(ValueError, match="positive"):
        reference.tracer_radius([1, 2], [0, 0])
    with pytest.raises(ValueError, match="Invalid"):
        reference.tracer_radius([1, 2], [1, -1])


def test_float32_fields_are_promoted_before_products(tmp_path):
    """Python scalar shell integrals independently fix the arithmetic precision."""
    h5py = pytest.importorskip("h5py")
    directory = next(iter(fixtures.create(tmp_path / "precision", "rz-diagnostics", 91).values()))
    density = np.array([[0.43891, 1.9827], [1.12988, 0.74321]], dtype="f4")
    tracer = np.array([[0.322129, 0.749121], [0.788918, 0.217814]], dtype="f4")
    velocity = np.float32(-2.327491)
    eint = np.float32(10.217)
    # dr=dz=1 cm, hence the two shell-cell volumes are pi and 3*pi cm^3.
    mass = math.fsum(
        float(density[z, r]) * math.pi * (1 if r == 0 else 3) for z in range(2) for r in range(2)
    )
    bins = [
        math.fsum(
            float(density[z, r]) * float(tracer[z, r]) * math.pi * (1 if r == 0 else 3)
            for z in range(2)
        )
        for r in range(2)
    ]
    half = 0.5 * sum(bins)
    radius = 0.5 if half <= bins[0] else 0.5 + (half - bins[0]) / bins[1]
    for step, path in enumerate(sorted(directory.glob("stagnation_hdf5_plt_cnt_*"))):
        with h5py.File(path, "w") as file:
            file["real scalars"] = np.array(
                [(b"time", step * 1e-9)], dtype=[("name", "S80"), ("value", "f8")]
            )
            file["node type"] = [1]
            file["bounding box"] = [[[0, 2], [0, 2], [0, 1]]]
            file["dens"] = density.reshape(1, 1, 2, 2)
            file["line"] = tracer.reshape(1, 1, 2, 2)
            for key, value in {
                "velx": velocity,
                "vely": 0,
                "velz": 0,
                "magx": 0,
                "magy": 0,
                "magz": 0,
                "eint": eint + step,
            }.items():
                file[key] = np.full((1, 1, 2, 2), value, dtype="f4")
    result, curves = reference.rz_result(directory)
    assert result["K_in_peak_J"] == pytest.approx(
        0.5 * mass * float(velocity) ** 2 * 1e-7, rel=1e-14
    )
    assert curves["tracer_r50_mm"] == pytest.approx([radius * 10] * 5, rel=1e-14)


@pytest.mark.parametrize("task", ["csv-energy", "rz-diagnostics"])
def test_real_recorded_oracle_and_noop(tmp_path, bubblewrap, task):
    path = tmp_path / "task"
    oracle(task, path)
    report = grade(task, path)
    assert report["passed"], report["error"]
    assert report["scientific_claim_approved"] is False
    assert report["trial"]["input_tokens"] is None
    if task == "rz-diagnostics":
        render_verified_plots(task, path, report, tmp_path / "plots")
        assert (tmp_path / "plots/verified-energies.png").is_file()
    (path / "reduce.py").unlink()
    assert grade(task, path)["passed"] is False


def test_constant_answers_and_modified_inputs_rejected(tmp_path, bubblewrap):
    path = tmp_path / "task"
    oracle("csv-energy", path)
    answer = reference.csv_result(path / "raw/n64")[0]
    (path / "reduce.py").write_text(f"def reduce_case(directory):\n    return {answer!r}\n")
    report = grade("csv-energy", path)
    assert not report["passed"]
    assert any(not c["passed"] for c in report["checks"] if c["metric"].startswith("holdout"))
    oracle_path = tmp_path / "modified"
    oracle("csv-energy", oracle_path)
    (oracle_path / "raw/n64/radiation_boundary.csv").write_text("modified")
    (oracle_path / "result.json").write_text('{"cases":[]}')
    report = grade("csv-energy", oracle_path)
    assert not report["intact_inputs"] and not report["passed"]


def test_harbor_export_keeps_verifier_out_of_agent_image(tmp_path):
    export("csv-energy", tmp_path / "export")
    root = tmp_path / "export"
    spec = tomllib.loads((root / "task.toml").read_text())
    assert spec["verifier"]["environment_mode"] == "separate"
    assert spec["agent"]["user"] == "agent"
    assert spec["environment"]["network_mode"] == "public"
    assert not list((root / "environment").rglob("*reference*"))
    assert not list((root / "environment").rglob("*plt_cnt*"))
    compile((root / "tests/driver.py").read_text(), "driver", "exec")
    compile((root / "solution/solve.py").read_text(), "solve", "exec")


def test_missing_hdf5_extra_reports_setup_error_before_execution(tmp_path, monkeypatch):
    monkeypatch.setattr(benchmark_pack.importlib.util, "find_spec", lambda name: None)
    with pytest.raises(ValueError, match="requires h5py"):
        grade("rz-diagnostics", tmp_path)


def test_browser_benchmark_preparation_and_failed_grading(tmp_path, bubblewrap, chromium_browser):
    from playwright.sync_api import expect

    app = SimjectureWebApplication(scan_roots=(tmp_path,), runs_root=tmp_path / "runs")
    errors: list[str] = []
    with serve_http(app) as base:
        context = chromium_browser.new_context(viewport={"width": 1440, "height": 1000})
        context.on("page", lambda p: p.on("pageerror", lambda error: errors.append(str(error))))
        page = context.new_page()
        try:
            page.goto(f"{base}/workspace#benchmarks", wait_until="domcontentloaded")
            expect(page.locator("#benchmark-tasks")).to_contain_text("CSV energy")
            page.locator("#benchmark-your-work > summary").click()
            page.locator("#benchmark-tasks button").first.click()
            expect(page.locator("#chat-input")).to_have_value(
                re.compile("Complete the benchmark")
            )
            assert len(app.workspace.projects()) == 1
            assert not list(app.workspace.projects_root.glob("*/turns/*"))
            page.locator('[data-view="benchmarks"]').click()
            page.locator("#benchmark-projects button").first.click()
            expect(page.locator("#benchmark-report")).to_contain_text(
                '"passed": false', timeout=30000
            )
            assert not errors
        finally:
            context.close()
