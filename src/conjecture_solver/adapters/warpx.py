"""Restricted WarpX/PICMI compiler and execution boundary.

The model-facing surface is a small set of validated scalar parameters. This
package, not a language model, owns the executable PICMI template and the
result-validity rules.
"""

from __future__ import annotations

from ._hashing import _canonical_json, _sha256_text, _warpx_versions_equivalent
from .warpx_adapter import WarpXAdapter
from .warpx_compiler import _distribution_components, _picmi_script, build_warpx_experiment
from .warpx_models import (
    ELECTRON_CHARGE_C,
    ELECTRON_MASS_KG,
    SPEED_OF_LIGHT_M_S,
    VACUUM_PERMITTIVITY_F_M,
    WARPX_ACTION,
    WARPX_ADAPTER_VERSION,
    WARPX_CONTRACT_VERSION,
    WARPX_MODEL,
    WARPX_REQUIRED_DIAGNOSTICS,
    WarpXCalibrationPoint,
    WarpXCaseSummary,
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
from .warpx_qualification import (
    build_warpx_physics_qualification,
    qualified_warpx_profile,
    qualify_warpx_picmi_compiler,
    warpx_physics_qualification_hash,
)
from .warpx_scheduler import SubprocessWarpXScheduler

__all__ = [
    "ELECTRON_CHARGE_C",
    "ELECTRON_MASS_KG",
    "SPEED_OF_LIGHT_M_S",
    "VACUUM_PERMITTIVITY_F_M",
    "WARPX_ACTION",
    "WARPX_ADAPTER_VERSION",
    "WARPX_CONTRACT_VERSION",
    "WARPX_MODEL",
    "WARPX_REQUIRED_DIAGNOSTICS",
    "SubprocessWarpXScheduler",
    "WarpXAdapter",
    "WarpXCalibrationPoint",
    "WarpXCaseSummary",
    "WarpXCompiledCase",
    "WarpXExecutionProfile",
    "WarpXNumericalConfig",
    "WarpXPairSummary",
    "WarpXPhysicalConfig",
    "WarpXPhysicsQualificationRecord",
    "WarpXQualificationRecord",
    "WarpXQualifiedScope",
    "WarpXRunnerKind",
    "_canonical_json",
    "_distribution_components",
    "_picmi_script",
    "_sha256_text",
    "_warpx_versions_equivalent",
    "build_warpx_experiment",
    "build_warpx_physics_qualification",
    "qualified_warpx_profile",
    "qualify_warpx_picmi_compiler",
    "warpx_physics_qualification_hash",
]
