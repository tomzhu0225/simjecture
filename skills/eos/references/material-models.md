# Material profiles and table export

Read this for `material-eos-0.1`, when constructing a thermodynamic table from
a named model or published material recipe. Use `feos-16.7` for direct native
FEOS state queries.

## Launch

The installed runtime exposes `MATERIAL_EOS_BUILD`, `FEOS_QUERY`, `FEOS_DATA`,
and `FEOS_TF_LIBRARY`. Launch the builder with the capability's Python, not an
unrelated host interpreter:

```python
import os
import subprocess
import sys

subprocess.run([sys.executable, os.environ["MATERIAL_EOS_BUILD"], "profiles"], check=True)
subprocess.run([
    sys.executable, os.environ["MATERIAL_EOS_BUILD"], "build",
    "--profile", "model.json", "--grid", "grid.json", "--output", "eos-output",
], check=True)
```

The wrapper program is the `source` of a normal `lab.run` with the advertised
`material-eos-0.1` capability. Keep profile, grid, database, script and outputs
inside the experiment workspace and record them in the prospective method.
Start with exploration while choosing a physical model or repairing the interface.

`grid.json` contains strictly increasing positive arrays `density_g_cm3` and
`temperature_K` covering your target domain and resolution. The output
directory must not already exist.

The `native-feos` profile additionally requires `--database material.dat` and
`--material-id ID`. It uses the native Cowan ion and bonding model from the
declared database. Copy the upstream database from `FEOS_DATA` only when that
is the intended material input; custom entries need their own parameter sources.
The current exporter supports single-element entries and rejects mixtures.

## Profiles are model identities

`profiles` lists the installed recipes and their scientific status. Read the
selected profile's `sources`, `parameters`, `modifications`, and `limitations`.
The package stores paper-specific parameters outside the general skill.
The source paper, the native code, and a reconstruction with repaired constraints
are different model identities even when they share an electronic backend.

A supplied JSON profile has schema version `1` (`id`, `version`, `engine`,
`scientific_status`, `sources`, `parameters`, `modifications`, `limitations`).
Copy a supported recipe before editing; adding a new physics engine requires
code and tests, and the paper engine enforces its declared element identity.
For a new element, configure a native material database or implement an
element-appropriate model.

When adapting a paper, distinguish reported coefficients, fitted quantities,
derived reference constraints, and reconstruction adjustments, assigning any
revised model a distinct version and verifying validity across the target state
domain.

## Component accounting

Native FEOS output uses its corrected electron/ion split; the electron term
already includes bonding. The paper engine uses raw TF thermal increments
relative to the same-density zero-temperature TF state, with the cold remainder
assigned to ions. The output records the actual partition. Do not compare these
electron fields as if they had identical definitions.

The builder adds constant component energy offsets (recorded in J/kg) so
exported energies remain positive without changing pressure or heat capacity.
Account for those offsets when initializing a downstream code by energy, and
keep temperature initializations within the table's domain.

## Outputs and checks

The output includes `table.cn4`, SI component arrays, a profile snapshot,
`metadata.json`, a parameter fragment, and checksums. IONMIX4 stores temperature
in eV, ion number density in cm^-3, pressure in J/cm^3, and energy in J/g.
The builder handles these conversions. Do not convert the output a second time.

The default export rejects failed regular-domain checks. Pass
`--allow-unstable` to retain unstable states in a research export along with
failure counts and per-node flags.

IONMIX4 stores six significant digits. If rounding produces flat
component-energy intervals, use a coarser grid or `--coarsen-temperature-grid`,
which drops only the temperature columns needed for monotonic serialization
(preserving endpoints and rejecting physical nonmonotonicity).

Use `eos_useLogTables = .false.` for the linear-data table format. Zero
radiation groups indicate a thermodynamic-only EOS table (no opacity data).
Adapt the parameter fragment's species name to match your compiled solver.
