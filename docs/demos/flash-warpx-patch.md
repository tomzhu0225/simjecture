# From a FLASH current sheet to kinetic pressure measurements

**This Simjecture 0.7.0 investigation supports the local pressure-isotropy
prediction within its tested scope.** Independent claim and report reviews both
accepted the retained evidence: two fresh particle realizations remain below the
0.20 threshold after adding the declared numerical and sampling allowances.

![FLASH source and patch geometry, kinetic magnetic field, local ion and electron pressure measurements, and numerical controls](../_static/demos/fresh-v070-coupled-fields.png)

The source and measurement panels locate the kinetic patch; magnetic field and
pressure maps show seed 6101. The control panel includes both fresh seeds, with
rightward bars adding the empirical sensitivity allowances.
[Download figure PDF](../_static/demos/fresh-v070-coupled-fields.pdf).

## What connects the two solvers

The worker selects a current sheet from a fresh $512^2$ FLASH trajectory at
$t/\tau_A=0.8001$, then transfers its density, scalar pressure, bulk flow, magnetic
field and current into WarpX. A discrete-curl reconstruction preserves a
solenoidal magnetic field; species drifts reproduce current and center-of-mass
flow. The measured sheet half-width is $1.0114d_i$, spanning 8.22 FLASH cells.

This is a one-way initialization of a collisionless local kinetic problem:
FLASH's scalar resistivity is not continued in PIC, and kinetic fields do not
feed back into FLASH. The physical mapping uses $m_i/m_e=25$ and initial $T_i/T_e=1$.

The worker freezes the source selection, mapping, measurement and decision rule
before collecting claim evidence. Local species mean flow is subtracted from
particle velocities before constructing the pressure tensor. The observable is

$$
A_s=\frac{\|P_s-\operatorname{tr}(P_s)I/3\|_F}
{\sqrt{3}\operatorname{tr}(P_s)/3},
$$

averaged over a fixed $4\times4$ interior grid and
$t\Omega_{ci,\mathrm{ref}}\in[0.4,0.9]$. Missing or underpopulated bins invalidate
the measurement rather than being discarded.

## What the tests found

| Species | Seed 6101 | Seed 6102 | Maximum mean + allowance | Threshold |
|---|---:|---:|---:|---:|
| Ions | 0.04939 | 0.04779 | 0.14747 | 0.20 |
| Electrons | 0.04733 | 0.05205 | 0.15448 | 0.20 |

The controls test source refinement, a $384^2\to768^2$ kinetic mesh change, a
halved timestep, 32 versus 64 particles per cell, a larger patch at matched
cell size, finer measurement bins and independent particle seeds. The additive
allowance also retains sampling, flow-shear and relativistic-pressure corrections.
The independent reviewer reproduced the fresh means from native tensors and
checked control outputs and identities before accepting the finite prediction.

Within this tested regime, the Debye scale remains underresolved, electric-field
noise varies with numerical settings, and boundary-flux quadrature is approximate;
the pressure controls and allowances support the threshold decision within these
stated modeling bounds.

## Execution and independent review

The numerical study used **Simjecture 0.7.0, commit
`cfca558cb30868d7bc12af7a9b636303f7bc500b`**. GPT-6.1 Sol at high effort served as
worker, director, and reviewer in separate contexts, retaining **25 successful
execution receipts and three failed receipts**, including a fresh FLASH source
and two prospective evidence-stage kinetic runs.

The initial two-hour wall budget ended before claim review finished, and report
review surfaced a nonblocking-comment formatting mismatch. A subsequent 30-minute
review-only session (`complete_review.py`) completed both independent reviews in
**469 seconds** using unchanged v0.7.0 validators without launching new simulations.

## Inspect and reproduce

- [Fresh compact audit and omitted-data identities](../../demos/flash_warpx_kinetic_patch/fresh_v070_record/manifest.json)
- [Original hypothesis](../../demos/flash_warpx_kinetic_patch/fresh_v070_record/operator_input/hypothesis.txt)
- [Independent claim verdict](../../demos/flash_warpx_kinetic_patch/fresh_v070_record/reviews/review_01645441bd0eaebf3e6391fd.json)
- {download}`Scientific report and full uncertainty ledger <../../demos/flash_warpx_kinetic_patch/fresh_v070_record/research/RESULTS.md>`
- [Post-run report assessment and session identity](../../demos/flash_warpx_kinetic_patch/fresh_v070_record/post_run_review.json)
- [Review-only controller](../../demos/flash_warpx_kinetic_patch/fresh_v070_record/post_run_session/complete_review.py)
- [Frozen figure provenance](../../demos/flash_warpx_kinetic_patch/fresh_v070_visual_data/coupled_study_provenance.json)

From the repository root:

```bash
uv run python scripts/verify_research_audit.py demos/flash_warpx_kinetic_patch/fresh_v070_record
uv run --extra flash-demo python scripts/render_fresh_plasma_examples.py
```

The public audit preserves original receipts, review packets, sources, and compact
outputs (large solver states are omitted). Running a fresh investigation requires
local qualified FLASH and WarpX capabilities and a configured agent backend.

The [historical two-hour study and its continuation](flash-warpx-patch-historical.md)
remain available alongside this record.
