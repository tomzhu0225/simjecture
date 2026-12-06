"""WarpX simulation adapter bridging compilation, scheduling, and normalization."""

from __future__ import annotations

from ..models import ExperimentSpec
from ._hashing import _canonical_json, _sha256_text, _warpx_versions_equivalent
from .base import (
    CapabilityManifest,
    CostEstimate,
    JobReference,
    JobStatus,
    NormalizedResult,
    RawResult,
    RunPackage,
    ValidationReport,
)
from .warpx_compiler import _picmi_script
from .warpx_models import (
    WARPX_ACTION,
    WARPX_ADAPTER_VERSION,
    WARPX_CONTRACT_VERSION,
    WARPX_MODEL,
    WARPX_REQUIRED_DIAGNOSTICS,
    WarpXCaseSummary,
    WarpXCompiledCase,
    WarpXExecutionProfile,
    WarpXNumericalConfig,
    WarpXPairSummary,
    WarpXPhysicalConfig,
    WarpXPhysicsQualificationRecord,
)
from .warpx_qualification import warpx_physics_qualification_hash
from .warpx_scheduler import SubprocessWarpXScheduler


class WarpXAdapter:
    _PHYSICAL_KEYS = set(WarpXPhysicalConfig.model_fields)
    _NUMERICAL_KEYS = set(WarpXNumericalConfig.model_fields)

    def __init__(
        self,
        scheduler: SubprocessWarpXScheduler,
        *,
        physics_qualification: WarpXPhysicsQualificationRecord | None = None,
    ) -> None:
        self.scheduler = scheduler
        self.physics_qualification = physics_qualification
        if scheduler.profile.qualified_for_scientific_evidence:
            if physics_qualification is None or not physics_qualification.passed:
                raise ValueError("a qualified execution profile requires its passing record")
            if scheduler.profile.qualification_hash != warpx_physics_qualification_hash(
                physics_qualification
            ):
                raise ValueError("execution profile qualification hash does not match its record")
        elif physics_qualification is not None:
            raise ValueError("an unqualified execution profile cannot carry a physics record")

    def capabilities(self) -> CapabilityManifest:
        return CapabilityManifest(
            adapter_name="warpx_picmi",
            adapter_version=WARPX_ADAPTER_VERSION,
            supported_actions=(WARPX_ACTION,),
            supported_models=(WARPX_MODEL,),
            supported_diagnostics=WARPX_REQUIRED_DIAGNOSTICS,
            supported_coordinates=("density", "mean_velocity", "variance"),
            supported_observable_kinds=("effective_fundamental_growth_rate",),
            supports_checkpoint=True,
            deterministic=False,
        )

    def _configs(
        self, experiment: ExperimentSpec
    ) -> tuple[WarpXPhysicalConfig, WarpXNumericalConfig]:
        return (
            WarpXPhysicalConfig.model_validate(experiment.physical_parameters),
            WarpXNumericalConfig.model_validate(experiment.numerical_parameters),
        )

    def validate(self, experiment: ExperimentSpec) -> ValidationReport:
        errors: list[str] = []
        warnings: list[str] = []
        if experiment.action_type != WARPX_ACTION:
            errors.append("unsupported action_type")
        unknown_physical = set(experiment.physical_parameters) - self._PHYSICAL_KEYS
        unknown_numerical = set(experiment.numerical_parameters) - self._NUMERICAL_KEYS
        if unknown_physical:
            errors.append(f"unknown physical parameters: {sorted(unknown_physical)}")
        if unknown_numerical:
            errors.append(f"unknown numerical parameters: {sorted(unknown_numerical)}")
        missing = set(WARPX_REQUIRED_DIAGNOSTICS) - set(experiment.required_diagnostics)
        extra = set(experiment.required_diagnostics) - set(WARPX_REQUIRED_DIAGNOSTICS)
        if missing:
            errors.append(f"missing required diagnostics: {sorted(missing)}")
        if extra:
            errors.append(f"unsupported diagnostics: {sorted(extra)}")
        if not errors:
            try:
                physical, numerical = self._configs(experiment)
            except ValueError as error:
                errors.append(f"invalid WarpX configuration: {error}")
            else:
                if self.physics_qualification is not None:
                    errors.extend(
                        self.physics_qualification.scope.validation_errors(
                            physical,
                            numerical,
                        )
                    )
                if numerical.grid_cells * numerical.electron_macroparticles_per_cell > 1e7:
                    warnings.append("the paired run initializes more than ten million electrons")
                cell_size = physical.domain_length_m / numerical.grid_cells
                thermal_crossing = physical.velocity_unit_m_s * (
                    numerical.time_step_omega_pe / physical.plasma_frequency_rad_s
                )
                if thermal_crossing / cell_size > 0.5:
                    warnings.append("thermal particles cross more than half a cell per step")
        return ValidationReport(valid=not errors, errors=tuple(errors), warnings=tuple(warnings))

    def estimate_cost(self, experiment: ExperimentSpec) -> CostEstimate:
        report = self.validate(experiment)
        if not report.valid:
            raise ValueError("; ".join(report.errors))
        _, numerical = self._configs(experiment)
        particles_per_case = numerical.grid_cells * (
            numerical.electron_macroparticles_per_cell + numerical.ion_macroparticles_per_cell
        )
        work = 2 * particles_per_case * numerical.max_steps
        snapshots = 2 * (numerical.max_steps // numerical.diagnostic_interval_steps + 1)
        return CostEstimate(
            compute_units=work / 100_000_000,
            wall_seconds=work / 5_000_000,
            storage_bytes=snapshots * numerical.grid_cells * 512,
        )

    def compile_input(self, experiment: ExperimentSpec) -> RunPackage:
        report = self.validate(experiment)
        if not report.valid:
            raise ValueError("; ".join(report.errors))
        physical, numerical = self._configs(experiment)
        cases = tuple(
            WarpXCompiledCase(
                case_name=case_name,
                script=script.strip(),
                script_hash=_sha256_text(script.strip()),
            )
            for case_name in (
                "unit_maxwellian_reference",
                "symmetric_mixture_candidate",
            )
            for script in (_picmi_script(case_name, physical, numerical),)
        )
        payload = {
            "contract_version": WARPX_CONTRACT_VERSION,
            "compiler": "restricted_picmi_template_v2",
            "expected_warpx_version": self.scheduler.profile.warpx_version,
            "physical": physical.model_dump(mode="json"),
            "numerical": numerical.model_dump(mode="json"),
            "cases": [case.model_dump(mode="json") for case in cases],
        }
        return RunPackage(
            experiment_id=experiment.id,
            adapter_name="warpx_picmi",
            payload=payload,
            package_hash=_sha256_text(_canonical_json(payload)),
        )

    def submit(self, run: RunPackage, *, idempotency_key: str) -> JobReference:
        if run.adapter_name != "warpx_picmi":
            raise ValueError("run package belongs to a different adapter")
        if run.package_hash != _sha256_text(_canonical_json(run.payload)):
            raise ValueError("WarpX run-package hash does not match its payload")
        expected_version = run.payload.get("expected_warpx_version")
        if not isinstance(expected_version, str) or not _warpx_versions_equivalent(
            expected_version, self.scheduler.profile.warpx_version
        ):
            raise ValueError("run package WarpX version does not match scheduler profile")
        physical = WarpXPhysicalConfig.model_validate(run.payload["physical"])
        numerical = WarpXNumericalConfig.model_validate(run.payload["numerical"])
        if self.physics_qualification is not None:
            scope_errors = self.physics_qualification.scope.validation_errors(physical, numerical)
            if scope_errors:
                raise ValueError("; ".join(scope_errors))
        return self.scheduler.submit(run, idempotency_key=idempotency_key)

    def monitor(self, job: JobReference) -> JobStatus:
        return self.scheduler.monitor(job)

    def retrieve(self, job: JobReference) -> RawResult:
        return self.scheduler.retrieve(job)

    def normalize(self, result: RawResult) -> NormalizedResult:
        payload = result.payload
        expected_artifact_hash = _sha256_text(_canonical_json(payload))
        if result.artifact_hashes != (expected_artifact_hash,):
            raise ValueError("WarpX raw-result artifact hash does not match its payload")
        physical = WarpXPhysicalConfig.model_validate(payload["physical"])
        numerical = WarpXNumericalConfig.model_validate(payload["numerical"])
        profile = WarpXExecutionProfile.model_validate(payload["execution_profile"])
        if profile != self.scheduler.profile:
            raise ValueError("WarpX raw-result execution profile does not match adapter profile")
        summary = WarpXPairSummary.model_validate(payload["pair_summary"])
        reference = summary.reference
        candidate = summary.candidate

        def expected_classification(case: WarpXCaseSummary) -> str:
            if case.amplitude_ratio < numerical.damped_ratio_threshold:
                return "damped"
            if case.amplitude_ratio > numerical.unstable_ratio_threshold:
                return "unstable"
            return "ambiguous"

        case_gates = {
            case.case_name: {
                "solver_converged": case.solver_converged,
                "finite_values": case.finite_values,
                "diagnostic_samples": (
                    case.diagnostic_samples >= numerical.minimum_diagnostic_samples
                ),
                "energy_drift": (
                    case.relative_energy_drift <= numerical.maximum_relative_energy_drift
                ),
                "gauss_residual": (
                    case.relative_gauss_residual <= numerical.maximum_relative_gauss_residual
                ),
                "charge_imbalance": (
                    case.relative_charge_imbalance <= numerical.maximum_relative_charge_imbalance
                ),
                "early_window_samples": (
                    case.early_window_sample_count >= numerical.minimum_window_samples
                ),
                "late_window_samples": (
                    case.late_window_sample_count >= numerical.minimum_window_samples
                ),
                "classification_consistent": (case.classification == expected_classification(case)),
            }
            for case in (reference, candidate)
        }
        moments_match = all(
            difference <= numerical.moment_tolerance
            for difference in (
                abs(reference.initial_density_normalized - candidate.initial_density_normalized),
                abs(
                    reference.initial_mean_velocity_normalized
                    - candidate.initial_mean_velocity_normalized
                ),
                abs(reference.initial_variance_normalized - candidate.initial_variance_normalized),
                abs(reference.initial_density_normalized - 1.0),
                abs(reference.initial_mean_velocity_normalized),
                abs(reference.initial_variance_normalized - 1.0),
                abs(candidate.initial_density_normalized - 1.0),
                abs(candidate.initial_mean_velocity_normalized),
                abs(candidate.initial_variance_normalized - 1.0),
            )
        )
        runtime_matches = _warpx_versions_equivalent(
            summary.runtime_warpx_version,
            profile.warpx_version,
        )
        numerical_validity = (
            all(all(gates.values()) for gates in case_gates.values())
            and moments_match
            and runtime_matches
        )
        separation = abs(
            candidate.effective_growth_rate_omega_pe - reference.effective_growth_rate_omega_pe
        )
        opposite = {reference.classification, candidate.classification} == {
            "damped",
            "unstable",
        }
        raw_witness = (
            numerical_validity and opposite and separation > numerical.outcome_tolerance_omega_pe
        )
        eligible = (
            numerical_validity
            and profile.qualified_for_scientific_evidence
            and self.physics_qualification is not None
            and self.physics_qualification.passed
            and not self.physics_qualification.scope.validation_errors(physical, numerical)
        )
        diagnostics = {
            "contract_version": WARPX_CONTRACT_VERSION,
            "run_package_hash": str(payload["run_package_hash"]),
            "physical": physical.model_dump(mode="json"),
            "numerical": numerical.model_dump(mode="json"),
            "execution_profile": profile.model_dump(mode="json"),
            "pair_summary": summary.model_dump(mode="json"),
            "validity_gates": {
                "cases": case_gates,
                "moments_match": moments_match,
                "runtime_version_matches_profile": runtime_matches,
                "numerical_validity_passed": numerical_validity,
            },
            "raw_witness_satisfies_predicate": raw_witness,
            "scientific_evidence_eligible": eligible,
        }
        return NormalizedResult(
            experiment_id=str(payload["experiment_id"]),
            observables={
                "maxwellian_growth_rate": reference.effective_growth_rate_omega_pe,
                "two_stream_growth_rate": candidate.effective_growth_rate_omega_pe,
                "moments_match": moments_match,
                "outcome_separation": separation,
                "numerical_validity_passed": numerical_validity,
                "hypothesis_falsified": eligible and raw_witness,
            },
            diagnostics=diagnostics,
            artifact_hashes=result.artifact_hashes,
        )

    def cancel(self, job: JobReference) -> JobStatus:
        return self.scheduler.cancel(job)
