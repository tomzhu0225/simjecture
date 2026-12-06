"""Typed WarpX/PICMI configuration, summary, and qualification models."""

from __future__ import annotations

import math
import platform
import re
from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import Field, model_validator

from ..models import StrictModel, utc_now
from ..search import SymmetricMixtureCandidate
from ._hashing import _sha256_text

ELECTRON_CHARGE_C = 1.602176634e-19
ELECTRON_MASS_KG = 9.1093837139e-31
VACUUM_PERMITTIVITY_F_M = 8.8541878128e-12
SPEED_OF_LIGHT_M_S = 299792458.0

WARPX_ADAPTER_VERSION = "0.3.0"
WARPX_CONTRACT_VERSION = "warpx_picmi_pair_v1"
WARPX_ACTION = "warpx_kinetic_sufficiency_confirmation"
WARPX_MODEL = "warpx_electrostatic_1d3v_pic"
WARPX_REQUIRED_DIAGNOSTICS = (
    "dominant_linear_mode",
    "distribution_moments",
    "field_energy",
    "gauss_residual",
    "openpmd_electric_field",
    "particle_energy",
)


class WarpXRunnerKind(StrEnum):
    CONTRACT_FIXTURE = "contract_fixture"
    LOCAL_CPU = "local_cpu"
    SITE_SCHEDULER = "site_scheduler"


class WarpXExecutionProfile(StrictModel):
    """Identity and trust status of the process that executes a run package."""

    profile_id: str = Field(min_length=1)
    runner_kind: WarpXRunnerKind
    warpx_version: str = Field(min_length=1)
    openpmd_backend: Literal["h5"] = "h5"
    qualification_hash: str | None = None
    qualified_for_scientific_evidence: bool = False

    @model_validator(mode="after")
    def qualification_is_coherent(self) -> WarpXExecutionProfile:
        if self.runner_kind is WarpXRunnerKind.CONTRACT_FIXTURE:
            if self.qualified_for_scientific_evidence or self.qualification_hash is not None:
                raise ValueError("a contract fixture can never be qualified as scientific evidence")
        elif self.qualified_for_scientific_evidence:
            if self.qualification_hash is None:
                raise ValueError("an evidence-qualified profile requires a qualification hash")
            if re.fullmatch(r"[0-9a-f]{64}", self.qualification_hash) is None:
                raise ValueError("qualification_hash must match ^[0-9a-f]{64}$")
        elif self.qualification_hash is not None:
            raise ValueError("an unqualified execution profile cannot carry a qualification hash")
        return self


class WarpXPhysicalConfig(StrictModel):
    reference_density_m3: float = Field(default=1.0e18, ge=1.0e12, le=1.0e25)
    velocity_unit_m_s: float = Field(default=1.0e6, ge=1.0e3, le=2.0e7)
    wavenumber_dimensionless: float = Field(default=0.5, ge=0.1, le=2.0)
    perturbation_amplitude: float = Field(default=0.02, ge=1.0e-7, le=0.05)
    inner_pair_weight: float = Field(default=0.5, gt=0, lt=1)
    inner_drift: float = Field(default=0.95, ge=0, lt=1)
    outer_drift: float = Field(default=0.95, ge=0, lt=1)

    @model_validator(mode="after")
    def candidate_is_safe(self) -> WarpXPhysicalConfig:
        candidate = self.candidate
        if (candidate.outer_drift + 6.0 * candidate.thermal_sigma) * self.velocity_unit_m_s > (
            0.25 * SPEED_OF_LIGHT_M_S
        ):
            raise ValueError("the declared nonrelativistic distribution extends above 0.25 c")
        return self

    @property
    def candidate(self) -> SymmetricMixtureCandidate:
        return SymmetricMixtureCandidate(
            inner_pair_weight=self.inner_pair_weight,
            inner_drift=self.inner_drift,
            outer_drift=self.outer_drift,
        )

    @property
    def plasma_frequency_rad_s(self) -> float:
        return math.sqrt(
            self.reference_density_m3
            * ELECTRON_CHARGE_C**2
            / (ELECTRON_MASS_KG * VACUUM_PERMITTIVITY_F_M)
        )

    @property
    def wavenumber_m_inverse(self) -> float:
        return self.wavenumber_dimensionless * self.plasma_frequency_rad_s / self.velocity_unit_m_s

    @property
    def domain_length_m(self) -> float:
        return 2.0 * math.pi / self.wavenumber_m_inverse


class WarpXNumericalConfig(StrictModel):
    grid_cells: int = Field(default=64, ge=32, le=4096)
    electron_macroparticles_per_cell: int = Field(default=512, ge=16, le=8192)
    ion_macroparticles_per_cell: int = Field(default=16, ge=1, le=1024)
    time_step_omega_pe: float = Field(default=0.05, ge=0.001, le=0.2)
    final_time_omega_pe: float = Field(default=20.0, ge=1.0, le=500.0)
    diagnostic_interval_steps: int = Field(default=2, ge=1, le=10000)
    random_seed: int = Field(default=1, ge=1, le=2_147_483_647)
    poisson_relative_tolerance: float = Field(default=1.0e-10, ge=1.0e-14, le=1.0e-4)
    poisson_max_iterations: int = Field(default=200, ge=10, le=10000)
    minimum_diagnostic_samples: int = Field(default=50, ge=3, le=10000)
    early_window_start_omega_pe: float = Field(default=0.0, ge=0)
    early_window_end_omega_pe: float = Field(default=4.0, gt=0)
    late_window_start_omega_pe: float = Field(default=14.0, gt=0)
    late_window_end_omega_pe: float = Field(default=18.0, gt=0)
    minimum_window_samples: int = Field(default=20, ge=3, le=10000)
    damped_ratio_threshold: float = Field(default=0.75, gt=0, lt=1)
    unstable_ratio_threshold: float = Field(default=1.5, gt=1)
    maximum_relative_energy_drift: float = Field(default=0.01, gt=0, le=1.0)
    maximum_relative_gauss_residual: float = Field(default=0.01, gt=0, le=1.0)
    maximum_relative_charge_imbalance: float = Field(default=0.01, gt=0, le=1.0)
    moment_tolerance: float = Field(default=0.05, gt=0, le=0.5)
    outcome_tolerance_omega_pe: float = Field(default=0.02, gt=0, le=1.0)

    @model_validator(mode="after")
    def discrete_layout_is_valid(self) -> WarpXNumericalConfig:
        if self.grid_cells & (self.grid_cells - 1):
            raise ValueError("grid_cells must be a power of two")
        if self.electron_macroparticles_per_cell % 4:
            raise ValueError("electron_macroparticles_per_cell must be divisible by four")
        steps = self.final_time_omega_pe / self.time_step_omega_pe
        if abs(steps - round(steps)) > 1.0e-10:
            raise ValueError("final_time_omega_pe must contain an integer number of steps")
        if self.max_steps % self.diagnostic_interval_steps:
            raise ValueError("diagnostic_interval_steps must divide the total step count")
        available_samples = self.max_steps // self.diagnostic_interval_steps + 1
        if available_samples < self.minimum_diagnostic_samples:
            raise ValueError("the diagnostic cadence cannot provide the required samples")
        windows = (
            self.early_window_start_omega_pe,
            self.early_window_end_omega_pe,
            self.late_window_start_omega_pe,
            self.late_window_end_omega_pe,
        )
        if not 0 <= windows[0] < windows[1] < windows[2] < windows[3] <= self.final_time_omega_pe:
            raise ValueError("the growth windows must be ordered and inside the run")
        cadence = self.diagnostic_interval_steps * self.time_step_omega_pe
        for start, end in ((windows[0], windows[1]), (windows[2], windows[3])):
            samples = math.floor((end - start) / cadence + 1.0e-10) + 1
            if samples < self.minimum_window_samples:
                raise ValueError("a growth window cannot provide the required samples")
        return self

    @property
    def max_steps(self) -> int:
        return round(self.final_time_omega_pe / self.time_step_omega_pe)


class WarpXCompiledCase(StrictModel):
    case_name: Literal["unit_maxwellian_reference", "symmetric_mixture_candidate"]
    script: str = Field(min_length=1)
    script_hash: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def hash_matches_script(self) -> WarpXCompiledCase:
        if _sha256_text(self.script) != self.script_hash:
            raise ValueError("compiled PICMI script hash does not match its content")
        return self


class WarpXCaseSummary(StrictModel):
    case_name: Literal["unit_maxwellian_reference", "symmetric_mixture_candidate"]
    solver_converged: bool
    finite_values: bool
    diagnostic_samples: int = Field(ge=0)
    effective_growth_rate_omega_pe: float
    early_rms_amplitude_v_m: float = Field(gt=0)
    late_rms_amplitude_v_m: float = Field(gt=0)
    amplitude_ratio: float = Field(gt=0)
    early_window_sample_count: int = Field(ge=0)
    late_window_sample_count: int = Field(ge=0)
    classification: Literal["damped", "ambiguous", "unstable"]
    fundamental_amplitude_initial_v_m: float = Field(ge=0)
    fundamental_amplitude_final_v_m: float = Field(ge=0)
    initial_density_normalized: float = Field(gt=0)
    initial_mean_velocity_normalized: float
    initial_variance_normalized: float = Field(ge=0)
    relative_energy_drift: float = Field(ge=0)
    relative_gauss_residual: float = Field(ge=0)
    relative_charge_imbalance: float = Field(ge=0)
    diagnostic_manifest_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class WarpXPairSummary(StrictModel):
    contract_version: Literal["warpx_picmi_pair_v1"] = WARPX_CONTRACT_VERSION
    postprocessor_version: Literal["warpx_openpmd_v2"] = "warpx_openpmd_v2"
    runtime_warpx_version: str = Field(min_length=1)
    reference: WarpXCaseSummary
    candidate: WarpXCaseSummary

    @model_validator(mode="after")
    def cases_have_expected_roles(self) -> WarpXPairSummary:
        if self.reference.case_name != "unit_maxwellian_reference":
            raise ValueError("reference summary has the wrong case name")
        if self.candidate.case_name != "symmetric_mixture_candidate":
            raise ValueError("candidate summary has the wrong case name")
        return self


class WarpXQualificationRecord(StrictModel):
    schema_version: Literal["0.1.0"] = "0.1.0"
    profile_id: str = Field(min_length=1)
    package_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_warpx_version: str = Field(min_length=1)
    observed_warpx_version: str | None = None
    qualification_kind: Literal["picmi_compile_only"] = "picmi_compile_only"
    compiled_case_hashes: dict[str, str] = Field(default_factory=dict)
    checks: dict[str, bool]
    passed: bool
    scientific_evidence_eligible: Literal[False] = False
    host_architecture: str = Field(default_factory=platform.machine)
    created_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def pass_matches_checks(self) -> WarpXQualificationRecord:
        if not self.checks:
            raise ValueError("a qualification record requires at least one check")
        if self.passed != all(self.checks.values()):
            raise ValueError("qualification pass flag must equal the conjunction of checks")
        if self.passed and set(self.compiled_case_hashes) != {
            "unit_maxwellian_reference",
            "symmetric_mixture_candidate",
        }:
            raise ValueError("a passing qualification must compile both cases")
        return self


class WarpXQualifiedScope(StrictModel):
    physical: WarpXPhysicalConfig
    minimum_grid_cells: int = Field(default=64, ge=32)
    minimum_electron_macroparticles_per_cell: int = Field(default=512, ge=16)
    minimum_ion_macroparticles_per_cell: int = Field(default=16, ge=1)
    maximum_time_step_omega_pe: float = Field(default=0.05, gt=0)
    minimum_final_time_omega_pe: float = Field(default=20.0, gt=0)
    maximum_diagnostic_cadence_omega_pe: float = Field(default=0.1, gt=0)
    early_window_start_omega_pe: float = Field(default=0.0, ge=0)
    early_window_end_omega_pe: float = Field(default=4.0, gt=0)
    late_window_start_omega_pe: float = Field(default=14.0, gt=0)
    late_window_end_omega_pe: float = Field(default=18.0, gt=0)
    maximum_damped_ratio_threshold: float = Field(default=0.75, gt=0, lt=1)
    minimum_unstable_ratio_threshold: float = Field(default=1.5, gt=1)
    maximum_poisson_relative_tolerance: float = Field(default=1.0e-10, gt=0)
    minimum_poisson_max_iterations: int = Field(default=200, ge=10)
    minimum_diagnostic_samples: int = Field(default=50, ge=3)
    minimum_window_samples: int = Field(default=20, ge=3)
    maximum_relative_energy_drift: float = Field(default=0.01, gt=0)
    maximum_relative_gauss_residual: float = Field(default=0.01, gt=0)
    maximum_relative_charge_imbalance: float = Field(default=0.01, gt=0)
    maximum_moment_tolerance: float = Field(default=0.05, gt=0)
    minimum_outcome_tolerance_omega_pe: float = Field(default=0.02, gt=0)

    def validation_errors(
        self,
        physical: WarpXPhysicalConfig,
        numerical: WarpXNumericalConfig,
    ) -> tuple[str, ...]:
        errors: list[str] = []
        if physical != self.physical:
            errors.append("physical configuration is outside the qualified scope")
        if numerical.grid_cells < self.minimum_grid_cells:
            errors.append("grid resolution is below the qualified scope")
        if (
            numerical.electron_macroparticles_per_cell
            < self.minimum_electron_macroparticles_per_cell
        ):
            errors.append("electron particle resolution is below the qualified scope")
        if numerical.ion_macroparticles_per_cell < self.minimum_ion_macroparticles_per_cell:
            errors.append("ion particle resolution is below the qualified scope")
        if numerical.time_step_omega_pe > self.maximum_time_step_omega_pe:
            errors.append("time step is above the qualified scope")
        if numerical.final_time_omega_pe < self.minimum_final_time_omega_pe:
            errors.append("run duration is below the qualified scope")
        cadence = numerical.diagnostic_interval_steps * numerical.time_step_omega_pe
        if cadence > self.maximum_diagnostic_cadence_omega_pe:
            errors.append("diagnostic cadence is coarser than the qualified scope")
        configured_windows = (
            numerical.early_window_start_omega_pe,
            numerical.early_window_end_omega_pe,
            numerical.late_window_start_omega_pe,
            numerical.late_window_end_omega_pe,
        )
        qualified_windows = (
            self.early_window_start_omega_pe,
            self.early_window_end_omega_pe,
            self.late_window_start_omega_pe,
            self.late_window_end_omega_pe,
        )
        if any(
            abs(configured - qualified) > 1.0e-12
            for configured, qualified in zip(configured_windows, qualified_windows, strict=True)
        ):
            errors.append("growth windows differ from the qualified scope")
        if numerical.damped_ratio_threshold > self.maximum_damped_ratio_threshold:
            errors.append("damped classification gate is weaker than the qualified scope")
        if numerical.unstable_ratio_threshold < self.minimum_unstable_ratio_threshold:
            errors.append("unstable classification gate is weaker than the qualified scope")
        if numerical.poisson_relative_tolerance > self.maximum_poisson_relative_tolerance:
            errors.append("Poisson tolerance is weaker than the qualified scope")
        if numerical.poisson_max_iterations < self.minimum_poisson_max_iterations:
            errors.append("Poisson iteration limit is below the qualified scope")
        if numerical.minimum_diagnostic_samples < self.minimum_diagnostic_samples:
            errors.append("diagnostic sample gate is weaker than the qualified scope")
        if numerical.minimum_window_samples < self.minimum_window_samples:
            errors.append("window sample gate is weaker than the qualified scope")
        if numerical.maximum_relative_energy_drift > self.maximum_relative_energy_drift:
            errors.append("energy-drift gate is weaker than the qualified scope")
        if numerical.maximum_relative_gauss_residual > self.maximum_relative_gauss_residual:
            errors.append("Gauss-residual gate is weaker than the qualified scope")
        if numerical.maximum_relative_charge_imbalance > self.maximum_relative_charge_imbalance:
            errors.append("charge-imbalance gate is weaker than the qualified scope")
        if numerical.moment_tolerance > self.maximum_moment_tolerance:
            errors.append("moment gate is weaker than the qualified scope")
        if numerical.outcome_tolerance_omega_pe < self.minimum_outcome_tolerance_omega_pe:
            errors.append("outcome-separation gate is weaker than the qualified scope")
        return tuple(errors)


class WarpXCalibrationPoint(StrictModel):
    seed: int = Field(ge=1)
    resolution_id: str = Field(min_length=1)
    grid_cells: int = Field(ge=32)
    electron_macroparticles_per_cell: int = Field(ge=16)
    time_step_omega_pe: float = Field(gt=0)
    run_package_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    normalized_result_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    execution_profile: WarpXExecutionProfile
    numerical_validity_passed: bool
    reference_growth_rate: float
    candidate_growth_rate: float
    reference_amplitude_ratio: float = Field(gt=0)
    candidate_amplitude_ratio: float = Field(gt=0)
    reference_classification: Literal["damped", "ambiguous", "unstable"]
    candidate_classification: Literal["damped", "ambiguous", "unstable"]
    reference_diagnostic_manifest_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    candidate_diagnostic_manifest_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class WarpXPhysicsQualificationRecord(StrictModel):
    schema_version: Literal["0.2.0"] = "0.2.0"
    qualification_kind: Literal["known_mode_matrix_v2"] = "known_mode_matrix_v2"
    compile_qualification: WarpXQualificationRecord
    calibration_points: tuple[WarpXCalibrationPoint, ...] = Field(min_length=1)
    postprocessor_version: Literal["warpx_openpmd_v2"] = "warpx_openpmd_v2"
    scope: WarpXQualifiedScope
    analytic_reference_growth_rate: float
    analytic_candidate_growth_rate: float
    expected_reference_classification: Literal["damped"] = "damped"
    expected_candidate_classification: Literal["unstable"] = "unstable"
    minimum_seed_count: int = Field(default=4, ge=2)
    minimum_resolution_count: int = Field(default=2, ge=2)
    minimum_effective_rate_separation: float = Field(default=0.1, gt=0)
    maximum_median_rate_shift: float = Field(default=0.03, gt=0)
    median_reference_rates_by_resolution: dict[str, float]
    median_candidate_rates_by_resolution: dict[str, float]
    checks: dict[str, bool]
    passed: bool
    authorizes_scientific_evidence: bool
    created_at: datetime = Field(default_factory=utc_now)

    @model_validator(mode="after")
    def status_is_coherent(self) -> WarpXPhysicsQualificationRecord:
        if not self.checks:
            raise ValueError("physics qualification requires checks")
        if self.passed != all(self.checks.values()):
            raise ValueError("physics qualification pass flag must equal all checks")
        if self.authorizes_scientific_evidence != self.passed:
            raise ValueError("only a passing physics qualification can authorize evidence")
        return self
