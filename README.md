# Simjecture

**Research decision training:** [Qwen3.5-9B SFT / RLOO / LoRA](research/decision_training/README.md) ·
[中文训练指南与运行命令](research/decision_training/训练指南.md).
This branch includes the current training implementation; final scientific C/D comparisons are still pending.

[![PyPI](https://img.shields.io/pypi/v/simjecture)](https://pypi.org/project/simjecture/)
[![CI](https://github.com/tomzhu0225/simjecture/actions/workflows/ci.yml/badge.svg)](https://github.com/tomzhu0225/simjecture/actions/workflows/ci.yml)
[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.21945748.svg)](https://doi.org/10.5281/zenodo.21945748)

[Try online](https://simjecture.com) · [Documentation](https://drawingsword.com/simjecture/) ·
[Research loop](https://drawingsword.com/simjecture/concepts/research-loop.html) · [Recorded studies](https://drawingsword.com/simjecture/demos/index.html) ·
[Contributing](https://github.com/tomzhu0225/simjecture/blob/main/CONTRIBUTING.md)

[中文安装、使用与开发指南](https://drawingsword.com/simjecture/zh-cn/research-group-guide.html)

**Hypothesize. Simulate. Falsify.**

Simjecture runs autonomous numerical investigations from a human-defined scientific
question. An agent designs experiments, searches for counterexamples and tests
revised hypotheses. The evidence system preserves what ran and a separate reviewer
examines whether the results justify the conclusion.

You set the question, physical scope and budget. The agent chooses how to work.
You can inspect intermediate results, steer the investigation and continue it in a
new phase. The result is a research record you can follow from hypothesis to code,
measurements, counterexamples and review.

## The research loop

[![Human direction and director oversight connect scientific hypothesis testing with independently reviewed instrument development](https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/architecture/research-loop.png)](https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/architecture/research-loop.pdf)

A counterexample must survive the relevant numerical controls. Under the **repair**
completion policy, the agent then proposes the smallest justified change to the
hypothesis, commits its predictions before testing them, and collects fresh
validation evidence. Missing evidence sends the work back through the loop.

The **answer** policy can also finish with a reviewed falsification of the original
claim. New browser studies default to answer; the CLI defaults to repair.

An optional research director monitors active runs, stops unaffordable experiments,
and requests replans when strategy stalls. The monitor records every adjustment and
its rationale alongside the study trace; see
[director control and recovery](https://drawingsword.com/simjecture/how-to/minimal-oversight.html#instrument-registration-recovery).

Read [how the loop works](https://drawingsword.com/simjecture/concepts/research-loop.html) or
[how evidence is checked](https://drawingsword.com/simjecture/concepts/evidence-and-claims.html).

## Follow a real investigation

The [**orbital-accuracy walkthrough**](https://drawingsword.com/simjecture/demos/kepler-energy.html)
investigates a concrete question: **does small energy error imply an accurate
trajectory?** It connects the research brief, numerical experiments, hypothesis
revisions, and independent review—finding five counterexamples in the original matrix
and supporting a four-case repair with fresh simulations. The retained record can be
verified locally in Python.

[**Magnetic-island coalescence with FLASH**](https://drawingsword.com/simjecture/demos/island-coalescence.html)
investigates a reconnection-rate scaling band with MHD simulations, numerical
qualification, and an independently reviewed counterexample.

![FLASH fields and the independently reviewed reconnection-rate contrast](https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/demos/fresh-v070-island-fields.png)

[**FLASH → WarpX kinetic follow-up**](https://drawingsword.com/simjecture/demos/flash-warpx-patch.html)
couples an MHD current sheet into local particle-in-cell calculations. Two fresh
particle seeds and numerical controls support the finite pressure prediction, with
independent claim and report acceptance.

![FLASH source, kinetic fields, pressure maps and reviewed numerical controls](https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/demos/fresh-v070-coupled-fields.png)

[**From hardware design to 3D plasma (Qin-1)**](https://drawingsword.com/simjecture/demos/qin1-hardware-plasma.html)
connects **CAD → mesh → circuits and electromagnetics → 3D plasma → visualization**.
An agent revised the coil and feed geometry, solved current sharing with Elmer,
and transferred the checked device field into native 3D WarpX. The selected
paired-feed design delivers **33–34% more upstream transverse field while retaining
97.8% of the array current** across matched refinements, while five plasma controls
pinpoint 11–71% bulk-flux sensitivity for follow-up mesh and resolution work. Explore
the [interactive results](https://drawingsword.com/simjecture/_static/demos/qin1/viewer.html)
or [inspect the retained record](https://github.com/tomzhu0225/simjecture/tree/main/demos/qin1_multiphysics).

[![Actual conductor geometry and 3D plasma density surfaces for the single-feed reference and paired-feed candidate](https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/demos/qin1/plasma_hardware_overlap.png)](https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/demos/qin1/plasma_hardware_overlap.pdf)

For a long-run stress test, the
[**48 hour FRC campaign on eight GPUs**](https://drawingsword.com/simjecture/research/frc-48-hour-campaign-20261014.html)
documents two days of multi-GPU solver development, numerical controls, public
model-usage and API-cost accounting, and controller lessons from an unresolved merger
study.

## What the evidence system preserves

| Question you should be able to ask | Recorded material |
|---|---|
| What was being tested? | Original hypothesis, operator requirements and committed repairs |
| What actually ran? | Frozen source and inputs, command, runtime identity and execution receipt |
| Where did this number come from? | Output files, hashes and the experiment cited by the claim |
| What challenged the result? | Counterexamples, controls, failed attempts and review gaps |
| Why did the investigation finish? | Independent review, completion policy and budget or stop reason |

A repaired claim requires fresh validation runs rather than reusing earlier exploratory
results. The service automatically verifies committed source, required cases, and
recorded output hashes, while an independent reviewer evaluates numerical adequacy and
scientific conclusions. See [the evidence guide](https://drawingsword.com/simjecture/concepts/evidence-and-claims.html).

## Try it

Open **[simjecture.com](https://simjecture.com)** for the hosted workspace with
supplied inference and compute within usage limits. Signed-in visitors can upload
files and retain projects. Guest conversations and artifacts are temporary.

For your own Linux or WSL machine, install the latest stable release:

```bash
curl -fsSL https://github.com/tomzhu0225/simjecture/releases/latest/download/install.sh | bash
```

The installer verifies the release bundle and prepares Python and the browser
workspace. Reopen it with `~/simjecture/start-workspace`. Research files live under
`~/simjecture/artifacts/projects`. See [installation options](https://drawingsword.com/simjecture/getting-started/installation.html).

In the local workspace, open **Knowledge → Connect folder** to make research files
searchable across new conversations. The library also indexes completed workspace
discussions and study reports, with versioned source citations. Indexing needs no
embedding service. See [the knowledge library guide](https://drawingsword.com/simjecture/getting-started/research-workspace.html#local-knowledge-library).

1. Choose a compatible API model or an authenticated native agent in the workspace.
2. Discuss your question and prepare a study brief with **Autonomous study**.
3. Review its hypothesis, evidence requirements, completion policy and budget.
4. Start the investigation and follow its experiments and **Evidence & review**.

The [first-study tutorial](https://drawingsword.com/simjecture/getting-started/first-run.html) walks through the full
counterexample-and-repair workflow. [Headless studies](https://drawingsword.com/simjecture/how-to/headless-studies.html)
cover terminal launches and automation.

For longer-running work, optional [projects and workspaces](https://drawingsword.com/simjecture/how-to/projects-and-workspaces.html)
group conversations and shared context, or keep separate local lab environments.
The default remains a single personal workspace. CLI and HTTP interfaces expose
the same project operations for external agents and scripts.

## Bring your instruments and compute

Python studies run out of the box without an external solver. Optional capabilities
include WarpX, operator-supplied FLASH, [CAD, meshing and FEM tools](https://drawingsword.com/simjecture/how-to/cad-and-simulation.html)
(FreeCAD, Gmsh, Elmer), [Quantum ESPRESSO DFT](https://drawingsword.com/simjecture/how-to/quantum-espresso.html),
Lean 4 / Mathlib, EOS/opacity and FAC atomic-physics tools, ITER diagnostics, and
[GPU cylinder flow](https://drawingsword.com/simjecture/how-to/cylinder-flow.html). The cylinder solver and its
validation records were contributed by [Zifei Meng](https://github.com/ZifeiMengSPH).

An experimental [Windows application interface](https://drawingsword.com/simjecture/how-to/windows-applications.html)
shares job execution, input snapshots, and artifact collection across product adapters.
It supports [CST magnetostatic jobs](https://drawingsword.com/simjecture/how-to/cst-windows.html), native CST Python
scripts, and SOLIDWORKS part rebuild/export (STEP, IGES, STL) via trusted Windows
processes.

- [Commission a scientific instrument](https://drawingsword.com/simjecture/how-to/guided-commissioning.html) or
  [add your own capability](https://drawingsword.com/simjecture/how-to/add-a-capability.html).
- Add optional scientific attention with [**Conjecture 1**](https://huggingface.co/tomzhu0225/Conjecture-1-4B/tree/v0.1)
  ([`packages/simjecture-monitor`](https://github.com/tomzhu0225/simjecture/tree/main/packages/simjecture-monitor),
  [setup guide](https://drawingsword.com/simjecture/how-to/scientific-attention.html)).
- [Run experiments on local or SSH workers](https://drawingsword.com/simjecture/how-to/ssh-workers.html).
- [Steer or continue an investigation](https://drawingsword.com/simjecture/how-to/continuation-steering.html).
- [Compare agents on recorded diagnostic tasks](https://drawingsword.com/simjecture/how-to/llm-bench.html).
- [Operate a hosted service](https://drawingsword.com/simjecture/how-to/public-trials.html).

Native agents retain their existing tools and run with their host-account access.
Numerical experiments use the selected execution backend, Bubblewrap by default.
Read [security guidance](https://github.com/tomzhu0225/simjecture/blob/main/SECURITY.md) and
[restricted-host setup](https://drawingsword.com/simjecture/how-to/restricted-containers.html) when deploying workers.

## Contribute

Help us test the research process on meaningful questions. Contributions can add
scientific instruments, validated diagnostics, reproducible studies, numerical
review, documentation or infrastructure. Start with [CONTRIBUTING.md](https://github.com/tomzhu0225/simjecture/blob/main/CONTRIBUTING.md)
or [open an issue](https://github.com/tomzhu0225/simjecture/issues) to discuss a study
or a substantial change.

[Release notes](https://github.com/tomzhu0225/simjecture/blob/main/CHANGELOG.md) ·
[Research status](https://drawingsword.com/simjecture/research/status.html) ·
[Archive & release checks](https://drawingsword.com/simjecture/archive/index.html)

## Citation and license

Use [CITATION.cff](https://github.com/tomzhu0225/simjecture/blob/main/CITATION.cff) and identify the exact version and Git commit used
for a result. The [concept DOI](https://doi.org/10.5281/zenodo.21945748) identifies
the release series.

Copyright 2026 Bowen Zhu and contributors. Licensed under [Apache 2.0](https://github.com/tomzhu0225/simjecture/blob/main/LICENSE).
See [third-party notices](https://github.com/tomzhu0225/simjecture/blob/main/THIRD_PARTY_NOTICES.md) for upstream attribution and
redistribution requirements.
