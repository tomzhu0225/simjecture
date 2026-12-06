---
name: opacity
description: Run and evaluate monochromatic and mean opacity tables (absorption, scattering, Planck, and Rosseland means) using an installed Optab capability.
---

# Opacity tables

Use `optab-1.3.1` to compute monochromatic and mean radiative opacities
(absorption, scattering, Planck, and Rosseland means) from an externally
supplied abundance table. For thermodynamic state equations, use the `eos`
skill; for atomic structure and E1/M1 line lists, use `atomic-physics`.

## Installed capability

| Capability | Package | What it evaluates |
|---|---|---|
| `optab-1.3.1` | Optab 1.3.x | Monochromatic and mean opacities from user-supplied chemical abundances |

## Execution workflow

- Run workspace-relative Python scripts with
  `lab.run(..., capability="optab-1.3.1", stage="exploration")` while testing
  inputs or verifying process switches, then commit source, inputs, runtime,
  and validation receipts via `lab.method` before `stage="evidence"` runs
  (use `lab.analyze` for postprocessing). Launches execute without a shell.
- Keep scripts, `input/fort.5`, abundance tables (`input/eos.h5`), atomic
  databases, and outputs in the workspace, recording process switches,
  abundance provenance, frequency grid, and file hashes.
- Read [execution and output](references/execution-output.md) for environment
  variables, HDF5 fields, and units. Read
  [local deployment](references/local-deployment.md) for installation or repair.

## Optab physics scope

- **External abundances required:** Optab synthesizes opacities for ideal-gas
  astrophysical plasmas from an externally supplied species number-density
  table (`input/eos.h5`); it does not solve Saha, Thomas–Fermi, or dense-plasma
  ionization.
- **Element range:** Free-free and bound-data loops cover **hydrogen through
  zinc** (Z = 1–30).
- **Process switches and databases:** Bound-bound, bound-free, free-free, and
  scattering are toggled independently and rely on installed line/photoionization
  databases (NIST, Kurucz, HITRAN, ExoMol, TOPbase). Record enabled switches
  and installed database files so missing data do not go unnoticed.
- **Units and means:** HDF5 outputs store **volume coefficients** in
  cm\(^{-1}\); divide by stored mass density for mass opacity (cm\(^2\)/g).
  Planck and Rosseland means use Optab's wavenumber grid and weighting.
- **Density regime:** Models dilute to moderately dense gas (omitting
  ion-sphere continuum lowering, dense-plasma broadening, and relativistic
  high-Z structure).

## Recommended workflow

1. Choose the target observable (monochromatic absorption/scattering, Planck or
   Rosseland mean, or analytic-limit check) and verify that `input/eos.h5` and
   installed databases cover all required species and processes.
2. Run a short `stage="exploration"` test that exercises the intended switches
   and writes a compact JSON summary with a top-level `checks` object.
3. Freeze the script, `input/fort.5`, abundance table, and frequency grid,
   commit via `lab.method`, and analyze raw HDF5 outputs from `stage="evidence"`
   runs.

Official resources:

- Optab: <https://github.com/nombac/optab>
- Hirose et al., A&A 659 A87 (2022): <https://doi.org/10.1051/0004-6361/202141076>
