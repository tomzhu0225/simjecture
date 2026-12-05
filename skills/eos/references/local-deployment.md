# Local deployment

Use this guide to install or repair local EOS runtimes.

## Licenses

The installer builds pinned upstream revisions into the gitignored `.runtime/`
directory. Review each upstream license before installing:

| Package | Upstream | Typical license |
|---|---|---|
| atoMEC | https://github.com/atomec-project/atoMEC | BSD-3-Clause |
| Singularity-EOS | https://github.com/lanl/singularity-eos | BSD-3-Clause |
| M-ANEOS | https://github.com/isale-code/M-ANEOS | MIT |
| Frankfurt FEOS | https://data.mendeley.com/datasets/6vjsv6v48p/1 | GPL-3.0-or-later |

Bundled third-party numerical libraries retain their original notices.

## Install with Simjecture

Use Install in Research tools, or run these commands from the installed Simjecture workspace:

```bash
uv run simjecture install atomec
uv run simjecture install singularity-eos
uv run simjecture install m-aneos
uv run simjecture install material-eos
uv run simjecture install feos
```

Repeating a command against a healthy runtime performs no installation. An
interrupted managed installation resumes when Install is clicked again; unrelated
unmanaged directories are never overwritten. `--dry-run` prints the bootstrap command without writing a runtime.
`--source` may point at an already cloned tree whose `HEAD` matches the pinned
revision; otherwise the bootstrap clones it. `--jobs` is passed to compilation
where relevant.

The installer provisions Python, Git and the required C++/Fortran compilers and
libraries into managed environments automatically. No system compiler or sudo
is needed. Compatible package downloads are shared through a common cache.
Failed readiness outputs remain in `.runtime/deployment/preflights/`.

Then verify:

```bash
uv run simjecture doctor --profile atomec
uv run simjecture doctor --profile singularity-eos
uv run simjecture doctor --profile m-aneos
uv run simjecture doctor --profile material-eos
uv run simjecture doctor --profile feos
```

Each doctor probe verifies binary execution and basic query parsing.

`material-eos` is a separate builder runtime that reuses the pinned FEOS source
bootstrap, adds the raw TF bridge and versioned material-profile/export package,
and provisions NumPy/SciPy in its own managed environment without altering an
existing `feos` runtime. Its probe checks table construction and serialization
on an upstream deck, and hashes the builder modules, profiles, FEOS binaries,
and data files.

## Runtime layout

The installer writes:

```text
.runtime/<capability>/
  bin/python
  bin/eos-query          # Singularity-EOS
  bin/maneos-query       # M-ANEOS
  bin/feos-query         # Frankfurt FEOS
  share/build-record.json
  share/preflight/ANEOS.INPUT   # M-ANEOS, upstream example deck
```

`bin/python` is the capability executable. Sibling scientific binaries are
declared in `identity_files` and hashed at discovery.

## What the installer builds

- **atoMEC 1.4.0:** a managed Python environment with libxc 6.2.2 and the pinned
  atoMEC revision. The probe is a helium ion-sphere SCF.
- **Singularity-EOS 1.12.1:** a query driver compiled against the pinned source
  for `IdealGas` and `IdealElectrons`. The probe evaluates `IdealGas` only.
- **M-ANEOS 1.0:** `libaneos.a`, the query driver, and the upstream example
  `ANEOS.INPUT` deck used by the doctor probe.
- **Frankfurt FEOS 16.7:** the public archive (`10.17632/6vjsv6v48p.1`,
  verified against SHA256
  `01c2e0d9e3d5c787418405bf9dd3bc5beec28566d4bdb7c53cffbabf756b5eb4`), query
  adapter, TF data, material database, license, and manual. `--source` accepts
  an extracted archive and verifies source-file hashes without requiring Git
  metadata. The probe queries the upstream aluminum deck.

Manual layouts remain valid if they match the capability descriptor. Rebuild
and requalify after compiler, Python, or upstream-revision changes.
