# Minimal Si starter protocol (smoke check)

Question: does the local Quantum ESPRESSO 7.4 installation complete a fast
two-atom diamond-Si PBE calculation end-to-end with verified inputs, XML
outputs, and optional cutoff/k-mesh SCF controls?

Model: two-atom diamond primitive cell, PBE, scalar-relativistic GBRV Si v1
USPP/NLCC (4 valence electrons per atom), nonmagnetic (`nspin=1`), fixed
occupations, `40/200 Ry` cutoffs, and a `4x4x4` Monkhorst-Pack mesh. These
coarse starter parameters are intended for fast installation verification and
onboarding only—not production convergence.

Modes:

- `--mode scf-only` runs a single SCF calculation (add `--convergence` to run
  the `50/250 Ry` and `6x6x6` SCF controls at the fixed starter cell).
- `--mode full` runs `vc-relax`, final-cell SCF, uniform `6x6x6` NSCF/DOS/PDOS,
  and a short `Gamma-X` band/projection path.

Checks: zero `exit_status`, SCF (and BFGS in full mode) convergence achieved,
finite energy/forces/stress, and valid XML/table/projection indexing. Physical
acceptance bounds are intentionally empty (`not_requested`) for this smoke
starter; define explicit convergence controls and acceptance bounds before
scientific claims (see `demos/qe_dft_reference/` for a full Si reference setup).
