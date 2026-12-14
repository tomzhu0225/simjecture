---
name: scientific-presentations
description: Design, revise, and audit scientific slide decks (PPTX, Beamer, interactive HTML/PDF), thesis and grant defenses, timed spoken scripts, and science narration with rendered visual QA.
---

# Scientific Presentations

Design, revise, or audit research decks, defenses, seminar talks, timed spoken scripts (`逐字稿`/`发言稿`), science videos, or outreach packages.

Presentation polish never alters scientific semantics. Never fabricate, inflate, or soften quantitative metrics, uncertainty bounds, publication statuses, or machine-readable evidence contracts. Treat the submitted manuscript, non-watermarked proposal PDF, verified raw data, and workspace files as ground truth.

## Reference Guides

- [Slide Design & Toolchain QA](references/slide-design-and-visual-hierarchy.md): one-claim budgets, editorial palettes, typography, figure adaptation, templates, and QA gates.
- [Defense Decks & Speech Scripts](references/defense-and-speech-scripts.md): talk arcs, intuition-first pedagogy, zero-leakage rules, spoken scripts, syllable timing, and Q&A.
- [Science Narration & Outreach](references/science-narration-and-outreach.md): epistemic ledgers, bilingual narration, animation sync, voiceover mastering, and outreach cards.

## Slide-vs-Speech & Visual Rules

- **Separate slides and speech:** Keep one claim per slide (add slides rather than shrinking fonts). Cut ~50% of draft prose into terse anchors and move caveats/citations to notes. Use declarative finding titles (`陈述句`/verb-object phrases), never generic labels or "Why..." questions.
- **Zero meta-scaffolding or collisions:** Strip narrator signposts (`过渡：`, `呼应前半场`, slide IDs), jokes, internal tags (`L1–L4`), repo paths, and unexpanded acronyms. Audit domain symbols (`B`, `J`), pair bilingual terms on first use in Chinese talks, and keep intuition-first pacing uniform across acts.
- **Editorial visuals & typography:** Ban heavy card walls, pastel boxes, bento grids, neon fills, rainbow borders, and garish covers. Use one dominant color (60–70%), crisp contrast, at most one red accent, and varied layouts. Keep labels `>= 22 px` (`1920×1080`) / `>= 15.5 pt` (PDF), `>= 26 px` body, `>= 0.58` dimming, natural punctuation instead of `/`, and zero orphan wraps (`单字折行`); never shrink one box to hide overflow.
- **Adapted figures:** Prefer empirical plots, photos, or clean vectors; crop paper grids to 1–3 enlarged panels at exact aspect ratio, localize labels, rebuild bitmaps as shapes, and check caption order.

## Defense Compliance, Scripts & Toolchain QA

- **Templates & zero leakage:** Match defense templates verbatim (fields, order, counts, fonts, unnumbered cover/acknowledgment, no unrequested backups) by subtracting clutter in place. Scrub prohibited IDs, advisor names, portraits, filenames, and paths from slides, media, notes, and `core.xml`.
- **Natural timed scripts:** Write full-sentence oral paragraphs without slide-pointing crutches, hype modifiers, or calques; explain mechanisms instead of reading tables. Budget ~200–225 CJK chars/min (+3–4 syllables per acronym/number, +0.7–2s/flip), finish 15–30s under strict cutoffs, and sync slides, PDFs, `i / N` pagination, and scripts.
- **Toolchain & QA:** *PPTX:* native shapes/bullets, OOXML structure edits before text via `defusedxml`, mutate `run.text`, bind fonts, strip `advTm`. *Beamer:* 16:9 macros, responsive TikZ, escaped `\_`, zero `Overfull`. *HTML/PDF:* offline IIFE HTML with strict CSP, zero unsafe DOM sinks/`<foreignObject>`/`<pattern>` hatches, `?print=1` 16:9 PDF, PyMuPDF `garbage=2` (never `4`). Run placeholder/pagination, schema/compile/CSP, and native PDF+PNG QA; for outreach videos, keep an epistemic fact ledger, check ASR before EBU R128 mastering, and re-plot mobile cards from raw data.
