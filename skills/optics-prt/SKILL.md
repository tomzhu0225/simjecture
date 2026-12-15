---
name: optics-prt
description: 3D global-frame Chipman/Yun polarization ray tracing, Abeles thin-film stacks, Cloude/Lu-Chipman Mueller diagnostics, and thermo-optical coupling (`optics-prt-1.0`).
---

# Optics PRT (`optics-prt-1.0`)

Use this capability for sequential/non-sequential 3D optical ray tracing, global-frame
Chipman/Yun polarization ray tracing (PRT), thin-film Abeles transfer-matrix stacks,
and coupled structural-thermal-optical (STOP) finite-element analysis.

## Provisioned Runtime

- Capability ID: `optics-prt-1.0`
- Install: `simjecture install optics-prt`
- Verify: `simjecture doctor --profile optics-prt`
- Key packages: `optiland`, `numpy`, `scipy`, `matplotlib`, `scikit-fem`, `trimesh`, `pillow`

## Recommended Workflow

1. Run `examples/preflight_optics_prt.py` first to verify complex-index metallic Fresnel
   coefficients, Cloude coherency PSD physicality, Abeles TMM energy conservation, and
   crossed-azimuth mirror diattenuation cancellation.
2. Keep optical geometry tracing, thin-film Fresnel/TMM evaluation, and Mueller matrix
   polar decomposition modular so every stage can be audited independently.
3. Validate every synthesized 4×4 Mueller matrix using Cloude coherency-matrix positive
   semi-definiteness (`min_eig(H) >= -1e-12`) and Lu–Chipman polar decomposition before
   using it in inverse-problem inference.
4. For thermo-elastic surface deformation or stress birefringence, solve 3D conduction and
   linear elasticity with `scikit-fem` on boundary-conforming tetrahedral meshes and project
   pupil-resolved retardance / Zernike sag directly onto the optical trace.

## Known Numerical Hazards

Read `references/numerical-hazards.md` before trusting metallic or 3D skew-ray polarization
outputs from PyPI `optiland==0.6.3`:

- `optiland==0.6.3` drops the extinction coefficient `k` in `JonesFresnel`, drops imaginary
  components in `be.array(complex)` on NumPy backends, and does not rotate `rays.p` during
  `localize()`/`globalize()`. These issues are fixed upstream on `optiland` `master`
  (PRs `#1177` and `#985`); until running `optiland >= 0.6.4`, compute global-frame 3D
  Chipman/Yun PRT matrices directly from the ray propagation vectors and complex refractive
  indices `(n + i k)` and verify against exact analytic Fresnel.
- Never extrapolate lossless dielectric Fresnel equations to absorbing conductors or coated
  mirrors; always use complex Snell refraction (`cos_theta_t = sqrt(1 - (n1 sin_i / N2)^2)`
  with `Im(N2 cos_theta_t) >= 0`).
