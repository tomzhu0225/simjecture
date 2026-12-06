# Cylinder flow with Warp-LBM

Simjecture includes an optional 2D cylinder-flow research tool contributed by
[Zifei Meng](https://github.com/ZifeiMengSPH), under Apache-2.0. It uses NVIDIA
Warp's GPU/CPU kernels for D2Q9 MRT lattice-Boltzmann hydrodynamics with a smooth
partially saturated solid boundary. NVIDIA Warp and WarpX are separate projects.

## Install and run

In **Research tools**, open the **Cylinder flow** card and select **Install**. When the numerical
readiness check passes, use **Run cylinder wake** for the starter simulation or
prepare a custom study in chat. The hosted workspace provides its installed
runtime; visitors use it without managing global installations.

The terminal equivalent is:

```bash
simjecture install warp-lbm
simjecture doctor --profile warp-lbm
```

The installer keeps the pinned Python packages, contributor source, license,
validation records and source/build hashes in `.runtime/warp-lbm-cylinder-1.0`.
Its generated capability descriptor detects CUDA devices and the WSL driver path.
CPU fallback is available when CUDA is absent, though large grids run much
slower than the GPU timing below.

For autonomous studies, copy `skills/warp-lbm/examples/run_cylinder.py` into
the research workspace and use `lab.run` with capability `warp-lbm-cylinder-1.0`.
The agent guide describes controls, arguments and read-only source inspection.
Project-owned modified source can be passed with `--solver-source` and retained
as a recorded experiment input.

## What the outputs mean

Each run retains its complete configuration, boundary choices, source identity,
force histories, a final wake-field crop and a plot. `summary.json` records units,
the completed interval and statistics over complete lift periods. `forces.npz`
and `forces.csv` retain the whole force history. `fields.npz` labels the cropped
field bounds and time; it is not a full-domain or time-mean field.

Time is `tU/D`; lengths are in cylinder diameters. Grid size is full domain length
and height multiplied by cells per diameter. The contributed reference case has
32 cells across D and an 80D×80D domain: 2560×2560 cells and 160,000 steps.
An independent run reproduced St≈0.164717, mean drag≈1.367441 and RMS lift≈0.238978,
in about 257 seconds on an RTX 4000 Ada.

The default qualification covers stationary-circle, isothermal Re=100 forward
simulations. Add grid and domain checks when exploring other shapes, rotation,
or Reynolds numbers.

## Research benchmark

**Prepare benchmark** opens a conversation containing the versioned
`cylinder-inlet-v1` task. It asks whether moving the inlet from 8D to 40D changes
mean drag or shedding frequency by more than 1%, while keeping the outlet,
height, Reynolds number and measurement definitions fixed. New simulations,
convergence controls, retained evidence and independent review determine success.

This benchmark is separate from the published CSV/RZ leaderboard.
