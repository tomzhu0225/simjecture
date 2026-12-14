---
name: academic-prose-craft
description: Audit and edit English and Chinese academic prose, CVs, cover letters, research emails, and DOCX/LaTeX/PPTX deliverables with anti-AI style rules and numerical parity.
---

# Academic Prose Craft

Use this skill when drafting, polishing, proofreading, or auditing papers, supplements, grants, peer-review replies, CVs, cover letters, emails, or announcements in English or Chinese.

## Scientific Integrity & Scope

1. **Preserve semantics.** Polishing never fabricates, alters, rounds inconsistently, or softens quantitative evidence, uncertainty bounds, proof scopes, or machine-readable contracts.
2. **Diagnostic cues only.** Apply de-slopping strictly for clarity and directness, never as authorship-detection claims or to evade disclosures.
3. **Formal register.** Prefer clear subjects, active verbs, and evidence-backed logic; never degrade scholarly prose into slang, chat, fake typos, or emojis.
4. **Sensitive-credential gate.** If text contains real passwords, API keys, tokens, private keys, or cookies, stop immediately without quoting or masking them and ask the user to remove them first.

## Cross-Cutting Hard Rules

- **Punctuation & hygiene:** Ban English em-dashes (`---`/`—`) across all academic outputs (use commas, colons, semicolons, or breaks; keep en-dashes for ranges/compounds). In formal Chinese prose, use half-width hyphens (`A-B-C`) inside compound chains and avoid `---`/`——`. Keep non-math `()` flat or decreasing and drop prose `()` from captions. Strip workflow narration (`本文通过……`, `In this revision we...`), provenance tags, placeholders (`XX`), stray fences, and emojis.
- **Anti-defensive voice & parity:** State scope positively once without anticipatory disclaimers (`this work does not...`) or self-diminishing tags, while never inflating claims. Bind tables and bounds by script from frozen records; anchor residuals to same-unit totals; attach denominators and baselines to ratios/speedups; separate internal checks from external validation, formal proofs from native binaries, targets (`could`) from achieved results, and enablers from drivers. Keep failed checks and negative results visible.
- **Language-matched de-slopping:** Never mix English and Chinese heuristics:
  - *English* ([English Prose & Style Bans](references/english-prose-and-style-bans.md)): drop `"rather than"` crutches, `"not X, but Y"` templates, symmetrical binaries, trailing `-ing` glosses, non-contrasting `, while`, and software-log diction; aim for ~15–25 word one-comma sentences, defined acronyms/symbols, and axis-matched units (`m/s`).
  - *Chinese* ([Chinese De-Slopping & Cadence](references/chinese-deslop-and-cadence.md)): audit every `不是/并非……而是……` (keep only for disambiguation, rebuttal, or scope boundary); replace weak-verb nominalizations (`进行/实现/推动 + 抽象名词`) with direct verbs; write declaratively (`平铺直叙`); strip grantese (`赋能`, `闭环`, `重塑`, `综上所述`), extreme adverbs, and calques (`翻译腔`).
- **Boundaries, audits & templates:** Read disk state first; show Before/After or HTML diffs before editing masters. On rough drafts (`糙稿`) or grammar-only passes (`保义改写`), keep 100% of facts, numbers, structure, and voice; chunk edits to $\le 80$–100 lines. Audit 10–25 sentence slices (`P0`/`P1`/`P2`/`CLEAN`, verifying critiques on disk). Edit suffixed DOCX/LaTeX/PPTX copies preserving styles, OMML, ASCII TeX, and visual QA. See [Correspondence & Verification](references/correspondence-and-verification.md).
