---
name: scientific-presentations
description: Design, revise, and audit scientific slide decks (PPTX, Beamer, interactive HTML/PDF), thesis and grant defenses, timed spoken scripts, and science narration with rendered visual QA.
---

# Scientific Presentations

Use this skill when designing, revising, or auditing research slide decks, grant or thesis defenses, seminar talks, time-budgeted spoken scripts (`逐字稿`/`发言稿`), science-communication video scripts, or visual research-outreach packages.

Presentation polish never alters scientific semantics. Never fabricate, inflate, or soften quantitative metrics, uncertainty bounds, publication statuses, or machine-readable evidence contracts. Treat the final submitted manuscript, non-watermarked proposal PDF, verified raw data, and current workspace artifacts as the sole ground truth.

## Reference Guides

Read the relevant guide before drafting or editing specialized deliverables:
- [Slide Design, Visual Hierarchy & Toolchain QA](references/slide-design-and-visual-hierarchy.md): one-claim-per-slide budgets, editorial palettes, projector typography, projection figure adaptation, template fidelity, and PPTX/Beamer/HTML+PDF QA gates.
- [Defense Decks, Talk Architecture & Speech Scripts](references/defense-and-speech-scripts.md): talk-type narrative arcs, intuition-first pedagogy, defense zero-leakage compliance, natural spoken scripts, syllable-based timing, and Q&A preparation.
- [Science Narration, Video Production & Public Outreach](references/science-narration-and-outreach.md): fact/epistemic ledgers, Chinese and bilingual science narration, dynamic animation sync, voiceover mastering, and mobile-first outreach cards.

## Core Slide-vs-Speech Architecture

Slides and speech perform separate jobs: slides provide visual anchors, empirical evidence, and spatial structure; the speaker carries narrative flow, causal reasoning, and detail.

1. **One core claim or intuition per slide.** Never cram two mechanisms onto one frame; add slides and never compress margins or shrink fonts.
2. **Speak less on stage.** Cut roughly half of first-draft slide prose. Keep on-slide text to terse factual anchors and headline metrics; move caveats, secondary details, and full citations or DOIs into speaker notes.
3. **Lead with declarative finding titles.** Write concise declarative findings (`陈述句`) or parallel verb-object phrases (`动宾短语`); avoid generic labels, slogans, or rhetorical "Why..." questions. Repeat exact titles across consecutive slides covering the same study.
4. **Ban meta-scaffolding and AI clichés.** Keep format jokes ("saying goodbye to static slides"), narrator signposts (`过渡：`, `前半场回顾`, `呼应前半场`, `回到全局：`, `转入第X章`, raw slide IDs), hollow closing platitudes, and theatrical metaphors off slides and scripts; transitions belong strictly in natural speech.
5. **Run a naive-audience and symbol-collision audit.** Strip internal codes (`L1–L4`, `Tier A–D`, `Phase X`), raw repository paths, compiler or version-control jargon, and unexpanded acronyms. Check symbols against the audience's home discipline (for example, avoid unitless `1B` where listeners read $B$ as magnetic field, or `det J` where $J$ means current density). Pair key terms bilingually (`中文术语 (English Term)`) on first mention in Chinese technical talks.
6. **Maintain intuition-first parity across all acts.** Present the roadmap and end-to-end workflow upfront before deep dives. Give your own research section the same patient, visual pedagogy as the introductory act; never teach fundamentals slowly and then dump dense metric tables in the second half. Pair headline results with honest scope boundaries and caveats.

## Visual Density, Typography & Figure Hierarchy

- **Reject heavy card walls and generic AI styling.** Ban pastel candy boxes, repetitive bento grids, neon fills, rainbow borders, title underlines, edge accent stripes, and garish full-bleed solid-color covers or closings.
- **Use a restrained editorial palette and varied rhythm.** Commit to one dominant color (60–70% visual weight), crisp high-contrast surfaces (white-backed clean-bordered cards, hairline dividers, or dual dark-chalkboard / light-paper modes), and distinct semantic palettes across major narrative regimes. Reserve red strictly for at most one distinguishing achievement or bottleneck per slide, and alternate layout archetypes across consecutive sibling slides to prevent visual fatigue.
- **Enforce projector-grade typography floors.** Keep prose and labels `>= 22 px` on `1920×1080` canvases (`>= 15.5–16.5 pt` in 16:9 PDF, `>= 26 px` body, `28–50 pt/px` titles), WCAG AA/AAA contrast, and dimming opacity `>= 0.58`. Match font families and sizes uniformly across equivalent roles, use `~1.5×` line spacing in multi-line top banners, replace `/` with natural punctuation (`、` / `与` / `and`), and eliminate single-character orphan wraps (`单字折行`). Never silently shrink one box's font to hide overflow; trim copy, widen containers, or split slides.
- **Adapt authentic figures for 16:9 projection.** Prefer empirical plots, facility photos, or clean 2D vector diagrams over crude mockups, AI stock art, or noisy UI screenshots. Never paste dense paper grids verbatim: crop margins and debug titles, enlarge 1–3 focal panels (unless the full figure is requested), preserve aspect ratios strictly, localize schematic labels to the deck language, rebuild illegible bitmap schedules as native editable shapes, and verify every caption against rendered panels left-to-right.

## Defense, Talk Pacing & Spoken-Script Discipline

- **Match the talk type and obey templates verbatim.** Separate internal progress updates from public conference talks and never translate internal decks literally; honor advisor topic-ratio caps and omit minor bug-fix lists or debugging detours from external talks. On defense or institutional templates, mirror cover fields, section titles and order, per-section slide counts, banner rules, font hierarchy, and pagination verbatim (cover and acknowledgment unnumbered; no unrequested backup slides), and improve slides by subtracting clutter in place without blank-canvas resets.
- **Enforce zero-leakage defense compliance.** Audit slides, screenshots, photos, video frames, hidden slides, speaker notes, and XML metadata (`core.xml`) to scrub prohibited identifiers, advisor names, unlisted portraits, internal filenames, and local paths; keep a clean zero-person standalone backup deck ready when a visual rule is ambiguous.
- **Write continuous, natural spoken scripts (`逐字稿`/`发言稿`).** Format scripts as warm, full-sentence oral paragraphs from opening through closing, never bullet lists or clipped late-act cue-card fragments. Ban slide-pointing crutches (`先用这一页说明...`, `下面这张表不需要逐项念参数...`), outline-colon agendas (`聊清楚四件事：…`), hype modifiers (`坚实`, `海量`, `首创`, `颠覆`), and English calques. Summarize dense tables as physical mechanisms and causal logic; do not recite parameter rows.
- **Budget time by real spoken syllables with a buffer.** Calibrate Chinese delivery at ~200–225 CJK characters/minute, adding ~3–4 syllables per English acronym or multi-digit number plus ~0.7–2 seconds per slide flip and demo buffer. Finish 15–30 seconds under strict defense cutoffs (1–2 minutes under longer talks), pre-mark 1–2 compressible slides, and synchronize slides, PDFs, `i / N` pagination, publication statuses, and spoken scripts together on every revision.

## PPTX, Beamer & Interactive HTML/PDF Workflow Discipline

- **PPTX / OOXML:** Build native editable shapes, charts, connectors, and native paragraph bullets (never fake bullets with shapes or literal `•`). On template decks, unpack OOXML and finish all structural operations (duplicating, reordering `<p:sldIdLst>`, deleting entire unused slot groups, pruning orphans) *before* editing text; parse with `defusedxml`, mutate `run.text` (not `text_frame.text`), bind East Asian and Latin fonts explicitly, choose metric-safe fonts, and strip all `<p:transition advTm="..."/>` auto-advance timers.
- **LaTeX / Beamer:** Use clean 16:9 widescreen styling (such as Metropolis) with centralized macros, avoiding hardcoded per-slide coordinates, automatic `\AtBeginSection` dividers synced to PDF bookmarks, responsive TikZ (`\resizebox{\linewidth}{!}`), escaped `\_` in `\texttt{}`, zero raw Markdown backticks, real presenter names in `\author{}`, and zero `Overfull`/`Underfull` warnings. Omit `\note{}` and local video links (`\href{run:...}`) unless requested, and obey "do not compile" instructions.
- **Interactive HTML/SVG & deterministic 16:9 PDF export:** Bundle offline, zero-CDN single-file classic-IIFE HTML runnable under `file://` and `http://127.0.0.1` (never `0.0.0.0`), with strict SHA-256 CSP, zero unsafe DOM sinks (`innerHTML`, `outerHTML`, `insertAdjacentHTML`, `document.write`, `eval`, `new Function`, `on*=`, `setAttribute('style', ...)`), zero SVG `<foreignObject>`, and deterministic `?print=1` 16:9 PDF states (`1440×810 pt`, zero active animations). In Playwright + PyMuPDF pipelines, lock `garbage=2` (never `garbage=4`, which corrupts Type3 CJK glyphs into tofu boxes) and ban SVG `<pattern>` hatch fills (which bloat PDF pages >100×).
- **Mandatory rendered visual QA:** Never ship from source code alone. Complete three checks: (1) text and placeholder sweep verifying `i / N` pagination, publication status, and zero draft markers; (2) schema, compile, or security integrity check (`--original`-baselined OOXML validation, clean TeX compile, or CSP + `/g0` CJK parity gate); and (3) fresh native rendering to PDF and high-resolution PNG contact sheets inspected for overflow, clipping, orphan wraps, aspect distortion, colorbar collisions, and metadata leaks.

## Science Narration & Outreach Guardrails

For public science videos and outreach packages, keep an internal fact and epistemic ledger separating evidence tiers, verify recent demonstrations before claiming feasibility, combine continuous programmatic animations with authentic domain footage in place of static narrated slideshows, audition voices and verify pronunciation/ASR before EBU R128 mastering, and re-plot simplified mobile-first 16:9 outreach cards from raw data. See [Science Narration, Video Production & Public Outreach](references/science-narration-and-outreach.md).
