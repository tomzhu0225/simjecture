---
name: peer-review-revision
description: Manage peer-review revisions, A/B/C comment triage, point-by-point response letters, marked-up diffs, desk-rejection pivots, and galley-proof audits.
---

# Peer-Review Revision

Run manuscript revisions in dependency order so Main Text, Supplemental Material (SM), figures, code, Response Letter, and Cover Letter stay synchronized.

**Scientific-Integrity Invariant:** Revision, diplomacy, and polishing never fabricate, alter, or soften quantitative measurements, uncertainty intervals, statistical definitions, or machine-readable evidence contracts. Anchor every claim to verified code, raw data, and checked proofs.

## Reference Guides

- [Response-Letter Protocol](references/response-letter-protocol.md): verbatim quoting, header cleanup, `we`/`you` voice, completed tense, compiled citations, and LaTeX template.
- [Triage & Rebuttal Strategy](references/triage-and-rebuttal-strategy.md): A/B/C triage, critique verification, result-first rebuttals, claim calibration, and venue pivots.
- [Submission, Diffs & Galley Checklist](references/submission-and-diff-checklist.md): `_org` baselines, `latexdiff`/HTML diffs, DOCX parsing, 4-way consistency sweeps, cover letters, and galley checks.

## Dependency-Order Workflow & A/B/C Triage

1. **Freeze baselines first:** Branch and archive immutable `_org` `.tex`/`.pdf` baselines; import every comment verbatim into `response_letter.tex` with blank `Response:` blocks. Wait for author triage approval before editing.
2. **Triage comments into A / B / C:**
   - **Bucket A (Blocking):** New computations, experiments, derivations, baseline audits, or core reframing (Day 1).
   - **Bucket B (Independent):** Standalone typos, definitions, citations, or clarifications (parallel with A).
   - **Bucket C (Dependent):** Bucket-A-contingent interpretations, consistency sweeps, overview replies, Editor's Summary, and **all figure redraws** (once after units/labels lock).
3. **Lock replies, summaries & diffs:** Draft numbered replies against locked text/SM; write General Comments, Editor's Summary, and Cover Letter last; rebuild clean PDFs and diffs *after* the final `.tex` edit and inspect portal previews.

## Core Rules

- **Scope tiers & diff-first approval:** Honor *Read-Only*, *Grammar-Only*, *Polish*, and *Structural Rewrite* tiers; mark sound text `CLEAN`. Never silently edit locked spans, verbatim quotes, verified numbers, equations, or keys; flag risks in `Author Confirmation Needed`. Show `Original -> Proposed -> Rationale` tables or HTML diffs before editing masters. Arbitrate in order: (1) facts/evidence/logic; (2) scope/locked spans; (3) voice/uncertainty; (4) flow; (5) formatting.
- **Response-letter hygiene:** Quote reviewer comments verbatim (zero diff), stripping redundant numbering and portal banners; never alter quotes later. Use `we`/`you` voice, completed tense (`we have revised`), compiled PDF reference numbers (no `\cite{...}`), and explicit SM labels (`Fig. S2 in the Supplemental Material`) separate from response-only checks (`our previous response`).
- **Result-first rebuttals:** Lead replies with what the new test showed (including null/negative results) and what changed. Audit critiques on disk (`P0`/`P1`/`P2`/`FALSE`). Qualify supporting models, hedge unsimulated regimes (`could`, not `is`), avoid shortcuts, and block claim inflation.
- **Four-way sync:** Keep Main Text, SM, Response Letter, and Cover Letter identical on numbers, units, labels, and excerpts; sweep deletions across all files and leave untouched sections/SM unchanged in late rounds.
