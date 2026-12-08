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

- Wrap your inner integrator in `{"type": "stokes", "integrator": {"type": "path", ...}}` and
  verify Stokes physicality (`S0 >= 0`, `sqrt(Q^2 + U^2 + V^2) <= S0`) on every render.
- Always repair mesh winding normals (`trimesh.repair.fix_normals`) and wrap open thin shells
  in `twosided` BSDFs; single-sided PLY meshes with inverted normals silently render black.
- Mitsuba `cylinder` primitives are open-ended tubes; cap ends explicitly with `disk` shapes
  when rendering solid lenses, mirrors, or windows.
- For extreme dynamic-range stray-light problems (`< 10^-10` rejection), decompose multi-stage
  baffle/labyrinth transfer factors rather than brute-forcing a single unbiased path trace.
