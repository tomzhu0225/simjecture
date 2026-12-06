# PIC numerical checks

Target numerical checks to the failure modes that can bias your primary
observable:

- **Spatial resolution:** cell size relative to Debye length, skin depth,
  gyroradius, wavelength, sheath, and gradient scales.
- **Temporal resolution & duration:** `dt` relative to plasma, cyclotron,
  collision, crossing, growth, and diagnostic timescales, and total run time
  long enough to enter the target physical regime.
- **Particle noise & deposition:** macroparticles per cell, loading
  correlations, seed sensitivity, particle shape, filtering, and numerical
  heating.
- **Domain & boundaries:** finite box size, periodic recurrences, boundary
  reflections, and cut-off modes.
- **Initialization & units:** proper-velocity (`gamma*v`) vs. momentum
  conventions, charge/mass normalization, and realized vs. nominal transport
  parameters as temperature and density evolve.
- **Conservation & diagnostics:** energy/charge balance, solver residuals,
  diagnostic aliasing, fixed fit windows, and single-axis convergence sweeps
  (change one parameter at a time while holding physics and estimators fixed).
