---
name: mitsuba-polarized
description: Differentiable 3D polarized spectral path tracing, microfacet depolarization, full-Stokes Mueller rendering, and reverse-mode AD (`mitsuba-polarized-1.0`).
---

# Mitsuba Polarized (`mitsuba-polarized-1.0`)

Use this capability for physically based 3D polarized spectral path tracing, microfacet
rough-surface depolarization, multi-bounce stray-light transfer budgets, and reverse-mode
differentiable optical rendering using Mitsuba 3 and Dr.Jit.

## Provisioned Runtime

- Capability ID: `mitsuba-polarized-1.0`
- Install: `simjecture install mitsuba-polarized`
- Verify: `simjecture doctor --profile mitsuba-polarized`
- Key packages: `mitsuba`, `drjit`, `numpy`, `matplotlib`, `pillow`

## Variant Selection (CPU & NVIDIA GPU)

Always select the polarized spectral variant explicitly before loading scenes:

```python
import mitsuba as mi

try:
    mi.set_variant("cuda_ad_spectral_polarized")
    _ = mi.Float(1.0)
except Exception:
    mi.set_variant("llvm_ad_spectral_polarized")
```

- `llvm_ad_spectral_polarized` works portably on x86_64 CPUs with zero GPU requirement.
- `cuda_ad_spectral_polarized` accelerates path tracing and reverse-mode AD on NVIDIA RTX
  GPUs with a matching CUDA/OptiX driver (`libnvoptix.so.1`). On WSL2, ensure `DRJIT_LIBCUDA_PATH`
  points to `/usr/lib/wsl/lib/libcuda.so.1` and `libnvoptix.so.1` matches the Windows host driver.

## Recommended Workflow & Numerical Hazards

Read `references/polarized-rendering.md` before building 3D scenes:

- Wrap your inner integrator in `{"type": "stokes", "integrator": {"type": "path", ...}}`, unpack
  `(S0, S1, S2, S3)` via `dict(scene.sensors()[0].film().bitmap().split())` (never slice raw
  `mi.render()` channels `0:3` as `S0` — raw tensors prepend unpolarized `<root>` RGB/RGBA!),
  and verify Stokes physicality (`S0 >= 0`, `sqrt(S1^2 + S2^2 + S3^2) <= S0 + eps`) on every render.
- Reconcile Mitsuba's Collett 2005 / `e^{+i omega t}` circular-polarization handedness (`M[2,3]`,
  `M[3,2]` sign flip vs `e^{-i omega t}` PRT) and sensor Stokes reference axes (`+S1` horizontal
  perpendicular to camera `up`) before cross-checking against external PRT/Fresnel solvers.
- Always repair mesh winding normals (`trimesh.repair.fix_normals`) and wrap open thin shells
  in `twosided` BSDFs; single-sided PLY meshes with inverted normals silently render black.
- Mitsuba `cylinder` primitives are open-ended tubes; cap ends explicitly with `disk` shapes
  when rendering solid lenses, mirrors, or windows.
- For extreme dynamic-range stray-light problems (`< 10^-10` rejection), decompose multi-stage
  baffle/labyrinth transfer factors rather than brute-forcing a single unbiased path trace.
