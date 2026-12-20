"""Static deployment specifications, capability registry, and profile enums."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Final

WARPX_CPU_CAPABILITY: Final[str] = "warpx-cpu-26.12"
WARPX_CUDA_CAPABILITY: Final[str] = "warpx-cuda-openpmd-26.12"
FLASH_MHD_CAPABILITY: Final[str] = "flash-island-coalescence-resistive-mhd-4.8"
ATOMEC_CAPABILITY: Final[str] = "atomec-1.4.0"
SINGULARITY_EOS_CAPABILITY: Final[str] = "singularity-eos-1.12.1"
M_ANEOS_CAPABILITY: Final[str] = "m-aneos-1.0"
FREECAD_CAPABILITY: Final[str] = "freecad-1.1.3"
LEAN_CAPABILITY: Final[str] = "lean-4.24.0"
GMSH_CAPABILITY: Final[str] = "gmsh-4.15.2"
ELMER_CAPABILITY: Final[str] = "elmer-0.1"
FEOS_CAPABILITY: Final[str] = "feos-16.7"
MATERIAL_EOS_CAPABILITY: Final[str] = "material-eos-0.1"
OPTAB_CAPABILITY: Final[str] = "optab-1.3.1"
QE_CAPABILITY: Final[str] = "quantum-espresso-7.4"
FAC_CAPABILITY: Final[str] = "fac-1.1.5"
ITER_PACK_CAPABILITY: Final[str] = "iter-pack-1.0"
WARP_LBM_CAPABILITY: Final[str] = "warp-lbm-cylinder-1.0"
OPTICS_PRT_CAPABILITY: Final[str] = "optics-prt-1.0"
MITSUBA_POLARIZED_CAPABILITY: Final[str] = "mitsuba-polarized-1.0"
MUJOCO_MBD_CAPABILITY: Final[str] = "mujoco-mbd-1.0"
CAD_FEM_CAPABILITY: Final[str] = "cad-fem-1.0"

PINNED_WARPX_REVISION: Final[str] = "a95aa2044002130552cda6fe6be7f71c28b9d2b9"
PINNED_ATOMEC_REVISION: Final[str] = "4b05849a1bcf6a9d682673c360ec2ebfb4eceab3"
PINNED_SINGULARITY_EOS_REVISION: Final[str] = "760ac3f8e106addc13dad8a47b9d4ad75e44ea48"
PINNED_MANEOS_REVISION: Final[str] = "58d75bc499a371c98de28d5bd7f772b43f97037f"
PINNED_OPTAB_REVISION: Final[str] = "2d95b7c1a944e15d80605afee783c22eed441ae1"
PINNED_FAC_REVISION: Final[str] = "6196889ac611f909dd99366fe447486411e27950"

PRIVATE_ROOT_ENV: Final[str] = "SIMJECTURE_PRIVATE_ROOT"
FLASH_BOOTSTRAP_SCRIPT: Final[str] = "skills/flash-mhd/scripts/bootstrap_flash.sh"
PROGRESS_FILE_ENV: Final[str] = "SIMJECTURE_PROGRESS_FILE"

_CORE_DISTRIBUTIONS: Final[tuple[str, ...]] = (
    "simjecture",
    "httpx",
    "matplotlib",
    "numpy",
    "pandas",
    "pydantic",
    "scipy",
    "pyvista",
    "vtk",
)


class DeploymentProfile(StrEnum):
    LEAN = "lean"
    FREECAD = "freecad"
    GMSH = "gmsh"
    ELMER = "elmer"
    WARP_LBM = "warp-lbm"
    ITER_PACK = "iter-pack"
    CORE = "core"
    WARPX_CPU = "warpx-cpu"
    WARPX_CUDA = "warpx-cuda"
    FLASH = "flash"
    ATOMEC = "atomec"
    SINGULARITY_EOS = "singularity-eos"
    M_ANEOS = "m-aneos"
    FEOS = "feos"
    MATERIAL_EOS = "material-eos"
    OPTAB = "optab"
    FAC = "fac"
    OPTICS_PRT = "optics-prt"
    MITSUBA_POLARIZED = "mitsuba-polarized"
    MUJOCO_MBD = "mujoco-mbd"
    CAD_FEM = "cad-fem"
    QUANTUM_ESPRESSO = "quantum-espresso"


@dataclass(frozen=True)
class _BootstrapSpec:
    capability: str
    script: str
    managed_marker: str
    pinned_revision: str
    source_label: str
    source_required: bool = False
    verify_revision: bool = True
    supports_source: bool = True


@dataclass(frozen=True)
class CapabilitySpec:
    capability: str
    profile: DeploymentProfile
    config_filename: str
    missing_runtime_remedy: str | None = None
    preflight_remedy: str | None = None
    bootstrap: _BootstrapSpec | None = None
    generated_runtime_subdir: str | None = None


_CAPABILITY_SPEC_ROWS: Final[tuple[CapabilitySpec, ...]] = (
    CapabilitySpec(
        capability=LEAN_CAPABILITY,
        profile=DeploymentProfile.LEAN,
        config_filename="lean-4.24.0.json",
        missing_runtime_remedy="Run `simjecture install lean`.",
        preflight_remedy="Inspect proof audit logs; rerun `simjecture install lean --repair`.",
        bootstrap=_BootstrapSpec(
            capability=LEAN_CAPABILITY,
            script="skills/lean/scripts/bootstrap.sh",
            managed_marker="share/build-record.json",
            pinned_revision="4.24.0",
            source_label="Lean and Mathlib",
            verify_revision=False,
            supports_source=False,
        ),
    ),
    CapabilitySpec(
        capability=QE_CAPABILITY,
        profile=DeploymentProfile.QUANTUM_ESPRESSO,
        config_filename="quantum-espresso-7.4.json",
        missing_runtime_remedy=(
            "Run `simjecture install quantum-espresso` "
            "(or `simjecture install quantum-espresso --source /path/to/qe` to register an "
            "existing HPC/Spack QE 7.x installation)."
        ),
        preflight_remedy=(
            "Inspect QE logs; rerun `simjecture install quantum-espresso --repair`."
        ),
        bootstrap=_BootstrapSpec(
            capability=QE_CAPABILITY,
            script="skills/quantum-espresso/scripts/bootstrap.sh",
            managed_marker="share/build-record.json",
            pinned_revision="7.4",
            source_label="Quantum ESPRESSO 7.x installation (prefix or bin directory)",
            verify_revision=False,
            supports_source=True,
        ),
    ),
    CapabilitySpec(
        capability=FREECAD_CAPABILITY,
        profile=DeploymentProfile.FREECAD,
        config_filename="freecad-1.1.3.json",
        missing_runtime_remedy="Run `simjecture install freecad`.",
        preflight_remedy="Inspect STEP checks; rerun `simjecture install freecad --repair`.",
        bootstrap=_BootstrapSpec(
            capability=FREECAD_CAPABILITY,
            script="skills/freecad/scripts/bootstrap.sh",
            managed_marker="share/build-record.json",
            pinned_revision="1.1.3",
            source_label="FreeCAD",
            verify_revision=False,
            supports_source=False,
        ),
    ),
    CapabilitySpec(
        capability=GMSH_CAPABILITY,
        profile=DeploymentProfile.GMSH,
        config_filename="gmsh-4.15.2.json",
        missing_runtime_remedy="Run `simjecture install gmsh`.",
        preflight_remedy="Inspect the mesh check; rerun `simjecture install gmsh --repair`.",
        bootstrap=_BootstrapSpec(
            capability=GMSH_CAPABILITY,
            script="skills/gmsh/scripts/bootstrap.sh",
            managed_marker="share/build-record.json",
            pinned_revision="4.15.2",
            source_label="Gmsh",
            verify_revision=False,
            supports_source=False,
        ),
    ),
    CapabilitySpec(
        capability=ELMER_CAPABILITY,
        profile=DeploymentProfile.ELMER,
        config_filename="elmer-0.1.json",
        missing_runtime_remedy="Run `simjecture install elmer --source /path/to/elmer-install`.",
        preflight_remedy="Inspect the Elmer runtime check and the supplied build.",
        bootstrap=_BootstrapSpec(
            capability=ELMER_CAPABILITY,
            script="skills/elmer/scripts/bootstrap.sh",
            managed_marker="share/build-record.json",
            pinned_revision="",
            source_label="prebuilt Elmer installation (bin, lib, share)",
            source_required=True,
            verify_revision=False,
        ),
    ),
    CapabilitySpec(
        capability=WARP_LBM_CAPABILITY,
        profile=DeploymentProfile.WARP_LBM,
        config_filename="warp-lbm-cylinder-1.0.json",
        preflight_remedy=(
            "Inspect the Warp-LBM runtime and rerun `simjecture install warp-lbm --repair`."
        ),
        generated_runtime_subdir=WARP_LBM_CAPABILITY,
        bootstrap=_BootstrapSpec(
            capability=WARP_LBM_CAPABILITY,
            script="skills/warp-lbm/scripts/bootstrap.sh",
            managed_marker="share/build-record.json",
            pinned_revision="",
            source_label="Cylinder Warp-LBM",
            verify_revision=False,
        ),
    ),
    CapabilitySpec(
        capability=ITER_PACK_CAPABILITY,
        profile=DeploymentProfile.ITER_PACK,
        config_filename="iter-pack-1.0.json",
        missing_runtime_remedy=(
            "Run `simjecture install iter-pack` for diagnostics and IMAS support."
        ),
        preflight_remedy="Inspect the report; run `simjecture install iter-pack --repair`.",
        bootstrap=_BootstrapSpec(
            capability=ITER_PACK_CAPABILITY,
            script="skills/iter-pack/scripts/bootstrap.sh",
            managed_marker="share/build-record.json",
            pinned_revision="",
            source_label="ITER diagnostics and data pack",
            verify_revision=False,
        ),
    ),
    CapabilitySpec(
        capability=WARPX_CPU_CAPABILITY,
        profile=DeploymentProfile.WARPX_CPU,
        config_filename="warpx-cpu-26.12.json",
        preflight_remedy=(
            "Inspect the runtime and rerun the CPU profile installer with --repair."
        ),
    ),
    CapabilitySpec(
        capability=WARPX_CUDA_CAPABILITY,
        profile=DeploymentProfile.WARPX_CUDA,
        config_filename="warpx-cuda-openpmd-26.12.json",
        preflight_remedy=(
            "Move or remove the existing CUDA runtime directories, then run "
            "`simjecture install warpx-cuda`."
        ),
        generated_runtime_subdir="warpx-cuda-openpmd",
    ),
    CapabilitySpec(
        capability=FLASH_MHD_CAPABILITY,
        profile=DeploymentProfile.FLASH,
        config_filename="flash-island-coalescence-resistive-mhd-4.8.json",
        missing_runtime_remedy=(
            "Obtain FLASH from the official FLASH Center, then run "
            "`simjecture install flash --source /path/to/flash` "
            "(or configure a private bootstrap overlay)."
        ),
        preflight_remedy="Check the FLASH build record and preflight logs.",
    ),
    CapabilitySpec(
        capability=ATOMEC_CAPABILITY,
        profile=DeploymentProfile.ATOMEC,
        config_filename="atomec-1.4.0.json",
        missing_runtime_remedy="Run `simjecture install atomec`.",
        preflight_remedy=(
            "Inspect the atoMEC runtime and rerun `simjecture install atomec --repair`."
        ),
        bootstrap=_BootstrapSpec(
            capability=ATOMEC_CAPABILITY,
            script="skills/eos/scripts/bootstrap_atomec.sh",
            managed_marker="share/build-record.json",
            pinned_revision=PINNED_ATOMEC_REVISION,
            source_label="atoMEC",
        ),
    ),
    CapabilitySpec(
        capability=SINGULARITY_EOS_CAPABILITY,
        profile=DeploymentProfile.SINGULARITY_EOS,
        config_filename="singularity-eos-1.12.1.json",
        missing_runtime_remedy="Run `simjecture install singularity-eos`.",
        preflight_remedy=(
            "Inspect the Singularity-EOS runtime and rerun "
            "`simjecture install singularity-eos --repair`."
        ),
        bootstrap=_BootstrapSpec(
            capability=SINGULARITY_EOS_CAPABILITY,
            script="skills/eos/scripts/bootstrap_singularity_eos.sh",
            managed_marker="share/build-record.json",
            pinned_revision=PINNED_SINGULARITY_EOS_REVISION,
            source_label="Singularity-EOS",
        ),
    ),
    CapabilitySpec(
        capability=M_ANEOS_CAPABILITY,
        profile=DeploymentProfile.M_ANEOS,
        config_filename="m-aneos-1.0.json",
        missing_runtime_remedy="Run `simjecture install m-aneos`.",
        preflight_remedy=(
            "Inspect the M-ANEOS runtime and rerun `simjecture install m-aneos --repair`."
        ),
        bootstrap=_BootstrapSpec(
            capability=M_ANEOS_CAPABILITY,
            script="skills/eos/scripts/bootstrap_maneos.sh",
            managed_marker="share/build-record.json",
            pinned_revision=PINNED_MANEOS_REVISION,
            source_label="M-ANEOS",
        ),
    ),
    CapabilitySpec(
        capability=FEOS_CAPABILITY,
        profile=DeploymentProfile.FEOS,
        config_filename="feos-16.7.json",
        missing_runtime_remedy=(
            "Run `simjecture install feos` to build the checksummed Frankfurt FEOS source."
        ),
        preflight_remedy=(
            "Inspect the FEOS build record and rerun `simjecture install feos --repair`."
        ),
        bootstrap=_BootstrapSpec(
            capability=FEOS_CAPABILITY,
            script="skills/eos/scripts/bootstrap_feos.sh",
            managed_marker="share/build-record.json",
            pinned_revision="01c2e0d9e3d5c787418405bf9dd3bc5beec28566d4bdb7c53cffbabf756b5eb4",
            source_label="Frankfurt FEOS 16.7",
            verify_revision=False,
        ),
    ),
    CapabilitySpec(
        capability=MATERIAL_EOS_CAPABILITY,
        profile=DeploymentProfile.MATERIAL_EOS,
        config_filename="material-eos-0.1.json",
        missing_runtime_remedy=(
            "Run `simjecture install material-eos` for model profiles and table export."
        ),
        preflight_remedy=(
            "Inspect the builder report; run `simjecture install material-eos --repair`."
        ),
        bootstrap=_BootstrapSpec(
            capability=MATERIAL_EOS_CAPABILITY,
            script="skills/eos/scripts/bootstrap_material_eos.sh",
            managed_marker="share/build-record.json",
            pinned_revision="01c2e0d9e3d5c787418405bf9dd3bc5beec28566d4bdb7c53cffbabf756b5eb4",
            source_label="Material EOS builder / Frankfurt FEOS 16.7",
            verify_revision=False,
        ),
    ),
    CapabilitySpec(
        capability=OPTAB_CAPABILITY,
        profile=DeploymentProfile.OPTAB,
        config_filename="optab-1.3.1.json",
        missing_runtime_remedy="Run `simjecture install optab`.",
        preflight_remedy="Inspect the Optab runtime and rerun `simjecture install optab --repair`.",
        bootstrap=_BootstrapSpec(
            capability=OPTAB_CAPABILITY,
            script="skills/opacity/scripts/bootstrap_optab.sh",
            managed_marker="share/build-record.json",
            pinned_revision=PINNED_OPTAB_REVISION,
            source_label="Optab",
        ),
    ),
    CapabilitySpec(
        capability=FAC_CAPABILITY,
        profile=DeploymentProfile.FAC,
        config_filename="fac-1.1.5.json",
        missing_runtime_remedy="Run `simjecture install fac`.",
        preflight_remedy="Inspect the FAC runtime and rerun `simjecture install fac --repair`.",
        bootstrap=_BootstrapSpec(
            capability=FAC_CAPABILITY,
            script="skills/atomic-physics/scripts/bootstrap_fac.sh",
            managed_marker="share/build-record.json",
            pinned_revision=PINNED_FAC_REVISION,
            source_label="FAC",
        ),
    ),
    CapabilitySpec(
        capability=OPTICS_PRT_CAPABILITY,
        profile=DeploymentProfile.OPTICS_PRT,
        config_filename="optics-prt-1.0.json",
        missing_runtime_remedy="Run `simjecture install optics-prt`.",
        preflight_remedy=(
            "Inspect the Optics PRT preflight report and rerun "
            "`simjecture install optics-prt --repair`."
        ),
        bootstrap=_BootstrapSpec(
            capability=OPTICS_PRT_CAPABILITY,
            script="skills/optics-prt/scripts/bootstrap.sh",
            managed_marker="share/build-record.json",
            pinned_revision="1.0",
            source_label="Optics PRT (Optiland + scikit-fem + trimesh)",
            verify_revision=False,
            supports_source=False,
        ),
    ),
    CapabilitySpec(
        capability=MITSUBA_POLARIZED_CAPABILITY,
        profile=DeploymentProfile.MITSUBA_POLARIZED,
        config_filename="mitsuba-polarized-1.0.json",
        missing_runtime_remedy="Run `simjecture install mitsuba-polarized`.",
        preflight_remedy=(
            "Inspect the Mitsuba Polarized preflight report and rerun "
            "`simjecture install mitsuba-polarized --repair`."
        ),
        generated_runtime_subdir=MITSUBA_POLARIZED_CAPABILITY,
        bootstrap=_BootstrapSpec(
            capability=MITSUBA_POLARIZED_CAPABILITY,
            script="skills/mitsuba-polarized/scripts/bootstrap.sh",
            managed_marker="share/build-record.json",
            pinned_revision="1.0",
            source_label="Mitsuba 3 polarized spectral ray tracing",
            verify_revision=False,
            supports_source=False,
        ),
    ),
    CapabilitySpec(
        capability=MUJOCO_MBD_CAPABILITY,
        profile=DeploymentProfile.MUJOCO_MBD,
        config_filename="mujoco-mbd-1.0.json",
        missing_runtime_remedy="Run `simjecture install mujoco-mbd`.",
        preflight_remedy=(
            "Inspect the MuJoCo MBD preflight report and rerun "
            "`simjecture install mujoco-mbd --repair`."
        ),
        bootstrap=_BootstrapSpec(
            capability=MUJOCO_MBD_CAPABILITY,
            script="skills/mujoco-mbd/scripts/bootstrap.sh",
            managed_marker="share/build-record.json",
            pinned_revision="1.0",
            source_label="MuJoCo 3D multibody dynamics and closed-loop mechanisms",
            verify_revision=False,
            supports_source=False,
        ),
    ),
    CapabilitySpec(
        capability=CAD_FEM_CAPABILITY,
        profile=DeploymentProfile.CAD_FEM,
        config_filename="cad-fem-1.0.json",
        missing_runtime_remedy="Run `simjecture install cad-fem`.",
        preflight_remedy=(
            "Inspect the CAD-FEM preflight report and rerun "
            "`simjecture install cad-fem --repair`."
        ),
        bootstrap=_BootstrapSpec(
            capability=CAD_FEM_CAPABILITY,
            script="skills/cad-fem/scripts/bootstrap.sh",
            managed_marker="share/build-record.json",
            pinned_revision="1.0",
            source_label="OpenCASCADE 3D CAD (build123d), Gmsh, and scikit-fem FEA",
            verify_revision=False,
            supports_source=False,
        ),
    ),
)

CAPABILITY_SPECS: Final[Mapping[str, CapabilitySpec]] = MappingProxyType(
    {spec.capability: spec for spec in _CAPABILITY_SPEC_ROWS}
)
CAPABILITY_BY_PROFILE: Final[Mapping[DeploymentProfile, CapabilitySpec]] = MappingProxyType(
    {spec.profile: spec for spec in _CAPABILITY_SPEC_ROWS}
)
_CAPABILITY_CONFIGS: Final[Mapping[str, str]] = MappingProxyType(
    {spec.capability: spec.config_filename for spec in _CAPABILITY_SPEC_ROWS}
)
_PROFILE_BY_CAPABILITY: Final[Mapping[str, DeploymentProfile]] = MappingProxyType(
    {spec.capability: spec.profile for spec in _CAPABILITY_SPEC_ROWS}
)
_CAPABILITY_BY_PROFILE: Final[Mapping[DeploymentProfile, str]] = MappingProxyType(
    {spec.profile: spec.capability for spec in _CAPABILITY_SPEC_ROWS}
)
_MISSING_RUNTIME_REMEDY: Final[Mapping[str, str]] = MappingProxyType(
    {
        spec.capability: spec.missing_runtime_remedy
        for spec in _CAPABILITY_SPEC_ROWS
        if spec.missing_runtime_remedy is not None
    }
)
_PREFLIGHT_REMEDY: Final[Mapping[str, str]] = MappingProxyType(
    {
        spec.capability: spec.preflight_remedy
        for spec in _CAPABILITY_SPEC_ROWS
        if spec.preflight_remedy is not None
    }
)
_BOOTSTRAP_SPECS: Final[Mapping[DeploymentProfile, _BootstrapSpec]] = MappingProxyType(
    {
        spec.profile: spec.bootstrap
        for spec in _CAPABILITY_SPEC_ROWS
        if spec.bootstrap is not None
    }
)
