# Optical Physics Verification Oracles & Cross-Code Checks

Every completed Zemax OpticStudio run should be audited Linux/WSL-side using
`conjecture_solver.zemax_oracles` after `results.json` SHA-256 verification.

## Quantitative Oracles (`src/conjecture_solver/zemax_oracles.py`)

| # | Oracle | Function | Quantitative Acceptance Criterion |
| --- | --- | --- | --- |
| 1 | Parameter Read-Back | `check_parameter_readback` | Every edited LDE/MCE/NCE numeric cell matches requested value within `rel_tol=1e-12`; strings match case-insensitively. |
| 2 | Paraxial ABCD Matrix | `check_paraxial_abcd` | Independent reduced-angle symplectic matrix (`|det(M) - 1| < 1e-12`) agrees with ZOS-API `EFFL`, `BFL`, `WFNO`, `ENPD`, `EXPD`, `MAGN`, and Petzval radius within `rel_err <= 1e-4`. |
| 3 | Ray-Trace vs `IAS_Spot` | `check_spot_rms_consistency` | Non-vignetted rays have `ErrorCode == 0`, vignetting fraction matches, and RMS/GEO spot radius from raw intercepts agrees with `IAS_Spot` within `rel_err <= 1e-3`. |
| 4 | Wavefront / Zernike / Strehl | `check_wavefront_zernike_strehl` | Valid OPD pupil samples are finite, orthonormal Zernike fit residual `||W - Zc||_2 / ||W||_2 < 1e-3`, and for diffraction-limited regimes (`sigma_W < 0.1 waves`) Strehl matches Marechal `exp(-(2*pi*sigma_W)^2)` within `+-0.03`. |
| 5 | MTF Diffraction Ceiling | `check_mtf_diffraction_bounds` | `|MTF(0) - 1| <= 1e-4`, `MTF >= 0`, `MTF(nu) <= MTF_diff(nu; F/#, lambda) + 1e-3` across tangential & sagittal curves, cutoff `nu_c = 1 / (lambda_mm * F/#)` respected, and optional FFT vs Huygens MTF agreement. |
| 6 | Energy & Polarization | `check_energy_and_polarization` | Sequential passive coatings satisfy `0 <= R, T <= 1` and `R + T <= 1 + 1e-9`; NSC flux ratio `<= 1 + 1e-6` with `1/sqrt(N)` shot-noise scaling; Mueller matrices satisfy Cloude coherency PSD (`min_eig(H) >= -1e-12`); Stokes vectors satisfy `sqrt(Q^2 + U^2 + V^2) <= S0 + 1e-9`. |

## Cross-Checking Against `optics-prt-1.0` and `mitsuba-polarized-1.0`

Use `crosscheck_with_optics_prt(zemax_payload, optics_prt_payload)` to validate
Zemax Fresnel reflections, multi-layer thin-film coatings (via exact Abeles 2x2
transfer matrices `abeles_thin_film_rt`), global-frame Mueller matrices, and
first-order focal lengths against Simjecture's sandboxed Linux optics engines:

- **Polarization & thin films**: compare ZOS-API Polarization Pupil Map / Coating
  Analysis against `optics-prt-1.0` (Optiland + Chipman/Yun 3D PRT + Abeles TMM).
- **Stray light & radiometry**: compare NSC detector flux budgets against
  `mitsuba-polarized-1.0` spectral Stokes path tracing.
- **Preflight check**: run `python skills/zemax-opticstudio/examples/doublet_preflight.py`
  to verify all six oracles on an analytic Fraunhofer N-BK7/N-SF2 achromatic
  doublet and a Cooke triplet before submitting Windows OpticStudio jobs.
