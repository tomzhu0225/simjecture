# Does energy conservation guarantee an accurate orbit?

**The original claim was falsified. A narrower, prospectively committed claim
passed independent review after four fresh numerical experiments.** The study
finished in 6 minutes 40 seconds, within its 20-minute budget.

This is a small, inspectable example of the [counterexample-and-repair loop](../concepts/research-loop.md).
Using standard CPU Python, it illustrates how a small energy error can coexist with
a growing orbital phase error.

![Energy remains within the proposed tolerance while position error exceeds its bound; a fresh refined run reduces both errors](../_static/demos/kepler-energy.png)

*Circular orbit, twenty periods. These curves were drawn after the investigation
from its preserved arrays. The violet curve is an original counterexample;
the green curve is one fresh validation case for the revised claim.*

## The question and the counterexample

The operator specified a planar Kepler problem with $GM=a=1$, a periapsis start,
and a kick–drift–kick leapfrog integrator. The original domain was the twelve
combinations of eccentricity $e\in\{0,0.3,0.6\}$ and
$N\in\{64,128,256,512\}$ steps per orbital period, integrated for twenty periods.

The hypothesis was an implication: if the maximum sampled relative energy error
stays below $10^{-3}$, the maximum position error at the same times stays below
$0.01a$.

The agent implemented the solver, checked an exact Kepler reference against an
independent high-accuracy integration, and ran the full twelve-case matrix. Six
cases met the energy criterion; **five of those violated the position bound**.
One particularly clear example is:

| Circular orbit, 256 steps per period | Measured maximum | Proposed bound |
|---|---:|---:|
| Relative energy error | $9.06374\times10^{-8}$ | $10^{-3}$ |
| Position error / $a$ | $0.0252822$ | $0.01$ |

The reviewer checked the source, retained trajectories, leapfrog update,
invariants and the analytic circular reference. It accepted the root falsification
in `review_9e9e9a5528a825b402183851`, based on
`exp_70ff32e6d28ef9ccd7312295`.

## What changed, and what was tested again

The repair replaced the energy-only implication with explicit resolution and
position-accuracy requirements for **four named cases**. It was recorded before
the validation runs. The agent also corrected an initial command binding before
running the tests; both commitments remain in the record.

| Eccentricity | Steps per period | Maximum position error / $a$ | Maximum relative energy error |
|---:|---:|---:|---:|
| 0 | 2,048 | 0.000395134 | $2.22\times10^{-11}$ |
| 0.3 | 2,048 | 0.00154621 | $5.12\times10^{-6}$ |
| 0.6 | 4,096 | 0.00642788 | $1.74\times10^{-5}$ |
| 0.6 | 8,192 | 0.00160695 | $4.36\times10^{-6}$ |

All four met the committed limits. A separate challenge at $e=0.6$, $N=2048$
failed the position requirement despite passing the energy criterion. That case
lies outside both the original twelve-case matrix and the revised four-case
claim; it is useful context, not a counterexample to the accepted repair.

The reviewer accepted the repair in `review_91da2f71f73cfdcb1b8e34d6` for these
four cases over twenty orbital periods.

## Inspect or reproduce it

The [source record](https://github.com/tomzhu0225/simjecture/tree/main/demos/kepler_energy)
contains the operator's hypothesis and instructions, six experiment receipts,
original solver code and JSON numerical summaries, both commitments, both
reviews and the generated study ledger. Heavy binary trajectory arrays
(`trajectories.npz`) and per-workspace `errors.png` plots are omitted from the
compact Git record; their SHA-256 hashes remain in `record/manifest.json` and
`reproduce.py` regenerates them offline. No API key is needed to inspect it.

From a repository checkout, verify the retained hashes, numerical measurements
and review/commitment relationships:

```bash
uv sync --frozen
uv run python demos/kepler_energy/verify_record.py
```

Rerun the original twelve-case experiment into a new directory:

```bash
uv run python demos/kepler_energy/reproduce.py \
  --experiment exp_70ff32e6d28ef9ccd7312295 \
  --output artifacts/kepler-reproduction
```

This reruns the retained numerical program locally. To start your own autonomous
investigation, follow [the first-study tutorial](../getting-started/first-run.md).

## Study metadata and usage

The operator supplied the question, domain, reference checks, and budget. **GPT-6
Luna (medium effort)** implemented the simulations and repair proposals; **GPT-6.1
Sol (high effort)** ran independent review in a separate context. The run used the
`repair` completion policy on commit `09ddd7a51387124b5e2ed38d254f76b601f9aa11`,
with Python, dependency, and model versions recorded in `record/manifest.json`. The
accepted review receipts and `research_report.json` record the completed outcome
(the agent's earlier `research/RESULTS.md` draft is kept verbatim alongside them).

The six numerical jobs took about 13 seconds within the 400-second total run.
Recorded session counters logged 1,526,631 input tokens (1,382,016 cached) and
17,834 output tokens, with two turns reporting incomplete usage.
