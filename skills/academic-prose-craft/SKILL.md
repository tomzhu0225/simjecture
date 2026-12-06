---
name: academic-prose-craft
description: Audit and edit English and Chinese academic prose, CVs, cover letters, research emails, and DOCX/LaTeX/PPTX deliverables with anti-AI style rules and numerical parity.
---

# Academic Prose Craft

Use this skill whenever drafting, revising, proofreading, or auditing academic manuscripts, supplementary notes, grant narratives, peer-review replies, CVs, cover letters, research emails, or public technical announcements in English or Chinese.

## Scientific Integrity & Editorial Scope

1. **Preserve scientific semantics unconditionally.** Formatting and prose polishing never fabricate, alter, round inconsistently, or soften quantitative measurements, uncertainty bounds, proof scopes, or machine-readable evidence contracts.
2. **Treat AI-prose patterns as structural editing cues only.** Use de-slopping diagnostics strictly to improve clarity, precision, and syntactic directness. Never use them as authorship-detection claims or to evade institutional disclosure policies.
3. **Preserve formal register.** Natural academic prose relies on clear subjects, active verbs, and evidence-backed logic. Never degrade formal scholarly prose into casual chat, slang, fake typos, or emojis.
4. **Run a sensitive-credential gate before editing.** If user-supplied text contains real passwords, API keys, access tokens, private keys, or session cookies, stop immediately without quoting, rewriting, or masking the secret, and instruct the user to remove the secret or substitute a neutral placeholder before proceeding.

## Core Cross-Cutting Hard Rules

### 1. Punctuation, Parentheses, and Zero-Artifact Hygiene
- **Zero em-dashes in English academic prose:** Ban `---` and Unicode `—` completely across manuscripts, supplements, appendices, captions, tables, cover letters, CVs, and response letters. Replace them with commas, colons, semicolons, or sentence breaks. Keep en-dashes (`--` / `–`) for numeric ranges (`2.5–5.4 mm`) and compound adjectives (`second-order`).
- **Chinese dash discipline:** Replace long dashes inside compound technical chains with half-width hyphens (`A-B-C`). Avoid `---` and `——` in formal Chinese academic papers.
- **Non-increasing parentheses budget:** Minimize non-mathematical parentheses `()` in running prose and remove prose parentheticals from figure captions. During revisions, keep the total `()` count flat or decreasing, and never swap a removed em-dash mechanically into a parenthetical aside.
- **Zero process narration or AI meta-leaks:** Strip workflow narration (`本文通过……进行了……`, `接下来将……`, `In this revision we...`), provenance parentheticals (`(based on provided CV)`), tutorial cues (`Notice the distinction:`), unfilled placeholders (`XX`, `待作者填写`), and stray Markdown fences.
- **Zero emojis:** Keep academic papers, technical posts, and research announcements completely free of emojis.

### 2. Anti-Defensive Voice Paired with Epistemic Parity
- **State scope positively once:** Cut repetitive anticipatory defenses (`this work does not...`, `no unproven placeholders`, `We note explicitly...`, `本稿不……`), apologetic figure disclaimers, and self-diminishing artifact adjectives (`reduced`, `representative`, `pre-release`). State concrete questions, regimes, and assumptions plainly, and leave genuine open ends visible.
- **Never trade timidity for hype:** Removing defensive caveats never justifies stronger causal claims. Keep strict evidence-to-claim and code-to-prose parity:
  - Extract tables, bounds, and counts programmatically from frozen source records, verifying exact rounding arithmetic.
  - Anchor every absolute tolerance or residual to the reference total in the exact same unit.
  - Attach exact denominators, subsets, and baselines to every ratio, pass rate, or speedup.
  - Separate internal verification from external validation against published benchmarks, formal model proofs from native-code correctness, single-step bounds from end-to-end accuracy, prospective targets (`would`, `could`) from achieved results, and passive constraints/enablers (`makes admissible`) from active drivers (`drives`).
  - Keep failed checks, partial outcomes, and negative findings visible. Never cite repository vanity metrics such as star counts or API timestamps as proof of scientific adoption.

### 3. Language-Matched De-Slopping
Match editing rules strictly to the manuscript language. Never apply Chinese de-slopping heuristics mechanically to English scientific prose or vice versa.

- **English academic prose (see [English Prose & Style Bans](references/english-prose-and-style-bans.md)):**
  - Ban `"rather than"` crutches, formulaic contrast templates (`"not X, but Y"`, `"Taken together, ... is rarely A, but rather ..."`), symmetrical binary scaffolds, trailing `-ing` glosses, non-contrasting `, while`, inanimate teleological openers, and software-log diction.
  - Aim for ~15–25 word forward sentences with at most one comma by default outside mathematics and thousands separators.
  - Define every acronym, symbol, and domain term on first appearance; drop unused one-off acronyms; prefer slash compound units (`m/s`, `kg/m/s`) matching plot axes.
- **Chinese academic prose (see [Chinese De-Slopping & Cadence](references/chinese-deslop-and-cadence.md)):**
  - Run a mandatory final-acceptance audit on `不是/并非……而是……` and sibling antithesis templates: keep an occurrence only for genuine conceptual disambiguation, documented rebuttal, targeted critique, or an indispensable scope boundary; rewrite every decorative or consecutive occurrence into direct positive or causal prose.
  - Replace weak-verb nominalizations (`为……提供了重要途径`, `进行/实现/推动/构建 + 抽象名词`) with direct verbs; write declaratively (`平铺直叙`) without rhetorical-question openings or subheadings.
  - Strip AI grantese (`赋能`, `闭环`, `重塑`, `贯通`, `深度融合`, `综上所述`, `值得注意的是`), extreme adverbs (`绝不`, `极其`, `极易`), and English calques (`翻译腔`). Keep explicit grammatical subjects across clauses, and cite Chinese-origin authors by verified Chinese names in Chinese running text while retaining English metadata in the reference list.

### 4. Editing Boundaries, Voice Preservation, and Diff-First Execution
- **Read current disk state first:** Re-read the target file before critiquing or editing so concurrent author changes are never overwritten.
- **Propose before editing master deliverables:** Whenever asked for suggestions, outlines, critiques, or wording options, output compact clause-level Before/After snippets (using `...` to isolate exact deltas) or a standalone HTML diff for multi-sentence revisions, and wait for explicit approval before modifying files. Honor read-only and stop-editing directives immediately.
- **Surgical voice preservation (`保义改写`):** When polishing a human author's rough draft (`糙稿`) or asked to fix grammar and flow only, preserve 100% of original facts, numbers, structure, confidence level, and authentic human textures. Restrict edits to genuine syntax defects, missing referents, punctuation, and exact collocations; never touch unmarked paragraphs or restore user-deleted content.
- **Chunk large file operations:** Keep every individual file write or edit call to at most 80–100 lines.

### 5. Independent Close-Reading Audit & Template-Safe Production
- **Close reading over keyword grepping:** Audit manuscripts in slices of 10–25 sentences by reading slowly as a senior domain editor. Classify each defect strictly as `P0` (blocking factual, numerical, citation, or build error), `P1` (genuine clarity, terminology, or AI-cadence defect), `P2` (optional polish), or `CLEAN`. Report `CLEAN` honestly whenever a slice has no real defects; never manufacture nitpicks.
- **Adversarial verification of external critiques:** Decompose secondary reviewer or AI critiques into atomic sub-claims and check each directly against files and data on disk (`TRUE & CRITICAL`, `PARTIALLY TRUE`, `FALSE / WRONG`) before accepting edits. Reject status inflation and benchmark conflation.
- **Template-safe DOCX, LaTeX, and PPTX workflows:** Never overwrite original master files; edit a suffixed copy and archive checkpoints. Preserve native Word styles, headings, bookmarks, cross-references, native footnotes, and OMML equations with zero raw LaTeX residue. Keep LaTeX sources pure ASCII, verify local builds with zero errors, zero `??`, and zero `Overfull` boxes, and visually inspect high-DPI rendered PDF or native PowerPoint pages before delivery.

## Reference Routing

Read the specific reference guide that matches your current task before editing or auditing:

| Task Type | Reference File | What It Covers |
|---|---|---|
| English manuscripts, abstracts, captions, and style audits | [references/english-prose-and-style-bans.md](references/english-prose-and-style-bans.md) | Punctuation and comma ceilings, AI-cliché kill list with clean rewrites, anti-defensive patterns, units/notation, and cold-reader scan |
| Chinese papers, proposals, technical reports, and `去AI味` passes | [references/chinese-deslop-and-cadence.md](references/chinese-deslop-and-cadence.md) | Eight Chinese AI-prose pattern families, mandatory `不是/并非……而是……` audit, translationese and grantese replacements, syntax, and `保义改写` rules |
| CVs, cover letters, emails, DOCX/LaTeX/PPTX production, and audits | [references/correspondence-and-verification.md](references/correspondence-and-verification.md) | 1-page CV curation, human cover letters, outreach and data-request emails, DOCX/LaTeX/`latexdiff`/PPTX safety, diagram de-AI-ification, and multi-pass close-reading protocol |

## Quick Pre-Delivery Acceptance Gate

Before handing back any drafted or edited document, verify all seven checks:
1. Zero em-dashes in English prose, zero `---` or long compound dashes in Chinese prose, and flat or decreasing prose `()` count.
2. Zero process narration, provenance tags, unfilled placeholders, stray Markdown fences, or emojis.
3. Every number, denominator, rounding digit, citation, and status label matches verified primary records.
4. Scope is stated positively once without anticipatory referee boilerplate, hype superlatives, or passive-vs-active causal confusion.
5. Language-matched anti-AI patterns (English: `rather than`, 5-part chassis, trailing `-ing` glosses; Chinese: unverified `不是……而是……`, weak-verb nominalizations, grantese, `翻译腔`) are fixed structurally.
6. Every acronym, symbol, and term is defined on first use, with consistent dialect, units, and canonical vocabulary across text, captions, and figures.
7. Edit scope honors user boundaries (Before/After diffs before editing masters; voice preserved on grammar-only passes), and compiled outputs pass log and visual checks.
