# Feasibility, Resource Budgeting & Panel-Review Audit

Reviewers rarely reject a well-motivated proposal solely for prose polish; they reject proposals whose scope exceeds the budget and duration, whose baseline assumptions fail technical scrutiny, whose resource requests look guessed, or whose preliminary claims overreach. This reference provides concrete scoping, budgeting, positioning, and pre-submission audit protocols.

## 1. Evidence-Backed Feasibility Architecture

### The 4-Pillar Structure (Especially for Individual & Fellowship Grants)
For individual doctoral, postdoctoral, or early-career fellowship grants, **never refer to a `"team"` (`永远不要写团队，这是个人项目`)**. Anchor `可行性分析` in four concrete pillars:
1. **Scientific clarity & sound theoretical pathway:** The governing physical or mathematical formulation is well-posed, with explicit validity boundaries and identifiable observables.
2. **Proven technical, algorithmic, or experimental pathway:** Core numerical methods, diagnostic tools, or open-source platforms are mature, verified against primary sources, and backed by preliminary benchmarks.
3. **Urgent strategic need & important application prospects:** Use calibrated weight (`重要前景` over bland `良好前景`) tied directly to concrete downstream design or modeling needs.
4. **Individual applicant track record & host institution (`依托单位`) infrastructure:** Combine the applicant's verified prior achievements with the host institution's key laboratories, experimental platforms, and compute allocations.

### Feasibility-Tiered Scoping Matrix
Classify every proposed capability into four explicit tiers before drafting `研究内容`, `研究目标`, and `研究方案`:

| Tier | Definition | Proposal Commitment Rule |
|---|---|---|
| **1. High-Confidence Core** | Directly builds on proven methods/baselines with low technical risk | **Must-deliver anchor:** guaranteed scientific output |
| **2. Reasonable Research Target** | Novel mechanism closure or prototype algorithm achievable within grant scale | **Primary project commitment:** backed by concrete verification metrics |
| **3. Stretch / Later Extension** | Full 3D production scaling, adaptive mesh coupling, or full multiphysics integration | **Explicitly scoped out or labeled future extension:** never promised as required deliverable |
| **4. Out of Scope** | Multi-year, multi-person production engineering or unbudgeted diagnostic campaigns | **Excluded clearly:** prevents feasibility attacks |

- Commit the central proposal **only** to Tiers 1–2 (representative mechanism closure and a defensible research prototype); do not promise a production-grade whole-system solver.
- Verify every technical-architecture feasibility claim against primary sources before freezing text: confirm cited baseline frameworks genuinely support the proposed coupling without conflating incompatible solver formulations, inspect local reference PDFs directly to catch misnamed files, and verify whether technical acronyms denote a software tool versus an institution.

### Dual-Track Fallback & Mid-Project Decision Gate
When proposing high-risk methodological or coupled-algorithm aims, pair them prominently with a **dual-track fallback pathway**:
- **Track A (Novel Coupled / Algorithmic Aim):** Target breakthrough method with explicit accuracy and speedup criteria.
- **Track B (Proven Decoupled Scientific Route):** High-fidelity local reference calculations → effective-closure or reduced-model extraction → macroscopic feedback analysis.
- **Mid-Project Go/No-Go Gate:** Define an explicit scheduled decision milestone specifying the quantitative criterion on which the project pivots to Track B if Track A hits unforeseen bottlenecks, guaranteeing core scientific completion regardless of algorithmic risk.

### AI / LLM Tooling & Independent Scientific Certification Boundary
- **Never list internal AI/LLM coding tools or agent harnesses as independent scientific deliverables** in a domain-science grant.
- Where AI-assisted engineering workflows genuinely accelerate implementation, position them strictly as **already-operational execution infrastructure and risk control** backed by prior track record, never as a speculative bet on future model capabilities.
- State explicitly that **the model never certifies scientific correctness**; independent checks (conservation identities, unit and regression tests, analytical relations, high-fidelity benchmarks, blinded hold-out test cases, and experimental constraints) do.
- Bound all automation or AI-agent claims to explicitly integrated and verified task suites, and frame broader impact as gradual expansion to domains with mature tools and verifiable criteria, never `"all researchers"`.

## 2. Measured Resource & Compute Budgeting

- **Replace vague resource claims with concrete commitments:** Never write `"具备算力/GPU资源"`. Specify the exact institutional or national HPC access pathway, estimated compute allocation, target hardware class (memory tier, typical vs. peak multi-device scaling), and how grant funds cover non-automatable expenses (compute hours, storage, parameter sweeps, focused collaboration, publication fees). Clarify explicitly whether budgets fund scientific simulation versus foundation-model training from scratch, and note ancillary costs (such as external API fees) funded separately.
- **Ground requests in measured baseline runs without false extrapolation:** Cite logged prior runs (device tier, node/card count, wall-clock duration, total compute-hours, distinguishing cached vs. uncached usage where relevant) explicitly as **reference baseline costs**, never as linear performance guarantees on newer hardware.
- **Four-phase gated campaign structure:**
  - *Phase 1:* Baseline reproduction, target-hardware deployment, throughput/memory benchmarking, and scaling measurement (explicitly gating later run counts on Phase-1 results).
  - *Phase 2:* Numerical verification, sensitivity analysis, and artifact diagnosis.
  - *Phase 3:* Flagship mechanism experiments and fixed-budget, repeatable evaluations.
  - *Phase 4:* Independent verification, blinded hold-out checks, manuscript submission, and reproducible public release.
- **Tier-matched sizing & arithmetic checks:** Avoid submitting an under-scoped toy budget for a major grant or compute-credit tier. Verify wall-clock and concurrency arithmetic across the grant window (confirm requested compute-hours do not exceed full-period single-job capacity without requesting concurrent multi-job execution), reserve a **~10% buffer** for restarts, anomaly re-checks, and control runs, and double-check cross-language numerical scale conversions (e.g., English `7B` = Chinese `70亿`, never `70B`).
- **Sponsor diplomacy:** When applying to a compute, model, or infrastructure sponsor, highlight the substantive, resource-intensive workload running on the sponsor's platform and refer neutrally to any upstream orchestration layers, never naming a rival product as a superior or supervising tier over the sponsor's system.

## 3. Preliminary-Work Positioning Without Overclaiming

- **Honest readiness boundaries:** Separate three categories unmistakably across prose, tables, and figures:
  1. Completed, peer-reviewed or formally accepted results.
  2. Ongoing lower-fidelity prototypes, minor-revision manuscripts, or unverified branches.
  3. Proposed future calculations and experiments.
  Report external compute or research collaboration interest transparently as exploratory/unfinalized; never present it as committed capacity.
- **Accuracy over "endorsement theater" (`背书感`):** Verify every international visit label, summer school/internship classification, verbatim referee quote, software community adoption statement, and photo caption strictly against primary records. Never claim upstream community adoption or code merges without verifiable evidence.
- **Literature-replication rigor:** Before citing a published model as reproduced in preliminary work, map its equations, update order, and citation chain to distinguish explicit primary-paper specifications, details delegated to earlier references, and unresolved modeling choices, recording every departure explicitly so adaptation is never conflated with exact replication.

## 4. Advisor-Markup Minimal-Edit & Revision Protocol

When revising a grant proposal after advisor, PI, or co-author markup:
1. **Stage a paragraph-indexed edit plan first:** Classify every paragraph (`keep / delete / relocate / fill placeholder`) before drafting replacement prose, separating **frozen** blocks from **editable** blocks.
2. **Freeze unmarked text verbatim:** Never rewrite unmarked paragraphs or core methodological definitions merely for stylistic flow, never restore text explicitly deleted by the advisor, and preserve advisor-provided strategic wording unless factual or grammatical repairs are explicitly requested.
3. **Preserve citation stability under caps:** Keep citation indices in frozen paragraphs intact. Under a fixed reference budget, replace weak or non-scholarly citations (e.g., commercial news links) **in place** with peer-reviewed studies so untouched entries keep their numbers.
4. **Defer mechanical global renumbering & scrub placeholders:** Defer global figure renumbering until final assembly so frozen paragraphs stay untouched, and scrub every leftover editing marker (`xxx`, `?`, `【】`, margin notes) before delivery.
5. **Maintain objective critique discipline:** Never assume a newer draft is automatically superior, and never invent nitpicks merely to produce feedback (`不要为了给意见而强行制造问题`). When asked consultative logic/prose questions with read-only constraints, answer directly without mutating files.

## 5. Simulated Panel-Review Audit Rubric

Run an adversarial dual-persona audit combining a **Broad Panelist (`大同行`)** checking clarity, value, and scope realism with a **Domain Specialist (`小同行`)** checking model assumptions, baselines, and equations, scoring every criterion as **PASS / FIX REQUIRED**:

| Dimension | Failure Trigger (Must Fix Before Submission) |
|---|---|
| **Abstract & Title** | Abstract exceeds 400 Chinese characters; repeats title without deepening Key Scientific Question; contains dangling `"这些现象"` pointers, repeated key verbs, soft endings (`提供参考`), or self-praise (`创新思想`); English/Chinese titles out of sync. |
| **Section Separation** | `"本项目拟……"` or applicant's planned work leaks into `1.1`/`1.2`; `研究内容` reads like software coding chores; `研究目标` blurs into procedural `研究方案`; `特色与创新` lists routine verbs (`提取`/`优化`). |
| **Gap & Baseline Rigor** | Literature review makes the problem look solved (`建立` where `拟合` applies); baseline model assumptions unstated; vague unquantified adjectives (`极高`/`大幅`) survive in Section 1.1; historical timelines conflated or single-author papers carry `et al.`/`等`. |
| **Logic & Concept Closure** | New variable appears abruptly in `因而`/`因此` ("出场即总结"); physical mechanism conflated with numerical discretization; indirect-question chains (`如何……`) remain; missing causal bridge between adjacent sentences; `研究内容` lacks inter-tier transitions. |
| **Scope & Feasibility** | Promises unexecutable `"全流程仿真"` or Tier 3–4 stretch items; high-risk algorithm lacks dual-track fallback and go/no-go gate; individual grant mentions `"团队"`; AI/LLM tools listed as scientific deliverables without independent verification gates; performance goals lack identical-model baselines or double-count conservation terms. |
| **Resource & Schedule** | Vague compute statements; uncalibrated hardware extrapolations; wall-clock/concurrency arithmetic fails; missing ~10% buffer; monthly micro-tasks where quarterly certification milestones belong; schedule contradicts grant duration or graduation date. |
| **Prose & Visual Craft** | AI buzzwords (`重塑`/`打通……链条`/`涌现`/`综上所述`) or calques (`前向模型`) remain; `语病` (verb-object mismatches, missing subjects, `长难句`) present; reused subfigures, pastel AI boxes, cartoon art, or `/` slashes inside flowchart nodes; mismatched figure-to-text terminology. |
| **Credentials & Differentiation** | Boastful `"唯一"` repeated in prose; completed vs. in-progress status blurred; dissertation differentiation missing any of the 3 axes (`研究对象`/`研究内容`/`研究方法`); CV/attachment remarks violate portal author/bolding/tag/URL rules. |

## 6. Dual Programmatic & Visual Verification Checklist

A valid `.docx` ZIP/XML package does **not** guarantee valid pagination, equation rendering, or figure legibility. Run both gates before delivery:

### Automated Programmatic Gate
- [ ] Zero leftover placeholders (`xxx`, `TBD`, `?`, `【】`) and zero forbidden stale strings from prior templates or unrelated samples.
- [ ] All official mandated headings, prompts, and numbering hierarchies match the read-only template verbatim.
- [ ] Exact character counts verified (including spaces/newlines/punctuation) for every capped field (400-char abstract, recommendation boxes, portal text fields).
- [ ] Citation continuity verified: strictly sequential, 100% 1-to-1 in-text vs. bibliography match, zero URLs/DOIs/news links, zero `[k]` markers after Section 1 if prohibited.
- [ ] Global consistency sweep completed across Title, CN/EN Abstracts, Key Scientific Question, Content, Goals, Plan, Schedule/Gantt, Figures/Captions, CV, Attachment Remarks, and document metadata properties.

### Visual Rendering Gate (Real Office Renderer / Exported PDF)
- [ ] Inspect representative pages across all sections for official font/color fidelity, clean page breaks (no stray blank pages, no page-bottom whitespace cavities), and zero single-character widow/orphan lines.
- [ ] Verify every equation renders as native OMML math and every subscript/superscript renders structurally (zero raw `_eff` strings or broken baselines).
- [ ] Confirm every figure stays locked on the same page as its caption, fills its frame without dead margins, and remains legible at printed page size.
- [ ] For online portal submissions, inspect the **exported portal PDF** for field mix-ups, cross-field duration/budget mismatches, raw Markdown punctuation, and visually clipped URLs or dates.

## 7. Blind-Review & Oral Defense Compliance Gate

When preparing grant-committee oral defense decks or blind-review attachments derived from a submitted proposal:
- **Zero prohibited identifiers:** Audit strictly for zero advisor names/titles, zero applicant age, zero uninvolved third-party names or scrolling tickers in cropped media, and explicit inclusion of required administrative fields (such as expected graduation date).
- **Strict deck & script hygiene:** Strip animations, speaker notes, and hidden backup slides whenever guidelines prohibit them; verify continuous `k / N` page numbers; verify identical synchronization across official ID-named `.pptx`, working `.pptx`, exported `.pdf`, visual proofs, and timed spoken scripts (preserving user-locked script passages verbatim and verifying total character count plus page-turn pauses fit safely inside the hard time limit).
- **Preview before mutating master deliverables:** Render side-by-side visual comparisons on temporary copies for explicit user approval before modifying official master proposal or defense files, and never submit or upload anything without explicit user sign-off.
