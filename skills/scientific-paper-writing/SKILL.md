---
name: scientific-paper-writing
description: Draft, organize, and audit scientific manuscripts, print-scale figures, LaTeX sources, bibliographies, and submission packages for journals, Letters, and preprints.
---

# Scientific Paper Writing

Write scientific manuscripts in the voice of domain scholarship and keep engineering logs, debug notes, and synthetic filler out of the paper. See the reference guides below for detailed rubrics and checklists:

- [Structure, Framing, and Venue Readiness](references/structure-and-framing.md) for titles, abstracts, introductions, section architecture, non-AI scientific voice, venue-tier budgets, cover letters, and AI-use disclosures.
- [Figures, Tables, Captions, and LaTeX Craft](references/figures-tables-and-latex.md) for print-scale figure design, caption synchronization, numeric density, mathematical typography, LaTeX workflows, BibTeX verification, Source Data workbooks, and bilingual conventions.
- [Evidence Rigor, Benchmarking, and Pre-Submission Audit](references/evidence-and-readiness-audit.md) for evidence-tier ledgers, claim calibration, fair equal-cost benchmarking, unrun-case honesty, and multi-track read-only submission audits.

## Scientific-Integrity Contract

Prose craft never alters scientific semantics. Every manuscript claim must trace to verifiable primary artifacts (code, checked formal proofs, raw experimental traces, or frozen checksum-verified result bundles):

1. **Preserve evidence verbatim.** Never fabricate citations, author metadata, funding statements, experimental parameters, or unobserved intermediate dynamics. Never weaken, omit, or silently rewrite machine-readable validation checks, theorem hypotheses, uncertainty intervals, or negative results to make prose read more smoothly.
2. **Respect author ownership and scope.** Never silently overwrite user-authored framing (titles, abstracts, introductions, or locked spans). Check for concurrent edits first. When reviewing or restructuring sensitive passages, supply an explicit Before/After comparison table with rationale and destination mapping before editing unapproved text.
3. **Separate evidence tiers explicitly.** Keep (a) machine-checked formal proofs, (b) outward-rounded numerical enclosures, (c) empirical floating-point solver runs with controls and replicates, and (d) unproved continuum or modeling assumptions clearly separated across text, figures, captions, and supplements.
4. **Bind numbers programmatically.** Extract formal declarations, constants, tables, and Source Data sheets directly from checked source files and frozen data bundles via scripts. Never rely on memory paraphrasing, mental arithmetic, or hand-copied tables, and always round certified numerical intervals strictly outward.

## Core Five-Stage Workflow

1. **Calibrate to the target venue and exemplars.** Inspect official formatting guidelines alongside 1–2 closest recent articles from the exact target journal to lock section ordering, word limits, main display-item caps, reference counts, caption length, and numeric density. Never copy post-review over-limit article lengths into an initial submission.
2. **Commit to one thesis and flagship hierarchy.** Match the Title, Abstract, Cover Letter, Introduction opening, Figure 1, and Discussion lead to one scientific claim. Anchor multi-study manuscripts on one dominant flagship investigation, demote toy or textbook walkthroughs to a compact `Worked example` inside `Methods` or `Implementation`, and strip arbitrary runtime tags or internal project language.
3. **Draft top-down, evidence-bound prose in single-source LaTeX.** Author and iterate in one canonical `.tex` file (one physical line per paragraph or caption, no hard line wraps) compiled to PDF, and run any required Word export once after content lock. Open every subsection with motivation and physical logic before tables or equations, maintain strict separation between physical formulation and numerical implementation, and calibrate claim verbs uniformly across main text, abstract, cover letter, and Supplemental Material.
4. **Build print-scale figures and verified references.** Compose standalone vector PDF figures directly at final column width (88 mm or 180 mm) with clean sans-serif typography ($\ge 5.0$ pt after scaling), fixed colorblind-safe role palettes, honest axes, and concise captions synchronized 1-to-1 with text and programmatic Source Data workbooks. Verify every BibTeX entry against primary publisher or DOI registry records.
5. **Run a multi-track read-only pre-submission audit.** Before uploading, run independent read-only checks covering (a) numerical and verbatim source ground truth, (b) hostile domain-specialist technical rigor, (c) straight-through sentence-by-sentence de-AI and cohesion reading, (d) programmatic PDF text-span plus high-DPI visual figure inspection, and (e) mechanical LaTeX, cross-reference, citation, word-limit, and clean-room archive rebuild gates. Verify raw high-severity findings adversarially against files on disk before applying surgical edits.

## Non-Negotiable Hard Rules

- **Canonical structure and headings:** Use traditional top-level headings (`Introduction`, `Methods`, `Results` or `Examples` for mixed-maturity preprints, `Discussion`, `Conclusion`, lettered `Appendices`; add `Implementation` or `Benchmarking` only for a genuinely distinct contribution). Never phrase subsection titles as questions (`Why...?`, `What...?`, `How...?`).
- **Submission-ready files only:** Maintain one clean canonical manuscript at all times. Keep draft watermarks, status banners, empty placeholder stubs, internal audit notes, and review logs strictly outside the manuscript in a dedicated `review/` folder. Never reference retired or abandoned earlier drafts ("our previous model") in reader-facing prose.
- **Direct, non-defensive scientific voice:** Eliminate em-dashes (`---` / `—`), minimize inline parentheses `()`, keep narrative sentences concise (targeting at most one comma), avoid stacked hedges and defensive disclaimers ("this manuscript does not..."), and allow genuine open ends and stated assumptions to remain visible without forced closure.
- **Numeric density and physical expressiveness:** Target ~35–50 numeric tokens per 1,000 main-text words ($\le 1$–2 numbers per sentence, 1-decimal relative gains, zero 3–4 decimal ratios in prose, 1–4 headline numbers in a $\le 150$-word citation-free Abstract). Express results in physical quantities with units; keep internal indices, solver counts, and reduced $\chi^2$ out of main-text headlines, and never inject unsolicited raw numbers during polishing.
- **Fair baselines and statistical discipline:** Benchmark against a competently configured incumbent classical baseline on identical hardware at matched accuracy or equal wall-clock runtime (Pareto curves). Never headline speedups relative to an expensive training-data generator; report oracle speedups only as context alongside amortized break-even run counts. Report multi-seed means, dispersion, confidence intervals, exact $n$, statistical tests, and $P$-values honestly without high-$\sigma$ rhetoric on tiny seed counts.
- **Zero-defect LaTeX and visual hygiene:** Expand every acronym at first appearance in main text and separately at first appearance in captions. Cite every figure, table, and supplement item in strict sequential order using semantic `\label`/`\ref`/`\cite` keys. Let floats move naturally without `[H]` or cascading `\FloatBarrier` gaps, keep `cited_entries == bibliography_entries`, and inspect compiled PDFs and figure PNGs visually after every layout edit.

## High-Frequency Anti-Patterns

| Anti-Pattern | Why It Fails Review | Concrete Correction |
|---|---|---|
| Technical-report register (commit hashes, internal stage/gate IDs, `N-hour` run headers, software logs) | Reads like raw engineering notes | Strip internal jargon; frame every section by physical question, mechanism, and scientific consequence |
| Opening main `Results` with a trivial toy or analytical verification check | Lowers perceived paper ceiling before flagship findings appear | Demote to a concise `Worked example` at the end of `Methods`/`Implementation`; open `Results` with heavyweight domain science |
| Claim inflation during polishing (upgrading refinement trends to "grid independence" or synthetic fits to "validation") | Creates fatal contradictions against tables, plots, and referee inspection | Match evidential verbs strictly to evidence tiers and synchronize claim strength identically across Abstract, body, cover letter, and SI |
| Slide-deck or dashboard figures (claim banners, callout boxes, rainbow palettes, `< 5 pt` fonts, truncated bars) | Fails publication typography checks and exaggerates modest gaps | Compose at native print width (88/180 mm) in one sans-serif font, $\ge 5$ pt floor, black text, honest zero-based or dot+CI encodings |
| Training-generator speedup headlines or strawman baselines | Immediate desk-rejection trigger in computational and ML venues | Lead with equal-cost Pareto curves against strong classical baselines on matched hardware plus break-even cost accounting |
| Defensive AI cadence (em-dashes, repetitive `-ing` significance tails, aphorism-moral sandwiches, pre-rebuttal disclaimers) | Reads as synthetic boilerplate and obscures real novelty | Run straight-through sentence-by-sentence close reading; state findings affirmatively and vary paragraph openings |
| Cross-section cloning and stale packaging (Abstract copied into Conclusion, uncited `.bib` entries, `-1.0` sentinels in Source Data) | Exposes sloppy quality control during editorial and proof checks | Synthesize Conclusions conceptually, verify BibTeX against Crossref, generate Source Data programmatically with `N/A`/blanks, and test clean-room rebuilds |
