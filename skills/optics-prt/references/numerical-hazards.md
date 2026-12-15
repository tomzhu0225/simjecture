# Numerical Hazards in 3D Polarization Ray Tracing & Thin Films

## 1. Complex Refractive Index & Branch Cut Convention

For an absorbing conductor or coated metal (`N = n + i k`, `k >= 0`) at angle of incidence `theta_i`
from an ambient medium `n_0`:

- Compute `cos_t = sqrt(1 - (n_0 * sin(theta_i) / N)^2)` choosing the square-root branch with
  `Im(N * cos_t) >= 0` so evanescent waves decay rather than amplify exponentially inside the film.
- Always check `|r_s|^2 <= 1`, `|r_p|^2 <= 1` for passive media and `R + T = 1` to machine precision
  for lossless dielectrics (`k = 0`).

## 2. Global-Frame 3D Chipman/Yun PRT vs Local 2D Jones Calculus

When tracing skew 3D rays across non-coplanar mirrors:

- Construct orthonormal local incidence/exit bases at each surface with outward normal `n`:
  - `s_in = normalize(cross(k_in, n))` (fallback to any unit vector perpendicular to `k_in` when
    `|cross(k_in, n)| < 1e-12` at normal incidence), `s_out = s_in`.
  - `p_in = cross(k_in, s_in)` and `p_out = cross(k_out, s_out)` (ensuring right-handed
    `(s, p, k)` triples).
- Maintain a single global 3D electric-field polarization matrix `P_total` (`3 x 3`) updated at each
  surface via `P_surf = O_out @ diag(r_s, r_p, 1) @ O_in^T`, where columns of `O_in` are
  `[s_in, p_in, k_in]` and columns of `O_out` are `[s_out, p_out, k_out]`.
- Project `P_total` onto the exit-pupil `(s_exit, p_exit)` and entrance `(s_ent, p_ent)` bases to
  form the exact `2 x 2` Jones matrix `J = E_exit^T @ P_total @ E_ent`, then convert to the `4 x 4`
  Mueller matrix via Pauli-spin coherency transformation
  `M_ab = 0.5 * Tr(sigma_a J sigma_b J^dagger)`.
- Do not concatenate naive 2D Jones matrices across out-of-plane folds without accounting for
  geometric Berry-phase / skew-frame rotations.

## 3. Thin-Film `r_p` Sign Convention & Cross-Engine Handedness

- **Macleod Abeles vs Fresnel `p`-wave sign:** Macleod's tangential-field (`E_x / H_y`) transfer
  matrix with `eta_p = N / cos_t` gives `r_tan = -r_p` and `t_tan = t_p * (cos_s / cos_0)` relative
  to the standard Fresnel `(s, p)` electric-field basis (`r_p = (N_1 cos_i - N_0 cos_t) /
  (N_1 cos_i + N_0 cos_t)`). Always reconcile `r_p = -r_tan` (and `t_p = t_tan * cos_0 / cos_s`)
  before building a `diag(r_s, r_p)` Jones matrix; omitting this flip injects a 180° retardance
  error (`M[2,2], M[3,3]` sign flip). Always verify a 0-layer stack matches exact bare-interface
  Fresnel amplitudes.
- **Cross-engine circular handedness (`e^{-i omega t}` vs Mitsuba 3 `e^{+i omega t}`):** Under
  `e^{-i omega t}` with `N = n + i k` (`k >= 0`), metallic reflection gives `M[2,3] = -M[3,2]`
  with the opposite sign from Mitsuba 3 (`mi.mueller.specular_reflection`, Collett 2005 /
  `e^{+i omega t}`). Reconcile the `S3` handedness sign (conjugating row 3 and column 3, i.e.,
  `diag(1, 1, 1, -1) @ M @ diag(1, 1, 1, -1)`) and the sensor Stokes reference axes before
  comparing full `4 x 4` Mueller matrices across engines.

## 4. PyPI `optiland==0.6.3` Polarization Caveats

When running `optiland==0.6.3`, verify metallic and 3D polarized traces independently:

1. `JonesFresnel` ignores `k` (extinction coefficient) for metallic coatings.
2. Under `numpy>=2.0`, `optiland.backend.array([1+2j])` raises `TypeError` (or drops imaginary
   components on older NumPy backends).
3. `CoordinateSystem.localize(rays)` / `globalize(rays)` rotate ray positions and direction cosines
   but omit rotating the polarization state vector `rays.p`.
4. Prefer the modern `optic.surfaces.add(...)` API over deprecated `optic.add_surface(...)`.

Both polarization bugs have been addressed upstream on `optiland/optiland` `master` (PRs `#1177`
and `#985`). Until upgrading to `optiland >= 0.6.4`, use Optiland for geometric surface/ray
intersection and compute exact global-frame Chipman/Yun PRT matrices directly from the traced ray
vectors.
