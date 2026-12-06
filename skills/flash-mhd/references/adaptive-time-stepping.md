# Adaptive FLASH time stepping

Start evolution runs with FLASH's adaptive CFL timestep rather than carrying a
pilot cap into production. FLASH selects the minimum across active physics
restrictions and `dtmax`; implicit diffusion or radiation operators still
respect the hydrodynamic CFL limit and their own accuracy tolerances.

- `dtinit` sets the initial step, `dtmax` caps the maximum step, and `cfl`
  scales the hydrodynamic stability bound.
- Keep adaptive CFL stepping enabled (inspecting the growth-factor parameter,
  native step log, and implicit-solver convergence messages) unless a fixed-step
  sensitivity test is intended.
- Verify timestep accuracy over the full target evolution window at matched
  mesh, physical inputs, boundaries, and analysis definitions—checking step
  history, solver convergence, positivity, energy budgets, peak timing, and
  divergence bounds.
- Run a complete coarse exploratory trajectory first to locate where resolution
  or timestep cost concentrates, separating setup/operator overhead from
  evolution time and benchmarking MPI rank scaling before scaling up.

Expose live progress telemetry during long runs with `monitor`:

```python
lab.run(
    'case_runner.py', outputs=['result.json', 'diagnostics.tar'],
    stage='exploration', purpose='validation',
    monitor={'path': 'case/execution.log', 'format': 'flash',
             'unit': 'ns', 'target': 40.0},
    resources={'cpus': 8, 'memory_mb': 16384, 'gpus': 0},
)
```

Set `target` and `unit` to match your study. If a full trajectory exceeds the
wall budget, adjust adaptive settings, mesh/output cadence, MPI topology, or
checkpoint restarts, documenting any change to physical scope.
