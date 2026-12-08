# Polarized Spectral Rendering & Radiometry Notes (Mitsuba 3)

## 1. Stokes Channel Layout & Physicality

When using `{"type": "stokes", "integrator": {"type": "path", "max_depth": ...}}`:

- Extract `(S0, S1, S2, S3)` from the rendered multi-channel bitmap and verify that every illuminated
  pixel satisfies `S0 >= 0` and `sqrt(S1^2 + S2^2 + S3^2) <= S0 + eps`.
- For unpolarized illumination reflecting off a metallic `roughconductor`, linear polarization
  `(S1, S2)` arises from Fresnel `R_p != R_s`, while increasing GGX microfacet roughness `alpha`
  introduces genuine 3D geometric depolarization (`DoP < 1`).

## 2. Geometry & Material Pitfalls

- **Open cylinders:** Mitsuba's `cylinder` shape has no end caps; add explicit `disk` shapes at
  both ends for solid optical elements or baffles.
- **Mesh normals:** Custom `ply` / `obj` meshes should have outward normals repaired via
  `trimesh.repair.fix_normals` and thin shell walls wrapped in `{"type": "twosided", "bsdf": ...}`.
- **Spectral vs RGB:** Always use `*_spectral_polarized` variants (`llvm_ad_spectral_polarized` or
  `cuda_ad_spectral_polarized`) rather than RGB-only variants when coupling wavelength-dependent
  complex conductor dispersion `(eta, k)` or birefringent retardance.

## 3. CPU vs NVIDIA GPU (CUDA / OptiX) Parity

- Always cross-check a small reference scene between `cuda_ad_spectral_polarized` and
  `llvm_ad_spectral_polarized` with identical `seed` and `spp` (expect relative L2 difference
  `< 1e-3`).
- On WSL2 hosts, ensure `libcuda.so.1` comes from `/usr/lib/wsl/lib` rather than an apt
  `libnvidia-compute-*` stub, and ensure `libnvoptix.so.1` matches the Windows display driver branch.
