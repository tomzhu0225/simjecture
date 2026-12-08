# Optics PRT and Mitsuba Polarized capabilities

Simjecture ships two optional, general-purpose optical simulation capabilities for
polarization ray tracing, thin-film optics, thermo-optical coupling, and differentiable
3D polarized spectral radiometry:

- **`optics-prt` (`optics-prt-1.0`):** Optiland, `scikit-fem`, and `trimesh` for sequential
  and non-sequential optical layouts, global-frame 3D Chipman/Yun polarization ray tracing,
  Abeles thin-film transfer-matrix stacks, and 3D thermo-elastic STOP coupling.
- **`mitsuba-polarized` (`mitsuba-polarized-1.0`):** Mitsuba 3 and Dr.Jit for physically based
  3D polarized spectral path tracing, microfacet depolarization, multi-bounce stray-light
  budgets, and reverse-mode differentiable optical rendering.

## Installation and readiness checks

```bash
simjecture install optics-prt
simjecture doctor --profile optics-prt

simjecture install mitsuba-polarized
simjecture doctor --profile mitsuba-polarized
```

Both installers provision isolated Python virtual environments under `.runtime/` and record
SHA-256 build metadata in `share/build-record.json` and `share/installed-requirements.txt`.

## CPU and NVIDIA GPU execution

- `optics-prt-1.0` runs purely on CPU with deterministic preflight checks covering complex-index
  metallic Fresnel reflection, Cloude coherency positive semi-definiteness, Abeles energy
  conservation (`R + T = 1`), and 90-degree crossed-azimuth diattenuation cancellation.
- `mitsuba-polarized-1.0` runs portably on CPU via `llvm_ad_spectral_polarized` and
  automatically validates `cuda_ad_spectral_polarized` parity (`rel_l2 < 1e-3`) when an NVIDIA
  RTX GPU with matching OptiX libraries is present.

## Numerical hazards

Before running metallic coatings or 3D skew-ray polarization traces on PyPI `optiland==0.6.3`,
consult `skills/optics-prt/references/numerical-hazards.md`. For Mitsuba 3 Stokes channel
physicality, mesh winding normals, and WSL2 OptiX driver alignment, consult
`skills/mitsuba-polarized/references/polarized-rendering.md`.
