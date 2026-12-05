---
name: eos
description: Run and evaluate equation-of-state (EOS) models and export thermodynamic tables using atoMEC, Singularity-EOS, M-ANEOS, Frankfurt FEOS, and the material EOS builder.
---

# Equation of state

Use this skill for thermodynamic state and ionization calculations across the
installed EOS capabilities. For frequency-dependent opacity tables, use the
`opacity` skill; for atomic levels and line spectra, use `atomic-physics`
(reconciling binding-energy conventions before combining with an EOS).

## Installed capabilities

| Capability | Package | What it evaluates |
|---|---|---|
| `atomec-1.4.0` | atoMEC 1.4.x | Finite-temperature Kohn–Sham average-atom electron structure (single element) |
| `singularity-eos-1.12.1` | Singularity-EOS 1.12.x | Analytic and tabulated EOS closures via query driver or Python module |
| `m-aneos-1.0` | M-ANEOS 1.0.x | Semi-analytic total-material Helmholtz EOS from an `ANEOS.INPUT` parameter deck |
| `feos-16.7` | Frankfurt FEOS 16.7 | QEOS electron/ion thermodynamics and charge state from a material database |
| `material-eos-0.1` | Material EOS builder | Versioned material EOS profiles, domain checks, and IONMIX4/FLASH table export |

## Execution workflow

1. Check which EOS capability is configured in the active study and run a
   workspace-relative Python script via `lab.run(..., capability=NAME,
   stage="exploration")` (use `stage="evidence"` after committing `lab.method`
   with inputs, runtime, and validation receipts; use `lab.analyze` for
   postprocessing). Launches execute directly without a shell.
2. Keep programs, material inputs, and outputs inside the workspace, recording
   exact package version, model/closure name, composition, units, and file
   hashes.
3. Read [execution and output](references/execution-output.md) for launch
   environment variables, units, and the JSON query contract. Read
   [material models and export](references/material-models.md) for table
   generation, [the FEOS interface](references/feos.md) for FEOS queries, and
   [local deployment](references/local-deployment.md) for installation or
   repair.

## Solver notes and physical scope

### Material EOS builder (`material-eos-0.1`)

- Select a profile, density/temperature grid, and (for `native-feos`) material
  database and material ID. Record profile sources, modifications, numerical
  energy offsets, and any grid coarsening in the output metadata.
- Distinguish native FEOS corrected electrons (which include bonding) from raw
  Thomas–Fermi thermal increments so bonding and ion terms are not
  double-counted.
- Keep failed domain checks visible when exporting with `--allow-unstable`.

### Frankfurt FEOS (`feos-16.7`)

- Combines Thomas–Fermi electrons, Cowan ions, and a bonding correction
  (distinct from the unrelated Rust/Python fluid package named `feos`).
- Calls `FEOS_Get_EOS_All` exclusively to retrieve separate corrected electron
  and ion components, with Maxwell construction and soft-sphere replacement
  disabled (subcritical expanded states can be metastable or have negative
  pressures).
- Supply and hash the exact material database; component energies include
  reference offsets, and Thomas–Fermi ionization omits shell structure and
  relativistic effects. See [the FEOS interface](references/feos.md) for units
  (eV-based entropy/derivatives) and batch queries.

### atoMEC (`atomec-1.4.0`)

- Solves a single-element, non-relativistic finite-temperature Kohn–Sham
  average-atom ion-sphere model for electronic structure and electron
  thermodynamics.
- Record exchange-correlation functional, boundary conditions, unbound-electron
  treatment, orbital cutoffs, radial grid, and which pressure estimator was
  used (thermodynamic finite difference, virial, or ideal continuum, which can
  disagree); check convergence with basis size and finite-difference step.

### Singularity-EOS (`singularity-eos-1.12.1`)

- Evaluates named analytic and tabulated EOS closures in CGS units by default
  (apply a unit-system modifier or explicit conversion before comparing with
  atoMEC or M-ANEOS).
- `IdealGas` is a classical \(\gamma\)-law closure; `IdealElectrons` is a
  classical Boltzmann electron gas \(P_e=\rho\,\bar{Z}\,k_B T/(\bar{A}\,m_p)\)
  where \(\bar{Z}\) is a caller-supplied input.
- Additional closures (Grüneisen, JWL, Davis, Helmholtz, Vinet, stiff gas,
  noble-abel, Carnahan–Starling, Spiner tables, stellar collapse, and EOSPAC
  where licensed SESAME data are supplied) apply within their respective
  constitutive domains.

### M-ANEOS (`m-aneos-1.0`)

- Evaluates a semi-analytic total-material Helmholtz free energy from a
  calibrated `ANEOS.INPUT` deck (upstream examples are geologic materials).
- Returns total pressure, internal energy (including ionic terms—avoid
  double-counting ion kinetic energy), entropy, heat capacity, sound speed,
  phase flag, and mean ionization. Ignore the legacy Rosseland/conduction
  analytic surrogate when opacity tables are needed.

## Recommended workflow

1. Choose the EOS observable (pressure, energy, heat capacity, ionization, or
   cross-model comparison) and verify that the installed capability and input
   deck match the material, model, and unit system.
2. Run a small exploratory script that writes a compact JSON summary with a
   top-level `checks` object, recording model name, composition, independent
   variables, units, estimator, and numerical settings.
3. Freeze the script and inputs, commit the method via `lab.method`, and run
   `stage="evidence"` comparisons at matching state points and unit conversions.

Upstream resources:

- atoMEC: <https://github.com/atomec-project/atoMEC>
- Singularity-EOS: <https://github.com/lanl/singularity-eos>
- M-ANEOS: <https://github.com/isale-code/M-ANEOS>
- Frankfurt FEOS: <https://data.mendeley.com/datasets/6vjsv6v48p/1>
