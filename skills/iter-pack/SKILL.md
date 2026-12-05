---
name: iter-pack
description: Install and use the ITER ecosystem diagnostics and data pack (CHERAB, Raysect, CHERAB-IMAS, CHERAB-ITER, and IMAS), or set up SOLPS-ITER, JOREK, and DINA-PS integrations.
---

# ITER ecosystem research tools

The `iter-pack-1.0` capability provides CHERAB/Raysect synthetic diagnostics
and IMAS data tools. SOLPS-ITER, JOREK, and DINA-PS are installed and
registered separately.

## Choose the relevant reference

- Installation, numerical demos, output formats, and synthetic diagnostics:
  [diagnostics.md](references/diagnostics.md)
- Edge plasma and neutrals: [solps.md](references/solps.md)
- Nonlinear MHD: [jorek.md](references/jorek.md)
- Equilibrium evolution and coil control: [dina.md](references/dina.md)

Check the tool library and build record to see which runtimes are installed
before submitting solver jobs.

## Execute through Simjecture

Copy the relevant example into the study workspace and run it with `lab.run`
targeting `iter-pack-1.0`, passing explicit input paths and fresh output
directories. Use `stage="exploration"` while debugging and commit the method
and measurements before `stage="evidence"` runs. In interactive chat, use
`start_simulation` for monitored runs.

The packaged demo (`examples/diagnostics_demo.py`) writes `iter_pack_demo.json`,
`iter_pack_demo.png`, `spectra.csv`, `profiles.nc`, and a local `cache/`
directory, verifying analytic ray tracing, free-free continuum scaling, IMAS
schema I/O, mock bolometer camera setup, and CHERAB-ITER geometry utilities.

When analyzing synthetic diagnostics, record the source simulation identity,
geometry, atomic data source, units, wavelength response, viewing chords, and
uncertainty estimates, keeping forward signals distinct from inverted profiles.
