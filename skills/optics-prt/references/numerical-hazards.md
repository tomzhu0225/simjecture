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

- Maintain a single global 3D electric-field polarization matrix `P_total` (`3 x 3`) updated at each
  surface via `P_surf = O_out @ diag(r_s, r_p, 1) @ O_in^T`, where `(s_in, p_in, k_in)` and
  `(s_out, p_out, k_out)` are orthonormal local incidence bases.
- Project `P_total` onto the exit-pupil `(s_exit, p_exit)` basis to form the exact `2 x 2` Jones
  matrix `J`, then convert to the `4 x 4` Mueller matrix via Pauli-spin coherency transformation
  `M_ab = 0.5 * Tr(sigma_a J sigma_b J^dagger)`.
- Do not concatenate naive 2D Jones matrices across out-of-plane folds without accounting for
  geometric Berry-phase / skew-frame rotations.

## 3. PyPI `optiland==0.6.3` Polarization Caveats

When running `optiland==0.6.3`, verify metallic and 3D polarized traces independently:

1. `JonesFresnel` ignores `k` (extinction coefficient) for metallic coatings.
2. `be.array(complex_values)` drops imaginary components under the default NumPy backend.
3. `RealRays.localize()` / `globalize()` rotate positions and direction cosines but omit rotating
   the polarization state vector `rays.p`.

Both issues have been addressed upstream on `optiland/optiland` `master` (PRs `#1177` and `#985`).
Until upgrading to `optiland >= 0.6.4`, use Optiland for geometric surface/ray intersection and
compute exact global-frame Chipman/Yun PRT matrices directly from the traced ray vectors.
