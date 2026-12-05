---
name: atomic-physics
description: Generate atomic levels, transition strengths, collision rates, and E1/M1 LTE line-spectrum diagnostics with an installed FAC capability.
---

# Atomic physics

Use `fac-1.1.5` when it is configured in the active study. It provides FAC's
`sfac`, `scrm`, and `spol` command-line tools in a Python runtime with NumPy
and SciPy (PFAC is not included).

Run a workspace-relative Python script with
`lab.run(..., capability="fac-1.1.5", stage="exploration")` (or
`stage="evidence"` for recorded runs). Python invokes the FAC executables via
environment variables and keeps inputs, logs, and outputs in the workspace.
Read [execution and output](references/execution-output.md) for environment
variables, FAC table formats, and the LTE line-spectrum helper.

## Model decisions

- Distinguish detailed fine-structure calculations from FAC's statistical
  UTA/SOSA mode. Treat configuration and charge-state truncation as model
  choices and test sensitivity to added shells and adjacent ion stages.
- Run each ion's potential optimization and table generation in a fresh process
  unless a multi-ion procedure is specifically required; FAC's mutable atomic
  state and potential ordering can alter cross-sections.
- Match the electron distribution, density effects, and population model to the
  physical regime. Isolated-ion energies and Saha populations assume optically
  thin LTE without continuum lowering or time-dependent non-LTE kinetics.
- Check boundary fractions at both ends of the charge-state window and expand
  the charge and configuration sets to verify completeness.
- Keep ionic, electronic, and binding-energy conventions consistent when
  combining atomic data with an EOS.

## FAC output details

- Use `PrintTable(..., 1)` for verbose text output: energies are in eV and
  radiative rates are in s⁻¹ (binary tables use different conventions).
- FAC allows one filename per database type per session. Write E1 and M1 blocks
  to a single transition file; separate transition filenames can abort the run.
- In detailed mode, `2J + 1` is the level degeneracy. In UTA output, the same
  column stores the statistical configuration weight minus one.
- Verbose transition tables report weighted oscillator strength `gf`; divide by
  the lower-state weight for unweighted absorption strength. UTA rows also
  include a standard deviation and a configuration-interaction multiplier that
  the text printer does not fold into `gf`.
- Conserve integrated line strength when rebinning onto spectral bins wider than
  a line; point sampling can drop narrow lines.

## LTE line-spectrum helper

`FAC_LTE_HELPER` points to `fac_lte.py`, which reads single-element,
adjacent-ion EN/TR files and outputs a normalized Saha–Boltzmann population
distribution plus binned E1/M1 bound-bound absorption. It applies Gaussian UTA
and Doppler broadening (with optional instrumental broadening) and omits
natural/Stark wings, continua, scattering, continuum lowering, and non-LTE
kinetics. Use the `opacity` skill when you need full material opacity tables or
Rosseland means.

Read [plasma validation lessons](references/plasma-validation.md) when coupling
atomic data to plasma models, and [local deployment](references/local-deployment.md)
for installation or repair.

Upstream: <https://github.com/flexible-atomic-code/fac>.
