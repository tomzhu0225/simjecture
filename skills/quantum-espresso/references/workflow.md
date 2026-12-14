# Material-configured DFT workflow

Fetch and SHA256-verify pseudopotentials before running offline:

```bash
examples/dft_workflow.py fetch --case case.json --pseudo-dir pseudo
```

An existing mismatched pseudopotential is rejected rather than overwritten.
After previewing and confirming a plan (see
[research-plan.md](research-plan.md)), execute offline into a fresh output
directory:

```bash
examples/dft_workflow.py run \
  --case case.json --protocol PROTOCOL.md \
  --plan plan.json --confirmation confirmation.json \
  --pseudo-dir pseudo --output fresh-run
```

Existing output directories are rejected. Select `--mode scf-only` (and
optional `--convergence` controls) when generating the plan (`--smoke` on `run`
must match an `scf-only` plan).

The version-1 JSON case supplies `cell_angstrom` (right-handed primitive
lattice), `atoms` (species and fractional coordinates), `species`
(label/mass/PP/source/license/hash), `functional`, cutoffs in Ry, tolerances,
relax/SCF/DOS k-meshes, `nbnd`, `crystal_b` k-path, DOS spacing, plot range,
command timeout, and optional `acceptance`/`controls` rules. All material,
electron, orbital, and band counts come from the case file and QE outputs.

## Implemented configuration and data paths

- `spin: nonmagnetic` or `collinear`, and/or consistent `nspin: 1` or `2`.
- `occupations`: fixed, smearing, tetrahedra, tetrahedra_lin or tetrahedra_opt.
  Smearing requires `smearing` (gaussian/gauss, mp/methfessel-paxton,
  mv/cold/marzari-vanderbilt, fd/fermi-dirac) and positive `degauss_ry`.
- `starting_magnetization`: mapping from configured species label to QE value.
  Species entries may also provide it. These are initial spin polarizations,
  not constraints on the self-consistent moment. QE 7.4 interprets magnitudes
  below one as polarization per valence electron and larger magnitudes as moments.
- Optional `tot_charge`; electrons are read from output, including odd or
  fractional counts. `scf_nbnd` optionally controls relax/SCF bands; smeared
  calculations otherwise use nbnd there too. nbnd always controls NSCF/path bands.
- `dos_occupations` optionally chooses the uniform NSCF method. Default: tetrahedra
  for fixed occupations, otherwise the configured occupations. `band_occupations`
  chooses fixed or smearing on the explicit path; tetrahedra cannot integrate a path.
- `dos_degauss_ry`/`dos_smearing` override Gaussian DOS/PDOS broadening. Defaults
  follow the configured PW smearing; PW and PP widths are in Ry, output energies
  and plotting ranges in eV. Both dos.x and projwfc.x receive consistent settings.
- `energy_reference`: auto, vbm, fermi or absolute; `energy_zero_ev` gives an
  explicit override. Auto uses VBM only for a fixed, identifiable occupied-band
  partition, otherwise the final uniform SCF Fermi energy. A path-derived Fermi
  energy is never silently used as the metal's BZ reference.
- `projection_states`: one-based atomic projector indices for marker weights,
  default [1] as a numerical demonstration. Atom/(l,m) mapping is in projwfc.out;
  the driver does not assume an element or angular channel for state 1.
- `relax_mode`: `vc-relax` (default), `relax` (fixed cell), or `none` (fixed
  input geometry, skipping the `relax` stage).
- `mpi_ranks` and `omp_threads`: positive bounded integers (defaults `1`, `1`).
  Multi-rank Simjecture runs use `SIMJECTURE_MPI_HELPER` with `--launcher $QE_BIN/orterun`
  and respect `SIMJECTURE_CPU_SLOTS` / `resources={"cpus": mpi_ranks * omp_threads}`;
  standalone multi-rank runs invoke `orterun`/`mpirun -np <mpi_ranks>`.
- Optional validated `pw.x` cards: `k_shift` (`[0|1, 0|1, 0|1]`), `gamma_only`,
  `nstep`, `cell_factor`, `diagonalization` (`david`/`cg`/`ppcg`/`rmm-davidson`),
  `mixing_mode` (`plain`/`local-TF`/`TF`), `vdw_corr` (`none`/`dft-d3`/`grimme-d3`/`ts`/`xdm`/`rvv10`),
  `hubbard` (QE 7.4 `HUBBARD (<projection>)` DFT+U / DFT+U+V block),
  `assume_isolated` (`none`/`2D`/`esm`/`martyna-tuckerman`), and `disk_io`
  (`low`/`medium`/`high`/`none`).
- Structure onboarding (`dft_workflow.py init --structure <cif|poscar|xyz>`)
  and physical pre-checks: UPF `z_valence` validation against `nbnd`/`scf_nbnd`,
  plus LibXC detection rejecting LibXC-only functionals (`SCAN`, `r2SCAN`, `M06L`,
  `TPSS`, `XC-*`) unless the registered QE build reports LibXC support.

## Execution and parsing

`relax_mode="vc-relax"` (default) relaxes ions and cell using explicit
`ibrav=0` `cell_dofree` options (`all`, `shape`, `2Dxy`, `2Dshape`, `x`/`y`/`z`,
`xy`/`xz`/`yz`, `epitaxial_*`); `relax_mode="relax"` relaxes ions at fixed cell;
`relax_mode="none"` runs SCF directly at the input geometry. QE 7.4 volume
mode requires ibrav=1 and is rejected for this explicit-cell driver. A new SCF
runs at the final geometry; each DOS and bands branch receives its own copy.

The uniform branch runs NSCF, dos.x and projwfc.x. The path uses nosym/noinv,
bands.x lsym=false/no_overlap=true, and unsymmetrized k-resolved projections.
For collinear spin, bands.x runs separately for spin_component=1 and 2 with
bands_up/bands_down inputs, logs and data; neither overwrites the other.

PW XML LSDA vectors concatenate up/down at each k point; atomic_proj.xml instead
contains spin-major k blocks and spin attributes. The parser preserves spin
labels/slices and checks every k vector, energy, state index and spin index.
PW energies are Hartree; projection energies are Ry and complex amplitudes become
modulus-squared weights. Rounded bands.x energies allow 0.00051 eV. Scalar and
LSDA DOS/PDOS column layouts and atomic LDOS channels are checked and plotted.
Higher-order smearing kernels can have negative lobes; positivity is not a
universal numerical success criterion. Projection sums are not forced to one.

Occupations come from QE arrays. Fractional occupations are not rounded into a
valence index; no universal nelec/2 or even-electron rule is imposed. A sampled
path gap is optional and may be null or negative. Only a case's explicit
acceptance contract can require a positive gap. Missing requested observables
fail clearly; metals can pass without a gap observable.

Signed total and absolute spin-density moments are retained in muB per cell;
per-atom values are arithmetic means, not atom-resolved local moments. Controls
also record moments, Fermi energy and the smearing energy contribution. Changing
smearing widths changes the variational functional; do not judge width convergence
by blindly applying a same-functional absolute-energy tolerance.

## Feature scope and upstream references

- Supported spin modes: nonmagnetic (`nspin=1`) and collinear (`nspin=2`).
  Noncollinear/SOC spinors and constrained two-Fermi magnetization are not
  implemented.
- Advanced exact-exchange hybrid controls (e.g., `nqx1`/`nqx2`/`nqx3`,
  `exxdiv_treatment`) require dedicated driver configuration; `DFT+U`/`DFT+U+V`
  is supported through the validated `hubbard` card and dispersion through
  `vdw_corr`.

Sources pinned to QE 7.4: [PW input](https://github.com/QEF/q-e/blob/qe-7.4/PW/Doc/INPUT_PW.def),
[XML writer](https://github.com/QEF/q-e/blob/qe-7.4/Modules/qexsd_init.f90),
[projection writer](https://github.com/QEF/q-e/blob/qe-7.4/PP/src/write_proj.f90),
[band tool](https://github.com/QEF/q-e/blob/qe-7.4/PP/src/bands.f90),
[DOS output](https://github.com/QEF/q-e/blob/qe-7.4/PP/src/dos.f90),
[PDOS format](https://github.com/QEF/q-e/blob/qe-7.4/PP/Doc/INPUT_PROJWFC.def).

## Execution integrity and optional PDOS

`pdos` defaults to `true` in `full` mode; setting `pdos: false` skips uniform
`projwfc.x` and its plot panel (`pdos_status=not_requested`) while running
relaxation, SCF, DOS, bands, and path projections (select `--mode scf-only` at
`plan` time for SCF only). When PDOS is enabled, the parser checks the complete
atom/radial-wavefunction inventory from `projwfc.out`, energy-grid alignment
with total PDOS, and exact atomic PDOS column counts: `1 + nspin*(1 + 2l + 1)`
(`E`, one LDOS per spin, and all `2l+1` `m` components per spin—e.g., 5/9
columns for `p` and 7/13 for `d`).

Every `pw.x` stage requires XML `exit_status=0`; SCF and relaxation require
electronic convergence (and optimizer convergence for relax), while NSCF/bands
are checked as non-SCF steps and non-finite `bands.x` outputs fail.

Both the launcher and standalone driver require a
[confirmed research plan](research-plan.md) matching the case, protocol, and
driver bytes. Any supplied external optimization XML is hashed and verified
against the final cell and atomic positions.
