<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/src/conjecture_solver/web/static/brand/simjecture-lockup-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/src/conjecture_solver/web/static/brand/simjecture-lockup-light.svg">
  <img alt="Simjecture" src="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/src/conjecture_solver/web/static/brand/simjecture-lockup-light.svg" height="42">
</picture>

<p><strong>Hypothesize. Simulate. Falsify.</strong></p>

<p>
  <a href="https://pypi.org/project/simjecture/"><img src="https://img.shields.io/pypi/v/simjecture" alt="PyPI"></a>
  <a href="https://github.com/tomzhu0225/simjecture/actions/workflows/ci.yml"><img src="https://github.com/tomzhu0225/simjecture/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://doi.org/10.5281/zenodo.21945748"><img src="https://zenodo.org/badge/DOI/10.5281/zenodo.21945748.svg" alt="DOI"></a>
</p>

<p>
  English · <a href="https://github.com/tomzhu0225/simjecture/blob/main/README.zh-CN.md">简体中文</a> &nbsp;|&nbsp;
  <a href="https://simjecture.com">Try online</a> ·
  <a href="https://drawingsword.com/simjecture/">Docs</a> ·
  <a href="https://drawingsword.com/simjecture/demos/index.html">Recorded studies</a> ·
  <a href="https://github.com/tomzhu0225/simjecture/blob/main/CHANGELOG.md">Changelog</a> ·
  <a href="https://github.com/tomzhu0225/simjecture/blob/main/CONTRIBUTING.md">Contributing</a>
</p>

</div>

Simjecture is an open-source research workspace for running numerical simulations, testing hypotheses against counterexamples, checking proofs in Lean 4, and drafting papers from verified outputs.

You set the question, physical scope, and budget. Work interactively with an agent in chat, or hand off a longer investigation to an autonomous study with multi-agent swarms, numerical controls, and independent review.

<p align="center">
  <a href="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/architecture/research-loop.pdf">
    <img alt="Counterexample-driven research loop with independent review" src="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/architecture/research-loop.png" width="92%">
  </a>
</p>

## Autonomous studies & parallel swarm workers

During an **Autonomous study**, agents design experiments, check numerical controls, and look for counterexamples. Depending on the completion mode, a run either finishes once a counterexample holds up (`answer`, browser default) or proposes a minimal revision and validates it with fresh runs (`repair`, CLI default). Frozen code, inputs, commands, and output hashes are checked by a separate reviewer before a conclusion is accepted.

**Swarm workers** run by default in v0.9.0. A lead agent can fan out isolated parallel workers for analysis, coding, and verification; workers only see read-only inputs inside their sandbox, and every output goes through SHA-256 verification before entering the main study store.

<p align="center">
  <img alt="Simjecture parallel swarm workers with isolated sandboxes and SHA-256 gate" src="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/readme/v090-swarm-en.png" width="100%">
</p>

More detail: [research loop](https://drawingsword.com/simjecture/concepts/research-loop.html) · [evidence and review](https://drawingsword.com/simjecture/concepts/evidence-and-claims.html) · [director oversight](https://drawingsword.com/simjecture/how-to/minimal-oversight.html#instrument-registration-recovery).

**Two agents in a local chat.** Open the model picker and select **Enable Agent 2**. Choose a model and swarm strategy for each agent, then pick **Review loop** (draft and alternate reviews and revisions), **Parallel + judge** (two answers followed by a synthesis), or **Relay** (assign planning, implementation and verification). Optional preferences go to the selected agent at each of its stages. Both agents can access the same project files. Parallel answers work best for read-only tasks.

Agent 2 settings stay with this conversation in this browser. **Apply to all** copies them to existing chats in the workspace. With Agent 2 off, only its switch is copied. Agent 1’s swarm setting stays per chat. Each stage makes a separate model call and saves its prompt in the local turn directory. Keep secrets out of preferences. [Desktop preview](media/dual-agent/desktop.png) · [Narrow preview](media/dual-agent/narrow.png)

## Persistent sessions, linked folders & `/btw`

**Warm session pool.** Agent sessions stay pre-warmed in memory instead of restarting and reloading context on every turn, making follow-ups and mid-run steering immediate.

<p align="center">
  <img alt="Cold start per turn vs persistent warm session pool" src="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/readme/v090-sessions-en.png" width="100%">
</p>

**Linked folders, `@` references & `/btw`.** Mount local code or paper directories with read-only or writable permissions while keeping original files clean, cite prior runs with `@`, and open `/btw` side tabs from a read-only snapshot to check math, errors, or papers without interrupting the main thread.

<p align="center">
  <img alt="Linked local folders, @ references, and multi-tab /btw side chat" src="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/readme/v090-workflow-en.png" width="100%">
</p>

## Solvers, Lean 4, and LaTeX writing

**Solvers & compute.** Python (NumPy, SciPy, pandas, Matplotlib, PyVista) works out of the box. More solvers and tools live under **Research tools** and run locally in a sandbox or over [SSH workers](https://drawingsword.com/simjecture/how-to/ssh-workers.html):

<p align="center">
  <img alt="Research tools catalog grouped by domain" src="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/readme/v090-tools-shelves.png" width="100%">
</p>

- **Plasma & MHD:** WarpX (CPU / CUDA), FLASH, SOLPS-ITER, JOREK, DINA-PS, ITER diagnostics
- **Fluid dynamics:** Warp-LBM GPU [cylinder flow](https://drawingsword.com/simjecture/how-to/cylinder-flow.html) (contributed by [Zifei Meng](https://github.com/ZifeiMengSPH))
- **CAD, optics, meshing & FEM:** [FreeCAD, Gmsh, Elmer](https://drawingsword.com/simjecture/how-to/cad-and-simulation.html); Windows adapters for [CST](https://drawingsword.com/simjecture/how-to/cst-windows.html), SOLIDWORKS, and Zemax OpticStudio (ZOS-API)
- **Materials & radiation:** [Quantum ESPRESSO DFT](https://drawingsword.com/simjecture/how-to/quantum-espresso.html), Frankfurt FEOS, Material EOS / opacity, FAC atomic physics

**Lean 4 + Mathlib.** Verify analytical derivations and discrete conservation laws with Lean 4.24 and Mathlib. Every check records the `.lean` source, zero-`sorry` status, and full transitive axioms (`propext`, `Classical.choice`, `Quot.sound`).

<p align="center">
  <img alt="Lean 4 conservation proof checked in the workspace" src="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/readme/v090-lean-proof.png" width="100%">
</p>

**LaTeX & PDF writing.** When you're ready to write up results, edit `.tex` and `.bib` files beside your simulations with live split-pane PDF preview, snapshots, word and `latexdiff` comparison, and figures linked back to the runs that produced them. Works locally with `tectonic` or TeX Live, and on [simjecture.com](https://simjecture.com) with sandboxed TeX Live, XeLaTeX, and CJK fonts.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/readme/v090-writing-split-dark.png">
    <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/readme/v090-writing-split-light.png">
    <img alt="Split-pane LaTeX source editor and live compiled PDF preview" src="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/readme/v090-writing-split-light.png" width="100%">
  </picture>
</p>

## Fair-parity benchmarks vs. barebone CLI agents

In v0.9.3 we audited Simjecture against frontier-model harness anti-patterns (prefix-cache invalidation, heavy ceremony prompts, multi-role cold starts, and local solver contention) across **64 independently audited live trials** on `gemini-4-neon-medium` with identical raw files, installed solver binaries, prompts, and budgets:

| Benchmark (fair parity) | Barebone `agy` | Simjecture v0.9.2 | **Simjecture v0.9.3 (unhobbled)** | Key takeaway |
|---|---|---|---|---|
| **Interactive QE 7.4 DFT (`fcc-Ni`, 600s/turn)** | `0/2` (`0.000`), `1,691.8s` | `0/2` (`0.456`), `1,805.5s`, `300.9k` unc | **`3/3` (`1.000`), `1,256.4s` (`-25.7%`), `102–142k` unc** | Domain-calibrated QE guidance + persistent workspace turns `0/2 → 3/3` with `90–94%` KV cache hits |
| **Interactive Lab KB (265 docs / 15.6 MB + erratum)** | `2/2` (`1.000`), `282.1s`, `878.8k` prm, `0` receipts | `2/2` (`1.000`), `333.6s`, `284.0k` unc | **`2/2` (`1.000`), `244.9s` (`-13.2%`), `873.9k` prm** | Beats barebone on wall time, prompt tokens & steps (`17.5` vs `20.0`), plus `18.0` MCP queries & `6.5` verified read receipts |
| **Autonomous 2D Resistive MHD + LaTeX/PDF (`2700s`)** | `2/2` (`1.000`), `518.3s`, `107.8k` unc | `2/2` (`1.000`), `907.7s`, `493.1k` unc (`6` convs) | **`2/2` (`1.000`), `557.0s` (`1.07×`), `202.3k` unc (`-59.0%`)** | Worker `117.1k` (`1.09×` bare) + `<= 48 KB` inline cold read-only judge (`85.1k`, `2` convs) |
| **Autonomous QE 7.4 PBE+U AFM-II NiO (`1800s`)** | `2/2` (`1.000`), `1,635.7s`, `131.5k` unc | `0/1` (`0.9625`), `1,801.1s`, `1,440.6k` unc (`8` convs) | **`t1: 1.000` (`approved`), `1,751.8s`, `281.4k` unc (`-80.5%`)** | `5.12×` cheaper than v0.9.2 with `14/14` sealed Bubblewrap SHA-256 QE receipts (`t2` timed out at `1800s` with `0` judge spend) |

*Scope note:* On short, self-contained pure-Python tasks, a barebone frontier CLI agent already scores `1.000` without an independent reviewer. Simjecture's advantage is where barebone falls short: pre-indexed Knowledge Bases with verified read receipts, domain-calibrated HPC/DFT workflows, Bubblewrap-sealed SHA-256 provenance, and independent cold read-only auditing.

## Recorded studies

- [**Qin-1 hardware → 3D plasma**](https://drawingsword.com/simjecture/demos/qin1-hardware-plasma.html): FreeCAD → Gmsh → Elmer → 3D WarpX. The revised paired-feed coil delivers **33–34% more upstream transverse field** at **97.8% of the array current**, while five plasma controls flag 11–71% bulk-flux sensitivity for follow-up mesh refinement ([interactive 3D viewer](https://drawingsword.com/simjecture/_static/demos/qin1/viewer.html), [retained record](https://github.com/tomzhu0225/simjecture/tree/main/demos/qin1_multiphysics)).
- [**FLASH → WarpX kinetic patch**](https://drawingsword.com/simjecture/demos/flash-warpx-patch.html): Couples an MHD current sheet into local WarpX PIC runs, with fresh particle seeds and numerical controls confirming finite kinetic pressure departure.
- [**Magnetic-island coalescence**](https://drawingsword.com/simjecture/demos/island-coalescence.html): Resistive MHD simulations in FLASH with numerical controls and an independently reviewed counterexample.
- [**Kepler orbital accuracy**](https://drawingsword.com/simjecture/demos/kepler-energy.html): Python ODE walkthrough testing whether small energy error implies an accurate trajectory (5 counterexamples, 4-case repair, reproducible locally).
- [**48-hour FRC campaign on 8 GPUs**](https://drawingsword.com/simjecture/research/frc-48-hour-campaign-20261014.html): Multi-GPU stress test with full API-cost accounting and controller postmortem from an unresolved merger study.

<table>
  <tr>
    <td width="50%" align="center">
      <a href="https://drawingsword.com/simjecture/demos/qin1-hardware-plasma.html">
        <img src="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/demos/qin1/plasma_hardware_overlap.png" alt="Qin-1 conductor geometry and 3D plasma density surfaces" width="100%">
      </a>
      <br><sub>Qin-1: conductor geometry and 3D WarpX plasma density</sub>
    </td>
    <td width="50%" align="center">
      <a href="https://drawingsword.com/simjecture/demos/flash-warpx-patch.html">
        <img src="https://raw.githubusercontent.com/tomzhu0225/simjecture/main/docs/_static/demos/fresh-v070-coupled-fields.png" alt="FLASH source, WarpX kinetic fields, pressure maps, and numerical controls" width="100%">
      </a>
      <br><sub>FLASH → WarpX: MHD handoff, kinetic fields, and controls</sub>
    </td>
  </tr>
</table>

## Try it

**Online:** Open [simjecture.com](https://simjecture.com). The hosted workspace includes 11 pre-installed sandboxed tools (WarpX CUDA, FLASH 4.8, Warp-LBM, ITER pack, FreeCAD, Gmsh, Elmer, FEOS, Material EOS, Lean 4.24 + Mathlib, and LaTeX & PDF), with hosted models and compute included within daily usage limits. Sign in with GitHub to keep projects and uploaded files.

**Local (Linux / WSL):**

```bash
curl -fsSL https://github.com/tomzhu0225/simjecture/releases/latest/download/install.sh | bash
```

Reopen anytime with `~/simjecture/start-workspace`. Files live under `~/simjecture/artifacts/projects`. Open **Knowledge → Connect folder** to make local papers and code searchable across conversations (no embedding server needed). The UI supports English and 简体中文.

Guides: [installation](https://drawingsword.com/simjecture/getting-started/installation.html) · [first study](https://drawingsword.com/simjecture/getting-started/first-run.html) · [headless runs](https://drawingsword.com/simjecture/how-to/headless-studies.html) · [adding custom tools](https://drawingsword.com/simjecture/how-to/guided-commissioning.html) · [Conjecture 1 monitor](https://drawingsword.com/simjecture/how-to/scientific-attention.html) · [security](https://github.com/tomzhu0225/simjecture/blob/main/SECURITY.md).

## Contribute, cite, license

If you want to try Simjecture on a real problem or add a solver, diagnostic, or benchmark, see [CONTRIBUTING.md](https://github.com/tomzhu0225/simjecture/blob/main/CONTRIBUTING.md) or [open an issue](https://github.com/tomzhu0225/simjecture/issues).

Cite via [CITATION.cff](https://github.com/tomzhu0225/simjecture/blob/main/CITATION.cff) with the exact version and commit ([concept DOI](https://doi.org/10.5281/zenodo.21945748)). Copyright 2026 Bowen Zhu and contributors, [Apache 2.0](https://github.com/tomzhu0225/simjecture/blob/main/LICENSE) ([third-party notices](https://github.com/tomzhu0225/simjecture/blob/main/THIRD_PARTY_NOTICES.md)).
