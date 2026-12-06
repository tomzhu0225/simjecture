---
name: peer-review-revision
description: Manage peer-review revisions, A/B/C comment triage, point-by-point response letters, marked-up diffs, desk-rejection pivots, and galley-proof audits.
---

# Peer-Review Revision

Run every manuscript revision round in dependency order. Peer review shifts the focus from broad initial framing to tight logic, accurate claim calibration, and exact consistency across manuscript text, Supplemental Material (SM), figures, code, and response documents.

**Scientific Integrity Invariant:** Revision, diplomacy, and prose polishing never fabricate, alter, or soften quantitative results, uncertainty intervals, statistical definitions, or machine-readable evidence contracts. Every revised claim must stay anchored to verified code, raw data, and formal proofs.

## Reference Guides

Read the reference guide for the active revision phase:

- [Response-Letter Protocol and LaTeX Template](references/response-letter-protocol.md): verbatim reviewer quoting, header cleanup, `we`/`you` voice and opening grammar, tense and compiled citation hygiene, audience calibration, and a compile-ready LaTeX template.
- [Triage, Rebuttal Strategy, and Desk-Rejection Framing](references/triage-and-rebuttal-strategy.md): Bucket A/B/C dependency planning, adversarial fact-checking of critiques, result-first rebuttals, experiment-linked claim calibration, principled pushback versus concession, and post-desk-rejection venue pivots.
- [Submission Packaging, Diffs, and Galley-Proof Checklist](references/submission-and-diff-checklist.md): baseline snapshots, `latexdiff` and dark-mode HTML diff workflows, multi-layer DOCX parsing, 4-way consistency and deletion sweeps, cover-letter hygiene, deliverables QA, and Proof 1 / Proof 2 galley audits.

## End-to-End Revision Sequence

Work through revisions in dependency order so downstream documents stay in sync:

1. **Scaffold and freeze baselines (zero content edits):** Create a dedicated version-control branch and checkpoint; preserve the previously submitted `.tex` and `.pdf` files as immutable `_org` baselines; archive superseded artifacts; import every editor and reviewer comment verbatim into `response_letter.tex` with **all `Response:` blocks left blank**. Do not modify the manuscript until the author approves the triage plan and proposed edits.
2. **Triage into dependency buckets (A / B / C):** Map cross-reviewer overlaps, identify the gatekeeper reviewer, and classify every comment before launching work (see below).
3. **Run Bucket A and Bucket B in parallel:** Start compute-heavy simulations, experiments, derivations, and code/data audits on Day 1 while completing independent text clarifications, citations, and notation fixes concurrently.
4. **Finalize Bucket C deliverables first:** Complete all dependent analyses, redraw all affected figures once (after new runs and unit conventions settle), and finalize the Main Text and Supplemental Material.
5. **Draft numbered point-by-point replies:** Work comment-by-comment directly against the finalized manuscript and SM, verifying exact section pointers, panel labels, and compiled reference numbers.
6. **Draft summaries and cover letter last:** Write General Comments and the Editor's Summary of Major Changes only after all numbered responses lock; update the resubmission cover letter last from the finalized response letter (never from stale prior-round drafts).
7. **Rebuild and cross-audit the entire package:** Compile all clean PDFs and marked-up diffs *after* the final `.tex` edit, run 4-way consistency and visual checks, and inspect the portal-compiled preview PDF before submission.

## Dependency-Aware A/B/C Triage

Classify every comment into exactly one bucket before drafting or editing:

| Bucket | Scope | Execution Timing |
|---|---|---|
| **A: Hard (Blocking)** | New computations, experiments, theoretical derivations, baseline audits, model replacements, or core framing overhauls. | Launch immediately on Day 1; resolve foundational critiques before dependent interpretive points. |
| **B: Independent Easy/Medium** | Typos, standalone definitions, missing citations, minor wording clarifications with zero dependence on Bucket A. | Run in parallel with Bucket A to clear queue volume early. |
| **C: Dependent Easy/Medium** | Interpretations contingent on Bucket A results, global consistency edits, overview replies, Editor's Summary, and **all figure replotting**. | Hold until Bucket A and global unit/label conventions lock, so no figure is redrawn twice. |

## Non-Negotiable Core Rules

### 1. Author Ownership, Scope Boundaries, and Diff-First Approval
- **Honor explicit edit-scope tiers strictly:** Distinguish *Read-Only Review* (zero file changes), *Proofread / Grammar-Only* (typos, syntax, punctuation only), *Polish* (clarity and flow preserving structure and voice), and *Structural Rewrite* (only when explicitly authorized). Return sound text as `CLEAN`; do not invent nitpicks.
- **Protect locked spans:** Never silently overwrite author-finalized sections (settled titles, locked Introductions, collaborator sections), verbatim reviewer quotes, verified numbers, equations, or citation keys. Surface factual or logical risks in locked text in a separate `Author Confirmation Needed` note without inserting inline editorial tags.
- **Propose before editing:** Present sentence- or phrase-level `Original -> Proposed -> Rationale` tables (plus move mappings for relocated paragraphs) or dark-mode-readable side-by-side HTML diffs, and wait for explicit sign-off before editing master files. Apply large overhauls one section at a time.
- **Five-level arbitration hierarchy:** Resolve trade-offs strictly in order: (1) facts, evidence strength, citations, and logic; (2) author purpose, register, scope, and protected spans; (3) authentic author voice and calibrated uncertainty; (4) natural prose flow; (5) original syntax and formatting.

### 2. Response-Letter Voice and Verbatim Quoting
- **Verbatim quotes with clean structure:** Reproduce every editor and reviewer comment word-for-word (verified at zero text diff against the decision letter). Strip redundant leading item numbers (`1.`, `1)`) inside quoted blocks when section headings (`Comment 1`) already number them, and remove administrative portal boilerplate and report banners. Never edit verbatim reviewer quotes when figure panels or models later change.
- **Consistent `we` / `you` direct voice:** Use `we`/`our` for authors and direct second person (`you`/`your`) in every individual reviewer section, eliminating third-person slips (`the referee`, `their`) inside direct replies. Match pronoun person strictly to the grammatical subject in shared opening paragraphs (`We thank the Editor and reviewers for their...` versus `Dear Editor and Reviewers, we thank you for your...`).
- **Completed tense and verified compiled citations:** Convert every future-tense promise (`we will revise`) into completed past or present-perfect tense (`we have revised`). Never use `\cite{...}` commands in standalone response letters; insert exact compiled reference numbers from the finalized manuscript PDF and re-verify shifted numbers after bibliography changes. Label supplement items explicitly (`Fig. S2 in the Supplemental Material`), and cite response-only exploratory checks as `our previous response`, never as SM.

### 3. Result-First Rebuttals and Experiment-Linked Discipline
- **Lead with the direct outcome:** Open every technical reply with what the new test or revision concretely established (including negative or null results and any response figure upfront) and what changed in the manuscript; place implementation details and geometry afterward. Burying inconclusive outcomes reads as evasion.
- **Fact-check every critique against primary artifacts:** Audit human, collaborator, and multi-model reviews against executed code, raw data, derivations, and official live journal guidelines before adopting changes. Classify items into `P0` (verified blocker), `P1` (real clarity/framing/consistency gap), `P2` (optional polish), or `FALSE` (OCR artifact, outdated rule, hallucinated defect).
- **Calibrate claims strictly to evidence:** Protect core empirical measurements while qualifying secondary supporting models (`independently confirms` -> `provides supporting evidence`). Hedge unsimulated regimes (`could be sufficient`, never `is sufficient`). Never introduce artificial numerical shortcuts into referee-facing simulations; replace weak supporting models and drop obsolete premises, and do not defend deprecated runs.
- **Guard against post-polish claim inflation:** Verify that prose tightening never upgrades convergence trends into grid independence, symmetry checks into proofs of zero numerical distortion, synthetic recovery into full validation, or conditional local bounds into global guarantees.

### 4. Four-Way Consistency and Minimal Blast Radius
- **Synchronize all four documents:** Maintain exact agreement across Main Text, Supplemental Material, Response Letter, and Cover Letter for numbers, signs, units, claim strength, figure/panel labels, and verbatim excerpts.
- **Zero deletion scar tissue:** Whenever deleting or moving an experiment, dataset, figure panel, or subsection, sweep Title, Abstract, Introduction, Methods, Results, Discussion, Conclusion, captions, tables, schematics, SM, bibliography, code READMEs, and Response Letter to remove every vestigial mention without narrating cut material in prose.
- **Protect late-round momentum:** In late or editor-decided rounds, never alter unrequested sections or untouched SM, write self-contained paragraphs aimed at the handling editor, and carry forward untouched SM PDFs without generating empty SM diffs.
