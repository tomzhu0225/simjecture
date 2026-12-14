---
name: scientific-paper-writing
description: Draft, organize, and audit scientific manuscripts, print-scale figures, LaTeX sources, bibliographies, and submission packages for journals, Letters, and preprints.
---

# Scientific Paper Writing

Write manuscripts in scholarly domain prose free of engineering logs, debug notes, or synthetic filler. Read the detailed guides before drafting or auditing:

- [Structure, Framing, and Venue Readiness](references/structure-and-framing.md): titles, abstracts, introductions, section order, voice, venue limits, cover letters, and AI disclosures.
- [Figures, Tables, Captions, and LaTeX Craft](references/figures-tables-and-latex.md): print-scale figures, caption sync, numeric density, LaTeX, BibTeX checks, Source Data, and bilingual rules.
- [Evidence Rigor, Benchmarking, and Pre-Submission Audit](references/evidence-and-readiness-audit.md): evidence tiers, claim calibration, equal-cost baselines, and read-only audits.

## Scientific-Integrity Contract

Prose craft never alters scientific semantics. Anchor every claim to primary code, formal proofs, raw traces, or checksum-verified bundles:

1. **Preserve evidence verbatim.** Never fabricate citations, metadata, parameters, or unobserved dynamics, and never weaken checks, theorem hypotheses, quantitative bounds, uncertainty intervals, or negative results.
2. **Respect author ownership.** Never overwrite user-authored framing or locked spans; read disk state first and present Before/After tables before editing unapproved text.
3. **Separate evidence tiers.** Distinguish formal proofs, outward-rounded enclosures, empirical floating-point runs with controls/replicates, and modeling assumptions across text, captions, and SI.
4. **Bind numbers programmatically.** Extract tables, constants, and Source Data by script from frozen artifacts; never hand-copy numbers, and round certified intervals outward.

## Core Workflow & Hard Rules

1. **Venue & thesis lock:** Check target guidelines plus 1–2 recent articles for word, figure, and reference caps. Align Title, Abstract, Cover Letter, Introduction, Figure 1, and Discussion to one thesis; anchor on one flagship study and move toy examples to `Methods`/`Implementation`.
2. **Single-source LaTeX:** Draft in one canonical `.tex` file (one line per paragraph/caption); export Word once after content lock. Use standard headings (`Introduction`, `Methods`, `Results`, `Discussion`, `Conclusion`, lettered `Appendices`), never question titles, and keep draft banners, review logs, and retired-model mentions out.
3. **Voice, numbers & baselines:** Ban em-dashes (`---`/`—`), minimize prose `()`, favor one-comma sentences, and cut defensive disclaimers. Keep ~35–50 numeric tokens per 1,000 words ($\le 1$–2 per sentence, 1–4 in a $\le 150$-word citation-free Abstract) in physical units. Benchmark against strong classical baselines at matched hardware/accuracy (Pareto curves, break-even costs; no training-generator speedup headlines), with multi-seed means, dispersion, exact $n$, tests, and $P$-values.
4. **Figures, BibTeX & audit:** Compose native-width vector PDFs (88/180 mm, sans-serif $\ge 5.0$ pt, colorblind-safe palettes, honest axes, synchronized captions, clean Source Data) and DOI-verified BibTeX (`cited == bib`). Expand acronyms on first use, avoid `[H]` float hacks, and run a read-only audit covering numeric parity, rigor, de-AI cohesion, PDF/PNG QA, and clean rebuilds.
