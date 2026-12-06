# Chinese Grant Prose, De-Slopping, Figures & DOCX Hygiene

Authentic, high-scoring grant prose reads like an experienced researcher explaining a sharp scientific bottleneck directly to peers, never like a translated English draft, a textbook entry, or a generic LLM essay. This reference covers concept logic, Chinese syntax/collocation repair, anti-AI de-slopping, visual craft, and template-safe document engineering.

## 1. Concept Hygiene & Logical Cohesion

### Foreshadow-and-Payoff Rule (No "出场即总结")
- **Never introduce a new technical quantity abruptly inside a `因而`/`因此` conclusion.** Every causal connector requires an established premise in preceding sentences, and every newly named physical or methodological parameter must be paid off later in concrete `研究内容` or `研究方案` tasks. If a parameter appears once in a conclusion and never returns, delete it.

### Explicit Causal Closure Across Adjacent Sentences
- When transitioning from a microscopic or underlying phenomenon (Sentence 1) to a macroscopic or effective modeling parameter (Sentence 2), state the equivalence or manifestation directly so the reviewer does not have to bridge a stiff textbook definition:
  - *Weak (textbook definitionese):* `……是描述A及其对B影响的重要参数。`
  - *Strong (active causal bridge):* `在宏观模型中，这一效应集中体现为……；它反映……，并直接决定……`
- Active, verb-driven bridges eliminate tangled `及其` noun stacks and plant a natural hook for downstream research tasks.

### Strict Separation of Physical Reality vs. Numerical Treatment
- **Never conflate natural mechanisms with discretization artifacts.** Do not write that a physical parameter *"affects the speed of X in numerical calculation."* Separate explicitly:
  - What nature governs physically (rates, coupling strengths, instability thresholds, dissipation channels).
  - What governs solver requirements (grid resolution, stiffness, time-step limits, algorithmic complexity).

### Register Calibration: Declarative & Domain-Native
- Write in plain, direct, declarative prose (`平铺直叙`) using standard proposal lead-ins (`本项目拟……`, `其中……被认为是……`); avoid translated first-person narrative (`我在做……时一直想弄清楚一个问题……`) or rhetorical questions.
- Keep project/funding framing (e.g., resource-driven design choices) inside proposals where appropriate, and swap it for scientific/engineering framing (`工程实施条件`) when adapting text for archival journal papers.
- Do **not** add redundant closing fluff or celebratory wrap-ups ("不要画蛇添足") to paragraphs that already end directly.

## 2. Chinese Grant Syntax & Collocation Audit (`语病排查`)

### Declarative Nominalization Over Indirect-Question Chains
- Avoid chained indirect-question clauses (`如何……、如何……以及如何……`) in formal grant prose. Convert them into crisp nominalized phrases (`……的方式/过程、……的传递机制以及……的演化行为`).
- **Subject positioning for momentum:** When transitioning directly into planned research tasks, promote the causal drivers to grammatical subject (`A、B以及C，共同决定了D`). Keep `D取决于……` when stating pure background facts.

### Breaking Nested Long Sentences (`长难句`) & Punctuation Clarity
- Break Chinese sentences exceeding ~60–80 characters with stacked clauses into crisp single-judgment sentences (**≤50 characters** in abstracts and summaries). Separate macro strategic judgments from concrete institutional/program examples, and split long concluding sentences at natural pivots (e.g., before `这对于……`).
- **Balanced compound transitions:** When linking parallel strategic imperatives (such as concurrent experimental construction and theoretical modeling), use compound frames (`在……加快建设的同时，……也需要同步推进`) in place of abrupt clipped sentences.
- **Pause after long prepositional frames (`断句不清`):** Always place a comma between a long `针对……` phrase and its main verb (`针对……，总结……`) to prevent garden-path misparsing.
- **Anchor grammatical subjects (`主语缺失`):** Never start a standalone sentence with a dangling result conjunction like `使得……`. Break overly long chained clauses (`明确……后，进一步……，通过……，进而……`) or restate `本项目`/`本研究` as the explicit subject.

### High-Frequency Collocation Fixes (`搭配不当`)

| Defect Type | Problematic Pattern | Corrected Idiomatic Pattern |
|---|---|---|
| Bare VP after `指导` | `指导：减少……、改善……` | `为以下方面提供指导：……` or `指导相关设计，以减少……、提升……` |
| Action verb + mode noun | `产生/实现两种工作模式` | `兼具……与……两种能力` or `既可用于……，又可用于……` |
| Process vs. outcome mismatch | `改善传热过程与效率` / `调节……作用` | `优化传热过程，提升传热效率` / `调控……行为` or `强化……效应` |
| Adjacent-verb ambiguity | `利用……认识调控关键过程` | `利用……认识并调控关键过程` |
| Subject-predicate mismatch | `该机制目前缺乏认识` | `该机制尚未得到系统阐明` |
| Non-parallel transition | `从“解释现象”深化为“定量模型”` (VP→NP mismatch) | `从定性分析转向定量建模` (strictly parallel structure) |
| Under-governing head noun | `物理过程、输运规律与构型的设计` | `物理过程与输运规律研究及构型优化设计` |
| Adjacent lexical/verb echoes | `战略途径……前沿战略方向` / two `持续参与` | `战略途径……前沿方向` / vary predicates across clauses |
| Stacked bio openers | `关于……，……；关于……，……` | Direct topic-led clauses (`研究内容分别聚焦……与……`) |

### Backbone-First Restructuring for Dense Abstracts
When polishing an overloaded 400-character Chinese abstract while preserving 100% of original meaning (`保义改写`):
1. Split combined background-and-mechanism openers into two crisp sentences (Sentence 1: strategic/domain background; Sentence 2: mechanism and impact).
2. Split ultra-long pre-modifiers (`围绕……这一关键科学问题，开展……`) using a backbone-first comma or colon phrase (`本项目围绕核心关键科学问题，即跨尺度耦合与反馈调控机理，分三个层次开展研究：`) so reviewers grasp the sentence anchor immediately without relying on double em-dashes. *(In both Chinese and English formal grant prose, eliminate em-dashes and split nested clauses with commas, colons, semicolons, or sentence breaks; avoid mechanical parenthetical asides.)*
3. Replace indirect `通过……与……对照` nominal chains with direct active verb pairs (`开展……模拟并与……对照`), insert structural `的` to break dense noun stacks, and put closing impact phrases in parallel verb-object triplets (`减少……、提高……、改善……`).

## 3. Anti-AI De-Slopping (`去AI味`) & Calque Kill List

### Hollow Grantese & "Deep-Sounding" Filler ("大而空") to Eliminate

| AI Slop / Buzzword | Why Reviewers Reject It | Natural Academic Chinese Replacement |
|---|---|---|
| `重塑`、`深度赋能`、`工程贯通` | Corporate/LLM hype with zero physical content | State concrete mechanism or quantitative improvement |
| `打通……链条`、`合入主分支` | Informal engineering/AI jargon for `大同行` | `建立……耦合途径`、`在……中得到应用` / `被正式采纳` |
| `涌现` (overused *emergence* calque) | Vague buzzword masking actual causality | Name the concrete collective behavior or transition |
| `升维/回映`、`神谕`、`外包区间` | Cryptic ML/translationese opaque to panelists | Plain operational physics or mathematical description |
| `承载着微观向宏观传递影响的物理信息` | Hollow prestige filler ("大而空") | State what governs what and exactly where it enters the model |
| `为……提供了重要途径` | Roundabout AI predication | Direct predication: `是……的重要途径` |
| `综上所述`、`不可估量`、`重大意义` | Stock AI wrap-up cliché; empty hyperbole | Substantive multi-axis impact tied to concrete outputs |
| `深耕`、`辨识` (when unnecessary) | Over-stylized or stiff register | `长期致力于`、`识别` |
| `（依据所提供CV）`、`均为示意` | Meta-slop and apologetic disclaimers | Delete entirely; verify facts and label schematics accurately |

### Literal English-to-Chinese Calques & Colloquialisms to Upgrade

| Literal Calque / Colloquialism | Idiomatic Scholarly Chinese |
|---|---|
| `前向模型` (*forward model*) | `正演模型` |
| `参数后验` (for broad panels) | `反演参数分布` |
| `X基` (terse `*-based` calque) | `基于X的` |
| `标记点` (*markers*) | `采样点` |
| `剖面` (*profile*, broad readers) | `结构` / `空间分布` |
| `响应` (over-broad *response*) | Domain-exact `稳定性` / `动态演化` |
| `范围内支持` | `通过检验` / `在误差范围内吻合` |
| `演化 + 宾语` (transitive calque) | `求解 / 模拟 + 宾语` |
| `代理模型` (when "agent" conflicts) | `快速预测模型` / `降阶模型` |
| `获得……的使用与反馈` | `被……采用并获得良好反馈` |
| `论文分别研究……` | `研究内容分别聚焦 / 涵盖……` |
| `突破……预测` / `播种……效应` | Natural Chinese verbs matching the physical action |
| `代码` / `高算` / `运动能量` / `物理方式` | `算法/程序` / `高性能计算平台` / `动能` / `物理途径` |
| `在哪个位置、哪个阶段` | `时空演化特性` |
| Mixed near-synonyms (`异常` vs. `反常`) | Pick ONE canonical domain prefix and unify globally |

### Terminology & Verification Discipline
- Expand compressed nominalizations that obscure *which* quantity is averaged, conserved, switched, or matched.
- When an unfamiliar technical shorthand is genuinely needed, define it plainly once on first mention and reuse the canonical form consistently across prose, figures, and captions.
- In English grant prose, avoid vague phrases (`several modules`), chore phrasing (`code development`), absolute buzzwords (`de-black-boxing`), ambiguous terms that conflate distinct physical processes, and sweeping claims (`all researchers`).

## 4. Authentic Grant Figure, Flowchart & Gantt Craft

### Anti-AI Visual Bans
- **Never reuse the exact same subfigure** across multiple figures in one proposal.
- **Ban telltale "AI-vibe" diagrams:**
  - Pastel rainbow multi-column card grids with sparse generic text boxes.
  - Glossy cartoon/pop-sci renderings or synthetic AI-generated facility/machine-room photos (use authentic institutional photos, clean symmetric KPI cards, or print-resolution 3D CAD/simulation cutaways).
  - Verbose AI Gantt headers and axis subtitles (`研究任务安排`, `项目启动后月数`); keep Gantt charts crisp and minimal.
  - Forward slashes `/` concatenating distinct concepts inside one flowchart bubble: split them into separate nodes or clean prose.
  - Dense inline middot (`·`) lists on visual slides/boxes: put each distinct point on its own line.

### Winning Visual Grammar (Replicate-Then-Adapt Workflow)
1. **Replicate geometry, then adapt content:** When designing technical roadmaps, match proven winning aspect ratios (**horizontal/wide ~2.3–2.5:1**), font-size hierarchy, dotted grouping frames, and clean arrow geometry, then populate nodes with original domain content and a distinct, restrained palette.
2. **Restrained color & rich technical density:** Use predominantly black/neutral linework plus **at most 2–3 muted accent colors**; vary structural layouts across sibling figures so diagrams never look stamped from one template. Populate nodes with concrete technical substance (governing equations, task owners, quantitative error/speedup criteria, explicit feedback loops); avoid abstract labels.
3. **Real data panels & target-language localization:** Embed authentic simulation fields, 2D spatial maps, diagnostic reconstructions, or adapted literature visuals (more intuitive for `大同行` than cryptic 1D line plots; avoid awkward vertical subfigures inside horizontal grids). Translate foreign-language schematic callouts directly, re-render dark-canvas 3D visuals onto pure white backgrounds for light pages/slides, match panel heights and font sizes across sibling figures, strip stray photo date stamps or decorative badges, and retain vector sources/rebuild scripts.
4. **Pre-redraw consistency audit:** Before redrawing highlighted proposal flowcharts, cross-check every embedded image against its caption and surrounding body text to catch unadapted template figures copied from unrelated projects, and confirm with the author whether to adapt the diagram to the target proposal before modifying.

## 5. Official DOCX Template-Safe Editing, Citations & Page-Budget Engineering

### Template as Convention, Never Factual Authority
- Keep original official `.docx`/`.xlsx` templates and submitted proposal files **strictly read-only** (back up blank templates before editing, and keep unpacked XML working directories outside the original template).
- Inspect exact template styles before writing: EastAsia vs. ASCII fonts (e.g., official `仿宋_GB2312`, `方正小标宋简体`, or body/heading serif/sans pairings), point sizes, bold/italic states, hex colors (including exact official instruction-prompt blue, avoiding generic gray), alignments, line/paragraph spacing, numbering hierarchy (`（1）（2）` vs. third-level headings), caption italics, and mandatory page breaks (such as an explicit page break between `摘要` and `报告正文`).
- **Zero unauthorized chrome:** Never insert unrequested applicant header banners, email/phone contact bars, keyword blocks, or custom page numbers when the submission portal stamps its own pagination.
- **Choose the least-disruptive edit path:**
  - Prefer **surgical package-preserving XML edits** whenever official form chrome, tables, fields, or content controls must survive intact.
  - Use a **style-matched rebuild** only when adapting a completed sample from a different topic where fragmented XML runs make safe in-place replacement impractical.
- **Single source of truth:** Keep draft Markdown/text sources, DOCX master files, rendered PDFs, and figure scripts strictly synchronized so automated rebuilds never overwrite manual edits made in Word. Deliver an **editable `.docx`**, never a flattened PDF or image-only substitute.

### Structural Math, Typography & Citation Hygiene
- **Structural equations & sub/superscripts:** Render every equation as native Word math (OMML) and every subscript/superscript via native Word formatting runs, never raw ASCII markup (`_eff`) or plain Unicode fallback hacks.
- **Consistent micro-typography:** Standardize compound terms and numeric ranges consistently (e.g., ASCII hyphen `-` where templates require uniform dashes), insert non-breaking spaces (`\u00A0`) between numbers and units (`0.5\u00A0mm`) to prevent cross-line splits, unify full-width Chinese punctuation and quotation marks (`“”`), eliminate wide spacing errors (`计算。 [21]。` or `（ 4 ）`), and strip stray Markdown backslashes around brackets.
- **Section-scoped citations & clean bibliographies:**
  - Restrict numbered `[k]` citations **strictly to Section 1 (`立项依据`)** whenever call guidelines forbid them in later sections, including stripping citation tags from post-Section-1 roadmap/methodology diagrams (track source provenance in separate manifests).
  - Render citation markers as clean superscripts (including inside bold text), keep bibliographies concise and recent (**~20–31 essential peer-reviewed items**, dropping commercial news/tenders and stripping all URLs, DOIs, and preprint links), match exact template formatting (e.g., first 3 authors + `et al.`, `[J]`/`[C]`, year, volume(issue):pages), verify **100% 1-to-1 in-text coverage** with zero uncited orphans, and apply hanging indents with justified alignment.

### Whitespace, Selective Emphasis & Hard Page-Limit Engineering
- **Eliminate page-bottom blank cavities without breaking templates:** Reflow text around figures (placing figures *after* explanatory prose or at subsection ends) and apply subtle, uniform tweaks only to margins or non-official body spacing. Never shrink figures unreadably and never alter official template heading spacing or auto-numbering.
- **Caption & widow hygiene:** Lock every figure with its caption on the same page, use title-style captions without trailing periods, and eliminate single-character orphan/widow wrap lines.
- **Selective bolding & indentation:** Reserve bold emphasis selectively (~≤50% of heavy callouts: only for core thesis statements, key quantitative gaps, innovation takeaways, and standalone publication-status lines). Format standalone bold summary paragraphs with standard 2-character first-line indentation matching body text.

## 6. Online Portal Plain-Text Form Craft

- **Zero raw Markdown:** Strip all `**bold**`, `*italics*`, `# headings`, and backticks before delivering text destined for web application boxes, where raw syntax renders literally as clutter.
- **Exact character budgeting:** Count *every* letter, digit, space, newline, and punctuation mark against strict per-field limits. When compressing, preserve both funder-critical pillars (technical frontier + phased resource plan) while trimming filler prose.
- **Exported PDF pre-submission check:** Inspect the portal's exported application PDF before final submission to catch cross-field duration/budget contradictions, accidental copy-paste field swaps, stray Markdown characters, and long URLs or dates visually clipped by form-box widths.
