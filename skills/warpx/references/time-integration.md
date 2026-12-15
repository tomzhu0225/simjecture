# Electromagnetic time integration

Choose the evolve scheme and timestep from the active physical timescales, and
record `dt` both in seconds and normalized to limiting plasma, cyclotron,
collision, transit, growth, drive, and diagnostic timescales.

## Explicit electromagnetic PIC

Construct `picmi.ExplicitEvolveScheme()` and pass it to
`picmi.Simulation(..., warpx_evolve_scheme=evolve_scheme)` (also the default
when omitted).

Enforce the multidimensional Yee CFL condition:

```text
c * dt * sqrt(sum_i(1 / dx_i**2)) < 1
```

In 2D with equal cell sizes this requires `dt < dx / (c * sqrt(2))`; verify
that kinetic, gyro, collision, transit, and source timescales are also resolved.

## Implicit electromagnetic PIC

WarpX 26.12 PICMI exposes (with substepping and `pc_algmg` preconditioner support):

- `picmi.ThetaImplicitEMEvolveScheme(nonlinear_solver=..., theta=...)`
- `picmi.SemiImplicitEMEvolveScheme(nonlinear_solver=...)`
- `picmi.NewtonNonlinearSolver(...)` and `picmi.PicardNonlinearSolver(...)`
- `picmi.GMRESLinearSolver(...)` for Newton solves

Pass the evolve object via `warpx_evolve_scheme=...` and inspect
`warpx_used_inputs_file` for `algo.evolve_scheme`,
`implicit_evolve.nonlinear_solver`, and `warpx.const_dt`. Record solver
tolerances, iteration limits, and convergence histories, and verify temporal
convergence against a smaller `dt` at fixed physics, seed policy, and estimator.

> **Known issue on `warpx-cuda-openpmd-26.12`:** Verify CUDA `theta_implicit_em`
> on your target build before relying on it (earlier 26.07 CUDA builds hit
> CUDA error 700 inside current deposition with Picard). Use
> `ExplicitEvolveScheme` with CFL-compliant stepping as the validated baseline on CUDA.
