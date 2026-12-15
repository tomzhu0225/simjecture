"""WarpX compile-only and known-mode physics qualification builders."""

from __future__ import annotations

import hashlib
import math
import os
import subprocess
from collections.abc import Sequence
from pathlib import Path
from statistics import median
from typing import Any

from ._hashing import _canonical_json, _sha256_text, _warpx_versions_equivalent
from .base import NormalizedResult, RunPackage
from .warpx_models import (
    WarpXCalibrationPoint,
    WarpXCompiledCase,
    WarpXExecutionProfile,
    WarpXNumericalConfig,
    WarpXPairSummary,
    WarpXPhysicalConfig,
    WarpXPhysicsQualificationRecord,
    WarpXQualificationRecord,
    WarpXQualifiedScope,
    WarpXRunnerKind,
)


def warpx_physics_qualification_hash(record: WarpXPhysicsQualificationRecord) -> str:
    def without_timestamps(value: Any) -> Any:
        if isinstance(value, dict):
            return {
                key: without_timestamps(item) for key, item in value.items() if key != "created_at"
            }
        if isinstance(value, list):
            return [without_timestamps(item) for item in value]
        return value

    return _sha256_text(_canonical_json(without_timestamps(record.model_dump(mode="json"))))


def build_warpx_physics_qualification(
    *,
    compile_qualification: WarpXQualificationRecord,
    calibration_results: Sequence[NormalizedResult],
    scope: WarpXQualifiedScope,
    analytic_reference_growth_rate: float,
    analytic_candidate_growth_rate: float,
    minimum_seed_count: int = 4,
    minimum_resolution_count: int = 2,
    minimum_effective_rate_separation: float = 0.1,
    maximum_median_rate_shift: float = 0.03,
) -> WarpXPhysicsQualificationRecord:
    points: list[WarpXCalibrationPoint] = []
    physical_configs: list[WarpXPhysicalConfig] = []
    numerical_configs: list[WarpXNumericalConfig] = []
    for result in calibration_results:
        diagnostics = result.diagnostics
        pair = WarpXPairSummary.model_validate(diagnostics["pair_summary"])
        profile = WarpXExecutionProfile.model_validate(diagnostics["execution_profile"])
        physical = WarpXPhysicalConfig.model_validate(diagnostics["physical"])
        numerical = WarpXNumericalConfig.model_validate(diagnostics["numerical"])
        resolution_id = (
            f"g{numerical.grid_cells}_ppc{numerical.electron_macroparticles_per_cell}_"
            f"dt{numerical.time_step_omega_pe:g}"
        )
        physical_configs.append(physical)
        numerical_configs.append(numerical)
        points.append(
            WarpXCalibrationPoint(
                seed=numerical.random_seed,
                resolution_id=resolution_id,
                grid_cells=numerical.grid_cells,
                electron_macroparticles_per_cell=(numerical.electron_macroparticles_per_cell),
                time_step_omega_pe=numerical.time_step_omega_pe,
                run_package_hash=str(diagnostics["run_package_hash"]),
                normalized_result_hash=_sha256_text(
                    _canonical_json(result.model_dump(mode="json"))
                ),
                execution_profile=profile,
                numerical_validity_passed=bool(
                    diagnostics["validity_gates"]["numerical_validity_passed"]
                ),
                reference_growth_rate=pair.reference.effective_growth_rate_omega_pe,
                candidate_growth_rate=pair.candidate.effective_growth_rate_omega_pe,
                reference_amplitude_ratio=pair.reference.amplitude_ratio,
                candidate_amplitude_ratio=pair.candidate.amplitude_ratio,
                reference_classification=pair.reference.classification,
                candidate_classification=pair.candidate.classification,
                reference_diagnostic_manifest_hash=(pair.reference.diagnostic_manifest_hash),
                candidate_diagnostic_manifest_hash=(pair.candidate.diagnostic_manifest_hash),
            )
        )

    seed_set = {point.seed for point in points}
    resolution_set = {point.resolution_id for point in points}
    matrix_keys = {(point.seed, point.resolution_id) for point in points}
    matrix_complete = (
        len(seed_set) >= minimum_seed_count
        and len(resolution_set) >= minimum_resolution_count
        and len(matrix_keys) == len(points) == len(seed_set) * len(resolution_set)
        and all(
            {point.seed for point in points if point.resolution_id == resolution_id} == seed_set
            for resolution_id in resolution_set
        )
    )

    def medians(attribute: str) -> dict[str, float]:
        return {
            resolution_id: float(
                median(
                    getattr(point, attribute)
                    for point in points
                    if point.resolution_id == resolution_id
                )
            )
            for resolution_id in sorted(resolution_set)
        }

    reference_medians = medians("reference_growth_rate")
    candidate_medians = medians("candidate_growth_rate")

    def median_range(values: dict[str, float]) -> float:
        return max(values.values()) - min(values.values()) if values else math.inf

    manifest_hashes = {
        digest
        for point in points
        for digest in (
            point.reference_diagnostic_manifest_hash,
            point.candidate_diagnostic_manifest_hash,
        )
    }
    checks = {
        "compile_qualification_passed": compile_qualification.passed,
        "compile_package_is_in_calibration_matrix": (
            compile_qualification.package_hash in {point.run_package_hash for point in points}
        ),
        "calibration_matrix_complete": matrix_complete,
        "calibration_packages_are_unique": (
            len({point.run_package_hash for point in points}) == len(points)
        ),
        "calibration_diagnostics_are_unique": len(manifest_hashes) == 2 * len(points),
        "calibration_profiles_were_unqualified": all(
            not point.execution_profile.qualified_for_scientific_evidence for point in points
        ),
        "calibration_runners_are_not_fixtures": all(
            point.execution_profile.runner_kind is not WarpXRunnerKind.CONTRACT_FIXTURE
            for point in points
        ),
        "calibration_configurations_are_in_scope": all(
            physical == scope.physical and not scope.validation_errors(physical, numerical)
            for physical, numerical in zip(physical_configs, numerical_configs, strict=True)
        ),
        "all_calibration_runs_are_numerically_valid": all(
            point.numerical_validity_passed for point in points
        ),
        "all_reference_cases_match_damped_oracle": all(
            point.reference_classification == "damped" for point in points
        ),
        "all_candidate_cases_match_unstable_oracle": all(
            point.candidate_classification == "unstable" for point in points
        ),
        "all_pairs_exceed_effective_rate_separation": all(
            point.candidate_growth_rate - point.reference_growth_rate
            >= minimum_effective_rate_separation
            for point in points
        ),
        "reference_median_rate_is_resolution_converged": (
            median_range(reference_medians) <= maximum_median_rate_shift
        ),
        "candidate_median_rate_is_resolution_converged": (
            median_range(candidate_medians) <= maximum_median_rate_shift
        ),
    }
    passed = all(checks.values())
    return WarpXPhysicsQualificationRecord(
        compile_qualification=compile_qualification,
        calibration_points=tuple(
            sorted(points, key=lambda point: (point.resolution_id, point.seed))
        ),
        scope=scope,
        analytic_reference_growth_rate=analytic_reference_growth_rate,
        analytic_candidate_growth_rate=analytic_candidate_growth_rate,
        minimum_seed_count=minimum_seed_count,
        minimum_resolution_count=minimum_resolution_count,
        minimum_effective_rate_separation=minimum_effective_rate_separation,
        maximum_median_rate_shift=maximum_median_rate_shift,
        median_reference_rates_by_resolution=reference_medians,
        median_candidate_rates_by_resolution=candidate_medians,
        checks=checks,
        passed=passed,
        authorizes_scientific_evidence=passed,
    )


def qualified_warpx_profile(
    record: WarpXPhysicsQualificationRecord,
    *,
    runner_kind: WarpXRunnerKind = WarpXRunnerKind.LOCAL_CPU,
) -> WarpXExecutionProfile:
    if not record.passed:
        raise ValueError("a failed physics qualification cannot create a profile")
    qualification_hash = warpx_physics_qualification_hash(record)
    return WarpXExecutionProfile(
        profile_id=f"warpx_qualified_{qualification_hash[:16]}",
        runner_kind=runner_kind,
        warpx_version=record.compile_qualification.expected_warpx_version,
        qualification_hash=qualification_hash,
        qualified_for_scientific_evidence=True,
    )


def qualify_warpx_picmi_compiler(
    run: RunPackage,
    *,
    python_executable: Path,
    work_directory: Path,
    profile_id: str = "warpx_cpu_26_12_compile",
) -> WarpXQualificationRecord:
    """Import WarpX and compile both generated PICMI cases without evolving them."""

    expected_version = str(run.payload["expected_warpx_version"])
    python_executable = python_executable.resolve()
    work_directory = work_directory.resolve()
    checks: dict[str, bool] = {}
    compiled: dict[str, str] = {}
    observed_version: str | None = None
    work_directory.mkdir(parents=True, exist_ok=True)
    isolated_env = {**os.environ, "PYTHONNOUSERSITE": "1"}
    try:
        version = subprocess.run(
            [
                str(python_executable),
                "-c",
                "import importlib.metadata; print(importlib.metadata.version('pywarpx'))",
            ],
            env=isolated_env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        checks["runtime_import"] = False
        checks["runtime_version"] = False
    else:
        observed_version = version.stdout.strip() if version.returncode == 0 else None
        checks["runtime_import"] = version.returncode == 0
        checks["runtime_version"] = (
            observed_version is not None
            and bool(observed_version)
            and _warpx_versions_equivalent(
                observed_version,
                expected_version,
            )
        )

    for case_payload in run.payload["cases"]:
        case = WarpXCompiledCase.model_validate(case_payload)
        case_dir = work_directory / case.case_name
        case_dir.mkdir(parents=True, exist_ok=True)
        script_path = case_dir / "run_picmi.py"
        script_path.write_text(case.script)
        try:
            execution = subprocess.run(
                [str(python_executable), str(script_path), "--compile-only"],
                cwd=case_dir,
                env=isolated_env,
                capture_output=True,
                text=True,
                timeout=180,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            checks[f"compile_{case.case_name}"] = False
            continue
        input_path = case_dir / "inputs"
        success = execution.returncode == 0 and input_path.exists()
        checks[f"compile_{case.case_name}"] = success
        if success:
            compiled[case.case_name] = hashlib.sha256(input_path.read_bytes()).hexdigest()

    return WarpXQualificationRecord(
        profile_id=profile_id,
        package_hash=run.package_hash,
        expected_warpx_version=expected_version,
        observed_warpx_version=observed_version,
        compiled_case_hashes=compiled,
        checks=checks,
        passed=bool(checks) and all(checks.values()),
    )
