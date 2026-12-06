---
name: grant-proposal-writing
description: Draft, revise, and audit Chinese (本子) and English/bilingual scientific grant and compute-resource proposals, covering section logic, feasibility, non-AI prose, figures, and official DOCX templates.
---

# Grant Proposal Writing

Use this skill whenever drafting, restructuring, polishing, formatting, or auditing a scientific grant proposal (Chinese 本子, fellowship application, or bilingual research/compute-credit proposal), as well as synchronizing submitted proposals with post-submission oral defense materials.

## Core Reviewer Psychology (`价值导向` & `大同行` Readability)

A grant proposal is **not** a narrow specialist journal paper. Cross-subfield panelists (`大同行`) scan quickly under heavy load; every opening and transition must make four beats effortless to verify:

1. **Strategic & scientific value:** Why solving this problem matters to the field and major engineering or scientific needs (`能干什么、有什么用`).
2. **Concrete bottleneck:** What single unresolved mechanism or quantitative limit currently blocks progress, backed by orders of magnitude and explicit baselines, avoiding vague adjectives (`极高`, `大幅`, `huge`, `ultra-fast`).
3. **Explicit knowledge gap:** Why prior work has *not* solved it yet (calibrate verbs so empirical fits are never misstated as solved predictive laws).
4. **Why this method works now:** Why the proposed pathway is technically sound, appropriately scoped to the grant duration, and executable by this applicant/institution.

Write in a plain, direct, declarative academic register (`平铺直叙`). Avoid first-person essayistic storytelling, rhetorical questions, grandiose self-praise (`提出……创新思想`), and defensive hedging.

## End-to-End Proposal Logic Chain

Every section plays one distinct logical role. Never blur boundaries across sections:

```text
标题 & 摘要 (Standalone 400-char Chinese / concise EN pitch: Bottleneck -> Gap -> Key Question -> 3-Tier Plan -> Verifiable Output)
  ↓
立项依据 (1.1 Significance Funnel -> 1.2 State of the Art & Gap Analysis -> 1.3 Concise Synthesis 小结)
  ↓
研究内容 (2.1 Scientific questions & mechanisms, NEVER software chores; 3 progressive tiers with explicit transitions)
  ↓
研究目标 (2.2 2–3 compact, scale-appropriate objectives mapped 1:1 to Research Content)
  ↓
拟解决的关键科学问题 (2.3 Crisp declarative mechanisms, zero interrogatives, deeper than the title)
  ↓
研究方案与技术路线 (2.4 Quantitative equations, parameters, algorithms, validation protocols + dual-track fallback)
  ↓
可行性分析 (2.4/2.5 4-pillar evidence: theory, technical route, application prospects, applicant + host platform)
  ↓
特色与创新 (2.5 Conceptual/methodological Characteristics + mechanistic/algorithmic/data Innovations; never routine verb lists)
  ↓
年度研究计划 & 预期研究成果 (2.6 Quarterly certification milestones + Gantt -> 2.7 1:1 outcome entities + submission targets)
  ↓
研究基础、工作条件与差异化 (3.x Credentials + plain-narrative prior work + host labs + thesis/grant boundary + CV/attachments)
```

## Non-Negotiable Hard Rules

1. **Strict functional separation across sections:** Keep `立项依据` (especially `国内外研究现状`) strictly focused on field context, literature, and unresolved gaps. Never insert `"本项目拟……"` or advertise the applicant's own plan inside literature-review paragraphs.
2. **Separate Content, Plan, Goals, and Innovations:**
   - **Research Content (`研究内容`)** = scientific questions, physical/domain mechanisms, criteria, and cross-scale feedback (never coding tasks).
   - **Research Plan (`研究方案`)** = concrete quantitative execution (equations, parameter sweeps, algorithms, error/speedup criteria, validation protocols).
   - **Innovations (`特色与创新`)** = conceptual, mechanistic, algorithmic, or physics-constrained data breakthroughs (never routine verbs like `提取`, `识别`, `优化`).
3. **Accurate organizational voice for individual grants:** In doctoral, postdoctoral, or individual fellowship proposals, **never** write `"团队"` (`team`). Anchor capabilities strictly in the individual applicant and the host institution's platform (`依托单位`).
4. **Scoped realism over whole-system overreach:** Commit the central proposal to a defensible research prototype and representative mechanism closure (`全链条仿真` / `代表性跨尺度仿真` / `关键阶段仿真`), never an unexecutable production-scale `"全流程仿真"`. Pair high-risk methods with a visible dual-track fallback and mid-project go/no-go gate.
5. **Measured resource & compute budgets:** Replace vague resource statements (`具备算力资源`) with concrete institutional/national platform access, measured baseline runs on existing hardware (explicitly labeled as reference costs, not linear cross-generation guarantees), Phase-1 benchmarking gates, verified concurrency/wall-clock arithmetic, and a ~10% restart/control buffer.
6. **AI/LLM tooling boundary:** Never list internal AI coding assistants or agent harnesses as independent scientific deliverables in a domain-science grant. Frame them, if relevant, as existing engineering infrastructure whose outputs are independently certified by conservation laws, analytical relations, unit/regression tests, high-fidelity benchmarks, and experimental constraints.
7. **Authentic Chinese prose & anti-AI de-slopping (`去AI味`):** Write declaratively; convert chained indirect questions (`如何……、如何……`) into nominalized phrases; ban AI grantese (`重塑`, `打通……链条`, `深度赋能`, `涌现`, `综上所述`, `不可估量`) and literal calques (`前向模型` → `正演模型`); enforce foreshadow-and-payoff (never introduce a new variable abruptly in an `因而`/`因此` conclusion); separate physical mechanisms from numerical discretization; and audit Chinese verb-object collocations (`语病`). In English grant prose, eliminate em-dashes (replace with commas, colons, semicolons, or sentence breaks; avoid parenthetical asides).
8. **Official template, citation & format fidelity:** Treat official `.docx` templates strictly as structural/visual convention (never factual authority) and keep originals read-only. Replicate exact measured fonts, sizes, hex colors, numbering levels, and page breaks; render equations structurally (native OMML/formatted runs, never raw `_eff`); restrict numbered `[k]` citations strictly to Section 1 when guidelines forbid them later; strip all URLs/DOIs from grant bibliographies/CVs; and deliver zero-Markdown plain text for online portal form boxes.
9. **Advisor markup minimal-edit discipline:** After supervisor or PI review, present a paragraph-indexed edit plan (`keep / delete / relocate / fill`) separating frozen vs. editable paragraphs. Leave unmarked paragraphs strictly verbatim, never restore advisor-deleted text, and replace references in-place under fixed citation caps so frozen citations keep their numbers.
10. **Global cross-section consistency sweep:** After any change to title, core terminology, scope boundary, budget/duration, or publication status, synchronize Title, Chinese/English Abstracts, Key Scientific Question, Research Content, Goals, Plan, Schedule/Gantt, Figures/Captions, CV, Attachment Remarks, and file metadata before delivery.

## Scientific-Integrity Contract

Prose polishing (`保义改写`), space compression, and figure redrawing must **never** fabricate, alter, or overstate quantitative measurements, baseline conditions, error bounds, compute-hour calculations, conservation budgets, publication statuses, reviewer quotes, or validation scope:
- Keep completed/published work, ongoing unverified branches, and proposed future calculations explicitly separated.
- Concretize optimization or efficiency goals with exact metric definitions and identical-driving-condition, identical-model baselines (never count cross-model differences as design gains, and never invent improvement percentages before calculations converge).
- Frame planned papers as submission milestones (`拟撰写并投稿`), never guaranteed acceptances.
- Never submit, upload, or contact a funding agency without explicit user authorization.

## Standard Workflow

1. **Scope & Template Audit:** Read call guidelines, character/page limits, and official templates (read-only). Map the proposal's core bottleneck, feasibility tiers, and target audience (`大同行` vs. specialist panel).
2. **Logic-Chain Outline:** Lock the 1:1 spine across Title, 400-char Abstract, Section 1 gaps, Research Content (3 tiers), Goals, Key Scientific Question, Technical Route/Plan, Innovations, and Expected Outcomes before drafting body prose.
3. **Drafting & De-Slopping:** Draft in crisp declarative prose (`平铺直叙`), build authentic non-AI technical figures/flowcharts matched to body text, and apply the Chinese/English de-slopping and collocation checks.
4. **Template-Safe Assembly & Visual Verification:** Populate DOCX via surgical XML edits (or style-matched rebuild when adapting an unrelated sample) or format clean plain-text portal boxes; run programmatic checks (placeholders, headings, citation continuity, counts) AND visually inspect rendered pages in a real office renderer.
5. **Simulated Panel Audit & Post-Submission Sync:** Run the panel-review rubric before submission; after submission, freeze the watermark-free submitted PDF as the single ground truth for any downstream defense slides and scripts.

## Detailed References

Read these reference guides for section rules, prose rewrite patterns, and audit checklists:

- [Section Architecture & Logical Chain](references/section-architecture.md): Section-by-section blueprint from Title and 400-character Abstract through `立项依据`, `研究内容`, `研究目标`, `拟解决的关键科学问题`, `研究方案/技术路线`, `特色与创新`, `年度计划`, `预期研究成果`, `研究基础/工作条件`, dissertation differentiation (`查重/差异化`), CV/recommendation/attachment remarks, online portal forms, and defense synchronization.
- [Chinese Grant Prose, De-Slopping, Figures & DOCX Hygiene](references/chinese-grant-prose-and-deslop.md): Concept closure, physical-vs-numerical separation, Chinese syntax and collocation (`语病`) fixes, AI-slop and calque replacement tables, backbone-first abstract restructuring, authentic anti-AI grant figure/flowchart standards, DOCX XML template-safe editing, citation/pagination engineering, and plain-text portal rules.
- [Feasibility, Resource Budgeting & Panel Review Audit](references/feasibility-and-review-audit.md): Feasibility-tiered scoping matrix, 4-pillar individual-grant framing, dual-track fallback and mid-project go/no-go gates, measured compute/resource budgeting, AI-tooling certification boundaries, advisor-markup minimal-edit protocol, preliminary-work positioning, and a simulated panel-review plus pre-submission audit rubric.
