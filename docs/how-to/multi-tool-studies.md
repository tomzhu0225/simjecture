# Combine scientific tools in one study

A study can use different instruments for different parts of a question. A fluid
simulation may identify a region for a kinetic follow-up; a radiation calculation
may need a material table from another package. The worker can choose those tools
from the advertised catalog rather than receive a fixed sequence of commands.
The resulting claim still needs a traceable chain of inputs and numerical checks.

## Expose instruments and give the physical question

New studies expose all available installed tools by default. The agent chooses
the tools each experiment needs. An advanced tool restriction is optional;
headless studies use `--capabilities auto` by default, a descriptor directory
for a restriction, or `--capabilities none` for Python only. Tools on prepared
remote workers come from those workers' registered inventories.

Commission the execution paths actually used. Describe the question, domain and resource budget in the
brief. State an instrument requirement when it matters scientifically, but leave
the experimental choices to the agent where possible.

The study service's `required_capability_prefixes` is an **any-of** allowance:
one matching family satisfies that instrument check. Listing FLASH and
WarpX there does not require evidence from both. Put a two-solver
requirement in the study brief so the reviewer inspects both
sets of receipts and their data relationship.

Each tool covers its own physics domain—for example, an EOS interpolator does
not supply missing atomic physics, and an opacity model does not replace an EOS.
When a dependency is missing, choose an appropriate tool or model rather than
fabricating a table or running an unrelated substitute.

## Preserve the handoff

Record the upstream experiment, actual output time, source file hash and the code
that creates the downstream input. Each submission has its own workspace. Declare
the transferred data and its metadata in `inputs`; files in another experiment
are not automatically available in the next one.

| Handoff | Information needed to interpret it |
|---|---|
| Fluid state → kinetic patch | Coordinates, units, physical scale, species, temperature partition, field/current/charge consistency, interpolation and boundary assumptions |
| Material generator → radiation solver | Composition, thermodynamic variables and units, model/data provenance, coverage, interpolation, conversion, consistency checks and actual table consumption |
| Simulation → diagnostic | Source state/time, control volume, normalization, estimator, output cadence and numerical uncertainty |

Treat conversion and interpolation as numerical methods. Test them on a case
with independently known quantities, then inspect the realized downstream state.
A file that loads successfully may still have swapped coordinates or the wrong
energy normalization. The [island audit](../demos/island-coalescence-historical.md#post-run-correction-a-half-cell-error-in-the-diagnostic)
shows a concrete failure: mixing cell-center and boundary origins produced false
15%-threshold rejections. A known analytic potential exposed the error that the
worker and its reviewer had missed.

## Review the combined conclusion

Use exploration and `lab.analyze` while preparing a method, then submit the
relevant source, runtime, input identities and validation receipts with
`lab.method`. Changed source or inputs require the applicable new review. Fresh
evidence must match the reviewed method and any committed repair.

Distinguish what each model measures: a collisionless kinetic patch initialized
from a resistive-MHD snapshot is a local follow-up rather than a corrected
global MHD rate, and an EOS evaluation does not model radiative transport.
Include controls that separate handoff artifacts from the physical mechanism.

The [recorded FLASH-to-WarpX investigation](../demos/flash-warpx-patch.md)
demonstrates source-controlled transfer helpers, kinetic controls, and an
independently reviewed conclusion supporting its local pressure-isotropy
prediction. See also the
[radiation tool-selection proposal](https://github.com/tomzhu0225/simjecture/tree/main/research/proposals/tool-selection-radiation).

See [guided commissioning](guided-commissioning.md),
[the research service API](research-service.md) and
[the evidence model](../concepts/evidence-and-claims.md).
