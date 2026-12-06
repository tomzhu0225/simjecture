"""Restricted PICMI script compiler and WarpX experiment builder."""

from __future__ import annotations

from typing import Literal

from ..models import ExperimentSpec
from ..search import SymmetricMixtureCandidate
from ._hashing import _canonical_json
from .warpx_models import (
    WARPX_ACTION,
    WARPX_REQUIRED_DIAGNOSTICS,
    WarpXNumericalConfig,
    WarpXPhysicalConfig,
)


def _distribution_components(
    case_name: str, physical: WarpXPhysicalConfig
) -> tuple[tuple[float, float, float], ...]:
    if case_name == "unit_maxwellian_reference":
        return ((1.0, 0.0, 1.0),)
    candidate = physical.candidate
    return tuple(
        (component.weight, component.drift, component.sigma)
        for component in candidate.distribution().components
    )


def _picmi_script(
    case_name: Literal["unit_maxwellian_reference", "symmetric_mixture_candidate"],
    physical: WarpXPhysicalConfig,
    numerical: WarpXNumericalConfig,
) -> str:
    """Render a fixed PICMI program containing validated numeric literals only."""

    omega_pe = physical.plasma_frequency_rad_s
    dt_s = numerical.time_step_omega_pe / omega_pe
    components = _distribution_components(case_name, physical)
    ppc = numerical.electron_macroparticles_per_cell // len(components)
    component_rows = _canonical_json(
        [
            {
                "density": weight * physical.reference_density_m3,
                "drift": drift * physical.velocity_unit_m_s,
                "sigma": sigma * physical.velocity_unit_m_s,
            }
            for weight, drift, sigma in components
        ]
    )
    return f'''#!/usr/bin/env python3
"""Generated from a typed source specification; edit that specification, not this file."""

import argparse
from pywarpx import picmi

CASE_NAME = {case_name!r}
COMPONENTS = {component_rows}

grid = picmi.Cartesian1DGrid(
    number_of_cells=[{numerical.grid_cells}],
    lower_bound=[0.0],
    upper_bound=[{physical.domain_length_m!r}],
    lower_boundary_conditions=["periodic"],
    upper_boundary_conditions=["periodic"],
    lower_boundary_conditions_particles=["periodic"],
    upper_boundary_conditions_particles=["periodic"],
    warpx_max_grid_size={min(64, numerical.grid_cells)},
)
solver = picmi.ElectrostaticSolver(
    grid=grid,
    required_precision={numerical.poisson_relative_tolerance!r},
    maximum_iterations={numerical.poisson_max_iterations},
)
simulation = picmi.Simulation(
    solver=solver,
    time_step_size={dt_s!r},
    max_steps={numerical.max_steps},
    particle_shape=2,
    verbose=1,
    warpx_random_seed={numerical.random_seed},
    warpx_serialize_initial_conditions=True,
    warpx_used_inputs_file="warpx_used_inputs",
)

electrons = []
for index, component in enumerate(COMPONENTS):
    distribution = picmi.AnalyticDistribution(
        density_expression=(
            f"{{component['density']}}*(1+{physical.perturbation_amplitude!r}*"
            f"cos({physical.wavenumber_m_inverse!r}*z))"
        ),
        directed_velocity=[0.0, 0.0, component["drift"]],
        rms_velocity=[0.0, 0.0, component["sigma"]],
    )
    species = picmi.Species(
        particle_type="electron",
        name=f"electrons_{{index}}",
        initial_distribution=distribution,
    )
    electrons.append(species)
    simulation.add_species(
        species,
        layout=picmi.GriddedLayout(
            grid=grid,
            n_macroparticle_per_cell=[{ppc}],
        ),
    )

ions = picmi.Species(
    particle_type="proton",
    name="immobile_ions",
    initial_distribution=picmi.UniformDistribution(
        density={physical.reference_density_m3!r},
        directed_velocity=[0.0, 0.0, 0.0],
    ),
    warpx_do_not_push=True,
)
simulation.add_species(
    ions,
    layout=picmi.GriddedLayout(
        grid=grid,
        n_macroparticle_per_cell=[{numerical.ion_macroparticles_per_cell}],
    ),
)

simulation.add_diagnostic(
    picmi.FieldDiagnostic(
        name="fields",
        grid=grid,
        period={numerical.diagnostic_interval_steps},
        data_list=["E", "rho"],
        warpx_format="openpmd",
        warpx_openpmd_backend="h5",
    )
)
simulation.add_diagnostic(
    picmi.ParticleDiagnostic(
        name="particles",
        period={numerical.max_steps},
        species=electrons,
        data_list=["weighting", "momentum", "position"],
        warpx_format="openpmd",
        warpx_openpmd_backend="h5",
    )
)
simulation.add_diagnostic(
    picmi.ReducedDiagnostic(diag_type="FieldEnergy", name="field_energy", period=1)
)
simulation.add_diagnostic(
    picmi.ReducedDiagnostic(diag_type="ParticleEnergy", name="particle_energy", period=1)
)

parser = argparse.ArgumentParser()
parser.add_argument("--compile-only", action="store_true")
arguments = parser.parse_args()
if arguments.compile_only:
    simulation.write_input_file(file_name="inputs")
else:
    simulation.step()
'''


def build_warpx_experiment(
    candidate: SymmetricMixtureCandidate | None = None,
    *,
    physical: WarpXPhysicalConfig | None = None,
    numerical: WarpXNumericalConfig | None = None,
    experiment_id: str = "experiment_warpx_moment_sufficiency_v1",
) -> ExperimentSpec:
    chosen = candidate or (
        physical.candidate
        if physical
        else SymmetricMixtureCandidate(inner_pair_weight=0.5, inner_drift=0.95, outer_drift=0.95)
    )
    base_physical = physical or WarpXPhysicalConfig(
        inner_pair_weight=chosen.inner_pair_weight,
        inner_drift=chosen.inner_drift,
        outer_drift=chosen.outer_drift,
    )
    if base_physical.candidate != chosen:
        raise ValueError("candidate and physical configuration disagree")
    numerical = numerical or WarpXNumericalConfig()
    return ExperimentSpec(
        id=experiment_id,
        hypothesis_ids=("hypothesis_low_moments_sufficient_for_stability",),
        action_type=WARPX_ACTION,
        physical_parameters=base_physical.model_dump(mode="json"),
        numerical_parameters=numerical.model_dump(mode="json"),
        required_diagnostics=WARPX_REQUIRED_DIAGNOSTICS,
        predictions={
            "sufficiency": "matched distributions have equal normalized growth rate",
            "counterexample": "matched distributions differ in normalized growth rate",
        },
        falsification_condition=(
            "both cases pass numerical gates and normalized growth rates differ by more than "
            f"{numerical.outcome_tolerance_omega_pe}"
        ),
    )
