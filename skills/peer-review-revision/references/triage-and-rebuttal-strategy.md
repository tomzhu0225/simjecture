# Triage, Rebuttal Strategy, and Desk-Rejection Framing

Use this guide to plan revision dependencies, fact-check critiques, calibrate claims, write evidence-first rebuttals, handle pushback, and respond to desk rejections.

## 1. Dependency-Aware A/B/C Triage and Overlap Planning

Before editing a single manuscript sentence, build a 1-to-1 triage table mapping every editor and reviewer comment to `response_letter.tex`:

1. **Bucket A: Hard (Blocking):** New simulations, experiments, derivations, code/data audits, comparator baselines, model replacements, or core narrative overhauls. Start all compute-heavy runs and code audits on Day 1.
2. **Bucket B: Independent Easy/Medium (Parallel):** Typos, notation unifications, missing citations, standalone definitions, and localized wording clarifications that do not depend on Bucket A. Run concurrently with Bucket A.
3. **Bucket C: Dependent Easy/Medium (Deferred):** Any interpretive edit contingent on Bucket A results, global summary sections, Editor's Summary of Major Changes, overview replies, and **all figure replotting**. Keeping every figure redraw in Bucket C prevents wasting cycles redrawing panels twice after new runs or unit changes land.

### Cross-Reviewer Coordination
- **Identify the gatekeeper reviewer:** Pinpoint which reviewer holds the decisive methodological or physical reservation, and schedule their blocking work first.
- **Map cross-reviewer overlaps:** Group comments from different reviewers that target the same physical mechanism, baseline, or figure so they are solved with one unified, non-contradictory revision.
- **Resolve coupled comments in causal order:** Address foundational modeling or experimental critiques before dependent interpretive or closing-section comments.
- **Track comment state explicitly:** Maintain a running ledger marking each item as `done`, `open`, or `blocked on calculation`, together with a parallel schedule and exact journal resubmission deliverables for coauthor coordination.

## 2. Adversarial Fact-Checking of Critiques and Multi-Model Reviews

Never accept or reject external, collaborator, or secondary-AI critiques blindly. Verify every disputed number, equation, theorem/identifier name, code path, bibliographic record, and journal policy directly against primary artifacts (raw execution logs, source code, frozen data manifests, live official journal guidelines, and published PDFs).

### Classification Rubric
- **`P0` (`TRUE & CRITICAL`):** Verified factual, mathematical, physical, numerical, bibliographic, visual-overlap, or hard portal-compliance blocker. Fix unconditionally.
- **`P1` (`PARTIALLY TRUE / NUANCED`):** Real clarity, framing, scope, or consistency gap, or subtle AI-prose cadence defect. Adopt selectively in the author's voice.
- **`P2` (Optional Polish):** Minor stylistic preference. Apply only if explicitly requested and risk-free.
- **`FALSE / WRONG`:** OCR misread of a PDF, hallucinated figure clipping, outdated or mythical venue rule (for example, claimed bans on active verbs in titles), or mathematically inapplicable request. Reject with documented evidence.
- **`CLEAN`:** Require read-only auditors to report `CLEAN` whenever a slice has no real defects; do not manufacture nitpicks.

### Multi-Role Review with Single-Voice Integration
For major overhauls, decompose read-only auditing into single-dimension passes (for example: Structure, Evidence Mapping, Methodological Rigor, Academic Prose, and Final Acceptance) and integrate approved changes centrally in **one unified authorial voice** without stitching raw reviewer outputs together. Redact private contact metadata before sending drafts to external tools, and maintain an integration log recording (a) adopted edits with evidence basis, (b) rejected critiques with technical rationale, and (c) risk warnings logged against locked sections.

### Mediating Collaborator or AI-Mediated Feedback
When a collaborator forwards a generic AI-generated summary that misstates scope or inverts logic, never dismiss it wholesale:
1. Immediately fix every real factual or bibliographic catch (such as wrong page numbers or DOIs).
2. Adopt genuinely helpful editorial suggestions.
3. Prepare a concise, calm, evidence-backed memo citing the exact sections and tables addressing valid boundary questions and clarifying actual scope and contributions.

## 3. Author Ownership, Scope Boundaries, and Arbitration Hierarchy

Before making any text edit, freeze a document-wide information ledger (facts, numbers, units, actors, attributions, exclusions, canonical terms) and argument graph (claims, evidence, conditions, causality). Apply the exact intervention tier authorized by the author:

1. **Read-Only / Review-Only:** Report findings and wait; touch zero manuscript files.
2. **Proofread / Grammar-Only:** Fix only unambiguous typos, syntax errors, missing predicates, duplicated prepositions, and punctuation. Preserve technical summaries, rounded bounds, and section structure untouched.
3. **Polish:** Tighten sentence flow, conciseness, and terminology while preserving paragraph roles, structure, voice, and exact scientific meaning.
4. **Structural Rewrite:** Re-architect sections only when explicitly authorized. Never force edits onto already natural, effective prose.

### Protected Spans and Escalation
- **Hash-lock author-finalized spans:** Never silently overwrite locked Introductions, settled Titles, collaborator-owned sections, verbatim reviewer quotes, equations, verified numbers, or citation keys.
- **Non-silent logic risk escalation:** When an author's own causal leap, comparison, or conclusion outruns current evidence, neither silently rewrite it nor inject inline editorial tags into final prose. Preserve the original wording and flag the issue in a separate `Author Confirmation Needed` section (and keep unlocked sections from repeating or amplifying unsupported claims from locked text).
- **Five-level arbitration hierarchy:** Resolve conflicting goals strictly from highest to lowest priority: (1) facts, meaning, evidence strength, citations, and logic; (2) user purpose, register, scope, and protected spans; (3) authentic author voice and calibrated uncertainty; (4) natural target-language flow; (5) original syntax and formatting.

## 4. Result-First Rebuttal Architecture

Organize complex technical replies in four steps so referees never feel an inconvenient outcome is being hidden:

1. **Thank and decompose:** Briefly thank the referee (crediting them explicitly if their comment motivated a new test or method) and split multi-part comments into distinct sub-questions.
2. **Lead with concrete outcomes upfront:** Report the direct answer, both positive and negative or null findings, and any response figure immediately at the start of the reply. Burying an inconclusive test behind long method setup reads as evasion.
3. **Bound interpretation and state manuscript edits:** Name what the test establishes and what it does not, state concrete model simplifications, justify retaining baseline analyses if kept, and summarize the resulting manuscript and SM edits with exact locations.
4. **Group technical details afterward:** Place implementation setup, geometry, and diagnostics in distinctly titled, non-redundant `\paragraph{...}` subsections.

### Four-Step Turnaround for Major Valid Critiques
When a referee exposes a genuine flaw in the earlier draft:
1. Take explicit ownership that the critique was right for the earlier version.
2. Diagnose the physical or numerical root cause concisely.
3. Introduce the redesigned model, baseline, or experiment.
4. Guide the reviewer panel-by-panel through the new results demonstrating resolution.

### Precision Rules for Rebuttal Text
- **Acknowledge every concrete observation and parenthetical sub-item:** Name the referee's specific quantitative or qualitative observations in one crisp sentence, and check every multi-item example list (`e.g., A, B, C, and D`) so no single sub-item goes unanswered.
- **Replace vague non-answers with exact outcomes:** Replace `"your question remains unresolved"` with the concrete outcome (`"this reduced calculation does not reproduce X"`), separating the outcome of the specific test from what remains open for higher-fidelity modeling.
- **Quantify qualitative comparisons apples-to-apples from raw data:** Never estimate multipliers visually across figures with mismatched colorbars or pooled versus fixed scales. Compute exact comparisons over consistent domains and reference conditions, and summarize in a concise parenthetical stating characteristic magnitudes, units, and the matched reference state (for example, `(approximately 2.4 versus 0.8 in common units at matched peak load)`).
- **Replace qualitative hand-waving with localized peak values:** Extract exact quantitative values from the physically relevant spatial or parameter region, and reconcile order-of-magnitude simulation-versus-experiment discrepancies explicitly (primary geometric or physical cause first).

## 5. Experiment-Linked Revision Discipline and Claim Calibration

- **Audit Methods and equations directly against executed code:** Confirm that every update rule, step count, clipping guard, boundary condition, and normalization convention (for example, per-coordinate versus total divergence) matches the exact code that produced headline numbers.
- **Audit baselines, splits, and ablations for fairness:**
  - Place fair, matched-control baselines in the main text; never hide stronger simple baselines in the supplement.
  - Keep simple or analytical baselines uncrippled (with the exact same standard numerical stabilizers enabled) and compare computational cost strictly against the cheapest baseline configuration meeting the exact same accuracy target.
  - Hold initialization, learning rate, perturbation scale, and budget identical across ablations; isolate solver or boundary fixes with learned weights frozen first so solver fixes are never miscredited to a learning component or branded optimizer.
  - Verify strict split discipline (never select headline checkpoints on a nominally held-out test set) and audit timing harnesses for measurement artifacts (such as coarse polling quantization).
  - Treat visual discrepancies in manuscript figures as first-class scientific warnings and run independent tests to separate numerical bugs from model limitations.
- **Keep referee-facing simulations physically faithful:** Never inject artificial numerical shortcuts or unphysical scaling factors into new runs built for a skeptical referee. When review exposes fundamental structural weaknesses (arbitrary parameters, artificial boundaries, overwhelming noise), **replace the model** with a physically defensible formulation; do not write rhetorical defenses around an untenable baseline, and keep retired attempts out of the manuscript and SM while acknowledging the replacement transparently in the response letter.
- **Isolate buggy legacy campaigns:** Never patch or silently mix outputs from incompatible software versions. Index prior exploratory trajectories as pre-study commissioning context and run a uniform-version validation campaign with complete provenance receipts.
- **Guard against post-polish claim inflation:** Check every prose pass so tighter wording never:
  - upgrades mesh or grid convergence trends into `"verified grid independence"`;
  - equates a symmetry check with `"proving zero numerical distortion"` (shared errors can cancel symmetrically);
  - labels same-model synthetic parameter recovery as `"full validation"`;
  - upgrades conditional local bounds into global end-to-end guarantees, or subspace lower bounds into exact dimensions;
  - conflates posterior importance-sampling diagnostics with `"global uncertainty quantification"`, or calls a nominal schedule `"measured"`;
  - reverses physical signs/directions or flattens mixed multi-observable / multi-seed trade-offs into a blanket win.
- **Hedge unsimulated regimes and protect prospective expectations:** Use calibrated wording (`"could be sufficient"`, `"provides a possible mechanism"`, `"will test whether the trend persists"`) for configurations not directly run, and never retroactively widen a stated prospective prediction after measuring a slightly off-band result.

## 6. Principled Pushback, Concession Scoping, and Diplomacy

- **Protect core findings while calibrating supporting models:** Stand firm on direct empirical measurements and the paper's core scientific identity, while readily toning down overstated supporting-simulation claims (`"independently confirms"` -> `"provides supporting evidence that X can arise"`) and dropping contested secondary hypotheses without re-arguing.
- **Scope concessions unambiguously:** When agreeing that an interpretation is uncertain or acknowledging a reviewer's term (such as `"speculative"`) for rapport, name the exact target explicitly (`"the explanation of the discrepancy"`, avoiding vague phrases like `"the proposed explanation"`) so you never accidentally retract the central mechanism or primary data.
- **Dissolve obsolete premises after model replacement:** When a redesigned simulation removes an artifact questioned in an earlier round, rewrite that reply from scratch so the old premise dissolves, and sweep the entire response letter to purge stale defenses of removed models.
- **Anchor pushbacks in scientific validation:** When justifying why an exploratory check does not replace the baseline analysis, or why an exhaustive sweep on synthetic tests lacks value, lead with concrete methodological validation requirements and the paper's scientific objective. Never cite only `"scope and additional effort"`, which reads as avoiding work.
- **Defend mathematical bounds and speedups precisely:** Distinguish mathematically sharp lower bounds from empirical runtime overhead (explaining the gap directly in main text), and defend speedup baselines by openly documenting the baseline search space and cheapest accuracy-meeting control in Methods and Results.
- **Choose positive minimal accommodations over defensive refusals (and reject irrelevant appeasement):** Never add scientifically irrelevant material solely to appease a passing remark (explain exclusions transparently in the response letter). Conversely, when a concise introductory context paragraph with citations resolves a request for redundant background, add it and report positively (`"In response to your suggestion, we have added..."`), avoiding defensive phrasing (`"We have opted not to add..."`). For broad requests for equations, add governing, scaling, or inversion equations, skip textbook definitions, and note that selection briefly.

- **Diplomacy mechanics that prevent unnecessary friction:**
  - *Replace blunt subheadings:* Replace confrontational headers (`"Why X is not applicable"`) with neutral, parallel headers (`"Role of X"`, `"Scope of X"`).
  - *Soften curt phrasing:* Turn `"serves no specific scientific objective"` or `"inapplicable"` into `"would be valuable for a separate investigation"` or `"lies outside the scope of the present study"`.
  - *Trim stacked charged adjectives:* Echoing a referee's characterization to disagree is fine, provided you trim extra multipliers (`"quick, easy, or minor"` -> `"minor"`).
  - *Do not lecture over minor reviewer imprecisions:* Briefly validate sound physical intuition and show how the model captures the macroscopic outcome without pedantically correcting minor wording slips.
  - *Resolve terminology misunderstandings 1-to-1:* When ambiguous wording caused a misread (such as spatial spreading versus geometric dilution, or output-cadence banding versus numerical aliasing), concede the ambiguity directly, supply a crisp quantitative or root-cause explanation, and sync both main text and SM.
  - *Name concrete model simplifications:* Avoid defensive binaries (`"a limitation of model geometry rather than theory"`); state the exact approximations directly (reduced dimensionality, idealized boundary symmetry) and frame future higher-fidelity modeling as a test of the interpretation without presupposing its outcome.
- **Reconcile editor-versus-referee tension:** When an earlier editorial guideline (such as noting limitations in the abstract) conflicts with a referee's stylistic objection (an awkward standalone closing caveat), fold the limitation into a subordinate clause inside the relevant claim sentence. When a referee writes out a complete replacement sentence among several options, treat that as a strong preference signal and adopt their exact wording when scientifically accurate.
- **Protect late-round momentum:** Never alter unrequested sections or untouched SM in late rounds; avoid over-cutting technically accurate statements out of fear; and present exploratory review checks as physical insights without complaining about runtime effort or labeling results `"unvalidated code"`.

## 7. Desk-Rejection Triage, Venue Pivoting, and Structural Framing

- **Diagnose editorial scope mismatch honestly:** Standard wording citing `"substantial practical or conceptual advance for a broad readership"` with `"no questions about quality"` signals a framing, breadth, or venue-fit mismatch, distinct from a technical bug. Do not discard a strong core for an unfocused rewrite, and do not resubmit unchanged to a sibling journal without closing the framing gap.
- **Stop polishing when the bottleneck is scientific:** Before committing months to an ultra-selective venue, audit known modeling confounds, missing multi-seed runs, and equal-cost baselines. When deciding between incremental patching and a major structural pivot, freeze the verified draft snapshot and run a time-boxed, falsifiable go/no-go pilot targeting the single decisive claim first.
- **Judge competing revision branches like a skeptical referee:** Never replace a clean, high-evidence result with a more ambitious claim whose controls favor trivial uniform refinement at equal cost, whose effect appears only in a contrived stress regime, or whose headline certifies only an intermediate condition. Always keep `Methods` rebalanced proportionally whenever `Results` are promoted or demoted.
- **Preempt skimming-referee traps and circularity objections:** Pull crisp 1–2 sentence clarifications forward into the Abstract, Introduction, and Framework openings whenever a likely puzzle is only answered pages later. Reframe "circularity" or "so what?" critiques around practitioner decision value (concrete failure modes or biases caught by the method), and frame failures of widely used community solvers diplomatically as setup/configuration pitfalls.
- **Fresh submission versus formal transfer disclosure:** After a desk rejection followed by a major reconception and title change, submitting fresh avoids negative editorial anchoring when journal policies only require disclosing active/related submissions. Match cover-letter wording (`transferred from` versus `previously considered by`) strictly to the actual portal path, state non-overlap with companion preprints directly, and never volunteer negative-anchoring or self-deprecating phrasing (`"declined without external review"`, apologizing for cut sections).
- **Space-neutral revisions and letter-to-article conversion:** In length-limited letters, offset referee-requested additions by trimming lower-priority background or moving secondary tables to SM. When expanding a desk-rejected letter into a full-length journal article, separate the general theoretical/numerical framework from the target case study, expand explicit discrete equations and boundary/initial conditions, and never shoehorn claims into an adjacent subfield without matching simulations.
