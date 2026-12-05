# Build material EOS tables

Simjecture provides two EOS tools in **Research tools**: **Frankfurt FEOS**
evaluates electron and ion QEOS thermodynamics directly, and **Material EOS
builder** constructs tables from a model profile and exports FLASH IONMIX4
thermodynamic files (pair with Optab or another opacity tool when radiative
opacity is needed). The EOS skill guides model selection, parameter provenance,
and validation for both.

## Install and inspect the profiles

From a source checkout:

```bash
uv run simjecture install material-eos
uv run simjecture doctor --profile material-eos
.runtime/material-eos-0.1/bin/python \
  .runtime/material-eos-0.1/bin/material-eos-builder profiles
```

The builder has an independent managed runtime containing FEOS 16.7, NumPy,
SciPy and the model code. Installation verifies the upstream archive and runs
an aluminium smoke test to verify the runtime interface. Direct FEOS queries
remain available via `simjecture install feos`.

Two profiles are included:

| Profile | Model and notes |
| --- | --- |
| `native-feos` | Native FEOS QEOS using a supplied material database and material ID. |
| `tin-ding-2026-reconstruction` | Research reconstruction of the tin paper using FEOS Thomas–Fermi electrons with separate ionic and bonding terms, calibrated to resolve inconsistent low-density parameters. |

The tin recipe records the [source paper](https://doi.org/10.1063/5.0350372),
parameters, reconstruction choices, and limitations. Paper-specific data live in
versioned profiles outside the general skill.

## Choose inputs and build

Provide a JSON grid containing strictly increasing positive arrays
`density_g_cm3` and `temperature_K`, with at least two values in each, sized for
the target simulation.

For the native model, supply a material database and a four-digit material ID:

```bash
.runtime/material-eos-0.1/bin/python \
  .runtime/material-eos-0.1/bin/material-eos-builder build \
  --profile native-feos --database material.dat --material-id 1234 \
  --grid grid.json --output native-eos-output
```

Replace `1234` with an entry ID from your database. The exporter validates the
selected entry and currently supports pure elements only. Keep material inputs
and their parameter sources with the experiment record.

For the tin reconstruction:

```bash
.runtime/material-eos-0.1/bin/python \
  .runtime/material-eos-0.1/bin/material-eos-builder build \
  --profile tin-ding-2026-reconstruction \
  --grid grid.json --output tin-eos-output
```

Output directories must be new. A custom JSON profile can replace the profile
name, but it must provide the complete supported schema. The tin engine rejects
relabeling its element. Tungsten requires its own sourced native material entry
or a separately implemented and calibrated model; changing atomic number and
mass does not transfer tin's phonon or bonding parameters.

Inside an agent experiment, use the advertised `material-eos-0.1` capability
and launch `MATERIAL_EOS_BUILD` with that capability's Python. The EOS skill's
`references/material-models.md` documents this execution route.

## Interpret and validate the result

Each successful build produces:

- `table.cn4`: fixed-width IONMIX4 thermodynamics with zero radiation groups.
- `table_si.npz`: component arrays and per-node diagnostic flags in documented SI units.
- `profile.json` and `metadata.json`: model, runtime and input identities,
  calibration, units, energy shifts, diagnostics and serialization errors.
- `flash.par.fragment` and `SHA256SUMS`: a species parameter example and artifact hashes.

Native FEOS assigns bonding to its corrected electron contribution. The tin
profile uses thermal TF electron increments relative to the same-density
zero-temperature state and assigns the cold remainder to ions. The metadata
records this distinction. Constant component energy shifts make the exported
energies positive; account for these shifts when initializing by energy.

The default rejects nonfinite quantities, invalid ionization, nonpositive bulk
modulus or component heat capacity, negative component pressure, and energy
nonmonotonicity. Pass `--allow-unstable` to export tables with recorded
thermodynamic-domain warnings for diagnostic inspection while still rejecting
nonfinite values or invalid ionization.

IONMIX4's finite precision can flatten adjacent energy values. The optional
`--coarsen-temperature-grid` removes temperature columns only when the model's
energies already increase strictly; it preserves endpoints and records every
removed temperature.

Before production runs, test the exported table in your target FLASH build
(species name, interpolation, and energy-to-temperature inversion) and validate
the EOS model against reference material data.
