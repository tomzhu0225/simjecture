# Polarized Spectral Rendering & Radiometry Notes (Mitsuba 3)

## 1. Stokes Channel Layout, Reference Frame & Physicality

When using `{"type": "stokes", "integrator": {"type": "path", "max_depth": ...}}`:

- **Extract named channels from the film bitmap** rather than guessing tensor channel offsets:
  ```python
  _ = mi.render(scene, spp=spp, seed=seed)
  ch = {k: np.array(v, dtype=np.float64) for k, v in scene.sensors()[0].film().bitmap().split()}
  s0, s1, s2, s3 = ch["S0"], ch["S1"], ch["S2"], ch["S3"]
  ```
- **Differentiable `mi.render(scene, params, ...)` tensor layout:** For reverse-mode AD directly
  on the rendered tensor, `pixel_format="rgb"` packs 15 channels: `<root>` (`0:3`), `S0` (`3:6`),
  `S1` (`6:9`), `S2` (`9:12`), `S3` (`12:15`); `pixel_format="rgba"` packs 16 channels (`<root>`
  `0:4`, `S0` `4:7`, `S1` `7:10`, `S2` `10:13`, `S3` `13:16`). Always slice the true `S0..S3`
  channels (not `0:3`) when constructing polarimetric AD losses.
- **Physicality & microfacet depolarization:** Verify every illuminated pixel satisfies `S0 >= 0`
  and `sqrt(S1^2 + S2^2 + S3^2) <= S0 + eps`. For unpolarized illumination reflecting off a
  metallic `roughconductor`, linear polarization `(S1, S2)` arises from Fresnel `R_p != R_s`, while
  increasing GGX roughness `alpha` introduces genuine 3D geometric depolarization (`DoP < 1`).
- **Sensor Stokes basis & circular handedness (`e^{+i omega t}`):**
  - On the sensor film, `+S1` aligns with the horizontal axis perpendicular to camera `up`.
  - Mitsuba 3 uses the Collett (2005) / `e^{+i omega t}` convention (`mi.mueller.specular_reflection`
    accepts `dr.scalar.Complex2f(n, k)` and canonicalizes the sign of `k`). Consequently, `M[2,3]`
    and `M[3,2]` carry the **opposite sign** relative to `e^{-i omega t}` (`N = n + i k`) PRT codes
    (`M_e_minus_iwt = D @ M_mitsuba @ D` with `D = diag(1, 1, 1, -1)` once linear bases match).
  - For full `4 x 4` Mueller reconstruction in a 3D scene, calibrate input states (`H, V, +45°,
    RCP`) with `polarizer` / `retarder` BSDF plugins and measure the **actual emitted/input Stokes
    vector** directly with the same sensor basis (since `polarizer(theta=45)` facing the camera can
    yield `S2/S0 = -1` depending on surface normal orientation) rather than assuming ideal `[1,0,1,0]`.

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
- On WSL2 hosts, ensure `DRJIT_LIBCUDA_PATH` points to `/usr/lib/wsl/lib/libcuda.so.1` (not an apt
  `libnvidia-compute-*` stub) and `DRJIT_LIBOPTIX_PATH` points to a full Linux driver
  `libnvoptix.so.1` (the stock ~10 KB `/usr/lib/wsl/lib/libnvoptix.so.1` loader stub omits
  `optixQueryFunctionTable` and fails OptiX initialization).
