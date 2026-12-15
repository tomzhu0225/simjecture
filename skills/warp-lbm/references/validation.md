# Reference benchmarks and scientific scope

The contributor's domain and grid studies for a stationary circular cylinder at
Re=100 are bundled under `share/source/docs`.

- **Reference Re=100 run (`H=L=80D`, `upstream=40D`, 2560×2560 cells, 160,000
  steps):** `St = 0.164717`, mean `Cd = 1.367441`, RMS `Cl = 0.238978`.
- **Lift RMS convention & WSL2 GPU note:** `cylinder_lbm.py` reports `Cl_rms`
  as the standard deviation around `mean(Cl)` (matching zero-mean stationary
  cylinders), whereas for rotating or asymmetric bodies with nonzero `mean(Cl)`
  distinguish `std(Cl)` from `sqrt(mean(Cl**2))` explicitly. On WSL2 hosts,
  ensure the generated descriptor under `.runtime/warp-lbm-cylinder-1.0/capabilities/`
  sets `device_paths: ["/dev/dxg"]` and `LD_LIBRARY_PATH: "/usr/lib/wsl/lib"`
  so Warp executes on CUDA rather than silently falling back to CPU.
- **Grid-refinement behavior (32 / 48 / 64 / 80 cells per diameter):** The two
  finest grids agree within 1% across the four reported observables, though
  lift convergence order is non-asymptotic and absolute force coefficients
  remain offset from low-blockage literature benchmarks—run dedicated grid and
  domain checks when tight continuum error bounds are required.
- **Physical scope:** 2D isothermal, weakly compressible forward hydrodynamics.
  High-Re wakes (which become three-dimensional), custom shapes, surface jets,
  and cylinder rotation require case-specific verification.

Use these records as reference baselines; run fresh recorded simulations when
testing new claims or benchmarks.
